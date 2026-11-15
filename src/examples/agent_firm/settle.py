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

| part         | rule                                                                      |
|--------------|---------------------------------------------------------------------------|
| cash         | the remittance is applied before any credit is asked, whatever the ruling |
| discount     | a memo and its application, compensated together, when the remittance     |
|              | arrived within the term and pays the discounted balance                   |
| credit       | a filing is admitted on its period's chain (`sla.claim`); its row is the  |
|              | op the gate's mandate rules on; credits admitted earlier and not posted   |
|              | are posted first, and the result lists each                               |
| posting      | `sla.posting`: in generations, one executor to each                       |
| what is left | the invoice's obligation: its latest revision read, then the statement,   |
|              | and its next revision claimed on that evidence, both read again when      |
|              | another settlement claims first                                           |
| supervisor   | spawned once for each episode of the obligation, from its opening or its  |
|              | reopening, while it is unsettled                                          |

Each result carries the balances after it (cash applied, cash unapplied, invoice open), the
obligation's revision and its episode's supervisor. A refusal by the credit's mandate, or by the
positive-amount policy, alone, is the result `Denied`; any other refusal is raised.
"""

from datetime import date, timedelta
from decimal import Decimal
from functools import partial
from typing import Annotated, Any, Literal, assert_never

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from effective.api import Effect, claim_ledger, read_ledger, step
from effective.domain import CallTool
from effective.govern import Refusal, Unbound
from effective.govern import Refused as Governed
from effective.keys import Index, Name, Subject, compose_key
from effective.ops import LedgerRow, Named
from effective.spawning import spawn_child

from .ar import ERP, key_of, performed, statement
from .erp.port import (
    RESULTS,
    Applied,
    Apply,
    ErpResult,
    Posted,
    PostMemo,
    Refused,
    Reverse,
    Statement,
    Unapplied,
    Unapply,
)
from .qtc.collect import FractionalCents, Supervision
from .qtc.events import Remittance, statement_evidence
from .qtc.obligation import (
    Obligation,
    StaleObligation,
    State,
    head,
    opened,
    revision_of,
    written,
)
from .saga import Compensated, Completed, Leg, LegKind, Outcome, Unlanded, saga
from .saga import Ended as SagaEnded
from .sla import claim as chain
from .sla import posting
from .sla.authority import APPROVE_CREDIT, POSITIVE
from .sla.contract import Cents, Contract, Telemetry, amount, entitlement

AR = "accounts-receivable"
"""The office that opens what an invoice still owes."""

SUPERVISOR, SUPERVISED = "obligation-supervisor", "obligation-supervised"
"""The ledger kinds of who spawns an obligation's supervisor, and of the task it spawned."""


class Billed(BaseModel):
    """The invoice a settlement is against, as the firm issued it."""

    model_config = ConfigDict(frozen=True)

    id: str
    issued: date
    due: date
    amount: Annotated[Cents, Field(gt=0)]


class DiscountTerm(BaseModel):
    """`percent` off the invoice when it is paid within `days` of its issue."""

    model_config = ConfigDict(frozen=True)

    percent: Annotated[int, Field(ge=0, le=100)]
    days: Annotated[int, Field(ge=0)]


class PaidInFull(BaseModel):
    request: Literal["paid-in-full"] = "paid-in-full"
    invoice: Billed
    remittance: Remittance


class EarlyPaymentDiscount(BaseModel):
    request: Literal["early-payment-discount"] = "early-payment-discount"
    invoice: Billed
    remittance: Remittance
    term: DiscountTerm


class SlaFiling(BaseModel):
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
    earlier: tuple[EarlierPosting, ...] = ()
    """Credits admitted earlier that this settlement posted, or tried to, before its own."""


class Settled(Ended):
    """Nothing asked, or the credit admitted, approved and posted."""

    result: Literal["settled"] = "settled"
    credit: chain.Credit | None = None
    memo: str | None = None
    discount: Cents = 0
    discount_refused: str | None = None
    """Why the term's discount, taken, was not applied and its memo reversed."""


class Denied(Ended):
    """The credit refused by its mandate's ruler, or as moving no money: the cash applied, no
    credit, what the statement shows left open."""

    result: Literal["denied"] = "denied"
    policy: str
    reason: str
    ruler: str | None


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
    executor holds it. The admission stands, and a later settlement posts it."""

    result: Literal["unposted"] = "unposted"
    credit: chain.Credit
    generation: int
    reason: str
    held_by: str | None = None


type Result = Annotated[
    Settled | Denied | AlreadyGranted | Exhausted | Contended | Unposted,
    Field(discriminator="result"),
]


class Settlement(BaseModel):
    """How a settlement is run: who it acts as, the chain's retry limit, and how its obligation
    is supervised."""

    model_config = ConfigDict(frozen=True)

    executor: str
    """The run that settles: the posting generations it executes are its own."""
    proposer: str
    """Who proposes a filing's credit, whom its mandate's ruler must not be."""
    attempts: Annotated[int, Field(ge=1)]
    supervision: Supervision
    remitted: Annotated[int, Field(ge=0)]
    """How many of the invoice's remittances the firm has read, this one included."""


def _cash(invoice: str, remittance: Remittance) -> Effect[Cents]:
    """Apply the remittance to `invoice`, once by the payment: what it has left unmatched."""
    fact = Named(compose_key(t"settle-cash:{Subject(invoice)},{Subject(remittance.payment)}"))
    call = CallTool(
        name=ERP,
        args=Apply(entry=remittance.payment, invoice=invoice).model_dump(mode="json"),
        result_schema=dict,
    )
    answer: ErpResult = RESULTS.validate_python(
        (yield from step("apply-cash", call, idempotency_key=fact))
    )
    match answer:
        case Applied(residual=residual):
            return _cents(invoice, residual)
        case Posted() | Unapplied() | Statement() | Refused() as unexpected:
            raise CashUnapplied(invoice, remittance.payment, str(unexpected))
        case unreachable:
            assert_never(unreachable)


def _cents(invoice: str, dollars: Decimal) -> Cents:
    held = dollars * 100
    if held != held.to_integral_value():
        raise FractionalCents(invoice, dollars)
    return int(held)


class CashUnapplied(RuntimeError):
    """The ERP did not apply a remittance to its invoice."""

    def __init__(self, invoice: str, payment: str, answer: str) -> None:
        super().__init__(invoice, payment, answer)
        self.invoice, self.payment, self.answer = invoice, payment, answer

    def __str__(self) -> str:
        return f"{self.payment} was not applied to {self.invoice}: {self.answer}"


def _discount(request: EarlyPaymentDiscount) -> Effect[dict[str, Any]]:
    """The term's discount, when the remittance arrived within the term and pays the discounted
    balance: a memo and its application to the invoice, keyed by the invoice, compensated
    together when either is refused."""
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
        return performed("discount-memo", memo, fact("memo"))

    def reverse(landed: Any) -> Effect[Outcome]:
        undo = Reverse(entry=str(landed["memo"]), reason="the discount was not applied")
        return performed("reverse-discount", undo, fact("reverse"))

    def apply(attempt: int, landed: Any) -> Effect[Outcome]:
        applied = Apply(entry=str(landed["memo"]), invoice=invoice.id)
        return performed("apply-discount", applied, fact("apply"))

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
        case Completed():
            return {"discount": cents}
        case Compensated(reason=reason):
            return {"discount": 0, "discount_refused": reason}
        case Unlanded():
            raise CashUnapplied(invoice.id, "the discount", str(outcome))
        case unreachable:
            assert_never(unreachable)


def _discounted(invoice: str, leg: str) -> Named:
    return Named(compose_key(t"settle-discount:{Name(leg)},{Subject(invoice)}"))


def _credited(request: SlaFiling, settlement: Settlement) -> Effect[dict[str, Any]]:
    """The filing's credit, as the fields of its result: its posting, or what the chain and the
    gate answered instead."""
    earlier: list[EarlierPosting] = []
    for credit in (yield from _unposted(request.claim)):
        retried = yield from _posting(credit, request, settlement)
        memo, generation = retried.get("memo"), int(retried.get("generation", 0))
        earlier.append(EarlierPosting(credit=credit, generation=generation, memo=memo))
        if retried["result"] != "settled":
            return retried | {"earlier": tuple(earlier)}
    return (yield from _admitted(request, settlement)) | {"earlier": tuple(earlier)}


def _admitted(request: SlaFiling, settlement: Settlement) -> Effect[dict[str, Any]]:
    """The filing admitted on its chain, and its credit posted."""
    found = entitlement(request.contract, request.telemetry)
    try:
        admission: (
            chain.Credit | chain.Exhausted | chain.AlreadyGranted | chain.Contended
        ) = yield from chain.admitted(
            request.claim,
            found,
            request.recipient,
            settlement.proposer,
            request.claimant,
            attempts=settlement.attempts,
        )
    except Unbound:
        # A ruling on another effect is no denial: the credit changed under it.
        raise
    except Governed as refused:
        match refused.refusals:
            case (Refusal(policy=policy, reason=reason, by=by),) if policy in (
                APPROVE_CREDIT,
                POSITIVE,
            ):
                return {"result": "denied", "policy": policy, "reason": reason, "ruler": by}
            case _:
                raise
    match admission:
        case chain.Credit() as credit:
            return (yield from _posting(credit, request, settlement))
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
        credit = chain.Credit.model_validate(
            {k: v for k, v in row.items() if k in chain.Credit.model_fields}
        )
        if not (yield from _completed(credit)):
            found.append(credit)
        revision += 1
    return found


def _completed(credit: chain.Credit) -> Effect[bool]:
    generation = 0
    while (ending := (yield from read_ledger(posting.ended_of(credit, generation)))) is not None:
        if ending.get("ending") == "completed":
            return True
        generation += 1
    return False


def _posting(
    credit: chain.Credit, request: SlaFiling, settlement: Settlement
) -> Effect[dict[str, Any]]:
    day = request.remittance.received if request.remittance else request.invoice.issued
    answer: posting.CreditPosted | posting.Unposted | posting.InFlight = yield from posting.posted(
        credit, day.isoformat(), executor=settlement.executor
    )
    match answer:
        case posting.CreditPosted(memo=memo, generation=generation):
            return {"result": "settled", "credit": credit, "memo": memo, "generation": generation}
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
                "reason": "another executor holds the posting",
                "held_by": executor,
            }
        case unreachable:
            assert_never(unreachable)


def _revised(obligation: Obligation, read: Statement, owed: Cents, note: str) -> Obligation | None:
    """The obligation's next revision on what the statement shows, or `None` when its state
    leaves the balance to its supervisor or nothing changed."""
    evidence = statement_evidence(read)
    match obligation.state:
        case State.OPEN if owed == 0:
            return obligation.discharged(obligation.office, 0, evidence, note, {})
        case State.OPEN if owed != obligation.owed:
            return obligation.observed(obligation.office, owed, evidence, note, {})
        case State.DISCHARGED if owed > 0:
            return obligation.reopened(obligation.office, owed, evidence, note, {})
        case State.OPEN | State.DISCHARGED | State.OFFERED | State.WRITTEN_OFF | State.BREACHED:
            return None
        case unreachable:
            assert_never(unreachable)


def _owed(invoice: Billed, note: str, attempts: int) -> Effect[tuple[Obligation, Cents]]:
    """The invoice's obligation after this settlement, and what the statement shows owed: the
    latest revision read first and the statement after it, so the evidence is never older than
    the revision it moves; an opening, or a revision another settlement claims first, sends both
    to be read again, at most `attempts` times."""
    for _ in range(attempts):
        latest = yield from head(invoice.id)
        read = yield from statement(invoice.id)
        owed = _cents(invoice.id, read.owed)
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
                continue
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


def _episode(id: str) -> Effect[int]:
    """How many times the obligation reopened after it was settled: its current episode."""
    episode, revision, before = 0, 0, None
    while (row := (yield from read_ledger(revision_of(id, revision)))) is not None:
        state = State(row["state"])
        if before is not None and _settled_state(before) and state == State.OPEN:
            episode += 1
        before, revision = state, revision + 1
    return episode


def _settled_state(state: State) -> bool:
    match state:
        case State.DISCHARGED | State.WRITTEN_OFF | State.BREACHED:
            return True
        case State.OPEN | State.OFFERED:
            return False
        case unreachable:
            assert_never(unreachable)


def _supervisor(
    obligation: Obligation, invoice: Billed, settlement: Settlement
) -> Effect[str | None]:
    """The task supervising the obligation's current episode: spawned by the first settlement
    that finds the episode unsettled, and read back by every later one."""
    episode = Index((yield from _episode(obligation.id)))
    supervised = compose_key(
        t"obligation-supervised:{Subject(obligation.id)},episode={episode:default=0}"
    )
    if (spawned := (yield from read_ledger(supervised))) is not None:
        return str(spawned["task"])
    if obligation.state not in (State.OPEN, State.OFFERED):
        return None
    held = yield from claim_ledger(
        LedgerRow(
            event_id=compose_key(
                t"obligation-supervisor:{Subject(obligation.id)},episode={episode:default=0}"
            ),
            kind=SUPERVISOR,
            obligation=obligation.id,
            executor=settlement.executor,
        )
    )
    if held["executor"] != settlement.executor:
        return None
    child = yield from spawn_child(
        "collect",
        "collect",
        {
            "obligation": obligation.id,
            "invoice": invoice.id,
            "remitted": settlement.remitted,
            "supervision": settlement.supervision.model_dump(mode="json"),
        },
    )
    yield from claim_ledger(
        LedgerRow(
            event_id=supervised, kind=SUPERVISED, obligation=obligation.id, task=str(child.task_id)
        )
    )
    return str(child.task_id)


def settle_cash(request: Request, settlement: Settlement) -> Effect[Result]:
    """Settle `request`'s cash against its invoice, its discount or its credit, and what is left
    as the invoice's obligation."""
    invoice, remittance = request.invoice, request.remittance
    unapplied = 0 if remittance is None else (yield from _cash(invoice.id, remittance))
    applied = 0 if remittance is None else remittance.amount - unapplied
    match request:
        case PaidInFull():
            fields: dict[str, Any] = {"result": "settled"}
        case EarlyPaymentDiscount():
            fields = {"result": "settled"} | (yield from _discount(request))
        case SlaFiling():
            fields = yield from _credited(request, settlement)
        case unreachable:
            assert_never(unreachable)
    obligation, owed = yield from _owed(invoice, str(fields["result"]), settlement.attempts)
    collector = yield from _supervisor(obligation, invoice, settlement)
    balances = Balances(applied=applied, unapplied=unapplied, open=owed)
    ended = fields | {"balances": balances, "obligation": obligation, "collector": collector}
    return RESULT.validate_python(ended)


RESULT: TypeAdapter[Result] = TypeAdapter(Result)
