"""`resolve`: take one payment from its invoice to a settlement, with a critic and an approver.

`settle_cash` applies the cash and records what is still owed, then asks for the `decision` here:

| stage   | what runs                                                                          |
|---------|------------------------------------------------------------------------------------|
| observe | `reconcile` holds the case to `INVARIANTS`                                         |
| explain | the firm's model proposes a resolution of an exception                             |
| engage  | an outside critic reviews the proposal, when the firm has one                      |
| decide  | the critique's credit stands over the proposal's; a refused answer decides nothing |

The credit that posts is what the contract computes, approved under the credit's policy, and the
decision is the evidence its approver reads. A case with no credit to decide asks no model. Every
model call is a step, so a resolution resumed after its approval replays them all and asks none
again.
"""

from collections.abc import Callable
from string.templatelib import Template
from typing import assert_never

from effective import story
from effective.api import Effect
from effective.channels import Field, Repair

from .ar import INVARIANTS
from .cases import Case
from .engage import Critique, Proposal, asked, engage, evidence, owed
from .knowledge import NO_RULES, Knowledge
from .reconcile import reconcile
from .settle import Decide, Decided, Result, Settlement, Undecided, request_of, settle_cash
from .sla.contract import cents_of
from .words import credit_memo, listed


def proposal_brief(case: Case, broken: tuple[str, ...], knowledge: Knowledge) -> Template:
    invoice, payment = case.invoice.model_dump_json(), case.payment.model_dump_json()
    documents = evidence(case, knowledge)
    credit, rationale, cites = owed(case), Field(str), Field(tuple[str, ...])
    return t"""This payment does not match its invoice; it breaks {", ".join(broken):data}.
Invoice: {invoice:data}
Payment: {payment:data}
Evidence:
{documents}Propose the credit memo in dollars that resolves the difference {credit}, why
{rationale}, and the ids of the documents you rely on {cites}"""


def _proposed(answer: Proposal | Repair, case: Case, broken: tuple[str, ...]) -> story.Outcome:
    match answer:
        case Proposal(credit=credit, cites=cites):
            said = t"Proposed {credit_memo(credit)}, citing {listed(cites)}"
            return story.Outcome(said, standing="claimed")
        case Repair(reason=reason):
            return story.Outcome(t"No usable proposal: {reason}", standing="refused")
        case unreachable:
            assert_never(unreachable)


def explainer(
    knowledge: Knowledge,
) -> Callable[[Case, tuple[str, ...]], Effect[Proposal | Repair]]:
    """The firm's model, asked to explain an exception with the firm's rules in hand."""

    @story.step(
        "Propose how to resolve the difference",
        reason="The payment does not match its invoice, and the documents may say why",
        outcome=_proposed,
    )
    def explain(case: Case, broken: tuple[str, ...]) -> Effect[Proposal | Repair]:
        return asked("explain", proposal_brief(case, broken, knowledge), Proposal, Proposal)

    return explain


def decided(
    case: Case, proposal: Proposal | Repair, critique: Critique | Repair | None
) -> Decided | Undecided:
    """The credit the models decide, in cents: the critique's whatever its verdict, since the
    critique is the evidence's reading, and the proposal's when there is no critique."""
    match proposal, critique:
        case (Repair(reason=reason), _) | (_, Repair(reason=reason)):
            return Undecided(reason=reason)
        case _, Critique(credit=credit, cites=cites, reason=reason):
            return Decided(credit=cents_of(case.name, credit), cites=tuple(cites), reviewed=reason)
        case Proposal(credit=credit, cites=cites), _:
            return Decided(credit=cents_of(case.name, credit), cites=tuple(cites))
        case unreachable:
            assert_never(unreachable)


def decision(case: Case, *, critic: bool, knowledge: Knowledge = NO_RULES) -> Decide:
    """The models' decision on `case`, as `settle_cash` asks it once the cash is applied and the
    obligation recorded: the firm's model explains the exception, the critic reviews the
    proposal when the firm has one, and the credit that stands is decided, in cents. A case paid
    in full or more asks no model and decides nothing, so a filing of nothing reaches the policy
    that refuses it."""

    def decide() -> Effect[Decided | Undecided | None]:
        if case.gap <= 0:
            return None
        reconciled = yield from reconcile([case], INVARIANTS, explainer(knowledge))
        (exception,) = reconciled.exceptions
        proposal, critique = exception.explanation, None
        if critic and isinstance(proposal, Proposal):
            critique = yield from engage(case, proposal, knowledge)
        return decided(case, proposal, critique)

    return decide


def resolve(
    case: Case, *, critic: bool, settlement: Settlement, knowledge: Knowledge = NO_RULES
) -> Callable[[], Effect[Result]]:
    """The program that settles `case` through `settle_cash` under `settlement`'s settings, with
    the models' `decision` as the evidence an approver reads beside the credit the contract
    computes; the claimant of a filing is the settlement's executor."""
    request = request_of(case, settlement.executor)
    decide = decision(case, critic=critic, knowledge=knowledge)

    def program() -> Effect[Result]:
        return (yield from settle_cash(request, settlement, decide))

    return program
