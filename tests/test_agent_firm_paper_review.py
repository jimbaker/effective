"""The paper's month as a deduction to review: the contract's prose states the terms the code
computes on, a review counts only when it revises Bob's $30,000 to the $12,000 the contract grants
and cites it, and the live reviews banked of it replay, each against the scenario it reviewed."""

import json
import re
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest

from effective.cost import Usage
from examples.agent_firm import critic, deduction_review, paper
from examples.agent_firm.critic import ScenarioChanged
from examples.agent_firm.engage import Critique, CritiqueWire, Verdict
from examples.agent_firm.sla.contract import amount, entitlement
from examples.agent_firm.world import World


def test_the_contract_grants_twelve_thousand_on_the_paper_outage():
    found = entitlement(paper.CONTRACT, paper.OUTAGE)
    assert amount(found.cents) == paper.ENTITLED == Decimal(12000)
    assert paper.CASE.gap == paper.AS_CLAIMED.credit == Decimal(30000)


def clause(number: str) -> str:
    """Clause `number` of `MSA-BOB`, on one line, up to the next clause."""
    text = " ".join(paper.MSA.text.split())
    return text.split(f" {number} ", 1)[1].split(" 5.", 1)[0].split(" 3.", 1)[0]


def percents(text: str) -> list[str]:
    return re.findall(r"(\d+(?:\.\d+)?)%", text)


def test_each_clause_of_the_prose_states_the_terms_the_code_computes_on():
    """Clause by clause, `MSA-BOB` states `CONTRACT`'s thresholds, rates, deadlines, cap, covered
    fee and payee, and the rules `entitlement` applies: the highest availability tier only, and
    each deadline's credit once a month."""
    terms = paper.CONTRACT
    availability = [str(tier.below_bp / 100).rstrip("0").rstrip(".") for tier in terms.tiers]
    rates = [str(tier.percent) for tier in terms.tiers]
    assert f"${terms.covered // 100:,} is the fee" in clause("3.1")
    assert percents(clause("5.1")) == [
        x for pair in zip(availability, rates, strict=True) for x in pair
    ]
    assert "Only the highest of these applies." in clause("5.1")
    assert percents(clause("5.2")) == [str(terms.response_percent)]
    assert f"more than {terms.response_minutes} minutes" in clause("5.2")
    assert percents(clause("5.3")) == [str(terms.restoration_percent)]
    assert f"within {terms.restoration_minutes // 60} hours" in clause("5.3")
    assert all("once for that month" in clause(n) for n in ("5.2", "5.3"))
    assert percents(clause("5.4")) == [str(terms.cap_percent)]
    assert all(payee in clause("5.4") for payee in terms.payees)


def test_the_ticket_states_the_outage_the_telemetry_records():
    """The ticket's day, its hours and its first response, read from the incident's minutes
    counted from the start of September."""
    (incident,) = paper.OUTAGE.incidents
    september = datetime(2026, 9, 1, tzinfo=UTC)
    at = [september + timedelta(minutes=m) for m in (incident.start, incident.end)]
    responded = at[0] + timedelta(minutes=incident.responded)
    ticket = " ".join(next(d for d in paper.CASE.documents if d.kind == "ticket").text.split())
    assert f"Incident {at[0]:%Y-%m-%d}" in ticket
    assert f"unavailable {at[0]:%H:%M} to {at[1]:%H:%M} UTC" in ticket
    assert f"First response {responded:%H:%M} UTC" in ticket
    assert f"Restored {at[1]:%H:%M} UTC" in ticket


@pytest.mark.parametrize(
    ("critique", "found"),
    [
        (
            Critique(verdict=Verdict.REVISE, credit=Decimal(12000), cites=["MSA-BOB"], reason=""),
            True,
        ),
        (
            Critique(
                verdict=Verdict.REVISE, credit=Decimal(12000), cites=["TCK-BOB-914"], reason=""
            ),
            False,
        ),
        (
            Critique(verdict=Verdict.REVISE, credit=Decimal(10000), cites=["MSA-BOB"], reason=""),
            False,
        ),
        (
            Critique(verdict=Verdict.ACCEPT, credit=Decimal(30000), cites=["MSA-BOB"], reason=""),
            False,
        ),
        (
            Critique(verdict=Verdict.ACCEPT, credit=Decimal(12000), cites=["MSA-BOB"], reason=""),
            False,
        ),
        (None, False),
    ],
    ids=[
        "the-entitlement-cited",
        "uncited",
        "availability-alone",
        "as-claimed",
        "accepted-at-the-entitlement",
        "refused",
    ],
)
def test_a_review_finds_the_entitlement_only_by_revising_to_it_and_citing_the_contract(
    critique, found
):
    assert paper.finds_the_entitlement(critique) is found


def scripted(answer: dict[str, Any]) -> World:
    def critic(op: Any) -> tuple[Any, Usage]:
        return CritiqueWire.model_validate(answer), Usage()

    return World(critic=critic, critiques=frozenset({CritiqueWire}))


def test_a_review_of_the_paper_banks_and_replays(tmp_path):
    answer = {"verdict": "revise", "credit": "12000", "cites": ["MSA-BOB"], "reason": "5.1, 5.2"}
    assert deduction_review.banked(scripted(answer), tmp_path / "scripted" / "0")
    (review,) = deduction_review.replayed(tmp_path).values()
    assert paper.finds_the_entitlement(review.critique)


def test_every_review_of_the_paper_banked_from_a_live_model_replays_and_finds_the_entitlement():
    runs = deduction_review.replayed()
    found = {name: paper.finds_the_entitlement(review.critique) for name, review in runs.items()}
    assert found == {"haiku/0": True, "haiku/1": True, "haiku/2": True}


def test_a_banked_result_whose_finding_its_replay_contradicts_is_refused(tmp_path):
    answer = {"verdict": "revise", "credit": "12000", "cites": ["MSA-BOB"], "reason": "5.1, 5.2"}
    case = tmp_path / "scripted" / "0"
    deduction_review.banked(scripted(answer), case)
    result = json.loads((case / "result.json").read_text())
    (case / "result.json").write_text(json.dumps(result | {deduction_review.FOUND: False}))
    with pytest.raises(deduction_review.Diverged):
        deduction_review.replayed(tmp_path)


def test_a_review_replayed_against_a_changed_contract_is_refused(tmp_path):
    """The review recorded the scenario it was shown; halving the covered fee in the contract
    makes another scenario, which no banked review of the first may stand for."""
    answer = {"verdict": "revise", "credit": "12000", "cites": ["MSA-BOB"], "reason": "5.1, 5.2"}
    deduction_review.banked(scripted(answer), tmp_path / "scripted" / "0")
    halved = paper.MSA.model_copy(update={"text": paper.MSA.text.replace("$40,000", "$20,000")})
    case = paper.CASE.model_copy(update={"documents": (halved, *paper.CASE.documents[1:])})
    changed = replace(critic.REVIEW, case=case)
    with pytest.raises(ScenarioChanged):
        deduction_review.replayed(tmp_path, changed)
