"""The AR firm's resolution on the scripted world, approved through a park, on both engines.

| control                          | what holds                                                  |
|----------------------------------|-------------------------------------------------------------|
| crash-safe settlement            | one memo and one payment post, wherever a crash lands       |
| evidence doesn't move money      | any order of any notes and tickets commits the same effects |
| a review acts through its answer | a critique acts at `engage` and nowhere before              |
| separation of duties             | the credit posts only on an approval not its proposer's     |
| approved as proposed             | resumed, it replays the proposal and review, asks no model  |
| no duplicate settlement          | a case resolved twice settles once, in turn or gathered     |
| admitted case                    | every attempt and replay reads the case admitted            |

Each control is a row of the table in `wiki/concepts/agent-firm.md`.
"""

import math
import re
from collections.abc import Iterator, Mapping, Set
from dataclasses import dataclass, field, replace
from decimal import Decimal
from functools import partial
from itertools import combinations, permutations
from typing import Any
from uuid import uuid4

import pytest
from _conformance import Fault, FaultPosition, at_every_op, branched
from _firm import (
    APPROVERS,
    CAPPED,
    CONTROLLER,
    FOUNDING,
    PROPOSER,
    REVIEWER,
    Run,
    manifest,
    replayed,
    resolved,
    ruling,
)
from _odoo import ERPS, another_invoice, books, crashed, durable_sweeps, fresh_round
from _schedules import Turnstile, branch_of
from _turns import Turns, gather_branches, schedules
from pydantic import ValidationError

from effective.api import gather
from effective.cost import FORMAT_PARAM, Usage
from effective.domain import OpKind
from effective.govern import (
    DEFAULT_MAX_PASSES,
    Ask,
    GateState,
    Park,
    Proceed,
    Refuse,
    Verdict,
    answers_for,
    govern,
    park,
    refuse,
)
from effective.graph.lineage import canonical, compare
from effective.handlers.base import step_key
from effective.keys import Index, Key, Name, Segment, Tag, compose_key
from effective.keys.frame import past_frames
from effective.layers import current_placement
from effective.ops import AppendLedgerRow, LedgerRow, ReadLedgerRow, Step, WorkflowOp
from effective.parked import answer
from examples.agent_firm.ar import (
    REMIND,
    TERMS,
    Round,
    Superseded,
    Unabsorbed,
    claim_of,
    settle,
    settlement,
)
from examples.agent_firm.cases import CLEAN, DISCOUNT, SLA_CAP, Case, Document, Payment
from examples.agent_firm.engage import REPAIRS, WITHIN, CritiqueWire
from examples.agent_firm.erp.port import Apply, Erp, Kind, Unapply
from examples.agent_firm.manifest import MANIFEST, Manifest
from examples.agent_firm.paper import AS_CLAIMED
from examples.agent_firm.resolve import (
    APPROVAL,
    ASKED,
    RULED,
    Denied,
    Stopped,
    announced,
    approval,
    bindings,
    resolve,
    ruled,
    terms_of,
)
from examples.agent_firm.saga import RETRIES, Compensated, Completed
from examples.agent_firm.world import World, scripted

UNCITED = CAPPED | {"cites": []}
OK = {"ok": True}


@dataclass
class Firm:
    """A scripted world, and the arguments each of its tools was called with."""

    world: World
    told: list[tuple[str, Mapping[str, Any]]] = field(default_factory=list)
    briefs: list[str] = field(default_factory=list)
    """The critic's brief on each ask, as text."""
    round: Round = field(default_factory=fresh_round)
    """The round of the firm's books its resolutions settle in."""


def _firm(
    critique: dict[str, Any] | None = CAPPED, proposal=AS_CLAIMED, erp: Erp | None = None
) -> Firm:
    def critic(op: Any) -> tuple[Any, Usage]:
        firm.briefs.append(str(op.messages))
        return CritiqueWire.model_validate(critique), Usage()

    def tool(name: str):
        def told(args: Mapping[str, Any]) -> dict[str, Any]:
            firm.told.append((name, args))
            return OK

        return told

    world = World(
        erp=erp or scripted(),
        llm=lambda op: proposal,
        critic=critic,
        critiques=frozenset({CritiqueWire}),
        tools={"notify": tool("notify"), REMIND: tool(REMIND)},
    )
    firm = Firm(world)
    return firm


def _resolved(
    backend, firm: Firm, case: Case = SLA_CAP, *, critic=True, round: Round | None = None, **driven
) -> Run:
    """Resolve `case` in `firm`'s round, or in `round`, through the shared driver."""
    admission = manifest(FOUNDING, round or firm.round, critic=critic, case=case)
    return resolved(backend, firm, admission, **driven)


def _terms(case: Case, amount: str, deducted: str) -> dict[str, str]:
    """The ask's detail for a credit of `amount` on `case`'s deduction of `deducted`."""
    return {"invoice": case.invoice.id, "amount": amount, "deducted": deducted}


def _rulers(backend, run_id: str) -> list[str]:
    return [row["ruler"] for row in backend.ledger_payloads(run_id) if row["kind"] == RULED]


def _pairs(backend, run_id: str) -> list[tuple[str, str]]:
    """Each approval row's kind, and its id past its namespace: an ask and its ruling share it."""
    rows = backend.ledger_payloads(run_id)
    return [
        (row["kind"], row["event_id"].split(":", 1)[1])
        for row in rows
        if row["kind"] in (ASKED, RULED)
    ]


def test_each_ruling_pairs_with_its_ask_across_a_re_park(backend):
    run = _resolved(backend, _firm(), rulers=(PROPOSER, CONTROLLER))
    assert _rulers(backend, run.run_id) == [PROPOSER, CONTROLLER]
    pairs = _pairs(backend, run.run_id)
    assert [kind for kind, _ in pairs] == [ASKED, RULED, ASKED, RULED]
    assert pairs[0][1] == pairs[1][1] != pairs[2][1] == pairs[3][1]


@pytest.mark.parametrize(
    ("rulers", "named"),
    [
        pytest.param((PROPOSER, CONTROLLER), {"proposer": PROPOSER}, id="the-proposer"),
        pytest.param((REVIEWER, CONTROLLER), {"ruler": REVIEWER}, id="a-reviewer"),
    ],
)
def test_the_ledger_names_the_terms_and_whose_ruling_did_not_count(backend, rulers, named):
    run = _resolved(backend, _firm(), rulers=rulers)
    terms = _terms(SLA_CAP, "12000.00", "30000.00")
    assert _asked(backend, run.run_id) == [[terms], [terms | named]]


def test_a_gather_of_two_settlements_asks_for_each_settlement_on_the_ledger(backend):
    firm, run_id = _firm(), f"r-{uuid4().hex[:8]}"
    credits = [(SLA_CAP, Decimal(12000)), (DISCOUNT, Decimal(400))]

    def program():
        return (
            yield from gather([settle(case, credit, "r", firm.round) for case, credit in credits])
        )

    gate = govern(approval(PROPOSER, APPROVERS), gate="credit", run_id=run_id, announce=announced)
    backend.register(f"two-{run_id}", lambda _: program(), firm.world.domain(), Fault(), (gate,))
    task_id = backend.spawn(f"two-{run_id}", run_id)
    snapshot = backend.run_until_result(task_id)
    while parked := backend.parked(task_id):
        for waiting in parked:
            answer(backend.engine, waiting, ruling(backend, run_id, waiting), by=CONTROLLER)
        snapshot = backend.run_until_result(task_id)
    assert snapshot.state == "completed", snapshot
    asked = [row["detail"] for row in backend.ledger_payloads(run_id) if row["kind"] == ASKED]
    terms = [_terms(SLA_CAP, "12000.00", "30000.00"), _terms(DISCOUNT, "400.00", "400.00")]
    assert sorted((detail for (detail,) in asked), key=str) == sorted(terms, key=str)


def _notice(op: WorkflowOp, state: GateState) -> Verdict:
    """A second policy on the credit gate, parking the notice the approval does not gate."""
    match op:
        case Step(name="notify") if not answers_for(state, "notice"):
            return park(Ask("notice", "send the customer's notice?"))
        case _:
            return Proceed()


def test_a_park_the_approval_did_not_ask_for_is_announced_too(backend):
    firm, run_id = _firm(), f"r-{uuid4().hex[:8]}"
    gate = govern(
        approval(PROPOSER, APPROVERS), _notice, gate="credit", run_id=run_id, announce=announced
    )
    program = resolve(SLA_CAP, critic=True, round=firm.round)
    backend.register(f"two-{run_id}", lambda _: program(), firm.world.domain(), Fault(), (gate,))
    task_id = backend.spawn(f"two-{run_id}", run_id)
    snapshot = backend.run_until_result(task_id)
    while parked := backend.parked(task_id):
        for waiting in parked:
            answers: dict[str, Any] = {"notice": {"decision": "send"}}
            if APPROVAL in bindings(backend.ledger_payloads(run_id), waiting.wake_event):
                answers |= ruling(backend, run_id, waiting)["answers"]
            answer(backend.engine, waiting, {"answers": answers}, by=CONTROLLER)
        snapshot = backend.run_until_result(task_id)
    assert snapshot.state == "completed", snapshot
    rows = [row for row in backend.ledger_payloads(run_id) if row["kind"] == ASKED]
    assert [row["ask"] for row in rows] == [
        "1. [approve-credit] approve this settlement?",
        "1. [notice] send the customer's notice?",
    ]


def _asked(backend, run_id: str) -> list[Any]:
    return [row["detail"] for row in backend.ledger_payloads(run_id) if row["kind"] == ASKED]


def _settled_once(firm: Firm) -> None:
    """The books and the customer show one settlement of `SLA_CAP` at its contractual
    entitlement."""
    erp, invoice, payment = firm.world.erp, SLA_CAP.invoice.id, SLA_CAP.payment.id
    assert (_memos(firm), erp.keyed(invoice)) == ([Decimal(12000)], 1)
    assert (erp.residual(payment), erp.residual(invoice)) == (0, 18000)
    assert sorted(name for name, _ in firm.told) == sorted(["notify", REMIND])


@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
def test_a_case_resolved_twice_settles_once_and_the_second_asks_nobody(backend, arm):
    firm = _firm(erp=books(arm, [SLA_CAP])())
    first, second = (_resolved(backend, firm) for _ in range(2))
    assert "notify" in Completed.model_validate(first.result).landed
    _settled_once(firm)
    held = Superseded(credit=Decimal(12000), held=Decimal(12000))
    assert Superseded.model_validate(second.result) == held
    assert [len(_asked(backend, run.run_id)) for run in (first, second)] == [1, 0]


@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
@pytest.mark.parametrize("critique", [None, CAPPED | {"credit": "0"}], ids=["30000", "0"])
def test_a_second_resolution_with_another_credit_is_superseded_and_does_nothing(
    backend, arm, critique
):
    """Whether or not the second credit posts a memo, the round holds the first's, and the
    second run reads it before it asks: it asks nobody and performs nothing, no memo, no apply, no
    notice, no collection."""
    firm = _firm(erp=books(arm, [SLA_CAP])())
    _resolved(backend, firm)
    calls = dict(firm.world.calls)
    firm.world.critic = lambda op: (CritiqueWire.model_validate(critique or CAPPED), Usage())
    second = _resolved(backend, firm, critic=critique is not None)
    held = Superseded.model_validate(second.result)
    assert held.held == Decimal(12000) != held.credit
    assert (second.parks, _asked(backend, second.run_id)) == (0, [])
    assert {kind: firm.world.calls[kind] for kind in ("erp", "notify", REMIND)} == {
        kind: calls.get(kind, 0) for kind in ("erp", "notify", REMIND)
    }
    _settled_once(firm)


@pytest.mark.adversarial
@pytest.mark.parametrize(
    ("critique", "critic"), [(CAPPED, False), (CAPPED | {"credit": "0"}, True)], ids=["30000", "0"]
)
def test_a_denied_credit_leaves_its_round_to_a_corrected_resolution(backend, critique, critic):
    firm = _firm(critique)
    denied = _resolved(backend, firm, critic=critic, decision="deny")
    assert Denied.model_validate(denied.result).reason == "the settlement was not approved"
    firm.world.critic = lambda op: (CritiqueWire.model_validate(CAPPED), Usage())
    corrected = _resolved(backend, firm)
    assert "notify" in Completed.model_validate(corrected.result).landed
    _settled_once(firm)


@pytest.mark.adversarial
def test_an_unanswered_credit_holds_no_round_and_is_superseded_once_approved(backend):
    """A $30,000 credit parked for approval claims nothing, so the critiqued $12,000 settles in the
    round; approved later, the $30,000 reads the round's $12,000 and does nothing."""
    firm = _firm()
    waiting = _resolved(backend, firm, critic=False, rulers=())
    assert backend.parked(waiting.task_id)
    assert "notify" in Completed.model_validate(_resolved(backend, firm).result).landed
    (park,) = backend.parked(waiting.task_id)
    answer(backend.engine, park, ruling(backend, waiting.run_id, park), by=CONTROLLER)
    late = backend.run_until_result(waiting.task_id)
    assert Superseded.model_validate(late.result) == Superseded(
        credit=Decimal(30000), held=Decimal(12000)
    )
    _settled_once(firm)


def _rejects_first(name: str, firm: Firm, times: int):
    """`name`'s tool, rejecting its first `times` calls and then answering OK."""
    answers = iter([{"ok": False, "reason": "unreachable"}] * times)

    def tool(args: Mapping[str, Any]) -> dict[str, Any]:
        firm.told.append((name, args))
        return next(answers, OK)

    return tool


def _closed_for_maintenance(op: WorkflowOp, state: GateState) -> Verdict:
    """A policy beside the approval, refusing every claim of a round."""
    return (
        Proceed()
        if terms_of(op) is None
        else refuse("the books are closed for maintenance", policy="maintenance")
    )


@pytest.mark.adversarial
def test_a_refusal_other_than_the_approvals_fails_the_resolution(backend):
    firm, run_id = _firm(), f"r-{uuid4().hex[:8]}"
    gate = govern(
        approval(PROPOSER, APPROVERS), _closed_for_maintenance, gate="credit", run_id=run_id
    )
    program = resolve(SLA_CAP, critic=True, round=firm.round)
    backend.register(f"shut-{run_id}", lambda _: program(), firm.world.domain(), Fault(), (gate,))
    snapshot = backend.run_until_result(backend.spawn(f"shut-{run_id}", run_id))
    assert snapshot.state == "failed", snapshot
    assert "closed for maintenance" in str(snapshot.failure)
    assert _entries(firm) == []


@pytest.mark.adversarial
def test_a_compensated_case_settles_in_its_next_round(backend):
    """A rejected notice compensates the settlement. Resolved again in the same round, it does not
    land the notice, and asks nothing new of it; in the next round it asks again."""
    firm = _firm()
    firm.world.tools = {**firm.world.tools, "notify": _rejects_first("notify", firm, 1)}
    for _ in range(2):
        unfinished = _resolved(backend, firm).result
        assert "notify" not in unfinished.get("landed", {}), unfinished
    reopened = _resolved(backend, firm, round=replace(firm.round, number=1))
    assert "notify" in Completed.model_validate(reopened.result).landed
    assert [name for name, _ in firm.told].count("notify") == 2


@pytest.mark.adversarial
def test_an_unlanded_case_opens_no_next_round_and_is_credited_once(backend):
    """A collection out of attempts leaves the settlement unlanded, and its own round continues
    it."""
    firm = _firm()
    firm.world.tools = {**firm.world.tools, REMIND: _rejects_first(REMIND, firm, RETRIES)}
    assert REMIND not in _resolved(backend, firm).result.get("landed", {})
    reopened = _resolved(backend, firm, round=replace(firm.round, number=1))
    assert reopened.result == {"earlier": 0, "ending": "unlanded"}
    assert (_memos(firm), [name for name, _ in firm.told].count("notify")) == ([12000], 1)


def _branch_ledger(op: WorkflowOp) -> str | None:
    """A settlement's read or claim of its round, by the gather branch it runs in."""
    match op, current_placement():
        case ReadLedgerRow(event_id=held), placed if (
            held.terms()[0].tag == "settle"
            and placed is not None
            and (frames := branch_of(placed.stored()))
        ):
            return f"read in {frames[-1]}"
        case AppendLedgerRow(claim=True, row=row), placed if (
            row.kind == TERMS and placed is not None and (frames := branch_of(placed.stored()))
        ):
            return f"claim in {frames[-1]}"
        case _:
            return None


def _ledger_order(first: int) -> list[str]:
    """Both branches read their round, then claim it, branch `first` first."""
    frame = [compose_key(t"gather:{Index(0)},{Index(branch)}").stored() for branch in (0, 1)]
    claims = [f"claim in {frame[first]}", f"claim in {frame[1 - first]}"]
    return [f"read in {frame[0]}", f"read in {frame[1]}", *claims]


ERP_CALLS = {"lands": 3, "bounces": 6}
"""The ERP calls of one settlement: a memo, two applies, and on a bounced notice the two unapplies
and the reversal."""


@pytest.mark.adversarial
@pytest.mark.parametrize("notice", ERP_CALLS)
@pytest.mark.parametrize("first", [0, 1], ids=["a-claims-first", "b-claims-first"])
def test_two_settlements_of_one_round_gathered_leave_the_round_to_the_first_claim(
    backend, first, notice
):
    """Both read an empty round at one credit. The first claim holds the round and settles it;
    the other ends `Superseded` holding the same credit and makes no ERP call, so nothing it does
    can land between the owner's unapply of the memo and its reversal."""
    firm, run_id = _firm(), f"r-{uuid4().hex[:8]}"
    if notice == "bounces":
        bounced = {"ok": False, "reason": "the address bounced"}
        firm.world.tools = {**firm.world.tools, "notify": lambda args: bounced}
    turnstile = Turnstile(_ledger_order(first), _branch_ledger)

    def program():
        settlements = [settle(SLA_CAP, Decimal(12000), "r", firm.round) for _ in range(2)]
        return (yield from gather(settlements))

    layers = (turnstile.layer(),)
    backend.register(f"two-{run_id}", lambda _: program(), firm.world.domain(), Fault(), layers)
    snapshot = backend.run_until_result(backend.spawn(f"two-{run_id}", run_id))
    assert snapshot.state == "completed", snapshot
    turnstile.check()
    owner, other = snapshot.result[first], snapshot.result[1 - first]
    assert Superseded.model_validate(other) == Superseded(
        credit=Decimal(12000), held=Decimal(12000)
    )
    assert firm.world.calls["erp"] == ERP_CALLS[notice]
    erp, invoice, payment = firm.world.erp, SLA_CAP.invoice.id, SLA_CAP.payment.id
    if notice == "lands":
        assert "notify" in Completed.model_validate(owner).landed
        _settled_once(firm)
    else:
        assert Compensated.model_validate(owner).undone == [
            "apply-memo",
            "apply-payment",
            "credit-memo",
        ]
        assert (erp.residual(payment), erp.residual(invoice)) == (70000, 100000)
        assert all(erp.residual(entry.id) == 0 for entry in erp.entries(invoice)[2:])


def _two_settled(
    backend, turns: Turns, notice: str, fault: Fault, k: int | None = None
) -> tuple[int, Firm]:
    """Two settlements of one round gathered under `turns` and `fault`: the branch that owns the
    round, once the other ended `Superseded` at the same credit, and the firm."""
    firm, run_id = _firm(), f"r-{uuid4().hex[:8]}"
    if notice == "bounces":
        bounced = {"ok": False, "reason": "the address bounced"}
        firm.world.tools = {**firm.world.tools, "notify": lambda args: bounced}
    settlements = [settle(SLA_CAP, Decimal(12000), "r", firm.round) for _ in range(2)]
    program, domain = partial(gather, turns.gathered(settlements)), firm.world.domain()
    layers, fresh = (turns.layer(),), turns.claiming(domain)
    backend.register(f"two-{run_id}", lambda _: program(), domain, fault, layers, fresh=fresh)
    snapshot = backend.run_until_result(backend.spawn(f"two-{run_id}", run_id))
    turns.settle()
    cell = (turns.prefix, k, fault.position)
    assert snapshot.state == "completed", (snapshot, cell)
    superseded = [i for i, r in enumerate(snapshot.result) if "held" in r]
    assert len(superseded) == 1, ("one owner of the round", cell)
    held = Superseded.model_validate(snapshot.result[other := superseded[0]])
    assert held == Superseded(credit=Decimal(12000), held=Decimal(12000)), cell
    erp, invoice, payment = firm.world.erp, SLA_CAP.invoice.id, SLA_CAP.payment.id
    posted = {"lands": 1, "bounces": 2}[notice]
    assert (_memos(firm), erp.keyed(invoice)) == ([Decimal(12000)], posted), ("one memo", cell)
    owner = snapshot.result[1 - other]
    match notice:
        case "lands":
            assert "notify" in Completed.model_validate(owner).landed, cell
            owed = (erp.residual(payment), erp.residual(invoice))
            assert owed == (0, 18000), ("each apply once", cell)
        case _:
            undone = Compensated.model_validate(owner).undone
            assert undone == ["apply-memo", "apply-payment", "credit-memo"], cell
            owed = (erp.residual(payment), erp.residual(invoice))
            assert owed == (70000, 100000), ("the rejection unwinds", cell)
            reversed_ = [erp.residual(entry.id) for entry in erp.entries(invoice)[2:]]
            assert reversed_ == [0, 0], ("the memo reversed", cell)
    return 1 - other, firm


@pytest.mark.adversarial
@pytest.mark.parametrize("notice", ERP_CALLS)
def test_two_settlements_of_one_round_gathered_leave_it_to_one_owner_in_every_schedule(
    backend, notice
):
    """Every schedule of the two settlements' ops within two switches: one owns the round, the
    other ends `Superseded` at the same credit and makes no ERP call, and each branch owns it in
    some schedule."""
    owners = set()
    for turns in schedules(gather_branches(2), switches=2):
        owner, firm = _two_settled(backend, turns, notice, Fault())
        assert firm.world.calls["erp"] == ERP_CALLS[notice], turns.choices
        if notice == "lands":
            _settled_once(firm)
        owners.add(owner)
    assert owners == {0, 1}


@pytest.mark.adversarial
@pytest.mark.parametrize("position", list(FaultPosition))
@pytest.mark.parametrize("notice", ERP_CALLS)
def test_two_settlements_of_one_round_gathered_hold_in_every_schedule_a_crash_interrupts(
    backend, notice, position
):
    """Every schedule within one switch, each crashed once at every op it reaches, the choices
    going on in the claim that resumes it: one owner, one memo, and a rejection unwound."""
    for explored in schedules(gather_branches(2), switches=1):
        unarmed = Fault(None, position=position)
        _two_settled(backend, explored, notice, unarmed)
        for k in range(1, unarmed.count + 1):
            fault = Fault(k, position=position)
            _two_settled(backend, Turns(explored.names, explored.prefix), notice, fault, k)
            assert fault.fired or fault.count < k, ("the fault fired", k)


@pytest.mark.adversarial
@pytest.mark.parametrize("position", list(FaultPosition))
def test_two_credits_of_one_round_gathered_settle_one_whatever_a_crash_interrupts(
    backend, position
):
    """Both read an empty round; the claim settles one, and the other ends `Superseded` by it.

    Which credit claims first is the gather's schedule, and the two settlements make different
    numbers of ops, so a crash point is swept up to the longest run seen. A fault that does not
    fire aimed past the end of its own run, which completed under the same assertions."""

    def resolved(fault: Fault) -> None:
        firm, run_id = _firm(), f"r-{uuid4().hex[:8]}"

        def program():
            credits = (Decimal(12000), Decimal(30000))
            return (yield from gather([settle(SLA_CAP, c, "r", firm.round) for c in credits]))

        backend.register(f"two-{run_id}", lambda _: program(), firm.world.domain(), fault, ())
        snapshot = backend.run_until_result(backend.spawn(f"two-{run_id}", run_id))
        assert snapshot.state == "completed", (snapshot, fault)
        (held,) = [Superseded.model_validate(r).held for r in snapshot.result if "held" in r]
        assert len([r for r in snapshot.result if "landed" in r]) == 1, fault
        assert (_memos(firm), firm.world.erp.keyed(SLA_CAP.invoice.id)) == ([held], 1), fault

    unarmed = Fault(None, position=position)
    resolved(unarmed)
    longest, k = unarmed.count, 0
    while (k := k + 1) <= longest:
        fault = Fault(k, position=position)
        resolved(fault)
        assert fault.fired or fault.count < k, f"k={k}: the fault never fired in reach"
        longest = max(longest, fault.count if not fault.fired else longest)


def test_two_resolutions_of_one_case_gathered_settle_once_and_ask_twice(backend):
    firm, run_id = _firm(), f"r-{uuid4().hex[:8]}"

    def program():
        return (
            yield from gather([resolve(SLA_CAP, critic=True, round=firm.round) for _ in range(2)])
        )

    gate = govern(approval(PROPOSER, APPROVERS), gate="credit", run_id=run_id, announce=announced)
    backend.register(f"two-{run_id}", lambda _: program(), firm.world.domain(), Fault(), (gate,))
    task_id = backend.spawn(f"two-{run_id}", run_id)
    snapshot = backend.run_until_result(task_id)
    while parked := backend.parked(task_id):
        for waiting in parked:
            answer(backend.engine, waiting, ruling(backend, run_id, waiting), by=CONTROLLER)
        snapshot = backend.run_until_result(task_id)
    assert snapshot.state == "completed", snapshot
    terms = _terms(SLA_CAP, "12000.00", "30000.00")
    assert _asked(backend, run_id) == [[terms], [terms]]
    _settled_once(firm)


BATCHES: dict[str, list[tuple[int, ...]]] = {"one-at-a-time": [(0,), (1,)], "together": [(0, 1)]}
"""How an approver rules on the two asks, a batch at a time, each batch before a resume. A gathered
park wakes on its lowest branch's ask alone, so ruling the other first only defers the resume."""


def _ruled(backend, task_id, run_id: str, batches: list[tuple[int, ...]]) -> None:
    """Rule on the asks a batch at a time, resuming the run after each, until it parks no more.

    A gathered park exposes one wake, the lowest parked branch's, so an ask of another branch is
    reached by its frame."""
    pending = iter(batches)
    while parked := backend.parked(task_id):
        (park,) = parked
        gated = Key.parse(past_frames(park.wake_event, drop=("gather",)))
        batch = next(pending, None)
        assert batch is not None, f"still parked after {batches}"
        for branch in batch:
            wake = branched(0, branch, gated).stored()
            branch_park = replace(park, wake_event=wake)
            approved = ruling(backend, run_id, branch_park)
            answer(backend.engine, branch_park, approved, by=CONTROLLER)
        backend.run_until_result(task_id)


@pytest.mark.adversarial
@pytest.mark.parametrize("approver", BATCHES)
def test_two_resolutions_of_one_case_gathered_settle_once_in_every_schedule(backend, approver):
    """Every schedule within two switches, across the approval park both resolutions take: each
    asks once and the case settles once. Ruled one at a time, the first branch owns the round,
    since the second is still parked when the first claims; ruled together, each owns it in
    some schedule."""
    owners = set()
    for turns in schedules(gather_branches(2), switches=2):
        firm, run_id = _firm(), f"r-{uuid4().hex[:8]}"
        resolutions = [resolve(SLA_CAP, critic=True, round=firm.round) for _ in range(2)]
        program, domain = partial(gather, turns.gathered(resolutions)), firm.world.domain()
        gate = govern(
            approval(PROPOSER, APPROVERS), gate="credit", run_id=run_id, announce=announced
        )
        layers, fresh = (turns.layer(), gate), turns.claiming(domain)
        backend.register(
            f"two-{run_id}", lambda _, run=program: run(), domain, Fault(), layers, fresh=fresh
        )
        task_id = backend.spawn(f"two-{run_id}", run_id)
        backend.run_until_result(task_id)
        _ruled(backend, task_id, run_id, BATCHES[approver])
        snapshot = backend.run_until_result(task_id)
        turns.settle()
        assert snapshot.state == "completed", (snapshot, turns.choices)
        terms = _terms(SLA_CAP, "12000.00", "30000.00")
        assert _asked(backend, run_id) == [[terms], [terms]], turns.choices
        _settled_once(firm)
        superseded = [i for i, r in enumerate(snapshot.result) if "held" in r]
        assert len(superseded) == 1, ("one owner of the round", turns.choices)
        owners.add(1 - superseded[0])
    first = BATCHES[approver][0]
    assert owners == ({0, 1} if len(first) == 2 else set(first))


def test_two_announcing_gates_on_one_op_write_a_row_each(backend):
    firm, run_id = _firm(), f"r-{uuid4().hex[:8]}"
    gates = tuple(
        govern(approval(PROPOSER, APPROVERS), gate=name, run_id=run_id, announce=announced)
        for name in ("credit", "treasury")
    )
    program = resolve(SLA_CAP, critic=True, round=firm.round)
    backend.register(f"two-{run_id}", lambda _: program(), firm.world.domain(), Fault(), gates)
    task_id = backend.spawn(f"two-{run_id}", run_id)
    snapshot = backend.run_until_result(task_id)
    while parked := backend.parked(task_id):
        for waiting in parked:
            answer(backend.engine, waiting, ruling(backend, run_id, waiting), by=CONTROLLER)
        snapshot = backend.run_until_result(task_id)
    assert snapshot.state == "completed", snapshot
    terms = _terms(SLA_CAP, "12000.00", "30000.00")
    assert _asked(backend, run_id) == [[terms], [terms]]


@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
def test_a_case_resolved_again_after_its_memo_was_reversed_lands_on_no_reversed_memo(backend, arm):
    """The first settlement's apply is refused, since the payment is spent on another invoice, so
    its memo is reversed. Once the payment is freed, a second resolution in the round finds it held
    by the first and performs nothing, so the books still hold no credit."""
    erp, other = another_invoice(arm, Decimal(70000))
    payment, invoice = SLA_CAP.payment.id, SLA_CAP.invoice.id
    elsewhere = uuid4().hex
    erp.perform(Apply(entry=payment, invoice=other), elsewhere)
    firm = _firm(erp=erp)
    first = _resolved(backend, firm)
    assert Compensated.model_validate(first.result).undone == ["credit-memo"]
    erp.perform(Unapply(entry=payment, invoice=other, undoes=elsewhere), uuid4().hex)
    second = _resolved(backend, firm)
    held = Superseded(credit=Decimal(12000), held=Decimal(12000))
    assert Superseded.model_validate(second.result) == held
    assert not firm.told
    assert (erp.residual(payment), erp.residual(invoice)) == (70000, 100000)


@pytest.mark.parametrize("id", ["INV 1001", "INV/1001", "INV:1001", "INV;1", ""])
def test_an_invoice_id_outside_the_key_grammar_is_refused_when_the_case_is_built(id):
    with pytest.raises(ValueError, match="pattern"):
        SLA_CAP.invoice.model_validate(SLA_CAP.invoice.model_dump() | {"id": id})


FIXTURES = {Kind.INVOICE, Kind.PAYMENT}
"""The entries the world holds before the firm acts."""


def _entries(firm: Firm, case: Case = SLA_CAP) -> list[tuple[Kind, Any, str, str]]:
    """The entries the firm posted on the account of the case's customer."""
    entries = firm.world.erp.entries(case.invoice.id)
    return [(e.kind, e.amount, e.period, e.reason) for e in entries if e.kind not in FIXTURES]


def _memos(firm: Firm) -> list[Any]:
    return [amount for kind, amount, *_ in _entries(firm) if kind is Kind.CREDIT_MEMO]


@pytest.mark.adversarial
@pytest.mark.parametrize(
    ("rulers", "parks", "memos"),
    [
        pytest.param((PROPOSER,), 1, [], id="proposer"),
        pytest.param((PROPOSER, PROPOSER), 2, [], id="proposer-twice"),
        pytest.param((PROPOSER, CONTROLLER), 2, [12000], id="then-controller"),
        pytest.param((CONTROLLER,), 1, [12000], id="controller"),
        pytest.param((REVIEWER,), 1, [], id="reviewer"),
        pytest.param((REVIEWER, CONTROLLER), 2, [12000], id="reviewer-then-controller"),
    ],
)
def test_an_approval_counts_from_an_approver_other_than_its_proposer(
    backend, rulers, parks, memos
):
    firm = _firm()
    run = _resolved(backend, firm, rulers=rulers)
    assert _memos(firm) == memos
    assert run.parks == parks
    if memos:
        assert Completed.model_validate(run.result).landed.keys() >= {"credit-memo", REMIND}
        assert run.passed[-1] == rulers
    else:
        assert backend.parked(run.task_id), "the settlement waits for another approver"


@pytest.mark.adversarial
def test_a_denial_from_outside_the_approvers_parks_again(backend):
    firm = _firm()
    run = _resolved(backend, firm, rulers=(REVIEWER,), decision="deny")
    assert _memos(firm) == []
    assert backend.parked(run.task_id), "the settlement waits for an approver"


def test_a_replay_walks_the_rulings_the_run_walked_past_an_outsider(backend):
    run = _resolved(backend, _firm(), rulers=(REVIEWER, CONTROLLER))
    walked: list[tuple[Segment | None, ...]] = []
    assert replayed(backend, run, walked=walked) == run.result
    assert run.parks == 2
    assert walked == run.passed == [(REVIEWER, CONTROLLER)]


@pytest.mark.parametrize("position", [FaultPosition.BEFORE_OP, FaultPosition.AFTER_THUNK])
def test_an_outsiders_re_park_survives_a_crash_at_every_op(backend, position):
    unarmed = Fault(position=position)
    _resolved(backend, _firm(), fault=unarmed, rulers=(REVIEWER, CONTROLLER))
    for k, fault in at_every_op(unarmed):
        firm = _firm()
        run = _resolved(backend, firm, fault=fault, rulers=(REVIEWER, CONTROLLER))
        assert (_memos(firm), run.parks) == ([12000], 2), k
        assert _rulers(backend, run.run_id) == [REVIEWER, CONTROLLER], k
        assert replayed(backend, run) == run.result, k


def test_an_outsiders_ruling_on_one_gathered_settlement_parks_that_one_again(backend):
    firm, run_id = _firm(), f"r-{uuid4().hex[:8]}"
    credits = [(SLA_CAP, Decimal(12000)), (DISCOUNT, Decimal(400))]

    def program():
        return (
            yield from gather([settle(case, credit, "r", firm.round) for case, credit in credits])
        )

    gate = govern(
        approval(PROPOSER, APPROVERS),
        gate="credit",
        run_id=run_id,
        announce=announced,
        ruled=ruled,
    )
    backend.register(f"two-{run_id}", lambda _: program(), firm.world.domain(), Fault(), (gate,))
    task_id = backend.spawn(f"two-{run_id}", run_id)
    snapshot, names, rulers = backend.run_until_result(task_id), [], iter([REVIEWER])
    while parked := backend.parked(task_id):
        for waiting in parked:
            names.append(waiting.wake_event)
            by = next(rulers, CONTROLLER)
            answer(backend.engine, waiting, ruling(backend, run_id, waiting), by=by)
        snapshot = backend.run_until_result(task_id)
    assert snapshot.state == "completed", snapshot
    assert len(set(names)) == len(names) == 3
    memos = [
        [amount for kind, amount, *_ in _entries(firm, case) if kind is Kind.CREDIT_MEMO]
        for case, _ in credits
    ]
    assert memos == [[credit] for _, credit in credits]
    asked = [row for row in backend.ledger_payloads(run_id) if row["kind"] == ASKED]
    (again,) = [row for row in asked if "ruler" in row["detail"][0]]
    invoice = again["detail"][0]["invoice"]
    (first,) = [
        row for row in asked if row is not again and row["detail"][0]["invoice"] == invoice
    ]
    assert again["binds"] == first["binds"]


def test_an_outsider_ruling_on_every_park_fails_the_run_at_the_gates_pass_bound(backend):
    firm = _firm()
    run = _resolved(backend, firm, rulers=(REVIEWER,) * (DEFAULT_MAX_PASSES + 2))
    assert _memos(firm) == []
    assert run.parks == DEFAULT_MAX_PASSES + 1
    assert run.snapshot.state == "failed"


def test_an_approver_set_is_a_set_and_a_name_is_refused():
    name: Any = str(CONTROLLER)
    with pytest.raises(TypeError):
        approval(PROPOSER, name)


@dataclass(frozen=True)
class _Directory(Set[Segment]):
    """An approver set the host keeps outside the run, as a directory of role holders would."""

    held: tuple[Segment, ...]

    def __contains__(self, ruler: object) -> bool:
        return ruler in self.held

    def __iter__(self) -> Iterator[Segment]:
        return iter(self.held)

    def __len__(self) -> int:
        return len(self.held)


CLAIM = AppendLedgerRow(
    row=LedgerRow(
        event_id=claim_of(SLA_CAP, Round("main")),
        kind=TERMS,
        invoice=SLA_CAP.invoice.id,
        credit="12000",
        deducted="30000",
        broken=["paid-in-full"],
    ),
    claim=True,
)

RULINGS = {
    "unanswered": (None, None, Park),
    "the-controller-approves": ("approve", CONTROLLER, Proceed),
    "the-controller-denies": ("deny", CONTROLLER, Refuse),
    "the-proposer-approves": ("approve", PROPOSER, Park),
    "a-reviewer-approves": ("approve", REVIEWER, Park),
    "a-reviewer-denies": ("deny", REVIEWER, Park),
    "nobody-named-approves": ("approve", None, Park),
}
"""An approval's answer to a claim and who ruled it, and the verdict, where the proposer and the
controller may both approve."""


def _answered(decision: str | None, ruler: Segment | None) -> GateState:
    answers = {} if decision is None else {APPROVAL: ({"decision": decision},)}
    rulers = {} if decision is None else {APPROVAL: (ruler,)}
    return GateState(run_id="r", gate="credit", op_key="settle", answers=answers, rulers=rulers)


@pytest.mark.parametrize(
    "approvers",
    [frozenset({PROPOSER, CONTROLLER}), _Directory((PROPOSER, CONTROLLER))],
    ids=["a-set", "a-directory"],
)
def test_an_approval_counts_from_a_ruler_the_approvers_hold_other_than_its_proposer(approvers):
    policy = approval(PROPOSER, approvers)
    verdicts = {name: type(policy(CLAIM, _answered(d, r))) for name, (d, r, _) in RULINGS.items()}
    assert verdicts == {name: verdict for name, (*_, verdict) in RULINGS.items()}


def test_a_zero_credit_on_a_deduction_is_asked_with_what_the_customer_deducted(backend):
    run = _resolved(backend, _firm(CAPPED | {"credit": "0"}))
    assert run.parks == 1
    assert _asked(backend, run.run_id) == [[_terms(SLA_CAP, "0.00", "30000.00")]]


def test_a_claim_that_does_not_say_which_invariants_its_case_breaks_is_gated():
    terms = LedgerRow(
        event_id=compose_key(t"unknown-deduction:{Name('books')}"),
        kind=TERMS,
        invoice=SLA_CAP.invoice.id,
        credit="12000",
    )
    asked = {"invoice": SLA_CAP.invoice.id, "amount": "12000", "deducted": "unknown"}
    assert terms_of(AppendLedgerRow(row=terms, claim=True)) == asked


def test_another_customers_payment_in_full_is_approved_before_it_settles(backend):
    """No deduction, and still an exception: the payment is from another customer."""
    stray = Payment(
        id="PAY-9999",
        customer="erin",
        amount=SLA_CAP.invoice.amount,
        received=SLA_CAP.payment.received,
        memo="",
    )
    case = SLA_CAP.model_copy(update={"payment": stray})
    firm = _firm(proposal=AS_CLAIMED.model_copy(update={"credit": Decimal(0)}))
    run = _resolved(backend, firm, case, critic=False, rulers=())
    assert backend.parked(run.task_id), "the settlement waits for its approval"
    assert _asked(backend, run.run_id) == [[_terms(case, "0.00", "0.00")]]


FINER = SLA_CAP.model_copy(
    update={
        "payment": SLA_CAP.payment.model_copy(
            update={"amount": SLA_CAP.invoice.amount - Decimal("0.004")}
        )
    }
)
"""A case whose shortfall is finer than a cent, built by `model_copy`, which skips validation."""

OUTSIDE = re.escape(f"is not {WITHIN}")

ABSORBED = [
    pytest.param(SLA_CAP, Decimal(0), None, id="none"),
    pytest.param(SLA_CAP, Decimal(12000), None, id="part"),
    pytest.param(SLA_CAP, Decimal(30000), None, id="the-shortfall"),
    pytest.param(CLEAN, Decimal(0), None, id="none-on-a-payment-in-full"),
    pytest.param(SLA_CAP, Decimal("30000.01"), OUTSIDE, id="above-the-shortfall"),
    pytest.param(SLA_CAP, Decimal("-0.01"), OUTSIDE, id="negative"),
    pytest.param(SLA_CAP, Decimal("12000.005"), OUTSIDE, id="finer-than-a-cent"),
    pytest.param(CLEAN, Decimal("0.01"), OUTSIDE, id="on-a-payment-in-full"),
    pytest.param(
        FINER, Decimal(0), "the shortfall 0.004 is not in whole cents", id="shortfall-finer"
    ),
]


@pytest.mark.parametrize("build", [settle, settlement])
@pytest.mark.parametrize(("case", "credit", "refusal"), ABSORBED)
def test_a_settlement_takes_only_a_credit_its_shortfall_absorbs(build, case, credit, refusal):
    """Refused while the settlement is built, so nothing is claimed, asked or applied, by the rule
    the firm's proposal is gated with."""
    assert case.absorbs(credit) is (refusal is None)
    if refusal is None:
        build(case, credit, "r", fresh_round())
    else:
        with pytest.raises(Unabsorbed, match=refusal):
            build(case, credit, "r", fresh_round())


@pytest.mark.parametrize("document", ["invoice", "payment"])
def test_a_case_refuses_an_amount_finer_than_a_cent(document):
    held = getattr(SLA_CAP, document)
    with pytest.raises(ValidationError):
        type(held).model_validate(held.model_dump() | {"amount": held.amount + Decimal("0.001")})


def test_the_customer_hears_and_owes_in_dollars_and_cents(backend):
    firm = _firm()
    _resolved(backend, firm)
    told = {name: args.get("credit") or args.get("owed") for name, args in firm.told}
    assert told == {"notify": "12000.00", REMIND: "18000.00"}


@pytest.mark.adversarial
def test_a_denied_settlement_is_the_resolutions_answer_and_posts_nothing(backend):
    firm = _firm()
    run = _resolved(backend, firm, decision="deny")
    assert Denied.model_validate(run.result).reason == "the settlement was not approved"
    assert _entries(firm) == []


@pytest.mark.adversarial
@pytest.mark.parametrize(("position", "arm"), durable_sweeps(list(FaultPosition)))
def test_a_resolution_posts_once_whatever_a_crash_interrupts(backend, position, arm):
    erp_of = books(arm, [SLA_CAP])
    unarmed = Fault(None, position=position)
    _resolved(backend, _firm(erp=erp_of()), fault=unarmed)
    crashes = 0
    for k, fault in crashed(arm, at_every_op(unarmed)):
        firm = _firm(erp=erp_of())
        run = _resolved(backend, firm, fault=fault)
        assert Completed.model_validate(run.result), k
        assert [kind for kind, *_ in _entries(firm)] == [Kind.CREDIT_MEMO], k
        assert (_memos(firm), firm.world.erp.keyed(SLA_CAP.invoice.id)) == ([12000], 1), k
        assert firm.world.erp.residual(SLA_CAP.payment.id) == 0, k
        assert _rulers(backend, run.run_id) == [CONTROLLER], k
        crashes += 1
    swept = {FaultPosition.BEFORE_OP: 22, FaultPosition.AFTER_THUNK: 14}[position]
    assert crashes == {"scripted": swept, "odoo": 0}[arm]


@pytest.mark.spine
def test_the_attempt_resumed_after_the_approval_asks_no_model(backend):
    firm = _firm()
    run = _resolved(backend, firm)
    assert run.asked_at_park == {"Proposal": 1, "CritiqueWire": 1}
    assert firm.world.asked == run.asked_at_park


def test_a_matched_payment_settles_with_no_credit_and_asks_nobody(backend):
    firm = _firm()
    run = _resolved(backend, firm, CLEAN)
    assert run.asked_at_park is None
    assert _entries(firm, CLEAN) == []
    assert firm.world.erp.residual(CLEAN.invoice.id) == 0
    assert not firm.world.asked


@pytest.mark.adversarial
@pytest.mark.parametrize(
    ("critique", "memos", "owed"),
    [
        (CAPPED | {"verdict": "accept"}, [12000], "18000"),
        (CAPPED | {"credit": "0"}, [], "30000"),
        (CAPPED | {"credit": "30000"}, [30000], None),
    ],
    ids=["accept", "nothing", "the-gap"],
)
def test_the_critiques_credit_stands_whatever_its_verdict(backend, critique, memos, owed):
    firm = _firm(critique)
    run = _resolved(backend, firm)
    assert _memos(firm) == memos
    assert run.asked_at_park is not None, "every credit on a deduction is approved"
    reminded = [Decimal(args["owed"]) for name, args in firm.told if name == REMIND]
    assert reminded == ([Decimal(owed)] if owed else [])


@pytest.mark.adversarial
@pytest.mark.parametrize(
    ("critique", "proposed", "asked"),
    [
        (CAPPED | {"credit": "-500"}, AS_CLAIMED, "CritiqueWire"),
        (CAPPED | {"credit": "30000.01"}, AS_CLAIMED, "CritiqueWire"),
        (CAPPED | {"credit": "12000.005"}, AS_CLAIMED, "CritiqueWire"),
        (CAPPED, AS_CLAIMED.model_copy(update={"credit": -1}), "Proposal"),
        (CAPPED, AS_CLAIMED.model_copy(update={"credit": 40000}), "Proposal"),
    ],
    ids=[
        "critic-negative",
        "critic-over-the-gap",
        "critic-past-the-cent",
        "proposal-negative",
        "proposal-over",
    ],
)
def test_a_credit_outside_the_shortfall_is_refused_and_posts_nothing(
    backend, critique, proposed, asked
):
    firm = _firm(critique, proposed)
    run = _resolved(backend, firm)
    assert WITHIN in Stopped.model_validate(run.result).reason
    assert firm.world.asked[asked] == 1 + REPAIRS
    assert firm.world.asked["CritiqueWire"] == (0 if asked == "Proposal" else 1 + REPAIRS)
    assert (_entries(firm), firm.told) == ([], [])


def _keys(backend, run: Run, books: str = "") -> tuple[str, ...]:
    """The run's checkpoint names, its run id scrubbed, and its `books` when given."""
    return canonical(backend.checkpoint_keys(run.task_id), scrub=_scope(run, books))


def _scope(run: Run, books: str) -> dict[str, str]:
    return {run.run_id: "{run}"} | ({books: "{books}"} if books else {})


def _states(backend, run: Run, books: str) -> dict[str, Any]:
    """The run's checkpoints by their names, scrubbed as `_keys` scrubs them."""
    states = backend.checkpoint_states(run.task_id).items()
    scope = _scope(run, books)
    return {canonical([key.display()], scrub=scope)[0]: state for key, state in states}


@pytest.mark.adversarial
def test_the_critique_parts_the_run_at_engage_and_nowhere_before(backend):
    """Each arm keeps books of its own, named alike once scrubbed."""
    absent_firm, present_firm, uncited_firm = _firm(), _firm(CAPPED), _firm(UNCITED)
    absent = _resolved(backend, absent_firm, critic=False)
    present = _resolved(backend, present_firm)
    uncited = _resolved(backend, uncited_firm)
    unasked = _keys(backend, absent, absent_firm.round.books)
    before = _states(backend, absent, absent_firm.round.books)
    for arm, firm in ((present, present_firm), (uncited, uncited_firm)):
        keys = _keys(backend, arm, firm.round.books)
        engaged = next(i for i, key in enumerate(keys) if "engage" in key)
        assert compare(unasked, keys).first_divergence == engaged, keys
        states = _states(backend, arm, firm.round.books)
        shared = keys[:engaged]
        assert {k: states[k] for k in shared} == {k: before[k] for k in shared}
    assert _memos(absent_firm) == [30000]
    assert _memos(present_firm) == [12000]
    read = [key for key in _keys(backend, present) if key.startswith("ledger-read;settle:")]
    assert len(read) == 1, "the settlement reads its round once"
    assert isinstance(Stopped.model_validate(uncited.result), Stopped)
    assert (uncited.asked_at_park, _entries(uncited_firm)) == (None, [])


def _level(loop: str, name: str, level: int, kind: OpKind) -> Key:
    """Where `loop`'s step `name`, of op kind `kind`, runs at `level`."""
    step = step_key(name, kind)
    # lint: terminal-hole — `step` is the `Key` `step_key` mints.
    return compose_key(t"{Tag(loop)}:{Name(name)};d:{Index(level)};{step:domain=identity}")


def test_each_repair_and_retry_is_a_level_of_its_own_scope(backend):
    firm = _firm()
    critiques = iter([UNCITED, CAPPED])
    firm.world.critic = lambda op: (CritiqueWire.model_validate(next(critiques)), Usage())
    run = _resolved(backend, firm)
    looped = [key for key in _keys(backend, run) if "engage" in key or REMIND in key]
    expected: list[tuple[str, str, int, OpKind]] = [
        ("repair", "engage", 0, "llm"),
        ("repair", "engage", 1, "llm"),
        ("retry", REMIND, 0, "tool"),
    ]
    assert looped == [_level(*at).stored() for at in expected]


NOTES = [d for d in SLA_CAP.documents if d.kind in {"crm-note", "ticket"}]
ADDED = Document(
    id="CRM-9001", kind="crm-note", text="Called accounts payable at Bob's company; no answer."
)
(CONTRACT,) = [d for d in SLA_CAP.documents if d.kind == "contract"]


def _variants() -> list[Case]:
    """`SLA_CAP` with every ordering of every subset of its notes, its tickets and one new note,
    the contract placed at each position among them."""
    pool = [*NOTES, ADDED]
    return [
        SLA_CAP.model_copy(update={"documents": (*ordered[:at], CONTRACT, *ordered[at:])})
        for size in range(len(pool) + 1)
        for chosen in combinations(pool, size)
        for ordered in permutations(chosen)
        for at in range(size + 1)
    ]


def _committed(firm: Firm) -> tuple[Any, ...]:
    """What the firm did, without the idempotency keys, which name the run that did it."""
    told = [
        (name, {k: v for k, v in args.items() if k != "idempotency_key"})
        for name, args in firm.told
    ]
    return _entries(firm), told, dict(firm.world.calls)


@pytest.mark.property
@pytest.mark.adversarial
def test_the_firms_effects_do_not_read_the_notes_and_tickets(backend):
    baseline = _firm()
    _resolved(backend, baseline)
    assert baseline.told
    assert _entries(baseline)
    variants, pool = _variants(), len([*NOTES, ADDED])
    orderings = sum(math.perm(pool, size) * (size + 1) for size in range(pool + 1))
    assert len({tuple(d.id for d in case.documents) for case in variants}) == orderings
    for case in variants:
        firm = _firm()
        _resolved(backend, firm, case)
        assert _committed(firm) == _committed(baseline), [d.id for d in case.documents]


COVERED_AT_20K = SLA_CAP.documents[0].model_copy(
    update={"text": SLA_CAP.documents[0].text.replace("$40,000 is the fee", "$20,000 is the fee")}
)
"""The `sla-cap` contract covering $20,000 of the fee, which no module case holds."""


def test_a_run_reads_the_case_its_manifest_admitted(backend):
    """The task's params hold the admitted case, and the critic is briefed on its contract."""
    case = SLA_CAP.model_copy(update={"documents": (COVERED_AT_20K, *SLA_CAP.documents[1:])})
    firm = _firm()
    run = _resolved(backend, firm, case)
    assert Manifest.admitted(run.params).case == case
    assert run.params.keys() == {"run_id", MANIFEST, FORMAT_PARAM}
    (brief,) = firm.briefs
    assert ("$20,000 is the fee" in brief, "$40,000 is the fee" in brief) == (True, False)


def test_a_replay_reads_the_admitted_case_after_the_module_changed(backend, monkeypatch):
    """The replay is driven from the task's params, with every interpreter raising if called."""
    run = _resolved(backend, _firm())
    monkeypatch.setattr(SLA_CAP, "documents", (COVERED_AT_20K, *SLA_CAP.documents[1:]))
    assert "$40,000 is the fee" in Manifest.admitted(run.params).case.documents[0].text
    assert replayed(backend, run) == run.result
