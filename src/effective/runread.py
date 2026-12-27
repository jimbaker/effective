"""What a run view reads from a store, composed from the substrate's readers.

The shaping lives in `effective.runview` (the joins) and `effective.graph.view` (the projections);
this module says which readers a surface calls and in what order, so a surface holds no database
code. A consumer renders a run with `to_markdown(view(store, task_id))` and no UI installed.

A store is named as `effective.engines.open` names it, or by a SQLite file's path:

| location                                 | read                                         |
|------------------------------------------|----------------------------------------------|
| a `Path`, or a `str` with no scheme      | the SQLite file at that path                 |
| `sqlite:///relative` `sqlite:////abs`    | the SQLite file at that path                 |
| `postgresql://...`, with `queue=`        | the Absurd queue `queue` and the ledger      |

Every read opens its own connection, read-only, and closes it: a pane or a command observes a store
another process writes, so it neither runs the engine's schema (as constructing an engine does)
nor creates a file a mistyped path names. A memory store (`sqlite://`) has no path another
connection can open, so it is refused.
"""

import json
from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import AbstractContextManager, closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, assert_never
from urllib.parse import urlsplit
from uuid import UUID

from effective.checkpoints import Checkpoint, read_sqlite_conn
from effective.engines import clock_in_force, refuse_a_held_clock
from effective.engines.absurd import queue_table
from effective.engines.sqlite import read_json, read_only, require_queues
from effective.graph.view import RunGraph, from_keys
from effective.keys import Key
from effective.ledgerread import StoredRow, pg_kind, pg_payloads, sqlite_kind, sqlite_payloads
from effective.parked import (
    ParkedTask,
    pending_key,
    read_absurd_parked,
    read_sqlite_parked_conn,
)
from effective.permission import Governance, RootRevision
from effective.postgres import connect, redacted
from effective.runs import RunStatus, read_absurd_runs, read_sqlite_runs_conn
from effective.runview import RunView, run_view
from effective.sql import bind
from effective.telemetry import Measurements

if TYPE_CHECKING:
    import sqlite3

    import psycopg

type Location = str | Path
"""A store: a SQLite file's path, or a URL as `effective.engines.open` takes it."""


class UnreadableLocation(ValueError):
    """A location no reader opens: a SQLite URL that carries more than a path, a memory store, or
    a scheme no reader serves."""

    def __init__(self, location: str, why: str) -> None:
        super().__init__(redacted(location), why)
        self.location = redacted(location)
        """The location, without a password it carries."""
        self.why = why

    def __str__(self) -> str:
        return f"{self.why}: {self.location!r}"


class StoreNotFound(FileNotFoundError):
    """A SQLite location with no file: reading it creates none. It is named as `redacted` shows
    it, since a Postgres connection string given where a URL belongs is read as a path."""

    def __init__(self, path: str | Path) -> None:
        super().__init__(redacted(str(path)))
        self.path = path

    def __str__(self) -> str:
        return f"no SQLite store at {redacted(str(self.path))!r}"


class _SqliteReads:
    def __init__(self, conn: sqlite3.Connection, queue: str) -> None:
        self.conn = conn
        self.queue = queue

    def runs(self, task_ids: Iterable[UUID] | None = None) -> tuple[RunStatus, ...]:
        return read_sqlite_runs_conn(self.conn, queue=self.queue, task_ids=task_ids)

    def queues(self) -> tuple[str, ...]:
        # A SQLite store makes a queue by writing on it, so its queues are those its runs, its
        # events, and its policies name.
        rows = self.conn.execute(
            "SELECT queue FROM tasks UNION SELECT queue FROM events "
            "UNION SELECT queue FROM root_scope ORDER BY queue"
        ).fetchall()
        return tuple(queue for (queue,) in rows)

    def tape(self, task_id: UUID) -> tuple[Checkpoint, ...]:
        held = self.conn.execute(
            *bind(t"SELECT 1 FROM tasks WHERE task_id = {task_id} AND queue = {self.queue}")
        ).fetchone()
        return () if held is None else read_sqlite_conn(self.conn, task_id, exclude=())

    def keys(self) -> dict[UUID, tuple[Key, ...]]:
        rows = self.conn.execute(
            *bind(
                t"SELECT c.task_id, c.name FROM checkpoints c JOIN tasks t "
                t"ON t.task_id = c.task_id WHERE t.queue = {self.queue} ORDER BY c.rowid"
            )
        )
        found: dict[UUID, list[Key]] = {}
        for task_id, name in rows:
            found.setdefault(task_id, []).append(Key.parse(name))
        return {task_id: tuple(keys) for task_id, keys in found.items()}

    def results(self, task_ids: Iterable[UUID]) -> dict[UUID, Any]:
        asked = json.dumps([str(task_id) for task_id in task_ids])
        rows = self.conn.execute(
            *bind(
                t"SELECT task_id, result FROM tasks WHERE queue = {self.queue} "
                t"AND state = 'completed' AND task_id IN (SELECT value FROM json_each({asked}))"
            )
        )
        return {task_id: None if result is None else read_json(result) for task_id, result in rows}

    def parks(self) -> tuple[ParkedTask, ...]:
        return read_sqlite_parked_conn(self.conn, clock=clock_in_force(), queue=self.queue)

    def ledger(self, run_id: str) -> tuple[dict[str, Any], ...]:
        return sqlite_payloads(self.conn, run_id)

    def of_kind(self, kind: str) -> tuple[StoredRow, ...]:
        return sqlite_kind(self.conn, kind)

    def delivery(self, name: str) -> tuple[bool, Any]:
        row = self.conn.execute(
            *bind(t"SELECT payload FROM events WHERE queue = {self.queue} AND name = {name}")
        ).fetchone()
        return (False, None) if row is None else (True, read_json(row[0]))

    def delivered(self, name: str) -> Any | None:
        return self.delivery(name)[1]

    def last_wait(self, task_id: UUID) -> str | None:
        row = self.conn.execute(
            *bind(
                t"SELECT waiting_event FROM tasks "
                t"WHERE task_id = {task_id} AND queue = {self.queue}"
            )
        ).fetchone()
        return None if row is None else row[0]

    def root_history(self) -> tuple[RootRevision, ...]:
        rows = self.conn.execute(
            *bind(
                t"SELECT revision, governance, set_by, set_at FROM root_scope "
                t"WHERE queue = {self.queue} ORDER BY revision"
            )
        )
        return tuple(
            RootRevision(
                revision=revision,
                governance=Governance.model_validate_json(governance),
                set_by=set_by,
                set_at=datetime.fromtimestamp(set_at, UTC),
            )
            for revision, governance, set_by, set_at in rows
        )


class _AbsurdReads:
    def __init__(self, conn: psycopg.Connection[Any], queue: str) -> None:
        self.conn = conn
        self.queue = queue

    def runs(self, task_ids: Iterable[UUID] | None = None) -> tuple[RunStatus, ...]:
        return read_absurd_runs(self.conn, queue=self.queue, task_ids=task_ids)

    def queues(self) -> tuple[str, ...]:
        rows = self.conn.execute("SELECT queue_name FROM absurd.list_queues() ORDER BY 1")
        return tuple(queue for (queue,) in rows.fetchall())

    def tape(self, task_id: UUID) -> tuple[Checkpoint, ...]:
        from effective.bridge_absurd import read_absurd_task

        return read_absurd_task(self.conn, task_id, queue=self.queue, exclude=())

    def keys(self) -> dict[UUID, tuple[Key, ...]]:
        from effective.bridge_absurd import read_absurd_keys

        return read_absurd_keys(self.conn, queue=self.queue)

    def results(self, task_ids: Iterable[UUID]) -> dict[UUID, Any]:
        # As `absurd.get_task_result` reads a result: the payload of a task that completed.
        tasks, asked = queue_table("t", self.queue), list(task_ids)
        rows = self.conn.execute(
            t"SELECT task_id, completed_payload FROM absurd.{tasks:i} "
            t"WHERE state = 'completed' AND task_id = ANY({asked})"
        )
        return dict(rows.fetchall())

    def parks(self) -> tuple[ParkedTask, ...]:
        return read_absurd_parked(self.conn, queue=self.queue)

    def ledger(self, run_id: str) -> tuple[dict[str, Any], ...]:
        return pg_payloads(self.conn, run_id)

    def of_kind(self, kind: str) -> tuple[StoredRow, ...]:
        return pg_kind(self.conn, kind)

    def delivery(self, name: str) -> tuple[bool, Any]:
        events = queue_table("e", self.queue)
        row = self.conn.execute(
            t"SELECT payload FROM absurd.{events:i} "
            t"WHERE event_name = {name} AND payload IS NOT NULL"
        ).fetchone()
        return (False, None) if row is None else (True, row[0])

    def delivered(self, name: str) -> Any | None:
        return self.delivery(name)[1]

    def last_wait(self, task_id: UUID) -> str | None:
        runs, tasks = queue_table("r", self.queue), queue_table("t", self.queue)
        row = self.conn.execute(
            t"SELECT r.wake_event FROM absurd.{tasks:i} t "
            t"JOIN absurd.{runs:i} r ON r.run_id = t.last_attempt_run "
            t"WHERE t.task_id = {task_id}"
        ).fetchone()
        return None if row is None else row[0]

    def root_history(self) -> tuple[RootRevision, ...]:
        rows = self.conn.execute(
            t"SELECT revision, governance, set_by, set_at FROM root_scope "
            t"WHERE queue = {self.queue} ORDER BY revision"
        ).fetchall()
        return tuple(
            RootRevision(
                revision=revision,
                governance=Governance.model_validate(governance),
                set_by=set_by,
                set_at=set_at,
            )
            for revision, governance, set_by, set_at in rows
        )


type Reads = _SqliteReads | _AbsurdReads
"""One open store's reads, the same methods on either engine: `runs()`, `queues()` (every queue
the store holds, by name), `tape(task_id)`, `keys()` (the keys of every run's tape in one query,
by task id, for a reader of many runs that needs no state; a run that committed none is absent),
`results(task_ids)` (what each of those runs returned once it completed, by task id, as
`fetch_task_result` reads it; a run not completed is absent),
`parks()` (every park, of any run), `ledger(run_id)`, `of_kind(kind)` (every ledger row of a
kind, of any run, each with its run and its `hypothetical` mark), `delivery(name)` (whether an
event's name holds a payload, and the payload, which can itself be null), `delivered(name)` (the
payload, or `None` before one is delivered), `last_wait(task_id)` (the event a run waits on, or
waited on when it was cancelled, or `None` where the store names none), and `root_history()`."""


@contextmanager
def _sqlite(path: str | Path, queue: str) -> Iterator[Reads]:
    if not Path(path).is_file():
        raise StoreNotFound(path)
    with closing(read_only(path)) as conn:
        require_queues(conn, path)
        conn.execute("BEGIN")  # one snapshot for every read, as on Postgres
        yield _SqliteReads(conn, queue)


@contextmanager
def _postgres(dsn: str, queue: str | None) -> Iterator[Reads]:
    from psycopg import IsolationLevel

    from effective.engines.absurd_install import StoreNotSetUp, lacks

    refuse_a_held_clock(clock_in_force())
    with connect(dsn) as conn:
        conn.read_only = True
        conn.isolation_level = IsolationLevel.REPEATABLE_READ  # one snapshot for every read
        if (lacking := lacks(conn, queue)) is not None:
            raise StoreNotSetUp(dsn, queue or "default", lacking)
        yield _AbsurdReads(conn, queue or "default")


def located(store: Location) -> Path | str:
    """The store `store` names: a SQLite file's `Path`, or a Postgres URL as given. A location no
    engine serves raises `UnreadableLocation`."""
    match store:
        case Path():
            return store
        case str() if "://" not in store:
            return Path(store)
        case str():
            try:
                parts = urlsplit(store)
            except ValueError:
                parts = None
            if parts is None:  # raised here, so `urlsplit`'s error, quoting the URL, is no context
                raise UnreadableLocation(store, "urlsplit cannot read it")
            match parts.scheme:
                case "sqlite" if parts.netloc or parts.query or parts.fragment:
                    raise UnreadableLocation(
                        store, "a SQLite URL names a file path and nothing else"
                    )
                case "sqlite" if not parts.path.removeprefix("/"):
                    raise UnreadableLocation(
                        store, "a memory store has no path another connection can read"
                    )
                case "sqlite":
                    return Path(parts.path.removeprefix("/"))
                case "postgresql" | "postgres":
                    return store
                case _:
                    raise UnreadableLocation(store, "no store reader serves this scheme")


def opened(store: Location, *, queue: str | None = "default") -> AbstractContextManager[Reads]:
    """The store at `store`, open read-only for the length of a `with`, for a caller that reads
    several things on one connection, on `queue`, or on none when it reads the store as a whole.
    Every read in the `with` sees the store's rows as they stood at the first, so a run that moves
    on meanwhile is read in one state. `parks` asks the clock too: a wait it gives once may pass
    its deadline before it is asked again.
    A Postgres store that lacks a part of this release, or the queue, raises `StoreNotSetUp`."""
    match located(store):
        case Path() as path:
            return _sqlite(path, queue or "default")
        case str() as dsn:
            return _postgres(dsn, queue)
        case unreachable:
            assert_never(unreachable)


def runs(store: Location, *, queue: str = "default") -> tuple[RunStatus, ...]:
    """Every run in the store, newest first, with its state and its failure."""
    with opened(store, queue=queue) as reads:
        return reads.runs()


def queues(store: Location) -> tuple[str, ...]:
    """Every queue the store holds, by name: on Postgres, those Absurd created; on SQLite, those
    its runs, events, and policies are written on."""
    with opened(store, queue=None) as reads:
        return reads.queues()


def tape(store: Location, task_id: UUID, *, queue: str = "default") -> tuple[Checkpoint, ...]:
    """The committed checkpoints, engine-internal names included, so the two engines' tapes of
    one run differ by the rows each engine keeps for itself: Absurd records a delivered await as
    `$awaitEvent:<name>`, which SQLite does not.

    A viewer must see what the record holds: `ViewingCtx` compares against this set, and a tape
    narrower than the record would make it refuse ops that are recorded."""
    with opened(store, queue=queue) as reads:
        return reads.tape(task_id)


def _graph(
    reads: Reads,
    task_id: UUID,
    committed: Sequence[Checkpoint],
    telemetry: Measurements | None,
) -> tuple[RunGraph, tuple[ParkedTask, ...]]:
    parked = tuple(p for p in reads.parks() if p.task_id == task_id)
    return (
        from_keys(
            str(task_id),
            [c.key.display() for c in committed],
            pending=pending_key(parked[0]) if parked else None,
            telemetry=telemetry,
        ),
        parked,
    )


def graph(
    store: Location,
    task_id: UUID,
    *,
    queue: str = "default",
    checkpoints: Sequence[Checkpoint] | None = None,
    telemetry: Measurements | None = None,
) -> tuple[RunGraph, tuple[ParkedTask, ...]]:
    """The unrolled graph plus the parks, joined on the one node that has no producer.

    No engine checkpoints an await while it is pending, so a parked run's pending node arrives
    through `from_keys(pending=...)`. `telemetry` gives each node its cost and time, and
    `telemetry.sidecar_measurements` reads one from a sidecar; a node it misses is unmeasured."""
    with opened(store, queue=queue) as reads:
        committed = checkpoints if checkpoints is not None else reads.tape(task_id)
        return _graph(reads, task_id, committed, telemetry)


def parks(store: Location, task_id: UUID, *, queue: str = "default") -> tuple[ParkedTask, ...]:
    """This run's parks."""
    with opened(store, queue=queue) as reads:
        return tuple(p for p in reads.parks() if p.task_id == task_id)


def status(store: Location, task_id: UUID, *, queue: str = "default") -> RunStatus | None:
    """This run's engine row, or `None` for a task id the store does not hold."""
    with opened(store, queue=queue) as reads:
        return next(iter(reads.runs([task_id])), None)


def ledger(store: Location, run_id: str, *, queue: str = "default") -> tuple[dict, ...]:
    """The canonical ledger rows of `run_id`, keyed by the run id and not the task id."""
    with opened(store, queue=queue) as reads:
        return reads.ledger(run_id)


def delivered(store: Location, name: str, *, queue: str = "default") -> Any | None:
    """The payload delivered under the event name `name`, as the engine stores it, or `None` when
    none is. The first payload delivered under a name stands, so this is the one every await on
    the name receives."""
    with opened(store, queue=queue) as reads:
        return reads.delivered(name)


def root_history(store: Location, *, queue: str = "default") -> tuple[RootRevision, ...]:
    """Every revision of the store's root, oldest first, each with who set it and when; the
    newest is in force. On Postgres the root is the queue's."""
    with opened(store, queue=queue) as reads:
        return reads.root_history()


def view(
    store: Location,
    task_id: UUID,
    *,
    queue: str = "default",
    project: Callable[[RunGraph], RunGraph] | None = None,
    telemetry: Measurements | None = None,
) -> RunView:
    """The whole shape a pane draws: graph, parks, recorded results, and the ledger join, read on
    one connection.

    `project` applies between the read and the join, since the joins are computed from node keys:
    a projection applied afterwards would discard a join made against the unrolled graph."""
    with opened(store, queue=queue) as reads:
        committed = reads.tape(task_id)
        run_graph, parked = _graph(reads, task_id, committed, telemetry)
        run = next(iter(reads.runs([task_id])), None)
        return run_view(
            project(run_graph) if project else run_graph,
            ledger=reads.ledger(run.run_id if run else str(task_id)),
            parked=parked,
            recorded={c.key.display(): c.state for c in committed},
        )


__all__ = [
    "Location",
    "Reads",
    "StoreNotFound",
    "UnreadableLocation",
    "delivered",
    "graph",
    "ledger",
    "located",
    "opened",
    "parks",
    "root_history",
    "runs",
    "status",
    "tape",
    "view",
]
