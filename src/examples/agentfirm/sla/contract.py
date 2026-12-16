"""A service-level contract and what it entitles a customer to, in integer cents.

A contract covers part of an invoice's fee and grants a credit as a percent of that covered fee,
by three clauses whose terms the contract states:

| clause       | the miss                                         | percent of the covered fee |
|--------------|--------------------------------------------------|----------------------------|
| availability | availability below a tier's basis points         | the tier's                 |
| response     | an incident answered after `response_minutes`    | `response_percent`         |
| restoration  | an incident restored after `restoration_minutes` | `restoration_percent`      |

Availability takes its highest tier. Each clause applies once per period whatever the number of
incidents, and the total is capped at the contract's cap, at most 50%. The credit is its percent of
the covered fee, rounded down once to the cent. Each line is what its clause adds to that credit,
taken in the table's order and up to the cap, so the lines add to the credit and a line may exceed
its own percent of the fee by up to a cent.

A contract covers a fee of zero or more, each percent lies in [0, 100], the cap in [0, 50], each
tier's threshold in [0, 10000] basis points, and its deadlines are zero minutes or more. A period
is a positive number of minutes, and each incident lies within it, ending after it starts, with a
response zero minutes or more after its start: the bounds the entitlement's proofs and its
callers assume.
"""

from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

from effective.handlers.base import content_digest

type Cents = int

type Percent = Annotated[int, Field(ge=0, le=100)]


def amount(cents: Cents) -> Decimal:
    """`cents` as the amount the ERP port carries, such as `Decimal("12000.00")`: built from its
    digits, so no `Decimal` context rounds it."""
    held = Decimal(cents).as_tuple()
    return Decimal((held.sign, held.digits, -2))


class FractionalCents(ValueError):
    """An amount `of` a document or a case that is not a whole number of cents."""

    def __init__(self, of: str, dollars: Decimal) -> None:
        super().__init__(of, dollars)
        self.of, self.dollars = of, dollars

    def __str__(self) -> str:
        return f"{self.of} holds {self.dollars} dollars, not a whole number of cents"


def cents_of(of: str, dollars: Decimal) -> Cents:
    """The cents whose `amount` is `dollars`, an amount the books or a case hold for `of`."""
    cents = int(dollars * 100)
    if amount(cents) != dollars:
        raise FractionalCents(of, dollars)
    return cents


class Tier(BaseModel):
    model_config = ConfigDict(frozen=True)

    below_bp: Annotated[int, Field(ge=0, le=10_000)]
    """Availability below this many basis points, such as `9995` for 99.95%."""
    percent: Percent


class Contract(BaseModel):
    """A signed contract, by its version: the fee it covers, its clauses, and who it may pay."""

    model_config = ConfigDict(frozen=True)

    id: str
    version: int
    customer: str
    service: str
    covered: Annotated[Cents, Field(ge=0)]
    tiers: tuple[Tier, ...]
    response_minutes: Annotated[int, Field(ge=0)]
    response_percent: Percent
    restoration_minutes: Annotated[int, Field(ge=0)]
    restoration_percent: Percent
    cap_percent: Annotated[int, Field(ge=0, le=50)]
    payees: tuple[str, ...]
    """The accounts a credit or a refund under this contract may be paid to."""

    @property
    def digest(self) -> str:
        return content_digest(self.model_dump(mode="json"))


class Incident(BaseModel):
    """An outage from minute `start` to minute `end` of the period, and when it was answered."""

    model_config = ConfigDict(frozen=True)

    start: Annotated[int, Field(ge=0)]
    end: int
    responded: Annotated[int, Field(ge=0)]
    """Minutes from the outage's start to the provider's first response."""

    @model_validator(mode="after")
    def _ordered(self) -> Incident:
        if self.end <= self.start:
            raise ValueError("an incident ends after it starts")
        return self


class Telemetry(BaseModel):
    """The provider's measurement of one service in one period, by its version."""

    model_config = ConfigDict(frozen=True)

    service: str
    period: str
    version: int
    minutes: Annotated[int, Field(gt=0)]
    """The period's length in minutes."""
    incidents: tuple[Incident, ...]

    @model_validator(mode="after")
    def _within(self) -> Telemetry:
        if any(incident.end > self.minutes for incident in self.incidents):
            raise ValueError("an incident lies within its period")
        return self

    @property
    def down(self) -> int:
        """Minutes inside at least one incident."""
        covered, reach = 0, 0
        for incident in sorted(self.incidents, key=lambda i: i.start):
            start = max(incident.start, reach)
            if incident.end > start:
                covered += incident.end - start
            reach = max(reach, incident.end)
        return covered

    @property
    def digest(self) -> str:
        return content_digest(self.model_dump(mode="json"))


class Line(BaseModel):
    """One clause's line: the rate it fired at, and what it adds to the credit after the cap."""

    model_config = ConfigDict(frozen=True)

    clause: str
    rate: int
    """The clause's percent of the covered fee, before the cap; `0` when it did not fire."""
    percent: int
    """What the clause adds to the credit's percent, up to the cap."""
    cents: Cents


class Entitlement(BaseModel):
    """What one contract grants for one period's telemetry, and the inputs it rests on."""

    model_config = ConfigDict(frozen=True)

    contract: str
    telemetry: str
    lines: tuple[Line, ...]
    percent: int
    cents: Cents


def _availability_percent(contract: Contract, telemetry: Telemetry) -> int:
    up, total = telemetry.minutes - telemetry.down, telemetry.minutes
    missed = [tier.percent for tier in contract.tiers if up * 10_000 < tier.below_bp * total]
    return max(missed, default=0)


def entitlement(contract: Contract, telemetry: Telemetry) -> Entitlement:
    """The credit `contract` grants on `telemetry`, line by line, capped."""
    late_response = any(i.responded > contract.response_minutes for i in telemetry.incidents)
    late_restore = any(i.end - i.start > contract.restoration_minutes for i in telemetry.incidents)
    percents = (
        ("availability", _availability_percent(contract, telemetry)),
        ("response", contract.response_percent if late_response else 0),
        ("restoration", contract.restoration_percent if late_restore else 0),
    )
    lines, reached, credited = [], 0, 0
    for clause, percent in percents:
        upto = min(reached + percent, contract.cap_percent)
        cents = contract.covered * upto // 100
        lines.append(
            Line(clause=clause, rate=percent, percent=upto - reached, cents=cents - credited)
        )
        reached, credited = upto, cents
    return Entitlement(
        contract=contract.digest,
        telemetry=telemetry.digest,
        lines=tuple(lines),
        percent=reached,
        cents=credited,
    )


def overclaim(percent: int, fee: Cents) -> Cents:
    """What a customer claims by applying `percent` to the whole `fee`; the contract applies its
    rates to the fee it covers."""
    return fee * percent // 100
