"""The paper's month as test data: Bob's contract and the outage it is measured against."""

from examples.agent_firm.sla.contract import Contract, Incident, Telemetry, Tier, entitlement

MONTH = 720 * 60
"""A 30-day month in minutes."""

PAPER = Contract(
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
"""The paper's contract: $40,000 of the $100,000 fee covered."""

OUTAGE = Telemetry(
    service="api",
    period="sep-2026",
    version=1,
    minutes=MONTH,
    incidents=(Incident(start=10_000, end=10_000 + 6 * 60, responded=40),),
)
"""Six hours down in a 720-hour month, answered after 40 minutes."""

ENTITLED = entitlement(PAPER, OUTAGE)
"""The paper's $12,000."""

CLAIMED = 3_000_000
"""Bob's agent's claim: 30% of the whole $100,000 fee."""
