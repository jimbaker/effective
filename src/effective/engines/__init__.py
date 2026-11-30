"""Durable engines: the stores `DurableHandler` runs a workflow on, opened by URL.

| URL                         | engine                                  |
|-----------------------------|-----------------------------------------|
| `sqlite:///relative/file`   | `effective.engines.sqlite.SqliteApp`    |
| `sqlite:////absolute/file`  | `SqliteApp`                             |
| `sqlite://`                 | `SqliteApp` in memory                   |
| `postgresql://...`          | `effective.engines.absurd.AbsurdEngine` |

`open` imports a driver only in its own arm, so a SQLite process loads neither psycopg nor the
Absurd SDK. An engine runs tasks (`Engine`); one this process drives batch by batch, as a test or a
command-line run does, also `Drives`. A spawn's idempotency key is the task's stable identity: a
repeat returns the task already spawned under it.
"""

import json
import os
import sys
import time
import traceback
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Protocol
from urllib.parse import urlsplit
from uuid import UUID

from effective.handlers.base import IncompleteJoin

if TYPE_CHECKING:
    from effective.engines.absurd import AbsurdEngine
    from effective.engines.sqlite import SqliteApp
    from effective.keys import Key
    from effective.parked import ParkedTask

type TaskFn = Callable[[dict[str, Any], Any], Any]


class TaskState(StrEnum):
    """Where a task is, on any engine.

    | state     | the task                                     |
    |-----------|----------------------------------------------|
    | pending   | is claimable now or once its retry comes due |
    | running   | is held by a worker's claim                  |
    | sleeping  | waits for a time                             |
    | waiting   | waits for an event, with or without a time   |
    | completed | returned a result                            |
    | failed    | failed for good                              |
    | cancelled | was cancelled before it finished             |
    """

    PENDING = "pending"
    RUNNING = "running"
    SLEEPING = "sleeping"
    WAITING = "waiting"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def terminal(self) -> bool:
        return self in (TaskState.COMPLETED, TaskState.FAILED, TaskState.CANCELLED)


@dataclass(frozen=True)
class Failure:
    """What a task failed of: its failing error's type name, `None` for a failure the engine wrote
    itself, and the engine's text for it, which names the type and the notes beside it."""

    kind: str | None
    text: str

    def __str__(self) -> str:
        return self.text


def failure_record(error: BaseException) -> dict[str, Any]:
    """An error as the Absurd SDK records a failed run: its type's name, its message, and its
    traceback rendered, which names the type and the notes beside it. The SDK's worker raises the
    error it records `from None`, so the rendering carries no chained error. An error that is not
    an `Exception` is recorded by its message alone, as the SDK records one."""
    if not isinstance(error, Exception):
        return {"message": str(error)}
    rendered = (
        "".join(traceback.format_exception(error, chain=False)) if error.__traceback__ else None
    )
    return {"name": type(error).__name__, "message": str(error), "traceback": rendered}


def read_failure(record: Any) -> Failure:
    """A failed run's record as a `Failure`: its error's name, and the traceback rendered, else
    its message. A name the engine wrote itself, as `$ClaimTimeout` for a lease that ran out,
    names no type."""
    match record:
        case {"name": str(kind), "message": str(text)} if kind.startswith("$"):
            return Failure(None, text)
        case {"name": str(kind), "traceback": str(rendered)}:
            return Failure(kind, rendered)
        case {"name": str(kind), "message": str(text)}:
            return Failure(kind, text)
        case {"message": str(text)}:
            return Failure(None, text)
        case _:
            return Failure(None, json.dumps(record))


CLAIM_TIMEOUT_FAILURE = {
    "name": "$ClaimTimeout",
    "message": "worker did not finish task within claim interval",
}
"""The record Absurd's claim sweep writes for a run whose lease ran out on its last attempt."""


@dataclass(frozen=True)
class TaskSnapshot:
    """A task's state, with its result once completed and its failure once failed."""

    state: TaskState
    result: Any = None
    failure: Failure | None = None


class Engine(Protocol):
    """A durable engine running tasks: what a consumer of either engine calls."""

    def register_task(
        self, name: str, *, default_max_attempts: int | None = None
    ) -> Callable[[TaskFn], TaskFn]: ...

    def spawn(
        self,
        name: str,
        params: dict[str, Any],
        max_attempts: int | None = None,
        *,
        idempotency_key: str | None = None,
    ) -> UUID: ...

    def emit_event(self, name: str | Key, payload: Any) -> None: ...

    def cancel(self, task_id: UUID) -> None:
        """Cancel a task that has not finished, and deliver `Cancelled` to the parent that
        spawned it. A finished task stays as it ended; an unknown one raises `LookupError`. The
        first delivery on a done event stands, so a running task that delivered its ending before
        the cancel ends cancelled while its parent has that ending."""
        ...

    def fetch_task_result(self, task_id: UUID) -> TaskSnapshot | None: ...

    def parked(self) -> tuple[ParkedTask, ...]: ...

    def close(self) -> None: ...


class Drives(Protocol):
    """An engine this process drives batch by batch."""

    def work_batch(self) -> bool: ...

    def run_until_result(self, task_id: UUID, max_batches: int = 64) -> TaskSnapshot | None: ...


CLAIM_TIMEOUT_SECONDS: int = 120
"""How long a claim holds a task before another worker may take it, the same on both engines and
named as Absurd names it (`absurd.CLAIM_TIMEOUT_SECONDS`, `sqlite.CLAIM_TIMEOUT_SECONDS`): the
SDK's default claim timeout. A checkpoint the claim writes renews it on either engine."""

INCOMPLETE_JOIN_EXIT = 75
"""The status a worker process exits with when a barrier gave up on branches still running
(`EX_TEMPFAIL`): the task is not failed, and its next attempt runs once the claim expires."""


def exit_on_incomplete_join[T](work: Callable[[], T]) -> T:
    """Run a worker process's `work`, such as one engine's `work_batch`, ending the process at once
    when a barrier raises `IncompleteJoin`.

        while True:
            exit_on_incomplete_join(engine.work_batch)

    The branches the barrier gave up on are threads in this process, and only the process's end
    stops them, which ends any overlap with the task's next attempt. `os._exit`, since an orderly
    exit waits for every executor thread and would wait for them. Neither engine's worker records
    anything for `IncompleteJoin`, a `BaseException`, so the claim expires and the task's next
    attempt replays from the record. Embed a worker without this, in a process that must outlive
    one, and the error reaches the caller instead."""
    try:
        return work()
    except IncompleteJoin as incomplete:
        try:
            traceback.print_exception(incomplete)  # with the error that made the barrier give up
            sys.stderr.flush()
        finally:
            os._exit(INCOMPLETE_JOIN_EXIT)


REPARK_MARGIN = 0.25
"""Seconds past its engine's clock at which a repark parks a task, the same on both engines.
Absurd's SDK returns without parking for an instant its clock has passed, and reads that clock
only after two checkpoint round trips, so the margin exceeds that latency on a localhost and on a
managed Postgres."""


def wall_clock() -> float:
    """The process's clock, looked up in `time` at each read, so a clock patched there reaches
    an engine built before the patch."""
    return time.time()


def drain(
    fetch: Callable[[UUID], TaskSnapshot | None],
    work_batch: Callable[[], bool],
    task_id: UUID,
    max_batches: int,
) -> TaskSnapshot | None:
    """Work batches until the task is terminal or nothing is claimable, as when it is parked."""
    for _ in range(max_batches):
        snapshot = fetch(task_id)
        if snapshot is not None and snapshot.state.terminal:
            return snapshot
        if not work_batch():
            break
    return fetch(task_id)


class NoDriver(ValueError):
    """A URL naming an engine this installation has no driver for."""


def open(
    url: str,
    *,
    queue: str = "default",
    default_max_attempts: int = 5,
    require_wal: bool = True,
    clock: Callable[[], float] = wall_clock,
) -> SqliteApp | AbsurdEngine:
    """The engine at `url`. `queue` is Absurd's; `require_wal` and `clock` are SQLite's. Absurd
    reads its server's clock, which a test holds through `absurd.fake_now` on its sessions."""
    parts = urlsplit(url)
    match parts.scheme:
        case "sqlite" if parts.netloc or parts.query or parts.fragment:
            raise ValueError(f"a SQLite URL names a file path and nothing else: {url!r}")
        case "sqlite":
            from effective.engines.sqlite import SqliteApp

            return SqliteApp(
                parts.path.removeprefix("/") or ":memory:",
                require_wal=require_wal,
                default_max_attempts=default_max_attempts,
                clock=clock,
            )
        case "postgresql" | "postgres" if clock is not wall_clock:
            raise ValueError(
                "Absurd reads its server's clock, so it takes no `clock`; hold `absurd.fake_now` "
                "on its sessions instead"
            )
        case "postgresql" | "postgres":
            from effective.engines.absurd import AbsurdEngine

            return AbsurdEngine(url, queue=queue, default_max_attempts=default_max_attempts)
        case scheme:
            raise NoDriver(f"no engine driver for {scheme!r} URLs")
