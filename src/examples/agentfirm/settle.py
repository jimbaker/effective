"""`settle_cash`: cash settlement against an invoice, including a claim's admission and posting.

It takes one of three requests:

| request                | carries                                                          |
|------------------------|------------------------------------------------------------------|
| `PaidInFull`           | the invoice and the remittance                                   |
| `EarlyPaymentDiscount` | the invoice, the remittance and the discount term it takes       |
| `SlaFiling`            | the invoice; the contract and the telemetry it reads; the claim  |
|                        | (customer, service, period, channel, total claimed); the run     |
|                        | that claims; the recipient; the remittance, or none by email     |

It runs in this order:

| part         | rule                                                                           |
|--------------|--------------------------------------------------------------------------------|
| cash         | the remittance is applied before any credit is asked, whatever the decision    |
| discount     | a memo and its application, compensated together, when the remittance          |
|              | arrived within the term and pays the discounted balance                        |
| credit       | a filing is admitted on its period's chain (`sla.claim`); its row is the       |
|              | op the gate's approval policy governs; credits admitted earlier and not posted |
|              | are posted first, and the result lists each                                    |
| posting      | `sla.posting`: in generations, each held by the attempt's invocation           |
| what is left | the invoice's obligation: its latest revision read, then the statement,        |
|              | and its next revision claimed on that evidence, both read again when           |
|              | another settlement claims first                                                |
| supervisor   | for each episode of the obligation, from its opening or its reopening,         |
|              | while it is unsettled: spawned after the cash and before the attempt, so       |
|              | an attempt parked on its approval has one, and checked again as the            |
|              | attempt returns; one that ended (completed, exhausted, stopped by a            |
|              | dispute, or failed) is replaced by a successor while the obligation is         |
|              | unsettled                                                                      |
| notice       | the attempt that ends the settlement logs its notice (how it ended, the        |
|              | credit posted, what the invoice still owes) before its ending, and hands       |
|              | it to the episode's collector, spawning one when none will read it,            |
|              | whether or not the obligation is settled (`qtc.notices`)                       |
| dispute      | a filing's attempt opens the settlement's dispute on the invoice before        |
|              | it can park, and the attempt that ends the settlement resolves it, so a        |
|              | credit left unposted holds every write-off until it posts                      |

A settlement opens once, under its invoice and its payment (a filing by email, its channel and
claimant), with its request; the same identity supplied with another request is refused. Each call
works one numbered attempt:

| the ledger holds                      | the call                                            |
|---------------------------------------|-----------------------------------------------------|
| a terminal attempt ending             | ends the settlement from it, and answers its ending |
| the next attempt held by another run  | does nothing, and answers `InFlight`                |
| a credit left unposted, another run   | does nothing, and answers `InFlight`, naming the    |
| posting it                            | credit and its generation                           |
| the next attempt free, or this run's  | applies the cash, records the obligation, works     |
| the last attempt stopped or contended | asks again, until the opening's attempts are spent  |
| its own credit left unposted          | posts that credit, with no decision                 |
| an earlier credit left unposted       | posts it, then admits its own, deciding no more     |

The models' decision runs in the attempt, after the cash and the obligation, and moves no money;
an attempt reads the decision an earlier one recorded rather than ask again.

Each result carries the balances after it (cash applied, cash unapplied, invoice open), the
obligation's revision and its episode's supervisor. A refusal by the credit's policy, or
by the positive-amount policy, alone, is the result `Denied`; any other refusal is raised.
"""

from collections.abc import Callable, Sequence
from datetime import date, timedelta
from enum import StrEnum
from functools import partial
from typing import Annotated, Any, Literal, Self, assert_never

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, model_validator

from effective import story
from effective.api import Effect, claim_ledger, read_ledger, step
from effective.domain import CallTool
from effective.govern import Refusal, Unbound
from effective.govern import Refused as Governed
from effective.handlers.base import content_digest
from effective.keys import Index, Key, Name, Subject, compose_key
from effective.keys.grammar import Atom, Coordinate, Term
from effective.markdown import plain
from effective.ops import LedgerRow, Minted, Named
from effective.spawning import spawn_child

from .ar import (
    CLAIMANT,
    MemoInDoubt,
    answered,
    key_of,
    left_standing,
    performed,
    posted_memo,
    statement,
)
from .cases import Case, DiscountTerm, SlaTerms, Terms, Untermed
from .erp.port import (
    Applied,
    Apply,
    ErpResult,
    Posted,
    PostMemo,
    Refused,
    Retired,
    Reverse,
    Statement,
    Unapplied,
    Unapply,
)
from .qtc import disputes, notices
from .qtc.collect import DISPUTED, STRANDED, SUPERSEDED, Collected, Supervision
from .qtc.events import Remittance, statement_evidence
from .qtc.obligation import (
    Obligation,
    StaleObligation,
    State,
    current,
    head,
    opened,
    written,
)
from .revisions import loaded
from .saga import Compensated, Completed, Leg, LegKind, Outcome, Rejected, Unlanded, saga
from .saga import Ended as SagaEnded
from .sla import claim as chain
from .sla import posting
from .sla.authority import APPROVE_CREDIT, POSITIVE
from .sla.contract import (
    Cents,
    Contract,
    Entitlement,
    Telemetry,
    amount,
    cents_of,
    entitlement,
)
from .words import figure, spoken

AR = "accounts-receivable"
"""The office that opens what an invoice still owes."""

SUPERVISOR, SUPERVISED = "obligation-supervisor", "obligation-supervised"
"""The ledger kinds of who spawns an obligation's supervisor, and of the task it spawned."""
TAKEOVER = "obligation-supervisor-takeover"
"""The ledger kind of a claim taken over from a settlement that ended without spawning under it."""
OPENED, ATTEMPT, DECISION = "settlement-opened", "settlement-attempt", "settlement-decision"
ATTEMPT_ENDED, ENDED = "settlement-attempt-ended", "settlement-ended"
"""The ledger kinds of a settlement's records: its opening, each attempt, the attempt's decision
and ending, and its own ending."""


class Billed(BaseModel):
    """The invoice a settlement is against, as the firm issued it."""

    model_config = ConfigDict(frozen=True)

    id: str
    issued: date
    due: date
    amount: Annotated[Cents, Field(gt=0)]


class PaidInFull(BaseModel):
    request: Literal["paid-in-full"] = "paid-in-full"
    invoice: Billed
    remittance: Remittance


class EarlyPaymentDiscount(BaseModel):
    request: Literal["early-payment-discount"] = "early-payment-discount"
    invoice: Billed
    remittance: Remittance
    term: DiscountTerm


DEDUCTION = "deduction"
"""The channel of a claim made by paying less than was billed."""


class FilingDisagrees(ValueError):
    """A filing whose claim says otherwise than the records filed with it."""

    def __init__(self, broken: Sequence[str]) -> None:
        super().__init__(broken)
        self.broken = broken

    def __str__(self) -> str:
        return f"a filing holds when {'; '.join(self.broken)}"


class SlaFiling(BaseModel):
    model_config = ConfigDict(frozen=True)

    request: Literal["sla-filing"] = "sla-filing"
    invoice: Billed
    contract: Contract
    telemetry: Telemetry
    claim: chain.Claim
    claimant: str
    """The run that files the claim, which a credit names so two runs' credits are told apart."""
    recipient: str
    remittance: Remittance | None = None
    """The payment the filing came with, by deduction; none when it came by email."""

    @model_validator(mode="after")
    def _agrees(self) -> Self:
        """Refuse a claim that says otherwise than the filing's own records. The credits drawn for
        a period are one chain, named by the customer, the service, and the period, so a claim
        that spells one of them its own way would open a second."""
        claim, contract, paid = self.claim, self.contract, self.remittance
        deducted = None if paid is None else self.invoice.amount - paid.amount
        agreed = {
            "its customer is the contract's": claim.customer == contract.customer,
            "its service is the contract's": claim.service == contract.service,
            "its telemetry measures its service": claim.service == self.telemetry.service,
            "its period is the telemetry's": claim.period == self.telemetry.period,
            "its invoice is the one billed": claim.invoice == self.invoice.id,
            "a deduction comes with its payment, and no other claim does": (
                (claim.channel == DEDUCTION) == (paid is not None)
            ),
            "it claims no more than was deducted": deducted is None or claim.claimed <= deducted,
            "the contract names the account it is paid to": self.recipient in contract.payees,
        }
        if broken := [rule for rule, holds in agreed.items() if not holds]:
            raise FilingDisagrees(broken)
        return self


type Request = Annotated[
    PaidInFull | EarlyPaymentDiscount | SlaFiling, Field(discriminator="request")
]


class Balances(BaseModel):
    """What the books show after a settlement, in cents, each a fact of its own."""

    applied: Cents
    """The remittance's cash matched to the invoice."""
    unapplied: Cents
    """The remittance's cash received and matched to nothing."""
    open: Cents
    """What the invoice still owes."""


class EarlierPosting(BaseModel):
    """A credit admitted by an earlier settlement whose posting this one took up."""

    credit: chain.Credit
    generation: int
    memo: str | None
    """The memo posted, or `None` when this generation did not post either."""


class Ended(BaseModel):
    balances: Balances
    obligation: Obligation
    collector: str | None
    """The task supervising the obligation's current episode, once one is spawned."""
    attempt: int = 0
    """The settlement's attempt that answered."""
    final: bool = True
    """Whether the settlement has ended; when not, a later pass opens or resumes an attempt."""
    earlier: tuple[EarlierPosting, ...] = ()
    """Credits admitted earlier that this settlement posted, or tried to, before its own."""


class Settled(Ended):
    """Nothing asked, or the credit admitted, approved and posted."""

    result: Literal["settled"] = "settled"
    credit: chain.Credit | None = None
    memo: str | None = None
    generation: int | None = None
    """The credit's posting generation that completed."""
    discount: Cents = 0
    unapplied: Cents = 0
    """How much of the credit or the discount matched nothing, being more than was owed."""
    discount_refused: str | None = None
    """Why the term's discount, taken, was not applied and its memo reversed."""


class Denied(Ended):
    """The credit refused by its policy's approver, or as moving no money: the cash
    applied, no credit, what the statement shows left open."""

    result: Literal["denied"] = "denied"
    policy: str
    reason: str
    approver: str | None


class AlreadyGranted(Ended):
    """The filing's total, capped by the entitlement, is already granted."""

    result: Literal["already-granted"] = "already-granted"
    stated: Cents
    granted: Cents


class Exhausted(Ended):
    """The period's entitlement is fully granted."""

    result: Literal["exhausted"] = "exhausted"
    entitled: Cents
    granted: Cents


class Contended(Ended):
    """Other runs held the chain's next revision past the retry limit."""

    result: Literal["contended"] = "contended"
    attempts: int


class Unposted(Ended):
    """The credit admitted and approved, and not posted: its generation compensated, or another
    invocation holds it, and a later attempt posts it; or its invoice's obligation was written off,
    which ends the settlement with the admission standing and posting nothing."""

    result: Literal["unposted"] = "unposted"
    credit: chain.Credit
    generation: int
    reason: str
    held_by: str | None = None
    pending: bool = False
    """Whether the credit is an earlier settlement's, with this filing's own admission still to
    come."""


class Stopped(Ended):
    """The models gave no usable decision; the cash is applied and the obligation recorded."""

    result: Literal["stopped"] = "stopped"
    reason: str


class InFlight(BaseModel):
    """Another run holds the settlement's current attempt, or the posting of the credit its last
    attempt left unposted, and has not ended it: this call did nothing, and reports what the
    ledger holds."""

    result: Literal["in-flight"] = "in-flight"
    held_by: str
    attempt: int
    obligation: Obligation | None
    final: bool = False
    credit: chain.Credit | None = None
    """The credit whose posting another run holds, when it is the posting that is held."""
    generation: int | None = None
    collector: str | None = None
    """The task supervising the obligation's current episode, once one is spawned."""


type Result = Annotated[
    Settled | Denied | AlreadyGranted | Exhausted | Contended | Unposted | Stopped | InFlight,
    Field(discriminator="result"),
]


class Decided(BaseModel):
    """The models' decision on a filing: the credit they name and what it cites. It moves no
    money: the contract decides the credit, and the approver reads this beside it."""

    credit: Cents
    cites: tuple[str, ...]
    reviewed: str | None = Field(default=None, exclude_if=lambda reason: reason is None)
    """Why the credit is what it is, as the model that reviewed the proposal says; left out where
    no model reviewed it."""

    def shown(self) -> dict[str, str]:
        """What the credit's row carries of it for the approver."""
        said = {} if self.reviewed is None else {"reviewed": self.reviewed}
        return {"decided": str(self.credit), "cites": ", ".join(self.cites)} | said


class Undecided(BaseModel):
    """The models gave no usable decision, and why."""

    reason: str


type Decide = Callable[[], Effect[Decided | Undecided | None]]
"""The models' work on a filing, run by the attempt after the cash and the obligation; `None` when
no model was asked."""


class SettlementRestated(ValueError):
    """An existing settlement identity supplied with a different request."""

    def __init__(self, key: str) -> None:
        super().__init__(key)
        self.key = key

    def __str__(self) -> str:
        return f"the settlement {self.key} opened with another request"


class Settlement(BaseModel):
    """How a settlement is run: who it acts as, the chain's retry limit, and how its obligation
    is supervised."""

    model_config = ConfigDict(frozen=True)

    executor: str
    """The run that settles: the posting generations it executes are its own."""
    proposer: str
    """Who proposes a filing's credit, whom its policy's approver must not be."""
    attempts: Annotated[int, Field(ge=1)]
    """How many credit revisions one attempt's admission proposes before it is contended."""
    settlement_attempts: Annotated[int, Field(ge=1)]
    """How many attempts a settlement's decision and admission work gets before a stopped or
    contended attempt ends it; recovering a posting is not bounded by it."""
    supervision: Supervision
    remitted: Annotated[int, Field(ge=0)]
    """How many of the invoice's remittances the firm has read, this one included."""
    enforce_entitlement: bool = True
    """Whether the contract caps the credit, as it does for every deployment. Off, for an
    experiment that shows what the cap prevents, the credit is what the models decided, at most
    what the customer claimed; its approval, its positive amount, and the period's one chain of
    credits hold either way. A worker refuses it unless it registered the tasks for one."""


def _matched(residual: Cents, invoice: str, remittance: Remittance) -> story.Outcome:
    paid = figure(remittance.amount)
    if residual:
        said = t"{paid} received, and {figure(residual)} of it matched nothing on {invoice}"
    else:
        said = t"{paid} applied to {invoice}"
    return story.Outcome(said, standing="confirmed")


@story.step(
    "Apply the customer's payment",
    reason="What is still owed is what the payment leaves",
    outcome=_matched,
)
def _cash(invoice: str, remittance: Remittance) -> Effect[Cents]:
    """Apply the remittance to `invoice`, once by the payment: what it has left unmatched."""
    fact = Named(compose_key(t"settle-cash:{Subject(invoice)},{Subject(remittance.payment)}"))
    op = Apply(entry=remittance.payment, invoice=invoice)
    answer: ErpResult = yield from answered("apply-cash", op, fact)
    match answer:
        case Applied(residual=residual):
            return cents_of(invoice, residual)
        case Posted() | Unapplied() | Retired() | Statement() | Refused() as unexpected:
            raise CashUnapplied(invoice, remittance.payment, str(unexpected))
        case unreachable:
            assert_never(unreachable)


class CashUnapplied(RuntimeError):
    """The ERP did not apply a remittance to its invoice."""

    def __init__(self, invoice: str, payment: str, answer: str) -> None:
        super().__init__(invoice, payment, answer)
        self.invoice, self.payment, self.answer = invoice, payment, answer

    def __str__(self) -> str:
        return f"{self.payment} was not applied to {self.invoice}: {self.answer}"


def _taken(fields: dict[str, Any], request: EarlyPaymentDiscount) -> story.Outcome:
    match fields:
        case {"discount_refused": str(reason)}:
            return story.Outcome(t"The books refused it: {reason}", standing="refused")
        case {"discount": int(cents)} if cents:
            return story.Outcome(t"{figure(cents)} given", standing="confirmed")
        case _:
            return story.Outcome(t"The payment did not earn it", standing="checked")


@story.step(
    "Give the early payment discount",
    reason="Paying within the term, and enough, is what earns it",
    outcome=_taken,
)
def _discount(request: EarlyPaymentDiscount) -> Effect[dict[str, Any]]:
    """The term's discount, when the remittance arrived within the term and pays the discounted
    balance: a memo and its application to the invoice, keyed by the invoice, compensated
    together when either is refused, unless the invoice owes nothing for the memo to match."""
    invoice, term, paid = request.invoice, request.term, request.remittance
    cents = invoice.amount * term.percent // 100
    late = paid.received > invoice.issued + timedelta(days=term.days)
    if late or cents == 0 or paid.amount < invoice.amount - cents:
        return {"discount": 0}
    memo = PostMemo(
        invoice=invoice.id,
        amount=amount(cents),
        date=paid.received.isoformat(),
        reason="early payment discount",
    )
    fact = partial(_discounted, invoice.id)

    def post(attempt: int, landed: Any) -> Effect[Outcome]:
        return _discount_posted(invoice.id, memo)

    def reverse(landed: Any) -> Effect[Outcome]:
        undo = Reverse(entry=str(landed["memo"]), reason="the discount was not applied")
        return performed("reverse-discount", undo, fact("reverse"))

    def apply(attempt: int, landed: Any) -> Effect[Outcome]:
        applied = Apply(entry=str(landed["memo"]), invoice=invoice.id)
        outcome = yield from performed("apply-discount", applied, fact("apply"))
        return (yield from left_standing(outcome, invoice.id, memo.amount))

    def unapply(landed: Any) -> Effect[Outcome]:
        undo = Unapply(entry=str(landed["memo"]), invoice=invoice.id, undoes=key_of(fact("apply")))
        return performed("unapply-discount", undo, fact("unapply"))

    run = saga(
        [
            Leg("memo", LegKind.COMPENSABLE, post, reverse),
            Leg("apply", LegKind.COMPENSABLE, apply, unapply),
        ]
    )
    outcome: SagaEnded = yield from run()
    match outcome:
        case Completed(landed=landed):
            return {"discount": cents, "unapplied": cents_of(invoice.id, landed["apply"])}
        case Compensated(reason=reason):
            return {"discount": 0, "discount_refused": reason}
        case Unlanded():
            raise CashUnapplied(invoice.id, "the discount", str(outcome))
        case unreachable:
            assert_never(unreachable)


def _discount_posted(invoice: str, memo: PostMemo) -> Effect[Outcome]:
    """The discount's memo posted. Its key is the invoice's, so a reversed memo under it is the
    discount an earlier settlement took back, and this one is refused."""
    fact = partial(_discounted, invoice)
    try:
        return (yield from posted_memo("discount-memo", memo, fact("memo"), fact("retire")))
    except MemoInDoubt as doubt:
        match doubt.found:
            case Retired():
                return Rejected(reason="the discount was reversed")
            case Refused():
                raise
            case unreachable:
                assert_never(unreachable)


def _discounted(invoice: str, leg: str) -> Named:
    return Named(compose_key(t"settle-discount:{Name(leg)},{Subject(invoice)}"))


def _granted(
    fields: dict[str, Any],
    request: SlaFiling,
    settlement: Settlement,
    decision: Decided | None,
    token: str,
) -> story.Outcome:
    match fields:
        case {"result": "settled", "credit": chain.Credit(amount=cents)}:
            said = t"{figure(cents)} credited, of the {figure(request.claim.claimed)} claimed"
            return story.Outcome(said, standing="confirmed")
        case {"result": "denied", "reason": reason}:
            return story.Outcome(t"Turned down: {reason}", standing="refused")
        case {"result": "already-granted" | "exhausted", "granted": int(cents)}:
            said = t"Nothing more is due: {figure(cents)} was already given for the period"
            return story.Outcome(said, standing="refused")
        case {"result": "unposted", "reason": reason}:
            return story.Outcome(t"Approved and not posted: {reason}", standing="refused")
        case _:
            said = t"Other claims on the same period came first, so it waits for another attempt"
            return story.Outcome(said, standing="refused")


@story.step(
    "Grant what the contract allows",
    reason="A claim is not a debt until the contract, the approver, and the books agree",
    outcome=_granted,
)
def _credited(
    request: SlaFiling, settlement: Settlement, decision: Decided | None, token: str
) -> Effect[dict[str, Any]]:
    """The filing's credit, as the fields of its result: its posting, or what the chain and the
    gate answered instead; the credit admitted carries `decision` for its approver."""
    earlier: list[EarlierPosting] = []
    for credit in (yield from _unposted(request.claim)):
        retried = yield from _posting(credit, settlement, token)
        memo, generation = retried.get("memo"), int(retried.get("generation", 0))
        earlier.append(EarlierPosting(credit=credit, generation=generation, memo=memo))
        if retried["result"] != "settled":
            return retried | {"earlier": tuple(earlier), "pending": True}
    own = yield from _admitted(request, settlement, decision, token)
    return own | {"earlier": tuple(earlier), "pending": False}


def _entitles(found: Entitlement, contract: Contract, telemetry: Telemetry) -> story.Outcome:
    covered = figure(contract.covered)
    said = (
        t"The contract grants {figure(found.cents)}, {found.percent}% of the {covered} it covers"
    )
    return story.Outcome(said, standing="checked")


_entitlement = story.step(
    "Work out the credit from the contract",
    reason="The contract sets the credit, whatever was claimed or proposed",
    outcome=_entitles,
)(entitlement)


def _admitted(
    request: SlaFiling, settlement: Settlement, decision: Decided | None, token: str
) -> Effect[dict[str, Any]]:
    """The filing admitted on its chain, its row carrying `decision`, and its credit posted."""
    found, claim = _entitlement(request.contract, request.telemetry), request.claim
    capped = settlement.enforce_entitlement or decision is None
    if not capped:
        stated = min(claim.claimed, decision.credit)
        claim = claim.model_copy(update={"claimed": stated})
    evidence = None if decision is None else decision.shown()
    try:
        admission: (
            chain.Credit | chain.Exhausted | chain.AlreadyGranted | chain.Contended
        ) = yield from chain.admitted(
            claim,
            found,
            request.recipient,
            settlement.proposer,
            request.claimant,
            attempts=settlement.attempts,
            commit=posting.admitting(_dated(request).isoformat(), evidence),
            capped=capped,
        )
    except Unbound:
        # A decision on another effect is no denial: the credit changed under it.
        raise
    except Governed as refused:
        match refused.refusals:
            case (Refusal(policy=policy, reason=reason, by=by),) if policy in (
                APPROVE_CREDIT,
                POSITIVE,
            ):
                return {"result": "denied", "policy": policy, "reason": reason, "approver": by}
            case _:
                raise
    match admission:
        case chain.Credit() as credit:
            return (yield from _posting(credit, settlement, token))
        case chain.AlreadyGranted(stated=stated, granted=granted):
            return {"result": "already-granted", "stated": stated, "granted": granted}
        case chain.Exhausted(entitled=entitled, granted=granted):
            return {"result": "exhausted", "entitled": entitled, "granted": granted}
        case chain.Contended(attempts=attempts):
            return {"result": "contended", "attempts": attempts}
        case unreachable:
            assert_never(unreachable)


def _unposted(claim: chain.Claim) -> Effect[list[chain.Credit]]:
    """The credits on `claim`'s chain whose posting has not completed, oldest first."""
    found: list[chain.Credit] = []
    revision = 1
    while (
        row := (
            yield from read_ledger(
                chain.credit_of(claim.customer, claim.service, claim.period, revision)
            )
        )
    ) is not None:
        credit = loaded(chain.Credit, row)
        _, done = yield from posting.standing(credit)
        if done is None:
            found.append(credit)
        revision += 1
    return found


def _dated(request: SlaFiling) -> date:
    """The day a filing's credit is posted: the day its remittance was received, or the
    invoice's."""
    return request.remittance.received if request.remittance else request.invoice.issued


WRITTEN_OFF = "the obligation was written off"
"""Why a credit is left unposted for good: its invoice's debt was forgiven before it posted."""


def _posting(credit: chain.Credit, settlement: Settlement, token: str) -> Effect[dict[str, Any]]:
    """`credit` posted by the plan its row approved, or left unposted, ending the settlement, when
    its invoice's obligation was written off first: the invoice owes nothing a credit could apply
    to."""
    obligation = yield from head(credit.invoice)
    if obligation is not None and obligation.state == State.WRITTEN_OFF:
        generation, done = yield from posting.standing(credit)
        if done is None:
            return {
                "result": "unposted",
                "credit": credit,
                "generation": generation,
                "reason": WRITTEN_OFF,
            }
    answer: posting.CreditPosted | posting.Unposted | posting.InFlight = yield from posting.posted(
        credit, executor=settlement.executor, token=token
    )
    match answer:
        case posting.CreditPosted() as done:
            return {"result": "settled", "credit": credit, **done.model_dump()}
        case posting.Unposted(generation=generation, reason=reason):
            return {
                "result": "unposted",
                "credit": credit,
                "generation": generation,
                "reason": reason,
            }
        case posting.InFlight(generation=generation, executor=executor):
            return {
                "result": "unposted",
                "credit": credit,
                "generation": generation,
                "reason": "another invocation holds the posting",
                "held_by": executor,
            }
        case unreachable:
            assert_never(unreachable)


def _revised(obligation: Obligation, read: Statement, owed: Cents, note: str) -> Obligation | None:
    """The obligation's next revision on what the statement shows, or `None` when its state
    leaves the balance to its supervisor or nothing changed. A write-off under way leaves it to
    the supervisor: the statement may show the memo the write-off has applied and not yet kept."""
    evidence = statement_evidence(read)
    match obligation.state:
        case State.OPEN if owed == 0:
            return obligation.discharged(obligation.office, 0, evidence, note, {})
        case State.OPEN if owed != obligation.owed:
            return obligation.observed(obligation.office, owed, evidence, note, {})
        case State.DISCHARGED if owed > 0:
            return obligation.reopened(obligation.office, owed, evidence, note, {})
        case (
            State.OPEN
            | State.DISCHARGED
            | State.OFFERED
            | State.WRITING_OFF
            | State.WRITTEN_OFF
            | State.BREACHED
        ):
            return None
        case unreachable:
            assert_never(unreachable)


def _still_owed(
    read: tuple[Obligation, Cents], invoice: Billed, note: str, attempts: int
) -> story.Outcome:
    obligation, owed = read
    holds = {
        "the books": plain(t"{figure(owed)} owed"),
        "the firm's record": str(obligation.state),
    }
    if owed == 0:
        return story.Outcome(t"{invoice.id} owes nothing", standing="confirmed", holds=holds)
    said = t"{figure(owed)} is owed on {invoice.id}"
    return story.Outcome(said, standing="confirmed", holds=holds)


@story.step(
    "Read from the books what is still owed",
    reason="The firm goes on from what the books show, not from what it meant to do",
    outcome=_still_owed,
)
def _owed(invoice: Billed, note: str, attempts: int) -> Effect[tuple[Obligation, Cents]]:
    """The invoice's obligation after this settlement, and what the statement shows owed: the
    latest revision read first and the statement after it, so the evidence is never older than
    the revision it moves; an opening, or a revision another settlement claims first, sends both
    to be read again, and the revision is given up after `attempts` revisions other settlements
    claimed first."""
    stale = 0
    while stale < attempts:
        latest = yield from head(invoice.id)
        read = yield from statement(invoice.id)
        owed = cents_of(invoice.id, read.owed)
        if latest is None:
            first = opened(
                invoice.id,
                invoice.id,
                "the statement shows the invoice owes nothing",
                AR,
                invoice.due,
                owed,
                statement_evidence(read),
                note,
            )
            # Landed or not, the revision to move is read back with a statement after it.
            yield from written(first)
            continue
        match _revised(latest, read, owed, note):
            case Obligation() as revision:
                pass
            case None:
                return latest, owed
            case unreachable:
                assert_never(unreachable)
        landed: Obligation | StaleObligation = yield from written(revision)
        match landed:
            case Obligation():
                return landed, owed
            case StaleObligation():
                stale += 1
            case unreachable:
                assert_never(unreachable)
    raise ContendedObligation(invoice.id, attempts)


class ContendedObligation(RuntimeError):
    """An invoice's obligation that other settlements revised at every attempt."""

    def __init__(self, invoice: str, attempts: int) -> None:
        super().__init__(invoice, attempts)
        self.invoice, self.attempts = invoice, attempts

    def __str__(self) -> str:
        return f"the obligation of {self.invoice} moved under {self.attempts} attempts"


TASK_STATE = "task-state"
"""The tool that reads where a task is on the engine: `{"state": ..., "result": ...}`, as the
engine's `TaskState` names it, and the result once it completed."""


class CollectorEnding(StrEnum):
    """How a collector ended:

    | ending      | the collector                                         |
    |-------------|-------------------------------------------------------|
    | `completed` | settled its obligation                                |
    | `exhausted` | spent its watches with the obligation unsettled       |
    | `disputed`  | stopped at a write-off a dispute on the invoice holds |
    | `stranded`  | stopped at a write-off memo the ERP would not reverse |
    | `superseded`| stopped at a revision of a later episode              |
    | `failed`    | failed or was cancelled on its engine                 |
    | `replaced`  | had a successor spawned in its place                  |
    | `closed`    | closed its notices before a notice handed to it       |
    """

    COMPLETED = "completed"
    EXHAUSTED = "exhausted"
    DISPUTED = "disputed"
    STRANDED = "stranded"
    SUPERSEDED = "superseded"
    FAILED = "failed"
    REPLACED = "replaced"
    CLOSED = "closed"


def _supervisor_key(obligation: str, episode: Index, successor: int) -> Key:
    return compose_key(
        t"obligation-supervisor:{Subject(obligation)},episode={episode:default=0},"
        t"successor={Index(successor):default=0}"
    )


def _supervised_key(obligation: str, episode: Index, successor: int) -> Key:
    return compose_key(
        t"obligation-supervised:{Subject(obligation)},episode={episode:default=0},"
        t"successor={Index(successor):default=0}"
    )


def _takeover_key(obligation: str, episode: Index, successor: int, generation: int) -> Key:
    return compose_key(
        t"obligation-supervisor-takeover:{Subject(obligation)},episode={episode:default=0},"
        t"successor={Index(successor):default=0},generation={Index(generation):default=0}"
    )


def _claiming_task(token: str) -> str | None:
    """The task a claim's token was minted in: a minted key names its task first
    (`idempotency_key_for`), and a claim with any other token names none."""
    if not token.startswith("idempotency:"):
        return None
    match Key.parse(token).structure().terms[:1]:
        case [Term(tag="idempotency", coordinates=[Coordinate(atoms=[Atom(text=task)])])]:
            return task
        case _:
            return None


def _abandoned(held: dict[str, Any], supervised: Key) -> Effect[bool]:
    """Whether the collector claim `held` was abandoned: the task that claimed it has ended on its
    engine and recorded no collector under it. A task that failed or was cancelled has any ledger
    write it still had in flight refused by the engine's fence, and one that completed ran to its
    end, so none records one later. A collector the ended task spawned and did not record can run
    beside the one a takeover spawns; the notices' delivery keys keep each notice sent once."""
    task = _claiming_task(str(held.get("token", "")))
    if task is None:
        return False
    call = CallTool(name=TASK_STATE, args={"task": task}, result_schema=dict)
    match (yield from step(TASK_STATE, call)):
        case {"state": "completed" | "failed" | "cancelled"}:
            return (yield from read_ledger(supervised)) is None
        case _:
            return False


def _supervised(obligation: Obligation) -> Effect[tuple[Index, int, dict[str, Any] | None]]:
    """The obligation's current episode, the number of its latest collector, and the row that
    records that collector's task, once one is spawned. The episode is its latest revision's,
    read upward from `obligation`."""
    episode = Index((yield from current(obligation)).episode)
    successor, latest = 0, None
    while (
        row := (yield from read_ledger(_supervised_key(obligation.id, episode, successor)))
    ) is not None:
        successor, latest = successor + 1, row
    return episode, max(successor - 1, 0), latest


def _collector(obligation: Obligation | None) -> Effect[str | None]:
    """The task supervising `obligation`'s current episode, read without spawning one."""
    if obligation is None:
        return None
    latest = (yield from _supervised(obligation))[2]
    return None if latest is None else str(latest["task"])


def _ending(spawned: dict[str, Any]) -> Effect[CollectorEnding | None]:
    """How the collector `spawned` records ended, as the engine holds its task, or `None` while
    it runs; the engine's answer is the step's checkpoint, so a replay reads what this run saw."""
    call = CallTool(name=TASK_STATE, args={"task": str(spawned["task"])}, result_schema=dict)
    held = yield from step(TASK_STATE, call)
    match held:
        case {"state": "completed", "result": dict() as result}:
            match Collected.model_validate(result):
                case Collected(settled=True):
                    return CollectorEnding.COMPLETED
                case Collected(cause=cause) if cause == DISPUTED:
                    return CollectorEnding.DISPUTED
                case Collected(cause=cause) if cause == STRANDED:
                    return CollectorEnding.STRANDED
                case Collected(cause=cause) if cause == SUPERSEDED:
                    return CollectorEnding.SUPERSEDED
                case _:
                    return CollectorEnding.EXHAUSTED
        case {"state": "completed" | "failed" | "cancelled"}:
            # A completed task whose result is no `Collected` ran something other than `collect`.
            return CollectorEnding.FAILED
        case _:
            return None


UNSETTLED = frozenset({State.OPEN, State.OFFERED, State.WRITING_OFF})
"""The states a collector supervises: a write-off under way among them, which a successor takes
back when the collector that began it ended."""


def _watching(
    task: str | None,
    obligation: Obligation,
    invoice: Billed,
    settlement: Settlement,
    handed: notices.Told | None,
) -> story.Outcome:
    owes = obligation.state in UNSETTLED
    if task is not None:
        does = "watches" if owes else "sends the customer word of"
        return story.Outcome(t"A collector {does} {invoice.id}", standing="confirmed")
    if owes:
        return story.Outcome(t"Another run is starting the collector")
    return story.Outcome(t"Nothing is owed, so there is nothing to watch", standing="checked")


@story.step(
    "Keep someone on what is owed",
    reason="A balance no one watches is a balance no one collects",
    outcome=_watching,
)
def _supervisor(
    obligation: Obligation,
    invoice: Billed,
    settlement: Settlement,
    handed: notices.Told | None = None,
) -> Effect[str | None]:
    """The task supervising the obligation's current episode: spawned by the first call that
    finds the episode unsettled, or holding a notice `handed` to it, with no collector that will
    read it, and read back by every later one while it runs. A collector that ended, or that
    closed the notice log before the notice handed, is replaced. The spawn is claimed with a
    token minted for this call, so of two calls by one executor, two gather branches say,
    exactly one spawns."""
    episode, successor, latest = yield from _supervised(obligation)
    replaces: dict[str, str] = {}
    owes = obligation.state in UNSETTLED or handed is not None
    if latest is not None:
        ended = yield from _ending(latest)
        if (
            ended is None
            and handed is not None
            and (int(episode), successor) in handed.closed_before
        ):
            ended = CollectorEnding.CLOSED
        if ended is None:
            return str(latest["task"])
        if not owes:
            return None
        successor += 1
        replaces = {"replaces": str(latest["task"]), "ended": str(ended)}
    elif not owes:
        return None
    token = yield from step(
        CLAIMANT, CallTool(name=CLAIMANT, args={}, result_schema=str), idempotency_key=Minted()
    )
    held = yield from claim_ledger(
        LedgerRow(
            event_id=_supervisor_key(obligation.id, episode, successor),
            kind=SUPERVISOR,
            obligation=obligation.id,
            executor=settlement.executor,
            token=token,
        )
    )
    supervised = _supervised_key(obligation.id, episode, successor)
    generation = 0
    while held.get("token") != token:
        # Each takeover is a claim of its own, numbered, so a takeover's holder that also ends
        # without spawning is taken over in turn.
        if not (yield from _abandoned(held, supervised)):
            return None
        held = yield from claim_ledger(
            LedgerRow(
                event_id=_takeover_key(obligation.id, episode, successor, generation),
                kind=TAKEOVER,
                obligation=obligation.id,
                executor=settlement.executor,
                token=token,
                abandoned=str(held.get("token")),
            )
        )
        generation += 1
    child = yield from spawn_child(
        "collect",
        "collect",
        {
            "obligation": obligation.id,
            "invoice": invoice.id,
            "remitted": settlement.remitted,
            "supervision": settlement.supervision.model_dump(mode="json"),
            "episode": int(episode),
            "number": successor,
        },
    )
    yield from claim_ledger(
        LedgerRow(
            event_id=_supervised_key(obligation.id, episode, successor),
            kind=SUPERVISED,
            obligation=obligation.id,
            task=str(child.task_id),
            done=child.done_event.stored(),
            **replaces,
        )
    )
    return str(child.task_id)


TERMINAL = frozenset({"settled", "denied", "already-granted", "exhausted"})
"""The results that end a settlement at the attempt that reaches them."""
BOUNDED = frozenset({"stopped", "contended"})
"""The results that end a settlement once its attempts are spent."""


def _identity(request: Request) -> Key:
    """Who a settlement is: an invoice and the payment settled against it, or an invoice and a
    filing by its channel and its claimant."""
    invoice = Subject(request.invoice.id)
    match request:
        case PaidInFull(remittance=paid) | EarlyPaymentDiscount(remittance=paid):
            return compose_key(t"paid:{invoice},{Subject(paid.payment)}")
        case SlaFiling(remittance=Remittance() as paid):
            return compose_key(t"paid:{invoice},{Subject(paid.payment)}")
        case SlaFiling(claim=claim, claimant=claimant):
            return compose_key(t"filed:{invoice},{Subject(claim.channel)},{Subject(claimant)}")
        case unreachable:
            assert_never(unreachable)


def _opened_key(request: Request) -> Key:
    return compose_key(t"settlement;{_identity(request):domain=address}")


def _ended_key(request: Request) -> Key:
    return compose_key(t"settlement-ended;{_identity(request):domain=address}")


def _attempt_key(request: Request, n: int) -> Key:
    at = Index(n)
    return compose_key(t"settlement-attempt:n={at:default=0};{_identity(request):domain=address}")


def resolution_of(request: Request) -> Key:
    """Where the settlement's dispute on the invoice is resolved, once the settlement ends."""
    return compose_key(t"dispute-resolved;{_identity(request):domain=address}")


def _attempt_ended_key(request: Request, n: int) -> Key:
    at = Index(n)
    return compose_key(
        t"settlement-attempt-ended:n={at:default=0};{_identity(request):domain=address}"
    )


def _decision_key(request: Request, n: int) -> Key:
    at = Index(n)
    return compose_key(t"settlement-decision:n={at:default=0};{_identity(request):domain=address}")


def _validated(request: Request) -> Request:
    """`request` as it validates, which every key and digest of it is made from: a copy may hold
    the same payment or amount in another form, and would otherwise be another request."""
    return REQUEST.validate_python(REQUEST.dump_python(request, mode="json"))


def _as_filed(
    held: tuple[Request, Settlement], request: Request, settlement: Settlement
) -> story.Outcome:
    invoice = request.invoice
    match request:
        case SlaFiling(claim=claim):
            said = t"{claim.customer} claims {figure(claim.claimed)} of {figure(invoice.amount)}"
        case PaidInFull() | EarlyPaymentDiscount():
            paid = figure(request.remittance.amount)
            said = t"{paid} came in for {invoice.id}, billed at {figure(invoice.amount)}"
        case unreachable:
            assert_never(unreachable)
    return story.Outcome(said, standing="claimed")


@story.step(
    "Open the settlement",
    reason="The same payment filed twice is settled once",
    outcome=_as_filed,
)
def _opened(request: Request, settlement: Settlement) -> Effect[tuple[Request, Settlement]]:
    """Open the settlement under its identity, once the request validates, since an opening cannot
    be taken back: refused when the identity opened with another
    request: the opening's request and settings, with this call's executor, remittances read, and
    whether the contract caps its credit.
    A filing by deduction keeps the opening's claimant whichever executor takes a later attempt; a
    filing by email holds its claimant in its identity."""
    request = _validated(request)
    asked = REQUEST.dump_python(request, mode="json")
    digest = content_digest({k: v for k, v in asked.items() if k != "claimant"})
    held = yield from claim_ledger(
        LedgerRow(
            event_id=_opened_key(request),
            kind=OPENED,
            request=asked,
            digest=digest,
            settings=settlement.model_dump(mode="json", exclude={"executor", "remitted"}),
        )
    )
    if held.get("digest") != digest:
        raise SettlementRestated(_opened_key(request).stored())
    calls = settlement.model_dump(include={"executor", "remitted", "enforce_entitlement"})
    opened = REQUEST.validate_python(held["request"])
    return opened, Settlement.model_validate(dict(held["settings"]) | calls)


def has_opened(request: Request) -> Effect[bool]:
    """Whether a settlement under `request`'s identity has opened."""
    return (yield from read_ledger(_opened_key(_validated(request)))) is not None


def _current(request: Request) -> Effect[tuple[int, dict[str, Any] | None]]:
    """The settlement's first attempt with no ending, and the ending of the one before it, which
    is the settlement's answer when it is terminal."""
    n, before = 0, None
    while (ending := (yield from read_ledger(_attempt_ended_key(request, n)))) is not None:
        n, before = n + 1, ending
    return n, before


def _decided_before(request: Request, n: int) -> Effect[Decided | None]:
    """The usable decision an earlier attempt of the settlement recorded, if one did."""
    for at in range(n):
        row = yield from read_ledger(_decision_key(request, at))
        if row is not None and isinstance(held := DECIDED.validate_python(row), Decided):
            return held
    return None


def _held_posting(
    before: dict[str, Any] | None, token: str
) -> Effect[tuple[chain.Credit, posting.InFlight] | None]:
    """The credit the last attempt left unposted, and another invocation's hold on its posting, if
    one holds it, so the settlement opens no attempt that could only find it held."""
    match before:
        case {"result": {"result": "unposted", "credit": dict() as left}}:
            credit = chain.Credit.model_validate(left)
        case _:
            return None
    holding = yield from posting.holder(credit, token)
    return None if holding is None else (credit, holding)


def _closes(
    ended: Result, request: Request, settlement: Settlement, row: dict[str, Any]
) -> story.Outcome:
    if isinstance(ended, InFlight):
        return story.Outcome(t"Another run holds it")
    left = figure(ended.balances.open) if ended.balances.open else "nothing"
    said = t"{request.invoice.id} is closed as {spoken(ended.result)}, with {left} still owed"
    return story.Outcome(said, standing="confirmed")


@story.step(
    "Close the settlement",
    reason="A later filing of the payment reads the ending recorded here",
    outcome=_closes,
)
def _ended(request: Request, settlement: Settlement, row: dict[str, Any]) -> Effect[Result]:
    """The settlement's canonical ending, `row` or the ending another run claimed first, with its
    obligation and that obligation's supervisor as they stand now: the ending row keeps them as
    they stood when the settlement ended, and collection goes on after it. A settlement whose
    logged notice has no collector to read it hands the notice again, which takes over a
    collector claim another settlement abandoned."""
    held = yield from claim_ledger(LedgerRow(event_id=_ended_key(request), kind=ENDED, result=row))
    ended = RESULT.validate_python(held["result"])
    if not isinstance(ended, Ended):
        return ended
    obligation = yield from current(ended.obligation)
    collector = yield from _collector(obligation)
    if collector is None:
        handed = yield from notices.found(obligation.id, _identity(request).stored())
        if handed is not None:
            collector = yield from _supervisor(obligation, request.invoice, settlement, handed)
    return ended.model_copy(update={"obligation": obligation, "collector": collector})


def _attempted(
    request: Request,
    settlement: Settlement,
    n: int,
    before: dict[str, Any] | None,
    decide: Decide | None,
    token: str,
) -> Effect[dict[str, Any]]:
    """Attempt `n`'s work: the request's credit or discount. A filing whose last attempt left its
    own credit unposted posts that credit; one whose last attempt left an earlier settlement's
    credit unposted takes the earlier credits and its own admission up again. Neither asks the
    models again once an earlier attempt recorded their decision."""
    match request:
        case PaidInFull():
            return {"result": "settled"}
        case EarlyPaymentDiscount():
            return {"result": "settled"} | (yield from _discount(request))
        case SlaFiling():
            match before:
                case {"result": {"result": "unposted", "pending": False, "credit": dict() as own}}:
                    credit = chain.Credit.model_validate(own)
                    return (yield from _posting(credit, settlement, token)) | {"pending": False}
                case _:
                    pass
            decision = yield from _decided_before(request, n)
            if decide is not None and decision is None:
                asked = yield from decide()
                answered: Decided | Undecided | None = (
                    None if asked is None else (yield from _kept(request, n, asked))
                )
                match answered:
                    case Undecided(reason=reason):
                        return {"result": "stopped", "reason": reason}
                    case Decided() | None:
                        decision = answered
                    case unreachable:
                        assert_never(unreachable)
            return (yield from _credited(request, settlement, decision, token))
        case unreachable:
            assert_never(unreachable)


def _kept(request: Request, n: int, asked: Decided | Undecided) -> Effect[Decided | Undecided]:
    """What attempt `n` has on record of the models' answer: `asked`, unless it held one before."""
    held = yield from claim_ledger(
        LedgerRow(
            event_id=_decision_key(request, n), kind=DECISION, **asked.model_dump(mode="json")
        )
    )
    return DECIDED.validate_python(held)


def settle_cash(
    request: Request, settlement: Settlement, decide: Decide | None = None
) -> Effect[Result]:
    """Settle `request`'s cash against its invoice, its discount or its credit, and what is left
    as the invoice's obligation, in the settlement's next attempt.

    The attempt is claimed first, by the executor and a token minted for this run, so another run
    finding it held does nothing; the owner, or the engine's retry of it, applies the cash and
    records the obligation before `decide`, the models' work, runs. An ended settlement, or one
    whose last attempt ended it, answers with its ending, which the first run to end it claimed,
    and with its obligation as it stands now."""
    request, settlement = yield from _opened(request, settlement)
    n, before = yield from _current(request)
    if before is not None and before["result"].get("final"):
        return (yield from _ended(request, settlement, before["result"]))
    token = yield from step(
        CLAIMANT, CallTool(name=CLAIMANT, args={}, result_schema=str), idempotency_key=Minted()
    )
    if (held_posting := (yield from _held_posting(before, token))) is not None:
        credit, holding = held_posting
        obligation = yield from head(request.invoice.id)
        return InFlight(
            held_by=holding.executor,
            attempt=n - 1,
            obligation=obligation,
            credit=credit,
            generation=holding.generation,
            collector=(yield from _collector(obligation)),
        )
    held = yield from claim_ledger(
        LedgerRow(
            event_id=_attempt_key(request, n),
            kind=ATTEMPT,
            executor=settlement.executor,
            token=token,
        )
    )
    if held.get("token") != token:
        obligation = yield from head(request.invoice.id)
        return InFlight(
            held_by=str(held["executor"]),
            attempt=n,
            obligation=obligation,
            collector=(yield from _collector(obligation)),
        )
    invoice, remittance = request.invoice, request.remittance
    unapplied = 0 if remittance is None else (yield from _cash(invoice.id, remittance))
    applied = 0 if remittance is None else remittance.amount - unapplied
    cashed, _ = yield from _owed(invoice, "the cash applied", settlement.attempts)
    resolution = resolution_of(request)
    if isinstance(request, SlaFiling):
        yield from disputes.opened(invoice.id, resolution)
    yield from _supervisor(cashed, invoice, settlement)
    fields = yield from _attempted(request, settlement, n, before, decide, token)
    result = str(fields["result"])
    final = (
        result in TERMINAL
        or (result in BOUNDED and n + 1 >= settlement.settlement_attempts)
        or fields.get("reason") == WRITTEN_OFF
    )
    obligation, owed = yield from _owed(invoice, result, settlement.attempts)
    if isinstance(request, SlaFiling) and final:
        yield from disputes.resolved(resolution)
    handed = None
    if final:
        handed = yield from notices.told(
            obligation.id,
            notices.NOTICE,
            _identity(request).stored(),
            (yield from _notice(request, n, fields, owed)),
        )
    collector = yield from _supervisor(obligation, invoice, settlement, handed)
    balances = Balances(applied=applied, unapplied=unapplied, open=owed)
    answered = RESULT.validate_python(
        fields
        | {
            "balances": balances,
            "obligation": obligation,
            "collector": collector,
            "attempt": n,
            "final": final,
        }
    )
    row = RESULT.dump_python(answered, mode="json")
    yield from claim_ledger(
        LedgerRow(event_id=_attempt_ended_key(request, n), kind=ATTEMPT_ENDED, result=row)
    )
    if final:
        return (yield from _ended(request, settlement, row))
    return answered


def _notice(
    request: Request, n: int, fields: dict[str, Any], owed: Cents
) -> Effect[dict[str, Any]]:
    """What a settlement tells its customer, frozen as its notice, from its ending attempt `n`'s
    `fields`:

    | field      | holds                                                                  |
    |------------|------------------------------------------------------------------------|
    | `result`   | how the settlement ended                                               |
    | `credited` | its own credit, when it posted; `None` otherwise                       |
    | `discount` | the discount it applied, in cents                                      |
    | `earlier`  | each earlier settlement's credit it posted, in any of its attempts     |
    | `open`     | what the invoice still owes                                            |
    """
    match fields:
        case {"result": "settled", "credit": chain.Credit() | dict() as own}:
            credited: Cents | None = chain.Credit.model_validate(own).amount
        case _:
            credited = None
    rows = [fields]
    for k in range(n):
        ended = yield from read_ledger(_attempt_ended_key(request, k))
        if ended is not None:
            rows.append(ended["result"])
    posted: dict[tuple[str, str, str, int], Cents] = {}
    for row in rows:
        for earlier in EARLIER.validate_python(row.get("earlier", ())):
            if earlier.memo is not None:
                credit = earlier.credit
                posted[(credit.customer, credit.service, credit.period, credit.revision)] = (
                    credit.amount
                )
    discount = int(fields.get("discount", 0)) if fields["result"] == "settled" else 0
    return {
        "result": str(fields["result"]),
        "credited": credited,
        "discount": discount,
        "earlier": sorted(posted.values()),
        "open": owed,
    }


def request_of(case: Case, claimant: str) -> Request:
    """The request a case is settled with: its invoice and payment in cents and days, and what its
    terms say the credit is computed from. A filing by deduction claims the case's gap, and is
    paid to the contract's first payee; `claimant` is the run that files it. The case is validated
    again, since a copy of one with another customer's invoice was never checked."""
    case = Case.model_validate(case.model_dump())
    terms = case.terms
    if terms is None:
        raise Untermed(case.name)
    invoice = Billed(
        id=case.invoice.id,
        issued=date.fromisoformat(case.invoice.issued),
        due=terms.due,
        amount=cents_of(case.name, case.invoice.amount),
    )
    paid = Remittance(
        payment=case.payment.id,
        amount=cents_of(case.name, case.payment.amount),
        received=date.fromisoformat(case.payment.received),
        advice=case.payment.memo,
    )
    match terms:
        case Terms(sla=SlaTerms(contract=contract, telemetry=telemetry)):
            claim = chain.Claim(
                customer=contract.customer,
                service=contract.service,
                period=telemetry.period,
                invoice=case.invoice.id,
                channel=DEDUCTION,
                claimed=cents_of(case.name, case.gap),
            )
            return SlaFiling(
                invoice=invoice,
                contract=contract,
                telemetry=telemetry,
                claim=claim,
                claimant=claimant,
                recipient=contract.payees[0],
                remittance=paid,
            )
        case Terms(discount=DiscountTerm() as term):
            return EarlyPaymentDiscount(invoice=invoice, remittance=paid, term=term)
        case Terms():
            return PaidInFull(invoice=invoice, remittance=paid)
        case unreachable:
            assert_never(unreachable)


RESULT: TypeAdapter[Result] = TypeAdapter(Result)
EARLIER: TypeAdapter[tuple[EarlierPosting, ...]] = TypeAdapter(tuple[EarlierPosting, ...])
REQUEST: TypeAdapter[Request] = TypeAdapter(Request)
DECIDED: TypeAdapter[Decided | Undecided] = TypeAdapter(Decided | Undecided)
