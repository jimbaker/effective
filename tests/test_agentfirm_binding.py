"""An approval of a round's settlement (`ar.settle`) binds the terms it was asked about and the
plan that settles them, on both engines.

| control              | what holds                                                    |
|----------------------|---------------------------------------------------------------|
| approved as asked    | a resume deriving other terms is refused, naming its approver |
| approved as planned  | a resume under a changed plan is refused before any leg       |
| continued as planned | a continuation under a changed plan is refused before its leg |
"""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from _conformance import Fault, FaultPosition, failure_kind
from _odoo import fresh_round
from pydantic import ValidationError

import examples.agentfirm.ar as ar
from effective.govern import govern
from effective.keys import Segment
from effective.parked import ParkedTask, answer
from effective.permission import announced, approval_policy, bindings
from effective.permission import decided as decided_row
from examples.agentfirm.ar import (
    APPLY_MEMO,
    MEMO,
    REMIND,
    TERMS,
    Planned,
    Round,
    Sent,
    settle,
)
from examples.agentfirm.cases import SLA_CAP
from examples.agentfirm.erp.port import Kind
from examples.agentfirm.saga import Unlanded
from examples.agentfirm.world import World, scripted

APPROVAL = "approve-settlement"
"""The policy these tests gate a round's terms with."""
CLERK, CONTROLLER = Segment("ar-clerk"), Segment("controller")
CREDIT = Decimal(12000)
OK = {"ok": True}


def gate(run_id: str) -> Any:
    """A gate whose one policy asks the controller for the terms of a round whose case breaks an
    invariant, and lets a clean case's terms through."""
    return govern(
        approval_policy(
            APPROVAL,
            TERMS,
            prompt="approve this settlement?",
            measure=lambda row: 1,
            approvers={str(CONTROLLER): 1},
            threshold=2,
            terms=lambda row: {name: str(row.get(name)) for name in ("invoice", "credit")},
            within=lambda row: row.get("broken") == [],
            proposer=lambda row: str(CLERK),
        ),
        gate="credit",
        run_id=run_id,
        announce=announced,
        decided=decided_row,
    )


@dataclass
class Firm:
    """A scripted world, what its tools were told, and the round it settles."""

    world: World
    told: list[str] = field(default_factory=list)
    round: Round = field(default_factory=fresh_round)


def _firm(
    notify: Callable[[], None] = lambda: None, remind: Callable[[], dict[str, Any]] = lambda: OK
) -> Firm:
    """A firm whose notice runs `notify` before it lands, and whose collection answers `remind`."""

    def tool(name: str):
        def told(args: Mapping[str, Any]) -> dict[str, Any]:
            firm.told.append(name)
            if name == REMIND:
                return remind()
            notify()
            return OK

        return told

    firm = Firm(World(erp=scripted(), tools={"notify": tool("notify"), REMIND: tool(REMIND)}))
    return firm


def _memos(firm: Firm) -> list[Decimal]:
    entries = firm.world.erp.entries(SLA_CAP.invoice.id)
    return [e.amount for e in entries if e.kind is Kind.CREDIT_MEMO]


def _approve(backend, run_id: str, park: ParkedTask) -> None:
    """The controller approves what `park` of `run_id` asks, on the effect its request binds."""
    effect = bindings(backend.ledger_payloads(run_id), park.wake_event)[APPROVAL]
    approval = {"answers": {APPROVAL: {"decision": "approve", "effect": effect}}}
    answer(backend.engine, park, approval, by=CONTROLLER)


def _settled(
    backend,
    firm: Firm,
    fault: Fault | None = None,
    derived: Callable[[], Decimal] = lambda: CREDIT,
) -> Any:
    """How the settlement of `firm`'s round ended, approved by the controller, each attempt
    settling the credit `derived` answers it."""
    run_id = f"r-{uuid4().hex[:8]}"

    def program(_params: Any):
        return (yield from settle(SLA_CAP, derived(), "5.1 and 5.2", firm.round)())

    backend.register(run_id, program, firm.world.domain(), fault or Fault(), (gate(run_id),))
    task_id = backend.spawn(run_id, run_id)
    backend.run_until_result(task_id)
    (park,) = backend.parked(task_id)
    _approve(backend, run_id, park)
    return backend.run_until_result(task_id)


def _refused_by_the_approval(snapshot: Any) -> None:
    """`snapshot` failed on a decision for another effect, naming the approval policy and its
    approver."""
    assert (snapshot.state, failure_kind(snapshot)) == ("failed", "Unbound"), snapshot
    assert APPROVAL in str(snapshot.failure), snapshot.failure
    assert CONTROLLER in str(snapshot.failure), snapshot.failure


@pytest.mark.adversarial
def test_a_resume_deriving_other_terms_is_refused_naming_its_approver(backend):
    """Approved for a $12,000 credit, resumed by code that derives $18,000: refused before the
    claim, so nothing posts."""
    firm, run_id, credits = _firm(), f"r-{uuid4().hex[:8]}", [CREDIT]

    def program(_params: Any):
        return (yield from settle(SLA_CAP, credits[0], "5.1 and 5.2", firm.round)())

    backend.register(run_id, program, firm.world.domain(), Fault(), (gate(run_id),))
    task_id = backend.spawn(run_id, run_id)
    backend.run_until_result(task_id)
    (park,) = backend.parked(task_id)
    credits[0] = Decimal(18000)
    _approve(backend, run_id, park)
    _refused_by_the_approval(backend.run_until_result(task_id))
    assert (_memos(firm), firm.told) == ([], [])


type Replan = Callable[[list[Planned]], list[Planned]]
"""How the plan a settlement was approved under differs from the plan it resumes under."""


def _without(name: str) -> Replan:
    return lambda plan: [leg for leg in plan if leg.name != name]


def _sending(name: str, undo: bool = False, **args: Any) -> Replan:
    """The leg `name` sending its act, or its undo, with `args` changed."""

    def changed(leg: Planned) -> Planned:
        sent = leg.undo if undo else leg.act
        assert sent is not None
        resent = sent.model_copy(update={"args": sent.args | args})
        return leg.model_copy(update={"undo" if undo else "act": resent})

    return lambda plan: [changed(leg) if leg.name == name else leg for leg in plan]


EARLIER_PLANS: dict[str, Replan] = {
    "a-leg-posting-added": _without(APPLY_MEMO),
    "a-leg-posting-nothing-added": _without(REMIND),
    "an-undo-changed": _sending(MEMO, undo=True, reason="reversed in error"),
    "the-notice-changed": _sending("notify", credit="999.00"),
    "the-reminder-changed": _sending(REMIND, owed="999.00"),
}
"""A settlement's plan when it was approved, against the plan of the code it resumes under."""


@pytest.mark.adversarial
@pytest.mark.parametrize("earlier", EARLIER_PLANS.values(), ids=EARLIER_PLANS.keys())
def test_a_settlement_resumed_under_another_plan_is_refused_before_any_leg(
    backend, monkeypatch, earlier
):
    """Approved under one plan, crashed once its notice was sent, and resumed under a plan that
    differs: refused before a leg runs again, so the ERP and the customer hear nothing more."""
    planned = ar.settlement
    current: list[Replan] = [earlier]
    since: dict[str, Any] = {}

    def settlement(*args: Any) -> list[Planned]:
        return current[0](planned(*args))

    def deployed() -> None:
        current[0] = lambda plan: plan
        since.update(residual=firm.world.erp.residual(SLA_CAP.invoice.id), told=len(firm.told))

    monkeypatch.setattr(ar, "settlement", settlement)
    firm = _firm(deployed)
    crash = Fault(on_name="notify", position=FaultPosition.AFTER_THUNK)
    _refused_by_the_approval(_settled(backend, firm, crash))
    assert firm.world.erp.residual(SLA_CAP.invoice.id) == since["residual"]
    assert len(firm.told) == since["told"], firm.told


@pytest.mark.adversarial
def test_a_settlement_resumed_as_clean_is_refused_before_any_leg(backend, monkeypatch):
    """Approved as an exception, crashed once its notice was sent, and resumed by code that finds
    the case clean, so its terms credit nothing and ask nobody: the round's claim names the
    approved plan, and the resume is refused before a leg of the clean plan runs."""
    since: dict[str, Any] = {}
    credits = [CREDIT]

    def deployed() -> None:
        credits[0] = Decimal(0)
        monkeypatch.delitem(ar.INVARIANTS, "paid-in-full")
        since.update(residual=firm.world.erp.residual(SLA_CAP.invoice.id), told=len(firm.told))

    firm = _firm(deployed)
    crash = Fault(on_name="notify", position=FaultPosition.AFTER_THUNK)
    snapshot = _settled(backend, firm, crash, lambda: credits[0])
    assert (snapshot.state, failure_kind(snapshot)) == ("failed", "Replanned"), snapshot
    assert firm.world.erp.residual(SLA_CAP.invoice.id) == since["residual"]
    assert len(firm.told) == since["told"], firm.told


@pytest.mark.adversarial
def test_a_continuation_under_another_plan_is_refused_before_its_leg(backend, monkeypatch):
    """A collection out of attempts leaves the settlement unlanded; continued under a plan whose
    collection asks for another amount, the continuation is refused before it asks again."""
    firm = _firm(remind=lambda: {"ok": False, "reason": "AP is closed today"})
    assert Unlanded.model_validate(_settled(backend, firm).result).leg == REMIND
    told = len(firm.told)
    planned = ar.settlement
    monkeypatch.setattr(
        ar, "settlement", lambda *args: _sending(REMIND, owed="1.00")(planned(*args))
    )
    run_id = f"c-{uuid4().hex[:8]}"
    backend.register(
        run_id, lambda _: ar.resume(SLA_CAP, firm.round)(), firm.world.domain(), Fault(), ()
    )
    snapshot = backend.run_until_result(backend.spawn(run_id, run_id))
    assert (snapshot.state, failure_kind(snapshot)) == ("failed", "Replanned"), snapshot
    assert len(firm.told) == told, firm.told


def test_a_step_sends_arguments_detached_from_its_plan():
    """A tool that changes what it was sent leaves the approved plan as it was."""
    sent = Sent(step="notify", tool="notify", args={"note": {"owed": "18000.00"}})
    args = sent.args_with({}, str)
    args["note"]["owed"] = "999999.00"
    assert sent.args == {"note": {"owed": "18000.00"}}


@pytest.mark.parametrize("value", [b"mail", {"mail"}], ids=["bytes", "a-set"])
def test_a_step_takes_only_json_arguments(value):
    """An argument the digest reads as JSON is sent as JSON, so two plans digesting alike send the
    same values."""
    with pytest.raises(ValidationError):
        Sent(step="notify", tool="notify", args={"payload": value})
