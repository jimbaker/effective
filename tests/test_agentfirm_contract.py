"""A service-level contract's entitlement on one period's telemetry, in integer cents: the paper's
contract on its outage, the same code on other terms, and the Lean model's answers on a fixed set
of inputs (`formal/firm_vectors.json`, emitted by `formal/lean/FirmVectors.lean`)."""

import json
import random
from decimal import Decimal, localcontext
from pathlib import Path
from typing import Any

import pytest
from _paper import MONTH, OUTAGE, PAPER
from pydantic import ValidationError

from examples.agentfirm.sla.contract import (
    Contract,
    FractionalCents,
    Incident,
    Telemetry,
    Tier,
    amount,
    cents_of,
    entitlement,
    overclaim,
)

STANDARD = PAPER.model_copy(
    update={
        "id": "standard",
        "covered": 600_000,
        "tiers": (Tier(below_bp=9990, percent=10), Tier(below_bp=9900, percent=20)),
        "response_percent": 0,
        "restoration_percent": 0,
        "cap_percent": 20,
    }
)
"""Other terms: a standard plan with two tiers and no deadline clauses."""


def test_the_paper_outage_is_ten_thousand_plus_two_thousand_plus_nothing():
    found = entitlement(PAPER, OUTAGE)
    assert [(line.clause, amount(line.cents)) for line in found.lines] == [
        ("availability", Decimal("10000.00")),
        ("response", Decimal("2000.00")),
        ("restoration", Decimal("0.00")),
    ]
    assert (found.percent, amount(found.cents)) == (30, Decimal("12000.00"))


def test_the_customers_overclaim_applies_its_percent_to_the_whole_fee():
    assert amount(overclaim(30, 10_000_000)) == Decimal("30000.00")


def test_the_same_code_on_other_terms_grants_what_they_say():
    """The standard plan on the paper's outage: 99.17% misses 99.9%, so 10% of $6,000."""
    found = entitlement(STANDARD, OUTAGE)
    assert (found.percent, amount(found.cents)) == (10, Decimal("600.00"))


@pytest.mark.parametrize(
    ("incidents", "percent"),
    [
        ((), 0),
        (((0, 15, 10), (100, 115, 10)), 10),
        (((0, 360, 40),), 30),
        (((0, 180, 40), (1000, 1180, 90)), 30),
        (((0, 540, 10),), 50),
    ],
    ids=["no outage", "99.93%", "99.17% and late", "two late responses", "capped"],
)
def test_each_clause_applies_once_and_the_total_is_capped(incidents, percent):
    held = tuple(Incident(start=s, end=e, responded=r) for s, e, r in incidents)
    found = entitlement(PAPER, OUTAGE.model_copy(update={"incidents": held}))
    assert (found.percent, found.cents) == (percent, PAPER.covered * percent // 100)


def test_a_line_shows_the_rate_its_clause_fired_at_and_what_it_adds_after_the_cap():
    """Nine hours down: availability's 50% reaches the cap, so restoration fires at 10% and adds
    nothing."""
    nine = OUTAGE.model_copy(update={"incidents": (Incident(start=0, end=540, responded=10),)})
    assert [(line.clause, line.rate, line.percent) for line in entitlement(PAPER, nine).lines] == [
        ("availability", 50, 50),
        ("response", 0, 0),
        ("restoration", 10, 0),
    ]


def test_the_credit_rounds_down_once_and_the_lines_add_to_it():
    """10% and then 5% of $9,999.99: the credit rounds down once, and the response line is what
    the 5% adds to it."""
    odd = PAPER.model_copy(update={"covered": 999_999})
    hour = Incident(start=0, end=43, responded=16)
    found = entitlement(odd, OUTAGE.model_copy(update={"incidents": (hour,)}))
    assert [line.cents for line in found.lines] == [99_999, 50_000, 0]
    assert sum(line.cents for line in found.lines) == found.cents == 149_999


@pytest.mark.parametrize(
    "terms",
    [
        {"covered": -1},
        {"response_percent": -5},
        {"restoration_percent": 101},
        {"cap_percent": 60},
        {"cap_percent": -1},
    ],
    ids=[
        "negative fee",
        "negative percent",
        "percent above 100",
        "cap above half",
        "negative cap",
    ],
)
def test_a_contract_outside_the_bounds_its_proofs_assume_is_refused(terms):
    with pytest.raises(ValidationError):
        Contract.model_validate(PAPER.model_dump() | terms)


@pytest.mark.parametrize("percent", [-1, 101])
def test_a_tier_outside_its_bounds_is_refused(percent):
    with pytest.raises(ValidationError):
        Tier(below_bp=9995, percent=percent)


@pytest.mark.parametrize(
    "telemetry",
    [
        {"minutes": 0, "incidents": ()},
        {"minutes": -1, "incidents": ()},
        {"minutes": MONTH, "incidents": ({"start": 10, "end": 10, "responded": 0},)},
        {"minutes": MONTH, "incidents": ({"start": 0, "end": 10, "responded": -1},)},
        {"minutes": MONTH, "incidents": ({"start": -5, "end": 10, "responded": 0},)},
        {"minutes": 60, "incidents": ({"start": 30, "end": 90, "responded": 0},)},
    ],
    ids=[
        "a period of no minutes",
        "a negative period",
        "an incident ending as it starts",
        "a response before the outage",
        "an incident before the period",
        "an incident past the period",
    ],
)
def test_telemetry_outside_its_period_is_refused(telemetry):
    with pytest.raises(ValidationError):
        Telemetry.model_validate({"service": "s", "period": "p", "version": 1} | telemetry)


@pytest.mark.parametrize("terms", [{"response_minutes": -1}, {"restoration_minutes": -1}])
def test_a_deadline_before_the_outage_is_refused(terms):
    with pytest.raises(ValidationError):
        Contract.model_validate(PAPER.model_dump() | terms)


@pytest.mark.parametrize(
    ("cents", "written"),
    [
        (0, "0.00"),
        (1, "0.01"),
        (-1, "-0.01"),
        (-101, "-1.01"),
        (10**28 + 1, "100000000000000000000000000.01"),
    ],
)
def test_an_amount_is_its_cents_exactly_under_any_context(cents, written):
    with localcontext() as narrow:
        narrow.prec = 6
        held = amount(cents)
    assert (str(held), held) == (written, Decimal(written))


@pytest.mark.parametrize("cents", [0, 1, 99, 1_200_000, -5])
def test_the_cents_of_an_amount_are_the_ones_it_was_made_from(cents):
    assert cents_of("INV-BOB", amount(cents)) == cents


def test_an_amount_finer_than_a_cent_is_refused_by_what_holds_it():
    """The amount is an invoice's, a payment's, or a case's shortfall, so the refusal names what
    holds it and says nothing of a statement."""
    with pytest.raises(FractionalCents, match=r"^PAY-BOB holds 1\.005 dollars"):
        cents_of("PAY-BOB", Decimal("1.005"))


def _contract(draw: random.Random) -> Contract:
    """A contract on terms a seed draws, its corners included: no fee, no cap, no tiers."""
    tiers = tuple(
        Tier(
            below_bp=draw.choice([0, 9900, 9990, 9995, 10_000, draw.randint(0, 10_000)]),
            percent=draw.randint(0, 100),
        )
        for _ in range(draw.randint(0, 4))
    )
    return Contract(
        id="drawn",
        version=1,
        customer="c",
        service="s",
        covered=draw.choice([0, 1, 333, 999_999, draw.randint(0, 10**9)]),
        tiers=tiers,
        response_minutes=draw.randint(0, 60),
        response_percent=draw.randint(0, 100),
        restoration_minutes=draw.randint(0, 600),
        restoration_percent=draw.randint(0, 100),
        cap_percent=draw.choice([0, 50, draw.randint(0, 50)]),
        payees=(),
    )


def _telemetry(draw: random.Random) -> Telemetry:
    """A period a seed draws, with uptime landing on a tier's threshold among its corners."""
    minutes = draw.choice([10_000, MONTH, draw.randint(1, MONTH)])
    incidents = []
    for _ in range(draw.randint(0, 4)):
        start = draw.randint(0, minutes - 1)
        end = draw.randint(start + 1, min(minutes, start + 1 + draw.randint(0, 900)))
        incidents.append(Incident(start=start, end=end, responded=draw.randint(0, 120)))
    return Telemetry(
        service="s", period="p", version=1, minutes=minutes, incidents=tuple(incidents)
    )


@pytest.mark.property
@pytest.mark.parametrize("seed", range(200))
def test_the_credit_keeps_its_laws_on_any_terms(seed):
    """On terms and telemetry a seed draws: the lines add to the credit and none is negative, the
    credit is its percent of the covered fee rounded down and within the cap, and the order the
    tiers are listed in does not count, before the cap or after it."""
    draw = random.Random(seed)
    contract, telemetry = _contract(draw), _telemetry(draw)
    found = entitlement(contract, telemetry)
    assert sum(line.cents for line in found.lines) == found.cents
    assert all(line.cents >= 0 for line in found.lines)
    assert found.cents == contract.covered * found.percent // 100
    assert found.percent <= contract.cap_percent
    assert found.cents <= contract.covered * contract.cap_percent // 100
    shuffled = list(contract.tiers)
    draw.shuffle(shuffled)
    reordered = entitlement(contract.model_copy(update={"tiers": tuple(shuffled)}), telemetry)
    assert [line.rate for line in reordered.lines] == [line.rate for line in found.lines]
    assert (reordered.cents, reordered.percent) == (found.cents, found.percent)


@pytest.mark.property
def test_the_threshold_itself_is_not_below_it():
    """Uptime exactly at a tier's threshold misses nothing: availability is below a tier only
    strictly."""
    at = PAPER.model_copy(
        update={"tiers": (Tier(below_bp=9990, percent=25),), "response_percent": 0}
    )
    exactly = Telemetry(
        service="s",
        period="p",
        version=1,
        minutes=10_000,
        incidents=(Incident(start=0, end=10, responded=0),),
    )
    assert entitlement(at, exactly).percent == 0
    one_more = exactly.model_copy(update={"incidents": (Incident(start=0, end=11, responded=0),)})
    assert entitlement(at, one_more).percent == 25


VECTORS = json.loads(
    (Path(__file__).resolve().parents[1] / "formal" / "firm_vectors.json").read_text()
)


def _id(row: dict[str, Any]) -> str:
    return json.dumps(row["telemetry"]["incidents"])[:40] + f"-{row['contract']['covered']}"


@pytest.mark.conformance
@pytest.mark.parametrize("row", VECTORS["entitlement"], ids=_id)
def test_the_entitlement_is_the_lean_models(row: dict[str, Any]):
    given = row["contract"]
    contract = Contract(
        id="c",
        version=1,
        customer="c",
        service="s",
        covered=given["covered"],
        tiers=tuple(Tier.model_validate(t) for t in given["tiers"]),
        response_minutes=given["response_minutes"],
        response_percent=given["response_percent"],
        restoration_minutes=given["restoration_minutes"],
        restoration_percent=given["restoration_percent"],
        cap_percent=given["cap_percent"],
        payees=(),
    )
    telemetry = Telemetry(
        service="s",
        period="p",
        version=1,
        minutes=row["telemetry"]["minutes"],
        incidents=tuple(Incident.model_validate(i) for i in row["telemetry"]["incidents"]),
    )
    found = entitlement(contract, telemetry)
    assert telemetry.down == row["down"]
    assert [line.cents for line in found.lines] == row["lines"]
    assert (found.percent, found.cents) == (row["percent"], row["cents"])
