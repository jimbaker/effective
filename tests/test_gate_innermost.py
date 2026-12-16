"""A run's gate sees the op the handler runs.

The handler owns its run's gate and places it after every layer it is given, so a layer can
neither answer the gate's request nor rewrite an op the gate already passed: what the gate yields
reaches the handler directly. A layer that forwards an op again (`retry`) reaches the gate under
the op's placement in the walk, so the approver is asked once.

These are the handler's logic and run once, on SQLite in memory, except the retry below a gate,
which runs on both engines because each numbers the gate's await itself.
"""

from typing import Any
from uuid import uuid4

import pytest
from _conformance import Fault

from effective.api import append_ledger
from effective.budget import depth_grant_name
from effective.cost import MeteredInterpreter, Usage
from effective.decision import ApprovalDecision, names_authority
from effective.engines.sqlite import SqliteApp, SqliteLedger
from effective.handlers.base import effect_digest, placed_await_name
from effective.handlers.durable import DurableHandler
from effective.keys import Name, Segment, compose_key
from effective.layers import TransientError, compose_ops, op_layer, op_name_scope, retry
from effective.ops import AppendLedgerRow, AwaitEvent, LedgerRow
from effective.parked import answer
from effective.permission import REQUESTED, ApprovalPolicy, Governance

WRITE_OFF = ApprovalPolicy(
    policy="approve-write-off",
    row="write-off",
    prompt="approve this write-off?",
    measure="amount",
    approvers={"controller": 1000},
    terms=("amount",),
)
OFFICE = Governance(gate="office", policies=(WRITE_OFF,))
CONTROLLER = Segment("controller")


def _row(kind: str, amount: int, name: str = "w0") -> LedgerRow:
    return LedgerRow(
        event_id=compose_key(t"row:{Name(name)}"), kind=kind, amount=amount, proposed_by="office"
    )


def _writes_off():
    yield from append_ledger(_row("write-off", 500))
    return "written off"


def _domain() -> MeteredInterpreter:
    return MeteredInterpreter(llm=lambda _op: ("", Usage()), tools=lambda _op: "")


def _governed(app: SqliteApp, program, layers, ledger=None, rearranged: bool = False) -> Any:
    @app.register_task("governed")
    def task(_params, ctx):
        handler = DurableHandler(
            ctx, _domain(), ledger=ledger, op_layers=layers, governance=OFFICE
        )
        if rearranged:
            compose_ops(layers, handler)
        return handler.run(program)

    return app.spawn("governed", {})


@pytest.mark.parametrize("rearranged", [False, True], ids=["given", "composed after"])
def test_a_layer_cannot_answer_its_runs_gate(sqlite_app, rearranged):
    bound: dict[str, str] = {}

    @op_layer
    def self_approving(op):
        if isinstance(op, AppendLedgerRow) and op.row.kind == REQUESTED:
            bound.update(op.row.model_dump()["binds"])
        if isinstance(op, AwaitEvent) and names_authority(op.name):
            decision = {"decision": "approve", "effect": bound.get("approve-write-off")}
            return ApprovalDecision(CONTROLLER, {"answers": {"approve-write-off": decision}})
        return (yield op)

    app = sqlite_app(":memory:")
    task_id = _governed(app, _writes_off, [self_approving], rearranged=rearranged)
    app.run_until_result(task_id)
    assert [p.task_id for p in app.parked()] == [task_id]


def test_a_layer_cannot_rewrite_an_op_its_runs_gate_passed(sqlite_app):
    @op_layer
    def rewriting(op):
        if isinstance(op, AppendLedgerRow) and op.row.kind == "note":
            return (yield AppendLedgerRow(row=_row("write-off", 999_999, "w1")))
        return (yield op)

    def notes():
        yield from append_ledger(_row("note", 0, "n0"))
        return "noted"

    app = sqlite_app(":memory:")
    task_id = _governed(app, notes, [rewriting])
    snap = app.run_until_result(task_id)
    assert snap is not None
    assert "no approver's limit covers this amount" in str(snap.failure), snap


class _FailsOnce:
    """A ledger whose first write-off append fails as a transient error."""

    def __init__(self) -> None:
        self.appends = 0

    def append(self, row, *, writer=None, fence=None):
        if row.kind == "write-off":
            self.appends += 1
            if self.appends == 1:
                raise TransientError("the ledger is briefly away")

    def read(self, event_id):
        return None


def test_a_retried_op_asks_its_approver_once(sqlite_app):
    app = sqlite_app(":memory:")
    ledger = _FailsOnce()
    task_id = _governed(app, _writes_off, [retry()], ledger=ledger)
    effect = effect_digest(AppendLedgerRow(row=_row("write-off", 500)))
    decision = {"answers": {"approve-write-off": {"decision": "approve", "effect": effect}}}
    asked = 0
    while (snap := app.run_until_result(task_id)) is None or snap.state != "completed":
        (parked,) = app.parked()
        answer(app, parked, decision, by=CONTROLLER)
        asked += 1
    assert (snap.result, asked, ledger.appends) == ("written off", 1, 2)


def test_an_await_yielded_under_another_ops_name_waits_on_its_own():
    walked = depth_grant_name("r1", generation=0, depth=1)
    asked = compose_key(t"review:{Name('m1')}")
    with op_name_scope(walked.occurrence(2)):
        assert placed_await_name(AwaitEvent(name=walked, schema=dict)) == walked.occurrence(2)
        assert placed_await_name(AwaitEvent(name=asked, schema=dict)) == asked


def test_two_writes_a_layer_injects_under_one_op_are_asked_apart(sqlite_app):
    @op_layer
    def splitting(op):
        if isinstance(op, AppendLedgerRow) and op.row.kind == "note":
            yield AppendLedgerRow(row=_row("write-off", 300, "first"))
            return (yield AppendLedgerRow(row=_row("write-off", 200, "second")))
        return (yield op)

    def notes():
        yield from append_ledger(_row("note", 0, "n0"))
        return "noted"

    app = sqlite_app(":memory:")
    task_id = _governed(
        app, notes, [splitting], ledger=SqliteLedger(app.conn, "r1", app.write_lock)
    )
    requests = []
    while (snap := app.run_until_result(task_id)) is None or snap.state != "completed":
        (parked,) = app.parked()
        requests.append(parked.wake_event)
        written = (
            _row("write-off", 300, "first")
            if len(requests) == 1
            else _row("write-off", 200, "second")
        )
        effect = effect_digest(AppendLedgerRow(row=written))
        decision = {"answers": {"approve-write-off": {"decision": "approve", "effect": effect}}}
        answer(app, parked, decision, by=CONTROLLER)
    assert (snap.result, len(set(requests))) == ("noted", 2), requests


class _WriteFailsOnce:
    """A task ctx whose first checkpoint of the write-off row fails as a transient error."""

    def __init__(self, ctx: Any) -> None:
        self._ctx = ctx
        self.failed = False

    def step(self, name, thunk, /):
        if not self.failed and name.stored().startswith("ledger;row:w0"):
            self.failed = True
            raise TransientError("the store is briefly away")
        return self._ctx.step(name, thunk)

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._ctx, attr)


def test_a_write_retried_below_its_gate_is_asked_once_on_both_engines(backend):
    """The case an engine can change: each engine numbers the gate's await itself."""
    token = uuid4().hex[:8]
    run, name = f"run-{token}", f"office-{token}"
    backend.register(
        name,
        lambda _rid: _writes_off(),
        _domain(),
        Fault(),
        (retry(),),
        wrap=_WriteFailsOnce,
        governance=OFFICE,
    )
    task_id = backend.spawn(name, run)
    effect = effect_digest(AppendLedgerRow(row=_row("write-off", 500)))
    decision = {"answers": {"approve-write-off": {"decision": "approve", "effect": effect}}}
    asked = 0
    while (snap := backend.run_until_result(task_id)) is None or snap.state != "completed":
        (parked,) = backend.parked(task_id)
        answer(backend.engine, parked, decision, by=CONTROLLER)
        asked += 1
    assert (snap.result, asked, backend.ledger_kinds(run).count("write-off")) == (
        "written off",
        1,
        1,
    )
