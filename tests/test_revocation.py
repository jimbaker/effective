"""A revoked approval: an op the gate let through on an approval is refused when the park's
revocation (`govern.revocation_of`, emitted by `parked.revoke`) was on record when the gate
checked. The gate checks with a wait on `ops.ON_RECORD`, the engine's own bounded wait, so it is
recorded: a gather branch answers it at once, and outside a gather Absurd answers it on the next
claim.

| the revocation                                        | the op                               |
|-------------------------------------------------------|--------------------------------------|
| none                                                  | runs                                 |
| emitted after the ruling, before the gate checked     | is refused as `Revoked`, with reason |
| emitted before the park was approved                  | is refused once it is approved       |
| emitted after the gate checked, before the op ran     | runs: on Absurd, the check answered  |
|                                                       | on the claim before                  |
| emitted after the op ran                              | its result stands                    |
| emitted for an approval given inside a gather branch  | is refused as `Revoked`              |
| emitted for either of two parks an op was let through | is refused as `Revoked`              |
| on                                                    |                                      |
| emitted by someone the root does not register         | is refused at the emit; the op runs  |

The rows that need no root run on both engines, since the reference engine suspends on the check
and answers it on the next claim. The register, a run with no ledger, a run spawned before the
feature, the refusal's contents and the revocation's name are the gate's logic, so they run once,
on SQLite in memory.
"""

from uuid import uuid4

import pytest
from _conformance import Fault, SqliteBackend
from test_conformance import _drain_past_reparks

from effective.api import append_ledger, await_event, gather
from effective.cost import MeteredInterpreter, Usage
from effective.engines import sqlite as sqlite_engine
from effective.govern import (
    REVOKED,
    Ask,
    GateState,
    NoGatePark,
    Park,
    Revoked,
    refuse_a_revoked_approval,
    revocation_of,
)
from effective.handlers.durable import DurableHandler
from effective.interpreters.tools import make_tool_runner
from effective.keys import Key, Name, Segment, compose_key
from effective.ops import FEATURES_PARAM, AppendLedgerRow, LedgerRow
from effective.parked import ParkedTask, answer, revoke
from effective.permission import Governance, MandateConfig, Unregistered, bindings
from effective.ruling import AuthorityRuling

WRITE_OFF = MandateConfig(
    policy="approve-write-off",
    row="write-off",
    prompt="approve this write-off?",
    measure="amount",
    rulers={"controller": 1000, "cfo": 1000},
    terms=("amount",),
)
OFFICE = Governance(gate="office", policies=(WRITE_OFF,))
CONTROLLER, CFO = Segment("controller"), Segment("cfo")


def _domain() -> MeteredInterpreter:
    return MeteredInterpreter(llm=lambda _op: ("", Usage()), tools=make_tool_runner({}))


def _writes_off():
    row = LedgerRow(
        event_id=compose_key(t"write-off-row:{Name('w0')}"),
        kind="write-off",
        amount=500,
        proposed_by="office",
    )
    yield from append_ledger(row)
    return "written off"


def _writes_off_then_waits(release: Key):
    def wf():
        written = yield from _writes_off()
        yield from await_event(release, dict)
        return written

    return wf


def _writes_off_in_a_branch():
    (written,) = yield from gather([_writes_off])
    return written


def _approve(backend, run: str, task) -> ParkedTask:
    """Answer the run's one park with an approval of what it binds; return the park."""
    (asked,) = backend.parked(task)
    bound = bindings(backend.ledger_payloads(run), asked.wake_event)
    approval = {
        policy: {"decision": "approve", "effect": effect} for policy, effect in bound.items()
    }
    answer(backend.engine, asked, {"answers": approval}, by=CONTROLLER)
    return asked


def _parked_for_approval(backend, program, *, governance=OFFICE):
    token = uuid4().hex[:8]
    name, run = f"office-{token}", f"r-{token}"
    backend.register(name, lambda _rid: program(), _domain(), Fault(), (), governance=governance)
    task = backend.spawn(name, run)
    backend.run_until_result(task)
    return task, run


@pytest.mark.parametrize(
    ("in_a_branch", "revoked_when", "ends"),
    [
        (False, None, "written off"),
        (False, "before the op ran", "Revoked"),
        (False, "before the approval", "Revoked"),
        (False, "after the op ran", "written off"),
        (True, "before the op ran", "Revoked"),
    ],
    ids=[
        "none",
        "before the op ran",
        "before the approval",
        "after the op ran",
        "in a gather branch",
    ],
)
def test_an_approved_op_is_refused_when_its_approval_is_revoked_before_it_runs(
    held_backend, in_a_branch, revoked_when, ends
):
    backend, clock = held_backend
    release = compose_key(t"release:{Segment('r' + uuid4().hex[:8])}")
    if in_a_branch:
        program = _writes_off_in_a_branch
    elif revoked_when == "after the op ran":
        program = _writes_off_then_waits(release)
    else:
        program = _writes_off
    task, run = _parked_for_approval(backend, program)
    if revoked_when == "before the approval":
        (asked,) = backend.parked(task)
        revoke(backend.engine, asked, by=CFO, reason="fraud")
    park = _approve(backend, run, task)
    if revoked_when == "before the op ran":
        revoke(backend.engine, park, by=CFO, reason="fraud")
    snap = _drain_past_reparks(backend, clock, task)
    if revoked_when == "after the op ran":
        revoke(backend.engine, park, by=CFO, reason="fraud")
        backend.emit_event(task, release, {})
        snap = _drain_past_reparks(backend, clock, task)
    assert snap is not None
    assert ends in f"{snap.result} {snap.failure}", snap
    if ends == "Revoked":
        assert snap.failure is not None
        assert (snap.failure.kind, "fraud" in snap.failure.text) == ("Revoked", True), snap


@pytest.fixture
def in_process():
    store = SqliteBackend()
    yield store
    store.close()


@pytest.mark.parametrize(("revoker", "ends"), [("cfo", "Revoked"), ("auditor", "written off")])
def test_only_a_ruler_the_root_registers_can_revoke(in_process, revoker, ends):
    """A revocation is a ruling, so on a store with a root its emitter must be a ruler the root
    in force registers, as for any ruling (`refuse_an_unregistered_ruler`)."""
    in_process.engine.set_root(OFFICE, by="operator")
    task, run = _parked_for_approval(in_process, _writes_off, governance=None)
    park = _approve(in_process, run, task)
    if revoker == "auditor":
        with pytest.raises(Unregistered):
            revoke(in_process.engine, park, by=Segment(revoker), reason="fraud")
    else:
        revoke(in_process.engine, park, by=Segment(revoker), reason="fraud")
    snap = in_process.run_until_result(task)
    assert ends in f"{snap.result} {snap.failure}", snap


def test_a_run_whose_handler_holds_no_ledger_runs_its_approved_op(in_process):
    """The check reads no ledger, so a handler in the durable no-commit mode gets its answer."""
    name = f"no-ledger-{uuid4().hex[:8]}"

    def body(params, ctx):
        handler = DurableHandler(
            ctx, _domain(), ledger=None, governance=OFFICE, gate_run=params["run_id"]
        )
        return handler.run(_writes_off)

    in_process.register_body(name, body)
    task = in_process.spawn(name, "r-no-ledger")
    in_process.run_until_result(task)
    (asked,) = in_process.parked(task)
    states = in_process.checkpoint_states(task)
    (ask,) = [state for key, state in states.items() if "approval-asked" in key.stored()]
    approval = {pol: {"decision": "approve", "effect": d} for pol, d in ask["binds"].items()}
    answer(in_process.engine, asked, {"answers": approval}, by=CONTROLLER)
    snap = in_process.run_until_result(task)
    assert (snap.state, snap.result) == ("completed", "written off"), snap


def test_a_run_spawned_before_the_feature_records_no_check(in_process, monkeypatch):
    """A run whose record holds no `Feature.REVOCATION` replays as it was written: no wait on a
    revocation, so a revocation emitted for it changes nothing."""
    admitted = sqlite_engine.admitted

    def before(params, *, root):
        stamped = admitted(params, root=root)
        features = {
            k: v for k, v in stamped[FEATURES_PARAM].items() if k != "governance.revocation"
        }
        return {**stamped, FEATURES_PARAM: features}

    monkeypatch.setattr(sqlite_engine, "admitted", before)
    task, run = _parked_for_approval(in_process, _writes_off)
    monkeypatch.setattr(sqlite_engine, "admitted", admitted)
    park = _approve(in_process, run, task)
    revoke(in_process.engine, park, by=CFO, reason="fraud")
    snap = in_process.run_until_result(task)
    assert (snap.state, snap.result) == ("completed", "written off"), snap
    recorded = [key.stored() for key in in_process.checkpoint_states(task)]
    assert not any("revoke:" in key for key in recorded), recorded


def test_a_revocation_emitted_after_the_gate_checked_is_too_late_on_absurd(held_backend):
    """Outside a gather, the reference answers the check on the claim after the approval, and the
    op runs on that claim: a revocation emitted in between is after the check."""
    backend, clock = held_backend
    if backend.name != "postgres":
        pytest.skip("SQLite answers the check at once (conform-sqlite-to-absurd-task)")
    task, run = _parked_for_approval(backend, _writes_off)
    park = _approve(backend, run, task)
    backend.app.work_batch()  # the ruling is read and the check suspends
    snap = backend.engine.fetch_task_result(task)
    assert snap is not None
    assert snap.state != "completed", snap
    revoke(backend.engine, park, by=CFO, reason="too late")
    snap = _drain_past_reparks(backend, clock, task)
    assert snap is not None
    assert (snap.state, snap.result) == ("completed", "written off"), snap


@pytest.mark.parametrize("revoked", ["first", "second"])
def test_a_revocation_of_either_of_two_parks_refuses_the_op(in_process, revoked):
    """The gate checks once for each park the op was let through on: an approval beyond its
    ruler's limit parks again for another ruler, and revoking either park refuses the op."""
    limited = MandateConfig(
        policy="approve-write-off",
        row="write-off",
        prompt="approve this write-off?",
        measure="amount",
        rulers={"controller": 100, "cfo": 1000},
        terms=("amount",),
    )
    task, run = _parked_for_approval(
        in_process, _writes_off, governance=Governance(gate="office", policies=(limited,))
    )
    first = _approve(in_process, run, task)  # 500 is beyond the controller's 100: it parks again
    in_process.run_until_result(task)
    (second,) = in_process.parked(task)
    assert second.wake_event != first.wake_event
    bound = bindings(in_process.ledger_payloads(run), second.wake_event)
    approval = {p: {"decision": "approve", "effect": e} for p, e in bound.items()}
    answer(in_process.engine, second, {"answers": approval}, by=CFO)
    revoke(in_process.engine, first if revoked == "first" else second, by=CFO, reason="fraud")
    snap = in_process.run_until_result(task)
    assert snap.failure is not None
    assert snap.failure.kind == "Revoked", snap


@pytest.mark.parametrize(
    ("answer_given", "reason"), [({"reason": "fraud"}, "fraud"), ({}, REVOKED)]
)
def test_a_revoked_refusal_names_each_policy_that_asked_and_the_revoker(answer_given, reason):
    op = AppendLedgerRow(row=LedgerRow(event_id=Key.parse("write-off-row:w0"), kind="write-off"))
    parked = Park(
        asks=(Ask(policy="approve-write-off", prompt="?"), Ask(policy="budget", prompt="?"))
    )
    with pytest.raises(Revoked) as raised:
        refuse_a_revoked_approval(op, parked, AuthorityRuling(CFO, answer_given))
    assert [(r.policy, r.reason, r.by) for r in raised.value.refusals] == [
        ("approve-write-off", reason, CFO),
        ("budget", reason, CFO),
    ]


@pytest.mark.parametrize(
    "state",
    [
        GateState(run_id="r-1", gate="office", op_key="ledger;write-off-row:w0"),
        GateState(
            run_id="r-1",
            gate="office",
            op_key="ledger;write-off-row:w0",
            generation=2,
            occurrence=1,
            pass_n=3,
        ),
        GateState(run_id="r-1", gate="office", op_key="ledger;govern:external"),
    ],
    ids=["first pass", "every coordinate", "a govern term in the op key"],
)
def test_the_gate_and_revoke_name_one_revocation(state):
    """The gate composes the name it waits on; `revoke` retags the park's own `govern:` term, the
    first after its frames, whatever the op key holds."""
    assert revocation_of(state.park_name) == state.revocation_name
    framed = state.park_name.prefixed("gather:0,1;")
    assert revocation_of(framed) == state.revocation_name.prefixed("gather:0,1;")


def test_a_name_with_no_gate_park_has_nothing_to_revoke():
    with pytest.raises(NoGatePark):
        revocation_of(Key.parse("budget-grant:r-1,2"))
