"""`resolve`: take one payment from its invoice to a settled ERP, with a critic and an approver.

| stage     | what runs                                                                |
|-----------|--------------------------------------------------------------------------|
| observe   | `reconcile` holds the case to `INVARIANTS`                               |
| explain   | the firm's model proposes a resolution of an exception                   |
| engage    | an outside critic reviews the proposal, when the firm has one            |
| decide    | the critique's credit stands over the proposal's; a refused answer stops |
| authorize | the gate's mandate parks the credit for a ruler other than its proposer   |
| act       | `settle` posts the credit and the payment by saga                        |

A matched case settles with no credit and asks nobody. A refused approval is the resolution's
answer, `Denied`. Every model call is a step, so a resolution resumed after its approval replays
them all and asks none again.

`resolve_cash` acts through `settle_cash` instead: the cash is applied and the obligation recorded
first, the explain and engage stages run as the settlement's `decision`, and the credit is what
the contract computes, approved under the credit's mandate. A case with no credit to decide asks
no model.
"""

from collections.abc import Callable
from decimal import Decimal
from enum import StrEnum
from string.templatelib import Template
from typing import assert_never

from pydantic import BaseModel

from effective.api import Effect
from effective.channels import Field, Repair
from effective.govern import (
    BudgetRefused,
    Refusal,
    Refused,
    Unbound,
)
from effective.keys import Key
from effective.ops import AppendLedgerRow

from .ar import INVARIANTS, Round, Settlement, claim_of, settle
from .cases import Case
from .engage import Critique, Proposal, asked, engage, evidence, owed
from .knowledge import NO_RULES, Knowledge, load_knowledge
from .manifest import Manifest
from .reconcile import reconcile
from .settle import Decide, Decided, Result, Undecided, request_of, settle_cash
from .settle import Settlement as Process

APPROVAL = "approve-credit"
"""The policy an approver answers, and the name its answer comes back under."""


class Stage(StrEnum):
    PROPOSAL = "proposal"
    CRITIQUE = "critique"


class Stopped(BaseModel):
    """A resolution that posted nothing, because the answer at `stage` was refused."""

    stage: Stage
    reason: str


class Denied(BaseModel):
    """A resolution whose credit `ruler` refused: it posted nothing and holds no round."""

    reason: str
    ruler: str


type Resolved = Settlement | Stopped | Denied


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


def explainer(
    knowledge: Knowledge,
) -> Callable[[Case, tuple[str, ...]], Effect[Proposal | Repair]]:
    """The firm's model, asked to explain an exception with the firm's rules in hand."""

    def explain(case: Case, broken: tuple[str, ...]) -> Effect[Proposal | Repair]:
        return asked("explain", proposal_brief(case, broken, knowledge), Proposal, Proposal)

    return explain


def decided(proposal: Proposal | Repair, critique: Critique | Repair | None) -> Proposal | Stopped:
    """The resolution the firm acts on: the critique's credit whatever its verdict, since the
    critique is the evidence's reading, and the proposal's when there is no critique."""
    match proposal, critique:
        case Repair(reason=reason), _:
            return Stopped(stage=Stage.PROPOSAL, reason=reason)
        case _, Repair(reason=reason):
            return Stopped(stage=Stage.CRITIQUE, reason=reason)
        case Proposal(), Critique(credit=credit, cites=cites, reason=reason):
            return Proposal(credit=credit, rationale=reason, cites=tuple(cites))
        case Proposal(), None:
            return proposal
        case unreachable:
            assert_never(unreachable)


def considered(
    case: Case, proposal: Proposal | Repair, critic: bool, knowledge: Knowledge
) -> Effect[Proposal | Stopped]:
    """The proposal after the critic's review, when the firm has a critic, or the channel's
    refusal that stops the resolution."""
    match proposal:
        case Proposal() if critic:
            critique = yield from engage(case, proposal, knowledge)
        case _:
            critique = None
    return decided(proposal, critique)


def decision(case: Case, *, critic: bool, knowledge: Knowledge = NO_RULES) -> Decide:
    """The models' decision on `case`, as `settle_cash` asks it once the cash is applied and the
    obligation recorded: the firm's model explains the exception, the critic reviews the
    proposal when the firm has one, and the credit that stands is decided, in cents. A matched
    case, and one paid in full or more, asks no model and decides no credit, so a filing of
    nothing reaches the policy that refuses it."""

    def decide() -> Effect[Decided | Undecided]:
        if case.gap <= 0:
            return Decided(credit=0, cites=())
        reconciled = yield from reconcile([case], INVARIANTS, explainer(knowledge))
        if not reconciled.exceptions:
            return Decided(credit=0, cites=())
        (exception,) = reconciled.exceptions
        match (yield from considered(case, exception.explanation, critic, knowledge)):
            case Stopped(reason=reason):
                return Undecided(reason=reason)
            case Proposal(credit=credit, cites=cites):
                return Decided(credit=int(credit * 100), cites=cites)
            case unreachable:
                assert_never(unreachable)

    return decide


def resolve_cash(
    case: Case, *, critic: bool, settlement: Process, knowledge: Knowledge = NO_RULES
) -> Callable[[], Effect[Result]]:
    """The program that settles `case` through `settle_cash` under `settlement`'s settings, with
    the models' `decision` as the evidence an approver reads beside the credit the contract
    computes; the claimant of a filing is the settlement's executor."""
    request = request_of(case, settlement.executor)
    decide = decision(case, critic=critic, knowledge=knowledge)

    def program() -> Effect[Result]:
        return (yield from settle_cash(request, settlement, decide))

    return program


def resolve(
    case: Case, *, critic: bool, round: Round, knowledge: Knowledge = NO_RULES
) -> Callable[[], Effect[Resolved]]:
    """The program that resolves `case` in `round` with the firm's `knowledge`, engaging the
    firm's critic when it has one."""

    def program() -> Effect[Resolved]:
        reconciled = yield from reconcile([case], INVARIANTS, explainer(knowledge))
        if not reconciled.exceptions:
            return (yield from settle(case, Decimal(0), "matched", round)())
        (exception,) = reconciled.exceptions
        match (yield from considered(case, exception.explanation, critic, knowledge)):
            case Stopped() as stopped:
                return stopped
            case Proposal(credit=credit, rationale=rationale):
                settled = settle(case, credit, rationale, round)
                return (yield from approved(settled, claim_of(case, round)))
            case unreachable:
                assert_never(unreachable)

    return program


def approved(
    settlement: Callable[[], Effect[Settlement]], claim: Key
) -> Effect[Settlement | Denied]:
    """`settlement`, or `Denied` when the approval alone refuses its `claim` of the round on a
    ruling, so a denial is one case's answer and its siblings settle. Any other refusal is raised:

    | the refusal                | why it is raised                               |
    |----------------------------|------------------------------------------------|
    | a refused spend            | every later metered op is refused the same way |
    | a ruling on another effect | the claim changed under the ruling             |
    | another policy's refusal   | only the approver denies                       |
    """
    try:
        return (yield from settlement())
    except BudgetRefused, Unbound:
        raise
    except Refused as refused:
        match refused.refusals, refused.op:
            case [Refusal(policy=policy, reason=reason, by=str(ruler))], AppendLedgerRow(
                row=row
            ) if policy == APPROVAL and row.event_id == claim:
                return Denied(reason=reason, ruler=ruler)
            case _:
                raise


def admitted(manifest: Manifest) -> Callable[[], Effect[Resolved]]:
    """The program that resolves what `manifest` admitted, with the snapshot of the firm's
    knowledge it pins."""
    case, critic, round, pinned = (
        manifest.case,
        manifest.critic,
        manifest.round,
        manifest.knowledge,
    )

    def program() -> Effect[Resolved]:
        knowledge = yield from load_knowledge(round.books, pinned)
        return (yield from resolve(case, critic=critic, round=round, knowledge=knowledge)())

    return program
