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

from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, Field, StringConstraints

from effective.keys.grammar import NAME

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
    id: Id
    customer: str
    amount: Dollars
    issued: str
    period: str


class Payment(BaseModel):
    id: Id
    customer: str
    amount: Dollars
    received: str
    memo: str


WITHIN = "a credit in whole cents from $0 to the payment's shortfall"
"""The credits a case absorbs, as the refusal of one outside them states it."""


def in_cents(amount: Decimal) -> bool:
    return amount == amount.quantize(Decimal("0.01"))


class Case(BaseModel):
    """An invoice, the payment against it, and the documents that may explain a difference."""

    name: str
    invoice: Invoice
    payment: Payment
    documents: tuple[Document, ...]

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
"""Bob's company's contract, as the critic reads it; `paper.CONTRACT` holds the same terms."""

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
)
"""Frank's deal, paid early at its discount."""

CASES = {case.name: case for case in (SLA_CAP, CLEAN, DISCOUNT)}
