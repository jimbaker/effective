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

from collections.abc import Callable, Iterator, Sequence
from contextlib import AbstractContextManager, closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit
from uuid import UUID

from effective.checkpoints import Checkpoint, read_sqlite_conn
from effective.engines import wall_clock
from effective.engines.sqlite import read_only
from effective.graph.view import RunGraph, from_keys
from effective.ledgerread import pg_payloads, sqlite_payloads
from effective.parked import (
    ParkedTask,
    pending_key,
    read_absurd_parked,
    read_sqlite_parked_conn,
)
from effective.permission import Governance, RootRevision
from effective.runs import RunStatus, read_absurd_runs, read_sqlite_runs_conn
from effective.runview import RunView, run_view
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
        super().__init__(location, why)
        self.location = location
        self.why = why

    def __str__(self) -> str:
        return f"{self.why}: {self.location!r}"


class StoreNotFound(FileNotFoundError):
    """A SQLite location with no file: reading it creates none."""

    def __init__(self, path: str | Path) -> None:
        super().__init__(str(path))
        self.path = path

    def __str__(self) -> str:
        return f"no SQLite store at {str(self.path)!r}"


class _SqliteReads:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def runs(self) -> tuple[RunStatus, ...]:
        return read_sqlite_runs_conn(self.conn)

    def tape(self, task_id: UUID) -> tuple[Checkpoint, ...]:
        return read_sqlite_conn(self.conn, task_id, exclude=())

    def parks(self) -> tuple[ParkedTask, ...]:
        return read_sqlite_parked_conn(self.conn, clock=wall_clock)

    def ledger(self, run_id: str) -> tuple[dict[str, Any], ...]:
        return sqlite_payloads(self.conn, run_id)

    def root_history(self) -> tuple[RootRevision, ...]:
        rows = self.conn.execute(
            "SELECT revision, governance, set_by, set_at FROM root_scope ORDER BY revision"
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

    def runs(self) -> tuple[RunStatus, ...]:
        return read_absurd_runs(self.conn, queue=self.queue)

    def tape(self, task_id: UUID) -> tuple[Checkpoint, ...]:
        from effective.bridge_absurd import read_absurd_task

        return read_absurd_task(self.conn, task_id, queue=self.queue, exclude=())

    def parks(self) -> tuple[ParkedTask, ...]:
        return read_absurd_parked(self.conn, queue=self.queue)

    def ledger(self, run_id: str) -> tuple[dict[str, Any], ...]:
        return pg_payloads(self.conn, run_id)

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


type _Reads = _SqliteReads | _AbsurdReads
"""One open store's reads: the same methods on either engine."""


@contextmanager
def _sqlite(path: str | Path) -> Iterator[_Reads]:
    if not Path(path).is_file():
        raise StoreNotFound(path)
    with closing(read_only(path)) as conn:
        yield _SqliteReads(conn)


@contextmanager
def _postgres(dsn: str, queue: str) -> Iterator[_Reads]:
    import psycopg

    with psycopg.connect(dsn) as conn:
        conn.read_only = True
        yield _AbsurdReads(conn, queue)


def _reading(store: Location, queue: str) -> AbstractContextManager[_Reads]:
    """The store at `store`, open read-only for the length of a `with`."""
    match store:
        case Path():
            return _sqlite(store)
        case str() if "://" not in store:
            return _sqlite(store)
        case str():
            parts = urlsplit(store)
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
                    return _sqlite(parts.path.removeprefix("/"))
                case "postgresql" | "postgres":
                    return _postgres(store, queue)
                case _:
                    raise UnreadableLocation(store, "no store reader serves this scheme")


def runs(store: Location, *, queue: str = "default") -> tuple[RunStatus, ...]:
    """Every run in the store, newest first, with its state and its failure."""
    with _reading(store, queue) as reads:
        return reads.runs()


def tape(store: Location, task_id: UUID, *, queue: str = "default") -> tuple[Checkpoint, ...]:
    """The committed checkpoints, engine-internal names included, so the two engines' tapes of
    one run differ by the rows each engine keeps for itself: Absurd records a delivered await as
    `$awaitEvent:<name>`, which SQLite does not.

    A viewer must see what the record holds: `ViewingCtx` compares against this set, and a tape
    narrower than the record would make it refuse ops that are recorded."""
    with _reading(store, queue) as reads:
        return reads.tape(task_id)


def _graph(
    reads: _Reads,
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
    with _reading(store, queue) as reads:
        committed = checkpoints if checkpoints is not None else reads.tape(task_id)
        return _graph(reads, task_id, committed, telemetry)


def parks(store: Location, task_id: UUID, *, queue: str = "default") -> tuple[ParkedTask, ...]:
    """This run's parks."""
    with _reading(store, queue) as reads:
        return tuple(p for p in reads.parks() if p.task_id == task_id)


def status(store: Location, task_id: UUID, *, queue: str = "default") -> RunStatus | None:
    """This run's engine row, or `None` for a task id the store does not hold."""
    with _reading(store, queue) as reads:
        return next((r for r in reads.runs() if r.task_id == task_id), None)


def ledger(store: Location, run_id: str, *, queue: str = "default") -> tuple[dict, ...]:
    """The canonical ledger rows of `run_id`, keyed by the run id and not the task id."""
    with _reading(store, queue) as reads:
        return reads.ledger(run_id)


def root_history(store: Location, *, queue: str = "default") -> tuple[RootRevision, ...]:
    """Every revision of the store's root, oldest first, each with who set it and when; the
    newest is in force. On Postgres the root is the queue's."""
    with _reading(store, queue) as reads:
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
    with _reading(store, queue) as reads:
        committed = reads.tape(task_id)
        run_graph, parked = _graph(reads, task_id, committed, telemetry)
        run = next((r for r in reads.runs() if r.task_id == task_id), None)
        return run_view(
            project(run_graph) if project else run_graph,
            ledger=reads.ledger(run.run_id if run else str(task_id)),
            parked=parked,
            recorded={c.key.display(): c.state for c in committed},
        )


__all__ = [
    "Location",
    "StoreNotFound",
    "UnreadableLocation",
    "graph",
    "ledger",
    "parks",
    "root_history",
    "runs",
    "status",
    "tape",
    "view",
]
