"""The factors of a resolution, projected from its admission, its ledger rows, and its tape, and
its two scores, each computed apart from the firm, on both engines.

| property                    | what holds                                                      |
|-----------------------------|-----------------------------------------------------------------|
| model calls counted         | uncrashed, model calls and, under v1, spend are the world's     |
| a crash loses only a record | a crash after a step's effect undercounts by the calls it lost  |
| approvers from the ledger   | the factors name each approver, from the ledger alone           |
| two scores                  | without the critic the decision is wrong and the books are not  |
| the entitlement turned off  | the books credit what was decided, at most the deduction        |
"""

from collections.abc import Callable
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from _cash import (
    CONTROLLER,
    REVIEWER,
    Run,
    admission,
    admitted,
    briefed,
    driven,
    fresh,
    settlement,
    world,
)
from _conformance import Fault, FaultPosition
from _sweeps import crash_points

from effective.api import Effect
from examples.agentfirm.cases import CLEAN, SLA_CAP, Case
from examples.agentfirm.erp.port import Issue, PostMemo, Refused
from examples.agentfirm.factors import factors
from examples.agentfirm.knowledge import NO_RULES, Pinned
from examples.agentfirm.manifest import Manifest
from examples.agentfirm.qtc.collect import WRITTEN_OFF
from examples.agentfirm.score import decided, scored
from examples.agentfirm.settle import (
    Decided,
    Exhausted,
    Settled,
    SlaFiling,
    Undecided,
    request_of,
    settle_cash,
)
from examples.agentfirm.sla.authority import POSITIVE

FOUNDING = Pinned(height=0, digest=NO_RULES.digest)


@pytest.fixture
def engine(backend):
    """`backend`, with an obligation's supervisor registered as a task that does nothing."""
    backend.register_body("collect", lambda params, ctx: None)
    return backend


def admitting(
    case: Case, *, critic: bool = True, enforced: bool = True
) -> Callable[[str], Manifest]:
    """`case` admitted at the founding knowledge, in books of its own, with the critic or without,
    and the contract's entitlement enforced or not."""
    books = f"books-{uuid4().hex[:8]}"

    def admit(run: str) -> Manifest:
        manifest = admission(case, books, FOUNDING, run, critic=critic)
        settling = manifest.settlement.model_copy(update={"enforce_entitlement": enforced})
        return manifest.model_copy(update={"settlement": settling})

    return admit


def _called(firm) -> int:
    """The model calls the world answered, the firm's and its critic's."""
    return firm.world.calls["llm"] + firm.world.calls["critic"]


def _factors(engine, run: Run):
    rows = engine.ledger_payloads(run.run_id)
    return factors(run.params, rows, engine.checkpoint_states(run.task_id))


def test_an_uncrashed_runs_model_calls_are_the_worlds(engine):
    bob = fresh(SLA_CAP)
    firm = briefed(engine, [bob])
    recorded = _factors(engine, admitted(engine, firm.world, admitting(bob)))
    assert (recorded.model_calls, _called(firm)) == (2, 2)
    assert (recorded.requests, recorded.approvers, recorded.spend) == (
        1,
        (CONTROLLER,),
        Decimal("0.01"),
    )


@pytest.mark.adversarial
def test_a_crash_after_a_steps_effect_loses_only_a_model_calls_record(engine):
    unarmed = Fault(position=FaultPosition.AFTER_THUNK)
    bob = fresh(SLA_CAP)
    admitted(engine, briefed(engine, [bob]).world, admitting(bob), fault=unarmed)
    losses = []
    for k, fault in crash_points(engine, unarmed):
        bob = fresh(SLA_CAP)
        firm = briefed(engine, [bob])
        run = admitted(engine, firm.world, admitting(bob), fault=fault)
        assert Settled.model_validate(run.result).balances.open == 1_800_000, k
        losses.append(_called(firm) - _factors(engine, run).model_calls)
    assert sorted(set(losses)) == [0, 1]
    assert sum(losses) == 2


def test_the_factors_name_each_approver_from_the_ledger_alone(engine):
    bob = fresh(SLA_CAP)
    firm = briefed(engine, [bob]).world
    run = admitted(engine, firm, admitting(bob), approvers=(REVIEWER, CONTROLLER))
    rows = engine.ledger_payloads(run.run_id)
    assert factors(run.params, rows, {}).approvers == (REVIEWER, CONTROLLER)


def test_a_hypothetical_runs_factors_read_its_own_rows(engine):
    bob = fresh(SLA_CAP)
    run = admitted(engine, briefed(engine, [bob]).world, admitting(bob), hypothetical=True)
    tape = engine.checkpoint_states(run.task_id)
    assert engine.ledger_payloads(run.run_id) == []
    recorded = factors(run.params, engine.hypothetical_payloads(run.run_id), tape)
    assert (recorded.requests, recorded.approvers) == (1, (CONTROLLER,))


@pytest.mark.parametrize(
    ("critic", "enforced", "decision", "books"),
    [(True, True, 12_000, 12_000), (False, True, 30_000, 12_000), (False, False, 30_000, 30_000)],
    ids=["with the critic", "without it", "without it or the entitlement"],
)
def test_the_decision_and_the_books_are_scored_apart(engine, critic, enforced, decision, books):
    """Without the critic the models decide $30,000, and the contract still credits $12,000. With
    its entitlement not enforced as well, the books show the overcredit, which an approver let
    through."""
    bob = fresh(SLA_CAP)
    firm = briefed(engine, [bob]).world
    run = admitted(engine, firm, admitting(bob, critic=critic, enforced=enforced))
    chosen = decided(bob, engine.ledger_payloads(run.run_id))
    assert chosen is not None
    posted = scored(bob, firm.erp)
    assert (chosen.credit, posted.credit) == (decision, books)
    assert chosen.gold == posted.gold == 12_000
    assert (chosen.correct, posted.correct) == (decision == 12_000, books == 12_000)
    assert run.parks == 1


def paid_in_full(case: Case) -> Case:
    """`case` paid all its invoice billed, so no model is asked about it."""
    paid = case.payment.model_copy(update={"amount": case.invoice.amount})
    return case.model_copy(update={"payment": paid})


@pytest.mark.parametrize(
    "case", [CLEAN, paid_in_full(SLA_CAP)], ids=["no contract", "nothing deducted"]
)
def test_a_case_no_model_was_asked_about_has_no_decision_to_score(engine, case):
    held = fresh(case)
    run = admitted(engine, briefed(engine, [held]).world, admitting(held))
    assert decided(held, engine.ledger_payloads(run.run_id)) is None


def test_the_books_are_scored_by_one_invoice_s_credits_without_its_write_off(engine):
    """Bob's account also holds another invoice's credit, and the write-off of what Bob owes."""
    bob = fresh(SLA_CAP)
    erp = world(engine, [bob]).erp
    ref = erp.perform(
        Issue(
            document=f"{bob.invoice.id}-B",
            customer=bob.invoice.customer,
            amount=Decimal(50_000),
            date="2026-09-01",
            due="2026-10-01",
            reason="services",
        ),
        "second-invoice",
    )
    assert not isinstance(ref, Refused)
    posted = [
        (bob.invoice.id, 12_000, "service credit"),
        (f"{bob.invoice.id}-B", 700, "service credit"),
        (bob.invoice.id, 18_000, WRITTEN_OFF),
    ]
    for n, (invoice, credited, reason) in enumerate(posted):
        memo = PostMemo(
            invoice=invoice, amount=Decimal(credited), date="2026-09-28", reason=reason
        )
        assert not isinstance(erp.perform(memo, f"memo-{n}"), Refused)
    assert scored(bob, erp).credit == 12_000


@pytest.mark.adversarial
def test_the_entitlement_turned_off_leaves_the_other_controls_in_force(engine):
    """A decision of $40,000 credits the $30,000 deducted and no more, on an approval, and another
    filing for the period is granted nothing more."""
    bob = fresh(SLA_CAP)
    books = world(engine, [bob])
    filing = request_of(bob, "bob")
    assert isinstance(filing, SlaFiling)

    def decide() -> Effect[Decided]:
        return Decided(credit=4_000_000, cites=("MSA-BOB",))
        yield

    def filed(request: SlaFiling) -> Run:
        uncapped = {"enforce_entitlement": False}
        return driven(
            engine,
            books,
            lambda run: settle_cash(request, settlement(run).model_copy(update=uncapped), decide),
        )

    first = filed(filing)
    credit = Settled.model_validate(first.result).credit
    assert credit is not None
    assert (credit.amount, first.parks) == (3_000_000, 1)
    email = {"claim": filing.claim.model_copy(update={"channel": "email"}), "remittance": None}
    again = filed(filing.model_copy(update=email))
    assert Exhausted.model_validate(again.result).granted == 3_000_000
    assert scored(bob, books.erp).credit == 30_000


@pytest.mark.adversarial
@pytest.mark.parametrize("decision", ["deny", "approve"])
def test_the_entitlement_turned_off_for_one_filing_is_on_for_the_next(engine, decision):
    """A filing decided at $30,000 with the contract's cap off leaves the contract's $12,000 on
    record: after a rejection the next filing is granted that, and after an approval nothing."""
    bob = fresh(SLA_CAP)
    books = world(engine, [bob])
    filing = request_of(bob, "bob")
    assert isinstance(filing, SlaFiling)

    def filed(request: SlaFiling, cents: int, capped: bool, decision: str = "approve") -> Any:
        def decide() -> Effect[Decided]:
            return Decided(credit=cents, cites=("MSA-BOB",))
            yield

        def program(run: str) -> Effect[Any]:
            held = settlement(run).model_copy(update={"enforce_entitlement": capped})
            return settle_cash(request, held, decide)

        return driven(engine, books, program, decision).result["result"]

    first = filed(filing, 3_000_000, False, decision)
    email = {"claim": filing.claim.model_copy(update={"channel": "email"}), "remittance": None}
    again = filed(filing.model_copy(update=email), 1_200_000, True)
    granted = {"deny": ("denied", "settled", 12_000), "approve": ("settled", "exhausted", 30_000)}
    assert (first, again, scored(bob, books.erp).credit) == granted[decision]


@pytest.mark.adversarial
def test_the_cap_is_each_runs_own_whatever_run_opened_the_settlement(engine):
    """A run with the cap off opens the settlement and stops with no decision; the run that takes
    it up with the cap on credits the contract's $12,000."""
    bob = fresh(SLA_CAP)
    books = world(engine, [bob])

    def filed(answer: Decided | Undecided, capped: bool) -> Any:
        def decide() -> Effect[Decided | Undecided]:
            return answer
            yield

        def program(run: str) -> Effect[Any]:
            held = settlement(run).model_copy(update={"enforce_entitlement": capped})
            return settle_cash(request_of(bob, "bob"), held, decide)

        return driven(engine, books, program).result["result"]

    stopped = filed(Undecided(reason="no usable answer"), False)
    settled = filed(Decided(credit=3_000_000, cites=("MSA-BOB",)), True)
    assert (stopped, settled, scored(bob, books.erp).credit) == ("stopped", "settled", 12_000)


@pytest.mark.adversarial
def test_the_entitlement_turned_off_credits_a_decision_of_nothing_with_nothing(engine):
    """The positive-amount policy refuses it, and nobody is asked."""
    bob = fresh(SLA_CAP)
    books = world(engine, [bob])

    def decide() -> Effect[Decided]:
        return Decided(credit=0, cites=("MSA-BOB",))
        yield

    def program(run: str) -> Effect[Any]:
        held = settlement(run).model_copy(update={"enforce_entitlement": False})
        return settle_cash(request_of(bob, "bob"), held, decide)

    run = driven(engine, books, program)
    assert (run.result["result"], run.result["policy"], run.parks) == ("denied", POSITIVE, 0)
    assert scored(bob, books.erp).credit == 0
