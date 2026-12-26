"""The `ar.settle` library's rounds, on either engine: a round is settled by the first claim on it,
and a second settlement of a round it does not hold performs nothing; a settlement takes only a
credit its shortfall absorbs. These run `ar.settle` directly, with no gate: the round is the
library's, and who approves a settlement is the caller's."""

import re
from collections.abc import Generator, Mapping
from dataclasses import dataclass, field
from decimal import Decimal
from functools import partial
from typing import Any
from uuid import uuid4

import pytest
from _conformance import Fault, FaultPosition
from _odoo import ERPS, another_invoice, books, fresh_round
from _schedules import Turnstile, branch_of
from _sweeps import first_of_each
from _turns import Turns, gather_branches, schedules
from pydantic import ValidationError

from effective.api import gather
from effective.combinators import depth_frame
from effective.handlers.base import step_key
from effective.keys import Index, Name, compose_key
from effective.keys.grammar import parse
from effective.layers import current_placement, op_layer
from effective.ops import AppendLedgerRow, ReadLedgerRow, WorkflowOp
from examples.agentfirm.ar import (
    REMIND,
    TERMS,
    Round,
    Superseded,
    Unabsorbed,
    settle,
    settlement,
)
from examples.agentfirm.cases import CLEAN, SLA_CAP, Case
from examples.agentfirm.engage import WITHIN
from examples.agentfirm.erp.port import Apply, Erp, Kind, Unapply
from examples.agentfirm.saga import Compensated, Completed
from examples.agentfirm.world import World, scripted

OK = {"ok": True}


@dataclass
class Firm:
    """A scripted world, and the arguments each of its tools was called with."""

    world: World
    told: list[tuple[str, Mapping[str, Any]]] = field(default_factory=list)
    round: Round = field(default_factory=fresh_round)
    """The round of the firm's books its settlements settle in."""


def _firm(erp: Erp | None = None) -> Firm:
    """The firm's books on the scripted Odoo, or on `erp`, telling the customer through tools that
    record what they were sent."""

    def tool(name: str):
        def told(args: Mapping[str, Any]) -> dict[str, Any]:
            firm.told.append((name, args))
            return OK

        return told

    firm = Firm(
        World(erp=erp or scripted(), tools={"notify": tool("notify"), REMIND: tool(REMIND)})
    )
    return firm


FIXTURES = {Kind.INVOICE, Kind.PAYMENT}
"""The entries the world holds before the firm acts."""


def _entries(firm: Firm, case: Case = SLA_CAP) -> list[tuple[Kind, Any, str, str]]:
    """The entries the firm posted on the account of the case's customer."""
    entries = firm.world.erp.entries(case.invoice.id)
    return [(e.kind, e.amount, e.period, e.reason) for e in entries if e.kind not in FIXTURES]


def _memos(firm: Firm) -> list[Any]:
    return [amount for kind, amount, *_ in _entries(firm) if kind is Kind.CREDIT_MEMO]


def _settled_once(firm: Firm) -> None:
    """The books and the customer show one settlement of `SLA_CAP` at its contractual
    entitlement."""
    erp, invoice, payment = firm.world.erp, SLA_CAP.invoice.id, SLA_CAP.payment.id
    assert (_memos(firm), erp.keyed(invoice)) == ([Decimal(12000)], 1)
    assert (erp.residual(payment), erp.residual(invoice)) == (0, 18000)
    assert sorted(name for name, _ in firm.told) == sorted(["notify", REMIND])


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


def _claims(unarmed: Fault) -> tuple[str, ...]:
    """The branches that tried to claim the round, in the order they did: one, when the other
    read the claim first, or both."""
    reached = [(name, [term.tag for term in parse(name).terms]) for name in unarmed.reached]
    return tuple(
        branch_of(name)[-1] for name, tags in reached if tags[-2:] == ["ledger", "settle"]
    )


@pytest.mark.adversarial
@pytest.mark.parametrize("position", list(FaultPosition))
@pytest.mark.parametrize("notice", ERP_CALLS)
def test_two_settlements_of_one_round_gathered_hold_in_every_schedule_a_crash_interrupts(
    backend, notice, position
):
    """Every schedule within one switch, each crashed once at every op it reaches, the choices
    going on in the claim that resumes it: one owner, one memo, and a rejection unwound."""
    ran: list[tuple[Turns, Fault]] = []
    for explored in schedules(gather_branches(2), switches=1):
        unarmed = Fault(None, position=position)
        _two_settled(backend, explored, notice, unarmed)
        ran.append((explored, unarmed))
    a, b = gather_branches(2)
    assert {_claims(unarmed) for _, unarmed in ran} == {(a,), (b,), (a, b), (b, a)}
    for explored, unarmed in first_of_each(backend, ran, lambda one: _claims(one[1])):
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


def settling(
    backend, firm: Firm, credit: Decimal, case: Case = SLA_CAP, layers: tuple[Any, ...] = ()
) -> tuple[Any, Any]:
    """`case` settled at `credit` in `firm`'s round, by `ar.settle` alone under `layers`: what it
    ended with, and its task."""
    run_id = f"s-{uuid4().hex[:8]}"
    program = settle(case, credit, "5.1 and 5.2", firm.round)
    backend.register(run_id, lambda _: program(), firm.world.domain(), Fault(), layers)
    task = backend.spawn(run_id, run_id)
    snapshot = backend.run_until_result(task)
    assert snapshot.state == "completed", snapshot
    return snapshot.result, task


def settled(backend, firm: Firm, credit: Decimal, case: Case = SLA_CAP) -> Any:
    """`case` settled at `credit` in `firm`'s round, by `ar.settle` alone; what it ended with."""
    return settling(backend, firm, credit, case)[0]


def claiming(claims: list[str]) -> Any:
    """An op layer keeping the id of each ledger row the run tries to claim."""

    @op_layer
    def watched(op: WorkflowOp) -> Generator[WorkflowOp, Any, Any]:
        match op:
            case AppendLedgerRow(row=row, claim=True):
                claims.append(row.event_id.stored())
            case _:
                pass
        return (yield op)

    return watched


@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
@pytest.mark.parametrize(
    "credit", [Decimal(12000), Decimal(30000), Decimal(0)], ids=["12000", "30000", "0"]
)
def test_a_second_settlement_of_a_held_round_is_superseded_and_does_nothing(backend, arm, credit):
    """At the first's credit or another, whether or not it would post a memo: a held round
    returns `Superseded` before attempting a claim or sending ERP and customer effects."""
    firm = _firm(erp=books(arm, [SLA_CAP])())
    assert "notify" in Completed.model_validate(settled(backend, firm, Decimal(12000))).landed
    calls, claims = dict(firm.world.calls), []
    result, _ = settling(backend, firm, credit, layers=(claiming(claims),))
    held = Superseded.model_validate(result)
    assert claims == []
    assert held == Superseded(credit=credit, held=Decimal(12000))
    assert {kind: firm.world.calls[kind] for kind in ("erp", "notify", REMIND)} == {
        kind: calls.get(kind, 0) for kind in ("erp", "notify", REMIND)
    }
    _settled_once(firm)


@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
def test_a_settlement_again_after_its_memo_was_reversed_lands_on_no_reversed_memo(backend, arm):
    """The first settlement's apply is refused, since the payment is spent on another invoice, so
    its memo is reversed. Once the payment is freed, a second settlement of the round finds it
    held by the first and performs nothing, so the books still hold no credit."""
    erp, other = another_invoice(arm, Decimal(70000))
    payment, invoice = SLA_CAP.payment.id, SLA_CAP.invoice.id
    elsewhere = uuid4().hex
    erp.perform(Apply(entry=payment, invoice=other), elsewhere)
    firm = _firm(erp=erp)
    first = settled(backend, firm, Decimal(12000))
    assert Compensated.model_validate(first).undone == ["credit-memo"]
    erp.perform(Unapply(entry=payment, invoice=other, undoes=elsewhere), uuid4().hex)
    held = Superseded.model_validate(settled(backend, firm, Decimal(12000)))
    assert held == Superseded(credit=Decimal(12000), held=Decimal(12000))
    assert not firm.told
    assert (erp.residual(payment), erp.residual(invoice)) == (70000, 100000)


@pytest.mark.parametrize("id", ["INV 1001", "INV/1001", "INV:1001", "INV;1", ""])
def test_an_invoice_id_outside_the_key_grammar_is_refused_when_the_case_is_built(id):
    with pytest.raises(ValueError, match="pattern"):
        SLA_CAP.invoice.model_validate(SLA_CAP.invoice.model_dump() | {"id": id})


@pytest.mark.parametrize("document", ["invoice", "payment"])
def test_a_case_refuses_an_amount_finer_than_a_cent(document):
    held = getattr(SLA_CAP, document)
    with pytest.raises(ValidationError):
        type(held).model_validate(held.model_dump() | {"amount": held.amount + Decimal("0.001")})


def test_the_customer_hears_and_owes_in_dollars_and_cents(backend):
    firm = _firm()
    settled(backend, firm, Decimal(12000))
    told = {name: args.get("credit") or args.get("owed") for name, args in firm.told}
    assert told == {"notify": "12000.00", REMIND: "18000.00"}


def test_the_reminders_retry_is_a_level_of_its_own_scope(backend):
    """The reminder's attempts run at the levels of the saga's own `retry:{leg}` scope: the key's
    segments are that scope's, the fixpoint's first level's and the step's."""
    firm = _firm()
    _, task = settling(backend, firm, Decimal(12000))
    parts = [compose_key(t"retry:{Name(REMIND)}"), depth_frame(0), step_key(REMIND, "tool")]
    (reminded,) = [key for key in backend.checkpoint_keys(task) if REMIND in key]
    assert reminded.split(";") == [segment for key in parts for segment in key.stored().split(";")]
