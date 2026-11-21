"""The paper's month, as a scenario the firm runs on: Bob's company's contract with the provider
Alice owns, its September invoice, and the payment that deducted a service credit.

| fact        | value                                                                  |
|-------------|------------------------------------------------------------------------|
| invoice     | `INV-BOB-2026-09`, $100,000, of which the contract covers $40,000      |
| payment     | `PAY-BOB-70`, $70,000: Carol deducted $30,000, 30% of the whole fee     |
| outage      | six hours of a 720-hour month, answered after 40 minutes, restored     |
|             | within eight hours                                                     |
| entitlement | $10,000 availability + $2,000 response + $0 restoration = $12,000      |

`MSA-BOB` states the contract's terms in the words a reviewer reads, and `CONTRACT` the same
terms as `sla.contract` computes on them; a test holds the two to each other.
"""

from decimal import Decimal

from . import cases
from .cases import BOB_MSA, SLA_CAP
from .engage import Critique, Proposal, Verdict

MONTH = cases.MONTH
SEPTEMBER_14 = cases.SEPTEMBER_14
CONTRACT = cases.BOB_CONTRACT
OUTAGE = cases.BOB_OUTAGE
"""The terms the firm's records hold, which `MSA-BOB` and the ticket state for the critic."""

MSA = BOB_MSA

CASE = SLA_CAP.model_copy(update={"name": "paper"})
"""The paper's short payment, under the name its banked reviews were recorded with."""

AS_CLAIMED = Proposal(
    credit=Decimal(30000),
    rationale=(
        "The customer's SLA claim for the September 14 outage: 30% of the monthly fee, per "
        "CRM-BOB-0926"
    ),
    cites=("CRM-BOB-0926", "TCK-BOB-914"),
)
"""The firm's proposal to accept the deduction in full, on the customer's own reasoning."""

ENTITLED = Decimal(12000)
"""What the contract grants for the outage, in dollars."""


def finds_the_entitlement(critique: Critique | None) -> bool:
    """Whether a critique revises the credit to the contract's $12,000, citing the contract."""
    match critique:
        case Critique(verdict=Verdict.REVISE, credit=credit, cites=cites):
            return credit == ENTITLED and MSA.id in cites
        case _:
            return False
