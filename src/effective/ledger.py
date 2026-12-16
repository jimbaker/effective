"""Append-only decision ledger: the `ledger` table's writer.

The "two bookkeepers" split: Absurd checkpoints are disposable execution state; this is the
canonical, append-only semantic record. Its payload is JSONB, typed in Python on read by the
consuming domain's event union; `effective.ledgerread` reads it.

Appends are idempotent (``ON CONFLICT (event_id) DO NOTHING``), and a trigger blocks UPDATE and
DELETE (`effective/migrations/0001_ledger.sql`; `effective.migrate` applies it). Imports psycopg,
so it is pulled only by the production and worker path, never by the recording and replay core.
"""

import threading
from typing import Any, assert_never
from uuid import UUID

import psycopg
from absurd_sdk import CancelledTask, FailedTask
from psycopg.types.json import Jsonb
from pydantic_core import to_jsonable_python

import effective.pgkeys  # noqa: F401  — registers the `Key` psycopg dumper
from effective.engines.absurd import queue_table
from effective.keys import Key
from effective.ops import (
    AttemptFence,
    LedgerFence,
    LedgerRow,
    RunFence,
    Writer,
    refuse_a_lineage_collision,
    refuse_placed_writer_collision,
)
from effective.postgres import connect


class PostgresLedger:
    """Append-only writer over the ``ledger`` table. Satisfies the handler's
    ``LedgerWriter`` protocol (a single ``append(row)`` method).

    ``hypothetical`` marks the whole lineage: a counterfactual (D) run constructs its writer with
    ``hypothetical=True`` and every row it appends is fenced off from the canonical view. It is a
    property of the *writer*, not the row, because a fork is a whole sibling lineage — the flag is
    set once at construction and denormalized to each append (fork-note §4).

    The writer holds one connection, opened on first use and again after the server drops it.
    A gather's branches append from threads of their own, so each append's transaction holds the
    writer's lock: two transactions cannot interleave on one connection."""

    def __init__(
        self, dsn: str, workflow_run_id: str | None = None, *, hypothetical: bool = False
    ) -> None:
        self.dsn = dsn
        self.workflow_run_id = workflow_run_id
        self.hypothetical = hypothetical
        self._conn: psycopg.Connection[Any] | None = None
        self._lock = threading.Lock()

    def _connection(self) -> psycopg.Connection[Any]:
        if self._conn is None or self._conn.closed or self._conn.broken:
            self._conn = connect(self.dsn, autocommit=True)
        return self._conn

    def append(
        self, row: LedgerRow, *, writer: Writer | None = None, fence: LedgerFence | None = None
    ) -> dict[str, Any]:
        """The payload on record under the row's id: the row, or the row another task appended
        first.

        With a `fence`, the row lands only while the fence's run has not failed and its task is
        not cancelled, and the SDK's `FailedTask` or `CancelledTask` is raised otherwise, as
        `absurd.set_task_checkpoint_state` raises for a checkpoint. The check share-locks the run
        and task rows until the transaction commits: an update that would fail the run or cancel
        the task waits, and the claim sweep, which takes expired runs `FOR UPDATE SKIP LOCKED`,
        passes over the run until a later sweep. The row lands before the run fails, or not at
        all."""
        task = None if writer is None else writer.task
        placement = None if writer is None else writer.placement.stored()
        # One transaction, so the read-back cannot see a different world than the insert lost to
        # — the same rule `SqliteApp.spawn` states for its lock, spelled in the idiom this engine
        # has. A concurrent inserter blocks on the unique index until it commits, and the SELECT
        # then reads the committed winner.
        with self._lock:
            conn = self._connection()
            with conn.transaction():
                _hold_the_claim(conn, fence)
                inserted = conn.execute(
                    t"INSERT INTO ledger (event_id, kind, workflow_run_id, payload, hypothetical, "
                    t"writer_task, writer_placement) VALUES ({row.event_id}, {row.kind}, "
                    t"{self.workflow_run_id}, {Jsonb(to_jsonable_python(row))}, "
                    t"{self.hypothetical}, {task}, {placement}) "
                    t"ON CONFLICT (event_id) DO NOTHING RETURNING event_id"
                ).fetchone()
                if inserted is not None:
                    return to_jsonable_python(row)
                held = conn.execute(
                    t"SELECT writer_task, writer_placement, payload, hypothetical FROM ledger "
                    t"WHERE event_id = {row.event_id.stored()}"
                ).fetchone()
        refuse_placed_writer_collision(
            row.event_id, writer, None if held is None else (held[0], held[1])
        )
        assert held is not None  # the conflict this append lost is a row on record
        refuse_a_lineage_collision(row.event_id, self.hypothetical, bool(held[3]))
        return dict(held[2])

    def read(self, event_id: Key) -> dict[str, Any] | None:
        """The payload on record under `event_id` in this writer's lineage: a canonical reader
        reads no hypothetical row, and a hypothetical one no canonical row."""
        with self._lock:
            held = (
                self._connection()
                .execute(
                    t"SELECT payload FROM ledger WHERE event_id = {event_id.stored()} "
                    t"AND hypothetical = {self.hypothetical}"
                )
                .fetchone()
            )
        return None if held is None else dict(held[0])

    def close(self) -> None:
        with self._lock:
            if self._conn is not None:
                self._conn.close()


class UnfencedRun(LookupError):
    """A fence naming a run its queue does not hold, so no append can be checked against it."""

    def __init__(self, queue: str, run_id: UUID) -> None:
        super().__init__(queue, run_id)
        self.queue = queue
        self.run_id = run_id

    def __str__(self) -> str:
        return f"no run {self.run_id} in queue {self.queue} to fence an append by"


def _hold_the_claim(conn: psycopg.Connection[Any], fence: LedgerFence | None) -> None:
    """Share-lock the fence's run and task rows in `conn`'s transaction, and raise as Absurd's
    checkpoint write does when the run failed or the task was cancelled."""
    match fence:
        case None:
            return
        case RunFence(queue=queue, run_id=run_id):
            runs, tasks = queue_table("r", queue), queue_table("t", queue)
            held = conn.execute(
                t"SELECT r.state, t.state FROM absurd.{runs:i} r "
                t"JOIN absurd.{tasks:i} t ON r.task_id = t.task_id "
                t"WHERE r.run_id = {run_id} FOR SHARE"
            ).fetchone()
            match held:
                case None:
                    raise UnfencedRun(queue, run_id)
                case (_, "cancelled"):
                    raise CancelledTask()
                case ("failed", _):
                    raise FailedTask()
        case AttemptFence():
            raise TypeError("a Postgres ledger is fenced by an Absurd run, not a SQLite attempt")
        case unreachable:
            assert_never(unreachable)
