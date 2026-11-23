"""A ledger append from an attempt the task has moved past lands nothing, on both engines.

The durable handler appends a ledger row inside the op's step, before the step's checkpoint is
written. A worker whose lease expired between its last checkpoint and that append still holds the
row in hand when another worker reclaims the task, when the claim sweep fails it on its last
attempt, or when the task is cancelled. The append is refused as the checkpoint write after it
would be, with the engine's own lost-claim error.
"""

from collections.abc import Callable
from threading import Event, Thread
from typing import Any
from uuid import uuid4

import psycopg
import pytest
from _attempts import TIMEOUT, expire
from _conformance import PG_DSN, AbsurdBackend, Fault
from _durable import pg_ready
from absurd_sdk import CancelledTask, FailedTask

from effective import ledger as pg_ledger
from effective.api import append_ledger, await_event, claim_ledger
from effective.cost import admitted
from effective.counterfactual import FORK_SEALED_KIND, FORKED_KIND
from effective.engines.sqlite import LedgerClaimLost, SqliteLedger
from effective.fork import run_fork
from effective.handlers.durable import GOVERNED
from effective.keys import Key, Run, compose_key
from effective.ledger import PostgresLedger
from effective.ops import LedgerRow, RunFence, Unretryable


class _Refuses(Unretryable):
    """The reclaiming attempt's own end: a failure no retry would fix."""


class _HoldsTheAppend:
    """Holds the first attempt inside its ledger step, after every checkpoint before it landed
    and before the row is appended, and keeps what the append raised; a later attempt fails for
    good at the same step."""

    def __init__(self, ctx: Any, first: bool, reached: Event, go: Event) -> None:
        self._ctx = ctx
        self._first = first
        self._reached = reached
        self._go = go
        self.raised: list[BaseException] = []

    def step(self, name: Key, thunk: Callable[[], Any], /) -> Any:
        if "ledger" not in name.stored():
            return self._ctx.step(name, thunk)
        if not self._first:
            raise _Refuses("the reclaiming attempt goes another way")

        def held() -> Any:
            self._reached.set()
            assert self._go.wait(TIMEOUT), "nothing let the stale append go"
            try:
                return thunk()
            except BaseException as raised:
                self.raised.append(raised)
                raise

        return self._ctx.step(name, held)

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._ctx, attr)


APPENDS = {"append_ledger": append_ledger, "claim_ledger": claim_ledger}
LOST = {
    ("sqlite", "reclaimed"): LedgerClaimLost,
    ("sqlite", "swept"): LedgerClaimLost,
    ("sqlite", "cancelled"): LedgerClaimLost,
    ("postgres", "reclaimed"): FailedTask,
    ("postgres", "swept"): FailedTask,
    ("postgres", "cancelled"): CancelledTask,
}
"""The error each engine refuses a superseded append with, the one its checkpoint write raises."""


def _superseded(backend: Any, append: str, ends: str, *, bare: bool = False) -> None:
    """Hold the first attempt at its append, supersede it as `ends` names, then let it append.

    `bare` hands the handler the SDK's own ctx, so the handler adapts it, as a worker that
    registers no concurrent gather does."""
    run_id = f"fence-{uuid4().hex[:8]}"
    event_id = compose_key(t"late:{Run(run_id)}")
    reached, go, attempts = Event(), Event(), []

    def wrap(ctx: Any) -> Any:
        held = _HoldsTheAppend(ctx._ctx if bare else ctx, not attempts, reached, go)
        attempts.append(held)
        return held

    def flow(_rid: str):
        yield from APPENDS[append](LedgerRow(event_id=event_id, kind="late"))
        return "appended"

    backend.register(run_id, flow, None, Fault(), (), wrap)
    task = backend.spawn(run_id, run_id, max_attempts=3 if ends == "reclaimed" else 1)
    errors: list[BaseException] = []

    def stale_worker() -> None:
        try:
            backend.app.work_batch()
        except BaseException as error:
            errors.append(error)
        finally:
            reached.set()

    stale = Thread(target=stale_worker, daemon=True)
    stale.start()
    try:
        assert reached.wait(TIMEOUT), "the first attempt never reached its append"
        if ends == "cancelled":
            backend.engine.cancel(task)
        else:
            expire(backend, task)
            for _ in range(6):
                backend.app.work_batch()
                snapshot = backend.engine.fetch_task_result(task)
                if snapshot is not None and snapshot.state == "failed":
                    break
    finally:
        go.set()
        stale.join(TIMEOUT)
    assert not stale.is_alive(), "the stale attempt never ended"
    assert not errors, errors
    assert len(attempts) == (2 if ends == "reclaimed" else 1)
    assert [type(raised) for raised in attempts[0].raised] == [LOST[(backend.name, ends)]]
    ended = "cancelled" if ends == "cancelled" else "failed"
    assert backend.engine.fetch_task_result(task).state == ended
    assert backend.ledger_ids(run_id) == []


@pytest.mark.parametrize("ends", ["reclaimed", "swept", "cancelled"])
@pytest.mark.parametrize("append", APPENDS)
def test_an_append_from_a_superseded_attempt_lands_nothing(backend, append, ends):
    """While the first attempt holds its row, its lease expires and a second worker reclaims the
    task (`reclaimed`) or, on its last attempt, sweeps it (`swept`), or the task is cancelled
    (`cancelled`). The append raises the engine's lost-claim error, the task ends without the
    row, and the row is not on the ledger."""
    _superseded(backend, append, ends)


@pytest.fixture
def postgres():
    if not pg_ready():
        pytest.skip("no Postgres with Absurd + ledger (just pgt-up)")
    backend = AbsurdBackend()
    yield backend
    backend.close()


@pytest.mark.parametrize("ends", ["swept", "cancelled"])
def test_an_adapted_sdk_ctx_fences_its_append(postgres, ends):
    """A worker that hands the handler the SDK's own ctx, which the handler adapts, has its
    append refused with `FailedTask` once the run is swept, and `CancelledTask` once the task is
    cancelled."""
    _superseded(postgres, "claim_ledger", ends, bare=True)


def test_a_failing_run_waits_for_an_append_that_passed_its_check(postgres, monkeypatch):
    """Between the fence's check and the insert, a write that would fail the run waits for the
    append's transaction, so a run cannot fail under a row that is landing."""
    task = postgres.spawn(f"fence-lock-{uuid4().hex[:8]}", "fence-lock")
    with psycopg.connect(PG_DSN, autocommit=True) as conn:
        found = conn.execute(
            "SELECT run_id FROM absurd.r_default WHERE task_id = %s", (task,)
        ).fetchone()
    assert found is not None, "the spawn made no run"
    run_id = found[0]
    held = pg_ledger._hold_the_claim
    waited: list[bool] = []

    def then_fail_the_run(conn: Any, fence: Any) -> None:
        held(conn, fence)
        with psycopg.connect(PG_DSN, autocommit=True) as other:
            other.execute("SET lock_timeout = '200ms'")
            try:
                other.execute(
                    "UPDATE absurd.r_default SET state = 'failed' WHERE run_id = %s", (run_id,)
                )
                waited.append(False)
            except psycopg.errors.LockNotAvailable:
                waited.append(True)

    monkeypatch.setattr(pg_ledger, "_hold_the_claim", then_fail_the_run)
    ledger = PostgresLedger(PG_DSN, workflow_run_id="fence-lock")
    try:
        event_id = compose_key(t"locked:{Run(str(uuid4()))}")
        ledger.append(
            LedgerRow(event_id=event_id, kind="k"),
            fence=RunFence(queue="default", run_id=run_id),
        )
        assert ledger.read(event_id) is not None
    finally:
        ledger.close()
        postgres.engine.cancel(task)
    assert waited == [True]


@pytest.mark.parametrize("kind", [FORKED_KIND, FORK_SEALED_KIND])
@pytest.mark.parametrize("ends", ["swept", "cancelled"])
def test_a_forks_own_rows_land_nothing_once_its_claim_is_lost(backend, kind, ends):
    """A fork appends its genesis and its seal outside the handler, through the rescoping ledger.
    When the fork's task loses its claim just before either row, the row is refused, and the
    task ends without it."""
    run_id = f"fork-{uuid4().hex[:8]}"
    reached = []

    def workflow():
        return (yield from await_event("answer", dict))

    @backend.engine.register_task(run_id, default_max_attempts=1)
    def task(params, ctx):
        if backend.name == "sqlite":
            store: Any = SqliteLedger(
                backend.app.conn, run_id, backend.app.write_lock, hypothetical=True
            )
        else:
            store = PostgresLedger(PG_DSN, workflow_run_id=run_id, hypothetical=True)

        class LosesTheClaim:
            """The store, with the task's claim lost just before the row of `kind`."""

            hypothetical = True

            def append(self, row, *, writer=None, fence=None):
                if row.kind == kind:
                    reached.append(row.event_id)
                    if ends == "cancelled":
                        backend.engine.cancel(ctx.task_id)
                    else:
                        expire(backend, ctx.task_id)
                        backend.app.work_batch()
                return store.append(row, writer=writer, fence=fence)

            def read(self, event_id):
                return store.read(event_id)

        try:
            return run_fork(
                ctx,
                workflow,
                child_run_id=run_id,
                seed={GOVERNED: None},  # a base admitted ungoverned recorded that
                hypothetical_ledger=LosesTheClaim(),
                domain=None,
                forked_from="base",
                forked_at_event="decision",
                fork_point=Key.parse("answer"),
                delta={"answer": "yes"},
                base_params=admitted({}, root=None),
            )
        finally:
            if isinstance(store, PostgresLedger):
                store.close()

    task_id = backend.spawn(run_id, run_id, max_attempts=1)
    backend.app.work_batch()
    assert len(reached) == 1
    ended = "cancelled" if ends == "cancelled" else "failed"
    assert backend.engine.fetch_task_result(task_id).state == ended
    assert kind not in backend.ledger_kinds(run_id)
