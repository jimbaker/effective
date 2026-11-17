"""Append-only decision ledger — a deliberately light SQLModel table + writer.

The "two bookkeepers" split: Absurd checkpoints are disposable
execution state; this is the canonical, append-only semantic record. The table
is write-mostly (no Read/Create variants); its payload is JSONB, typed in Python
on read via the consuming domain's event union.

Appends are idempotent (``ON CONFLICT (event_id) DO NOTHING``); a trigger blocks
UPDATE/DELETE (see the Alembic migration). Imports SQLAlchemy/SQLModel, so it is
pulled only by the production/worker path — never by the recording/replay core.
"""

from datetime import datetime
from typing import Any, assert_never
from uuid import UUID

from absurd_sdk import CancelledTask, FailedTask
from pydantic_core import to_jsonable_python
from sqlalchemy import BigInteger, Boolean, Column, DateTime, column, select, table, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.engine import Connection
from sqlmodel import Field, SQLModel, create_engine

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


def to_sqlalchemy_url(dsn: str) -> str:
    """``postgresql://`` (psql / absurd-sdk) -> ``postgresql+psycopg://`` (SQLAlchemy/psycopg3)."""
    if dsn.startswith("postgresql://"):
        return "postgresql+psycopg://" + dsn[len("postgresql://") :]
    return dsn


class LedgerEntry(SQLModel, table=True):
    __tablename__ = "ledger"

    seq: int | None = Field(
        default=None, sa_column=Column(BigInteger, primary_key=True, autoincrement=True)
    )
    event_id: str = Field(index=True, unique=True)
    kind: str
    workflow_run_id: str | None = Field(default=None, index=True)
    payload: dict[str, Any] = Field(sa_column=Column(JSONB, nullable=False))
    recorded_at: datetime | None = Field(
        default=None,
        sa_column=Column(DateTime(timezone=True), server_default=text("now()"), nullable=False),
    )
    # A counterfactual (D) lineage is fenced off, not separated: every row of a hypothetical run
    # carries this flag (denormalized from the `forked` genesis, `effective.counterfactual`), so
    # the canonical audit view filters with one predicate — `WHERE NOT hypothetical` — and no join
    # (fork-note §4 / §10, the column over derive-by-join). The default projection is
    # canonical-only; a counterfactual view opts *in*. The flag is itself append-only (the
    # UPDATE/DELETE trigger covers hypothetical rows too), so a fork cannot be laundered into the
    # record by flipping it.
    hypothetical: bool = Field(
        default=False,
        sa_column=Column(Boolean, nullable=False, server_default=text("false")),
    )
    # WHO wrote the row (`effective.ops.Writer`). Both nullable, and the nullability is the
    # contract rather than a migration convenience: a direct writer append (a fork's genesis or
    # seal, which bypass `ctx.step`) genuinely has no placement, and every row written before
    # these columns existed has none either. The collision check reads unknown as ALLOW, so
    # neither becomes a landmine.
    writer_task: str | None = Field(default=None)
    writer_placement: str | None = Field(default=None)


class PostgresLedger:
    """Append-only writer over the ``ledger`` table. Satisfies the handler's
    ``LedgerWriter`` protocol (a single ``append(row)`` method).

    ``hypothetical`` marks the whole lineage: a counterfactual (D) run constructs its writer with
    ``hypothetical=True`` and every row it appends is fenced off from the canonical view. It is a
    property of the *writer*, not the row, because a fork is a whole sibling lineage — the flag is
    set once at construction and denormalized to each append (fork-note §4)."""

    def __init__(
        self, dsn: str, workflow_run_id: str | None = None, *, hypothetical: bool = False
    ) -> None:
        self._engine = create_engine(to_sqlalchemy_url(dsn))
        self.workflow_run_id = workflow_run_id
        self.hypothetical = hypothetical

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
        table = LedgerEntry.__table__  # ty: ignore[unresolved-attribute]
        stmt = (
            pg_insert(table)
            .values(
                event_id=row.event_id,
                kind=row.kind,
                workflow_run_id=self.workflow_run_id,
                payload=to_jsonable_python(row),
                hypothetical=self.hypothetical,
                writer_task=None if writer is None else writer.task,
                writer_placement=None if writer is None else writer.placement.stored(),
            )
            .on_conflict_do_nothing(index_elements=["event_id"])
            .returning(table.c.event_id)
        )
        # One transaction, so the read-back cannot see a different world than the insert lost to
        # — the same rule `SqliteApp.spawn` states for its lock, spelled in the idiom this engine
        # has. A concurrent inserter blocks on the unique index until it commits, and the SELECT
        # then reads the committed winner.
        with self._engine.begin() as conn:
            _hold_the_claim(conn, fence)
            if conn.execute(stmt).first() is not None:
                return to_jsonable_python(row)
            held = conn.execute(
                select(
                    table.c.writer_task,
                    table.c.writer_placement,
                    table.c.payload,
                    table.c.hypothetical,
                ).where(table.c.event_id == str(row.event_id.stored()))
            ).first()
        refuse_placed_writer_collision(
            row.event_id, writer, None if held is None else (held[0], held[1])
        )
        assert held is not None  # the conflict this append lost is a row on record
        refuse_a_lineage_collision(row.event_id, self.hypothetical, bool(held[3]))
        return dict(held[2])

    def read(self, event_id: Key) -> dict[str, Any] | None:
        """The payload on record under `event_id` in this writer's lineage: a canonical reader
        reads no hypothetical row, and a hypothetical one no canonical row."""
        table = LedgerEntry.__table__  # ty: ignore[unresolved-attribute]
        with self._engine.begin() as conn:
            held = conn.execute(
                select(table.c.payload).where(
                    table.c.event_id == str(event_id.stored()),
                    table.c.hypothetical == self.hypothetical,
                )
            ).first()
        return None if held is None else dict(held[0])

    def close(self) -> None:
        self._engine.dispose()


class UnfencedRun(LookupError):
    """A fence naming a run its queue does not hold, so no append can be checked against it."""

    def __init__(self, queue: str, run_id: UUID) -> None:
        super().__init__(queue, run_id)
        self.queue = queue
        self.run_id = run_id

    def __str__(self) -> str:
        return f"no run {self.run_id} in queue {self.queue} to fence an append by"


def _hold_the_claim(conn: Connection, fence: LedgerFence | None) -> None:
    """Share-lock the fence's run and task rows in `conn`'s transaction, and raise as Absurd's
    checkpoint write does when the run failed or the task was cancelled."""
    match fence:
        case None:
            return
        case RunFence(queue=queue, run_id=run_id):
            runs = table(
                queue_table("r", queue),
                column("run_id"),
                column("task_id"),
                column("state"),
                schema="absurd",
            )
            tasks = table(
                queue_table("t", queue), column("task_id"), column("state"), schema="absurd"
            )
            held = conn.execute(
                select(runs.c.state, tasks.c.state)
                .join_from(runs, tasks, runs.c.task_id == tasks.c.task_id)
                .where(runs.c.run_id == run_id)
                .with_for_update(read=True)
            ).first()
            match None if held is None else tuple(held):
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
