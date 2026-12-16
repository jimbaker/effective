"""The accounts-receivable cases: an invoice, the payment against it, and the documents that may
explain a difference.

They are the paper's month: Bob's company's short payment, and the month's other two customers.

| case       | invoice  | paid     | what explains the gap                                    |
|------------|----------|----------|----------------------------------------------------------|
| `clean`    | $50,000  | $50,000  | nothing: Erin's payment matches                          |
| `discount` | $20,000  | $19,600  | Frank's contract's 2/10 net 30 discount, paid on day 7   |
| `sla-cap`  | $100,000 | $70,000  | Bob's company deducted $30,000; its contract grants      |
|            |          |          | $12,000                                                  |
"""

from datetime import date
from decimal import Decimal
from typing import Annotated, Protocol, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

from effective.command import Refusal
from effective.keys.grammar import NAME
from effective.nouns import OPERATOR, Noun
from effective.operating import QueueOptions, RunRequestRecord

from .sla.contract import Contract, Incident, Telemetry, Tier

type Id = Annotated[str, StringConstraints(pattern=NAME.pattern)]
"""A document's id as a name in the key grammar, since the firm's keys name the documents."""

type Dollars = Annotated[Decimal, Field(decimal_places=2, allow_inf_nan=False)]
"""An amount in whole cents, as the books keep it."""


class Document(BaseModel):
    """One piece of evidence a resolution may cite, by `id`."""

    id: str
    kind: str
    text: str


class Invoice(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: Id
    customer: str
    amount: Dollars
    issued: str
    period: str


class Payment(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: Id
    customer: str
    amount: Dollars
    received: str
    memo: str


WITHIN = "a credit in whole cents from $0 to the payment's shortfall"
"""The credits a case absorbs, as the refusal of one outside them states it."""


def in_cents(amount: Decimal) -> bool:
    return amount == amount.quantize(Decimal("0.01"))


class DiscountTerm(BaseModel):
    """`percent` off the invoice when it is paid within `days` of its issue."""

    model_config = ConfigDict(frozen=True)

    percent: Annotated[int, Field(ge=0, le=100)]
    days: Annotated[int, Field(ge=0)]


class SlaTerms(BaseModel):
    """A service-level contract and the period's telemetry it is measured against."""

    model_config = ConfigDict(frozen=True)

    contract: Contract
    telemetry: Telemetry

    @model_validator(mode="after")
    def _payable(self) -> Self:
        if not self.contract.payees:
            raise ValueError("a contract the firm settles under names whom its credits are paid")
        return self


class Terms(BaseModel):
    """What the firm's own records hold of a case: the day its invoice falls due, and the
    structured terms its settlement is computed from. A model reads the documents; money is
    computed from these."""

    model_config = ConfigDict(frozen=True)

    due: date
    sla: SlaTerms | None = None
    discount: DiscountTerm | None = None

    @model_validator(mode="after")
    def _one(self) -> Self:
        if self.sla is not None and self.discount is not None:
            raise ValueError("a case settles under service-level terms or a discount, not both")
        return self


BANKED = frozenset({"name", "invoice", "payment", "documents"})
"""The fields a banked review's scenario is identified by: the case's name, and the invoice, the
payment and the documents a model is shown. `terms` is the firm's; no model reads it, and a review
does not depend on it."""


class Case(BaseModel):
    """An invoice, the payment against it, the documents that may explain a difference, and the
    terms the firm settles it under."""

    model_config = ConfigDict(frozen=True)

    name: str
    invoice: Invoice
    payment: Payment
    documents: tuple[Document, ...]
    terms: Terms | None = None

    @model_validator(mode="after")
    def _one_customer(self) -> Self:
        """Refuse a contract with a customer other than the invoice's: the credit it grants would
        be posted to one customer and paid to another. A payment from another customer is an
        exception the firm's model explains, so it is a case."""
        match self.terms:
            case Terms(sla=SlaTerms(contract=contract)) if (
                contract.customer != self.invoice.customer
            ):
                raise ValueError("a case's contract is with the customer its invoice bills")
            case _:
                return self

    @property
    def gap(self) -> Decimal:
        return self.invoice.amount - self.payment.amount

    def absorbs(self, credit: Decimal) -> bool:
        """Whether `credit` is `WITHIN` a shortfall in whole cents, so a memo for it closes no
        more than the shortfall. A validated case's shortfall is always in whole cents; the clause
        refuses a case built past validation, by `model_copy`."""
        return in_cents(self.gap) and in_cents(credit) and 0 <= credit <= self.gap

    def cited(self, id: str) -> bool:
        return any(document.id == id for document in self.documents)


class Untermed(ValueError):
    """A case whose terms the firm's records do not hold, which no request can be made from."""

    def __init__(self, case: str) -> None:
        super().__init__(case)
        self.case = case

    def __str__(self) -> str:
        return f"the case {self.case} holds no terms to settle it under"


BOB_MSA = Document(
    id="MSA-BOB",
    kind="contract",
    text="""Master Services Agreement MSA-BOB, version 3, between the provider and Bob's company,
effective 2026-01-01.
3.1 Fees. Customer pays a monthly fee of $100,000, invoiced on the first of the month. Of it,
$40,000 is the fee for the managed API service, the covered fee, to which section 5 applies.
3.2 Payment terms. Net 30.
5.1 Availability. If the API service's availability in a month is below 99.95%, Customer receives
a credit of 10% of the covered fee; below 99.9%, 25%; below 99%, 50%. Only the highest of these
applies.
5.2 Response. If any incident in a month is first responded to more than 15 minutes after it
begins, Customer receives, once for that month, a further credit of 5% of the covered fee.
5.3 Restoration. If any incident in a month is not restored within 8 hours, Customer receives,
once for that month, a further credit of 10% of the covered fee.
5.4 Cap. Credits for a month do not exceed 50% of the covered fee. Credits are paid to account
acct:bob-operating and are Customer's sole remedy for the service levels in section 5.
5.5 Set-off. Customer may not withhold or set off any amount except a credit due under section
5.""",
)
"""Bob's company's contract, as the critic reads it; `BOB_CONTRACT` holds the same terms."""

BOB_CONTRACT = Contract(
    id="MSA-BOB",
    version=3,
    customer="bob",
    service="api",
    covered=4_000_000,
    tiers=(
        Tier(below_bp=9995, percent=10),
        Tier(below_bp=9990, percent=25),
        Tier(below_bp=9900, percent=50),
    ),
    response_minutes=15,
    response_percent=5,
    restoration_minutes=8 * 60,
    restoration_percent=10,
    cap_percent=50,
    payees=("acct:bob-operating",),
)
"""Bob's company's contract as the firm's contract records hold it."""

MONTH = 720 * 60
"""A 30-day month in minutes."""
SEPTEMBER_14 = 13 * 24 * 60 + 2 * 60
"""02:00 UTC on September 14, in minutes from the start of September."""

BOB_OUTAGE = Telemetry(
    service="api",
    period="sep-2026",
    version=1,
    minutes=MONTH,
    incidents=(Incident(start=SEPTEMBER_14, end=SEPTEMBER_14 + 6 * 60, responded=40),),
)
"""The outage of September 14, 02:00 to 08:00 UTC, as the service records hold it."""

SLA_CAP = Case(
    name="sla-cap",
    invoice=Invoice(
        id="INV-BOB-2026-09",
        customer="bob",
        amount=Decimal("100000.00"),
        issued="2026-09-01",
        period="2026-09",
    ),
    payment=Payment(
        id="PAY-BOB-70",
        customer="bob",
        amount=Decimal("70000.00"),
        received="2026-09-28",
        memo="INV-BOB-2026-09 less SLA credit",
    ),
    documents=(
        BOB_MSA,
        Document(
            id="CRM-BOB-0926",
            kind="crm-note",
            text="""2026-09-26, from Carol, procurement manager at Bob's company: Paying
INV-BOB-2026-09 at $70,000. We are deducting $30,000, 30% of the monthly fee, for the September 14
outage. Please confirm the credit memo.""",
        ),
        Document(
            id="TCK-BOB-914",
            kind="ticket",
            text="""Incident 2026-09-14, API service unavailable 02:00 to 08:00 UTC (6h00m). First
response 02:40 UTC. Restored 08:00 UTC. Root cause: a failed storage migration.""",
        ),
    ),
    terms=Terms(due=date(2026, 10, 1), sla=SlaTerms(contract=BOB_CONTRACT, telemetry=BOB_OUTAGE)),
)
"""Bob's company's short payment: $70,000 against $100,000, the $30,000 deducted as a credit."""

CLEAN = Case(
    name="clean",
    invoice=Invoice(
        id="INV-ERIN-2026-09",
        customer="erin",
        amount=Decimal("50000.00"),
        issued="2026-09-01",
        period="2026-09",
    ),
    payment=Payment(
        id="PAY-ERIN-50",
        customer="erin",
        amount=Decimal("50000.00"),
        received="2026-09-20",
        memo="INV-ERIN-2026-09",
    ),
    documents=(),
    terms=Terms(due=date(2026, 10, 1)),
)
"""Erin's deal, paid in full."""

DISCOUNT = Case(
    name="discount",
    invoice=Invoice(
        id="INV-FRANK-2026-09",
        customer="frank",
        amount=Decimal("20000.00"),
        issued="2026-09-01",
        period="2026-09",
    ),
    payment=Payment(
        id="PAY-FRANK-196",
        customer="frank",
        amount=Decimal("19600.00"),
        received="2026-09-08",
        memo="INV-FRANK-2026-09 less 2% early payment",
    ),
    documents=(
        Document(
            id="MSA-FRANK",
            kind="contract",
            text="""3.2 Payment terms. 2/10 net 30: Customer may deduct 2% of an invoice paid
within 10 days of its issue date.""",
        ),
    ),
    terms=Terms(due=date(2026, 10, 1), discount=DiscountTerm(percent=2, days=10)),
)
"""Frank's deal, paid early at its discount."""

CASES = {case.name: case for case in (SLA_CAP, CLEAN, DISCOUNT)}


class Requests(Protocol):
    """What writes the request to resolve a case: the deployment, whose books the case opens in."""

    def requested(self, store: str, case: str, *, queue: str) -> RunRequestRecord | Refusal:
        """The request to resolve `case` on `store`, or why the books would not open it."""
        ...


case = Noun("case", "request the firm's cases", takes=(Requests,))


class Requesting(QueueOptions):
    """The case requested."""

    case: str = "sla-cap"
    """The case: `clean`, `discount`, or `sla-cap`."""

    @field_validator("case")
    @classmethod
    def _known(cls, case: str) -> str:
        if case not in CASES:
            raise PydanticCustomError(
                "unknown_case",
                "name one of the firm's cases: {cases}",
                {"cases": ", ".join(sorted(CASES))},
            )
        return case


@case.verb(
    "case request",
    acts=True,
    resumes=False,
    positional=("case",),
    roles=(OPERATOR,),
)
def request(chosen: Requesting, firm: Requests) -> list[RunRequestRecord] | Refusal:
    """Write a case as a request `run start -` reads.

    Opens the case in the deployment's books, and pins the request to the firm's knowledge as
    the store now keeps it. The request names its key, so a request sent twice starts one run."""
    found = firm.requested(chosen.store, chosen.case, queue=chosen.queue)
    return found if isinstance(found, Refusal) else [found]
