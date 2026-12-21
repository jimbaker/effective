"""Is this run alive, done, or dead — and if dead, why. The read every surface needs and none had.

**Written because a run view could not tell a FAILED run from an empty one.** The terminal surface
rendered a run whose workflow had raised as a tree with no nodes, a status line reading `0 ops · 0
parked`, and nothing else — which is exactly what a run that did nothing looks like. Neither
bookkeeper can answer it: the checkpoint tape holds what a run *did*, and a run that died before
committing anything did nothing, truthfully. The engine's task row is where the difference lives.

**Normalized the way `ParkedTask.state` is.** SQLite says `waiting` for an event park and
`sleeping` for a timed one; Absurd says `sleeping` for both, and Absurd's `pending` is SQLite's
`ready`. A consumer that had to branch on which engine answered would be reproducing the divergence
rather than reading past it. `RunState` is the vocabulary both are read into, and `raw_state` keeps
the engine's own word for anyone debugging the engine rather than the run. Both engines read either
kind of park as `PARKED`, and name the event in `waiting_on` only for an event park: Absurd's
latest run carries a `wake_event` for an event park and none for a timed one.

The failure needs no decision: both engines keep the SDK's record of a failed run, and `failure` is
its text either way.
"""

import json
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from string.templatelib import Template
from typing import TYPE_CHECKING, Any
from uuid import UUID

from effective.engines import read_failure
from effective.engines.absurd import queue_table
from effective.engines.sqlite import read_json, read_only, require_queues, stored_failure
from effective.sql import bind

if TYPE_CHECKING:
    import psycopg


class RunState(StrEnum):
    """What a run is doing, in the vocabulary an engine's own word is read into.

    Six, and the split that matters is `PARKED` against `READY`: a parked run is waiting on
    somebody, and a ready one is waiting on a drain. Those are different obligations and a surface
    that showed one word for both would tell a reader to sit still when the answer was to run a
    process."""

    READY = "ready"
    RUNNING = "running"
    PARKED = "parked"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"

    @property
    def live(self) -> bool:
        """Is there more to come? A terminal run's picture is final; a live one's is a snapshot."""
        return self in {RunState.READY, RunState.RUNNING, RunState.PARKED}


@dataclass(frozen=True)
class RunStatus:
    """One task row, read as a run.

    `failure` is the field this type exists for and it is `str | None` rather than a bool: "it
    failed" without the message sends a reader to a database, which is the drop-out that produced
    this module."""

    task_id: UUID
    task_name: str
    state: RunState
    raw_state: str
    failure: str | None = None
    waiting_on: str | None = None
    params: dict[str, Any] | None = None

    @property
    def run_id(self) -> str:
        """The LEDGER's id, which is not the task id: a caller's convention living in `params`.

        Falls back to the task id when params carry no `run_id`, which suits a task nobody
        scoped: it matches no ledger rows, and there are none to match."""
        return str((self.params or {}).get("run_id", self.task_id))


_ABSURD_STATES = {
    "pending": RunState.READY,
    "running": RunState.RUNNING,
    "sleeping": RunState.PARKED,
    "completed": RunState.COMPLETED,
    "failed": RunState.FAILED,
    "cancelled": RunState.CANCELLED,
}
"""Absurd's words, mapped as SQLite's are: `sleeping` covers an event park and a timed one."""

_SQLITE_STATES = {
    "ready": RunState.READY,
    "running": RunState.RUNNING,
    "waiting": RunState.PARKED,
    "sleeping": RunState.PARKED,
    "completed": RunState.COMPLETED,
    "failed": RunState.FAILED,
    "cancelled": RunState.CANCELLED,
}
"""This engine's words, mapped. A word not in here is a divergence rather than a default — see
`_state`, which refuses instead of guessing."""


class UnmappedState(ValueError):
    """An engine's word for a task's state that its table does not map."""

    def __init__(self, raw: str) -> None:
        super().__init__(raw)
        self.raw = raw

    def __str__(self) -> str:
        return f"unmapped engine state {self.raw!r}: map it in the engine's table deliberately"


def _state(raw: str, states: dict[str, RunState] = _SQLITE_STATES) -> RunState:
    """Normalize, or REFUSE.

    A `.get(raw, RunState.READY)` would turn an engine word nobody mapped into a confident wrong
    answer, and the wrong answer would be the reassuring one — a surface saying "ready" about a run
    in a state this module has never heard of. The engines are ours and their vocabularies are
    small, so an unmapped word is a fact worth raising on."""
    if raw not in states:
        raise UnmappedState(raw)
    return states[raw]


def _sqlite_runs(queue: str, task_ids: Iterable[UUID] | None = None) -> Template:
    """Every run of `queue`, or those `task_ids` names, newest first, with `waiting_on` answered
    only where the task is parked. Runs asked for by id are selected by the table's key, so a read
    of one run reads that run alone.

    **A park is a STATE.** `tasks.waiting_event` names the event a park registered under, and the
    claim that takes the task out of `waiting` is what ends that park, so a sleep, a retry or a
    completion leaves the column standing until then. Reported raw it said a sleeping task was
    PARKED on an event nobody was waiting for, which is the one thing this view exists to tell an
    operator correctly.

    **Deliberately a different question from `parked.read_sqlite_parked`**, which also asks whether
    the deadline is still ahead. That relation is *what an emit can still answer*; this column is
    *what this run is parked on*, and a run whose deadline is running out is parked on it right up
    to the claim that ends it. Showing the name is how an operator sees the wait they are about to
    lose."""
    if task_ids is None:
        chosen = t""
    else:
        asked = json.dumps([str(task_id) for task_id in task_ids])
        chosen = t"AND task_id IN (SELECT value FROM json_each({asked}))"
    return t"""
        SELECT task_id, name, state, failure,
               CASE WHEN state = 'waiting' THEN waiting_event END, params
        FROM tasks
        WHERE queue = {queue} {chosen:q}
        ORDER BY rowid DESC"""


def read_sqlite_runs(path: str | Path, *, queue: str = "default") -> tuple[RunStatus, ...]:
    """Every run of `queue` in a SQLite engine file, newest first, opened READ-ONLY.

    `file:…?mode=ro` rather than a `SqliteApp`, whose constructor runs `executescript(_SCHEMA)` —
    a read-only observer that reached for the driver would issue DDL against somebody else's store
    to answer a GET. The same rule `read_sqlite_parked` follows, and for the same reason."""
    conn = read_only(path)
    try:
        require_queues(conn, path)
        return read_sqlite_runs_conn(conn, queue=queue)
    finally:
        conn.close()


def read_sqlite_runs_conn(
    conn: sqlite3.Connection,
    *,
    queue: str = "default",
    task_ids: Iterable[UUID] | None = None,
) -> tuple[RunStatus, ...]:
    """`read_sqlite_runs` over an ALREADY-OPEN connection — an `:memory:` store has no path to
    reopen. Mirrors the pair in `checkpoints` and `parked`. Given `task_ids`, only those runs."""
    return tuple(
        RunStatus(
            task_id=task_id,
            task_name=name,
            state=_state(state),
            raw_state=state,
            failure=None if failure is None else stored_failure(failure).text,
            waiting_on=waiting_event,
            params=read_json(params) if params else None,
        )
        for task_id, name, state, failure, waiting_event, params in conn.execute(
            *bind(_sqlite_runs(queue, task_ids))
        )
    )


def read_absurd_runs(
    conn: psycopg.Connection[Any],
    *,
    queue: str = "default",
    task_ids: Iterable[UUID] | None = None,
) -> tuple[RunStatus, ...]:
    """Every task on an Absurd queue, or those `task_ids` names, newest first, joined to its
    latest attempt. Tasks asked for by id are selected by the table's key.

    The task row holds the state; its latest attempt, `t.last_attempt_run`, holds the failure and
    the wake event, so the join gives one row per task, as `read_absurd_parked`'s does. A task
    never claimed has a pending attempt of its own, so the join keeps every task."""
    r_tbl, t_tbl = queue_table("r", queue), queue_table("t", queue)
    chosen = t"" if task_ids is None else t"WHERE t.task_id = ANY({list(task_ids)})"
    rows = conn.execute(
        t"""
        SELECT t.task_id, t.task_name, t.state, r.wake_event, r.failure_reason, t.params
        FROM absurd.{t_tbl:i} t
        LEFT JOIN absurd.{r_tbl:i} r ON r.run_id = t.last_attempt_run
        {chosen:q}
        ORDER BY t.enqueue_at DESC, t.task_id DESC"""
    ).fetchall()
    return tuple(
        RunStatus(
            task_id=task_id,
            task_name=name,
            state=_state(state, _ABSURD_STATES),
            raw_state=state,
            failure=read_failure(failure).text if state == "failed" and failure else None,
            waiting_on=wake_event if state == "sleeping" else None,
            params=params,
        )
        for task_id, name, state, wake_event, failure, params in rows
    )


__all__ = [
    "RunState",
    "RunStatus",
    "UnmappedState",
    "read_absurd_runs",
    "read_sqlite_runs",
    "read_sqlite_runs_conn",
]
