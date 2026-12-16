"""Shared fixtures for the durable-replay tests (run against the Podman test PG).

Not a test module (leading underscore) — just the common machinery the
`test_replay_*` files reuse: the DSN + readiness gate, the Absurd engine opened by URL,
the `FaultCtx` crash injector, and ledger/result helpers. Domain-free: the canned
domain the durable tests drive lives in ``_approval_domain.py``.
"""

import os
import threading
from collections.abc import Mapping
from typing import Any, Protocol

import psycopg
from _owned import owned

from effective.cost import RecordedFormat
from effective.engines.absurd import AbsurdEngine
from effective.keys import Key
from effective.ledger import PostgresLedger

DSN = os.environ.get("DATABASE_URL", "postgresql://effective:effective@localhost:5432/effective")

# Immediate retry — no backoff — so a tight work_batch() loop claims the retry at once.
IMMEDIATE_RETRY = {"kind": "fixed", "base_seconds": 0}


def pg_ready() -> bool:
    """True iff the Podman test Postgres (Absurd schema + ledger) is reachable."""
    try:
        with psycopg.connect(DSN, connect_timeout=2) as conn:
            conn.execute("SELECT 1 FROM ledger LIMIT 0")
            conn.execute("SELECT 'absurd'::regnamespace")  # raises when the schema is absent
        return True
    except Exception:
        return False


class FaultInjected(Exception):
    """A simulated crash raised before the k-th op commits."""


class Fault:
    """One-shot crash before the k-th ctx op; persists across retry attempts."""

    def __init__(self, k: int | None) -> None:
        self.k = k  # crash before the k-th op (1-based); None/0 => never
        self.count = 0
        self.armed = k is not None
        # Counting and deciding are one step, as in `_conformance.Fault`: a gather's branches
        # tick from threads of their own.
        self.lock = threading.Lock()


class FaultCtx:
    """Proxies an Absurd ctx, crashing once before the k-th step/await/sleep."""

    def recorded_format(self) -> RecordedFormat:
        return self._ctx.recorded_format()

    def recorded_params(self) -> Mapping[str, Any]:
        return self._ctx.recorded_params()

    def __init__(self, ctx: Any, fault: Fault) -> None:
        self._ctx: Any = ctx  # the Absurd TaskContext — duck-typed (step/await_event/sleep_until)
        self._fault = fault

    def _tick(self) -> None:
        f = self._fault
        with f.lock:
            f.count += 1
            fire = f.armed and f.count == f.k
            if fire:
                f.armed = False
        if fire:
            raise FaultInjected(f"crash before op #{f.k}")

    def step(self, name, fn):  # duck-typed ctx
        self._tick()
        return self._ctx.step(name, fn)

    def await_event(self, name):
        self._tick()
        return self._ctx.await_event(name)

    def sleep_until(self, when, *, name: Key | None = None):
        self._tick()
        return self._ctx.sleep_until(when, name=name)

    def clock(self) -> float:
        return self._ctx.clock()

    def repark(self, name):
        # The no-burn wake-race reschedule is a ctx-op touch too (kept aligned
        # with tests/_conformance.py's FaultCtx; no gather workflow runs through
        # this suite today, so the touch is latent until one does).
        self._tick()
        return self._ctx.repark(name)

    def __getattr__(self, name):  # delegate the rest
        return getattr(self._ctx, name)


def absurd() -> AbsurdEngine:
    """The Absurd engine on the default queue, opened by its URL."""
    from effective.engines import open

    opened = open(DSN)
    assert isinstance(opened, AbsurdEngine)
    return owned(opened)


def pg_ledger(
    run_id: str | None = None, *, dsn: str | None = None, hypothetical: bool = False
) -> PostgresLedger:
    """A ledger writer on the test Postgres, closed when the test ends: a task body that builds
    one per attempt leaves it to the harness."""
    return owned(PostgresLedger(dsn or DSN, run_id, hypothetical=hypothetical))


class Executes(Protocol):
    """The one method the harness's own writes use, so a test can hand them a fake."""

    def execute(self, query: Any, params: Any = None) -> Any: ...


def is_disposable(conn: Executes) -> bool:
    """Whether this database has declared itself a throwaway fixture (`scripts/pgtest_up.sh`).

    Every row the test harness writes on its own account is gated on it: `DATABASE_URL` cannot
    tell the pg-test container from a dev database, and pytest may run against a production
    database, where a run parked for a human sign-off is non-terminal and must be kept."""
    found = conn.execute("SELECT to_regclass('_pgtest_disposable')").fetchone()
    return found is not None and found[0] is not None


def cancel_leftover_runs(conn: Executes) -> int:
    """Cancel every task with a non-terminal run on the `default` queue, returning how many.
    Refused on a database that has not declared itself disposable.

    Joined to its task, because a run can outlive a task row deleted by hand."""
    if not is_disposable(conn):
        raise PermissionError("this database is not marked disposable; cancelling nothing")
    return conn.execute(
        "SELECT absurd.cancel_task('default', task_id) FROM ("
        "SELECT DISTINCT task_id FROM absurd.r_default JOIN absurd.t_default USING (task_id)"
        " WHERE r_default.state IN ('pending', 'running', 'sleeping')) AS leftover"
    ).rowcount


def ledger_kinds(run_id: str) -> list[str]:
    with psycopg.connect(DSN) as conn:
        rows = conn.execute(
            "SELECT kind FROM ledger WHERE workflow_run_id = %s ORDER BY seq", (run_id,)
        ).fetchall()
    return [r[0] for r in rows]
