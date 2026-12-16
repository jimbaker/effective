"""A resolution on `settle_cash`, on the paper's month: the cash applied and the obligation
recorded before the firm's model or its critic is asked, the models' decision recorded beside the
credit the contract computes, and a case with nothing to decide settled asking no model."""

import json
from datetime import timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from _month import BOB, POLICIES, SUPERVISION, Month

from effective.cost import Usage
from examples.agentfirm.assembly import Policies
from examples.agentfirm.cases import CLEAN, DISCOUNT, SLA_CAP
from examples.agentfirm.engage import REPAIRS, CritiqueWire, Proposal
from examples.agentfirm.paper import AS_CLAIMED
from examples.agentfirm.qtc.collect import WRITE_OFF
from examples.agentfirm.qtc.events import midnight
from examples.agentfirm.settle import (
    DECISION,
    Denied,
    EarlyPaymentDiscount,
    PaidInFull,
    Settled,
    Stopped,
    request_of,
)
from examples.agentfirm.sla.authority import POSITIVE

CAPPED = {"verdict": "revise", "credit": "12000", "cites": ["MSA-BOB"], "reason": "5.1, 5.2"}
"""The critic's reading of the paper's contract: 25% and 5% of the covered fee."""
BELOW = Proposal(credit=Decimal(5000), rationale="the outage's hours alone", cites=("MSA-BOB",))
"""A proposal below what the contract grants."""


def scripted(proposal: Proposal, critique: dict[str, Any] = CAPPED) -> dict[str, Any]:
    """The firm's model answering every ask with `proposal`, and its critic with `critique`."""
    return {
        "llm": lambda op: proposal,
        "critic": lambda op: (CritiqueWire.model_validate(critique), Usage()),
        "critiques": frozenset({CritiqueWire}),
    }


def decisions(month: Month) -> list[dict[str, Any]]:
    rows = month.app.conn.execute("SELECT payload FROM ledger WHERE kind = ?", (DECISION,))
    return [json.loads(payload) for (payload,) in rows]


def obligations(month: Month) -> list[dict[str, Any]]:
    rows = month.app.conn.execute("SELECT payload FROM ledger WHERE kind = 'obligation'")
    return [json.loads(payload) for (payload,) in rows]


def requests(month: Month) -> list[dict[str, Any]]:
    """The detail of each approval request the run announced."""
    rows = month.app.conn.execute("SELECT payload FROM ledger WHERE kind = 'approval_requested'")
    return [detail for (payload,) in rows for detail in json.loads(payload)["detail"]]


@pytest.mark.parametrize(
    ("proposal", "critic", "decided"),
    [
        (AS_CLAIMED, True, 1_200_000),
        (AS_CLAIMED, False, 3_000_000),
        (BELOW, False, 500_000),
    ],
    ids=["the-critic", "no-critic-as-deducted", "no-critic-below-the-entitlement"],
)
def test_the_contract_credits_twelve_thousand_whatever_the_models_decide(
    sqlite_app, proposal, critic, decided
):
    month = Month(sqlite_app, models=scripted(proposal))
    task = month.resolve(SLA_CAP, critic=critic)
    month.decide(task, "approve")
    settled = Settled.model_validate(month.result(task))
    assert settled.credit is not None
    assert (settled.credit.amount, settled.balances.open) == (1_200_000, 1_800_000)
    assert [row["credit"] for row in decisions(month)] == [decided]
    assert month.owed() == Decimal(18000)


def test_the_models_are_asked_once_the_cash_is_applied_and_the_obligation_recorded(sqlite_app):
    seen: list[tuple[str, Decimal, list[tuple[str, int, str]]]] = []

    def observed(model: str) -> list[tuple[str, int, str]]:
        held = [(row["subject"], row["owed"], row["office"]) for row in obligations(month)]
        seen.append((model, month.owed(), held))
        return held

    def proposer(op: Any) -> Proposal:
        observed("proposer")
        return AS_CLAIMED

    def critic(op: Any) -> tuple[CritiqueWire, Usage]:
        observed("critic")
        return CritiqueWire.model_validate(CAPPED), Usage()

    month = Month(sqlite_app, models=scripted(AS_CLAIMED) | {"llm": proposer, "critic": critic})
    month.decide(month.resolve(SLA_CAP), "approve")
    recorded = [(SLA_CAP.invoice.id, 3_000_000, "accounts-receivable")]
    assert seen == [
        ("proposer", Decimal(30000), recorded),
        ("critic", Decimal(30000), recorded),
    ]


def test_the_attempt_resumed_after_the_approval_asks_no_model_again(sqlite_app):
    month = Month(sqlite_app, models=scripted(AS_CLAIMED))
    month.decide(month.resolve(SLA_CAP), "approve")
    assert dict(month.world.asked) == {"Proposal": 1, "CritiqueWire": 1}


@pytest.mark.parametrize("asked", ["the proposal", "the critique"])
def test_a_credit_the_shortfall_cannot_absorb_stops_with_the_cash_applied(sqlite_app, asked):
    models = scripted(AS_CLAIMED)
    if asked == "the proposal":
        models = scripted(AS_CLAIMED.model_copy(update={"credit": Decimal(40000)}))
    else:
        beyond = CritiqueWire.model_validate(CAPPED | {"credit": "40000"})
        models |= {"critic": lambda op: (beyond, Usage())}
    month = Month(sqlite_app, models=models)
    stopped = Stopped.model_validate(month.result(month.resolve(SLA_CAP)))
    assert [row["reason"] for row in decisions(month)] == [stopped.reason]
    assert stopped.balances.model_dump() == {
        "applied": 7_000_000,
        "unapplied": 0,
        "open": 3_000_000,
    }
    assert (month.credited(), month.app.parked()) == (0, ())


@pytest.mark.parametrize("critic", [True, False], ids=["the-critic", "no-critic"])
def test_the_approver_reads_what_the_models_decided_beside_the_credit(sqlite_app, critic):
    month = Month(sqlite_app, models=scripted(AS_CLAIMED))
    task = month.resolve(SLA_CAP, critic=critic)
    (decision,) = decisions(month)
    (request,) = requests(month)
    assert (request["amount"], request["decided"], request["cites"]) == (
        "1200000",
        str(decision["credit"]),
        ", ".join(decision["cites"]),
    )
    month.decide(task, "approve")


@pytest.mark.parametrize(
    "paid", [Decimal(100000), Decimal("100000.01")], ids=["in-full", "a-cent-over"]
)
@pytest.mark.parametrize(
    "policies",
    [POLICIES, Policies(credit={}, write_off={})],
    ids=["an-approver", "no-approver"],
)
def test_a_filing_of_nothing_is_denied_by_the_positive_amount_policy_asking_no_model(
    sqlite_app, paid, policies
):
    month = Month(sqlite_app, models=scripted(AS_CLAIMED), policies=policies)
    payment = SLA_CAP.payment.model_copy(update={"id": "PAY-BOB-100", "amount": paid})
    case = SLA_CAP.model_copy(update={"payment": payment})
    request = request_of(case, "run-1")
    assert request.remittance is not None
    month.receive(request.remittance)
    denied = Denied.model_validate(month.result(month.resolve(case)))
    assert (denied.policy, denied.approver) == (POSITIVE, None)
    assert (dict(month.world.asked), month.app.parked(), month.credited()) == ({}, (), 0)


@pytest.mark.parametrize(
    ("case", "discount"),
    [(CLEAN, 0), (DISCOUNT, 40_000)],
    ids=["paid-in-full", "early-payment-discount"],
)
def test_a_case_with_no_credit_to_decide_settles_asking_no_model_and_nobody(
    sqlite_app, case, discount
):
    month = Month(sqlite_app, models=scripted(AS_CLAIMED))
    request = request_of(case, "run-1")
    assert isinstance(request, PaidInFull | EarlyPaymentDiscount)
    month.issue(request.invoice)
    month.receive(request.remittance)
    settled = Settled.model_validate(month.result(month.resolve(case)))
    assert (settled.discount, settled.balances.open) == (discount, 0)
    assert (dict(month.world.asked), month.app.parked()) == ({}, ())


def test_another_executor_posts_a_compensated_credit_under_the_claim_as_filed(sqlite_app):
    """Bob's credit is admitted and its memo's application refused, so run-1's attempt ends
    unposted; run-2's resolution of the same case takes the next attempt and posts the same
    credit, still filed by run-1."""
    month = Month(sqlite_app, models=scripted(AS_CLAIMED), rejecting="sla-memo:apply-credit")
    first = month.resolve(SLA_CAP, executor="run-1")
    month.decide(first, "approve")
    assert month.result(first)["result"] == "unposted"
    settled = Settled.model_validate(month.result(month.resolve(SLA_CAP, executor="run-2")))
    assert settled.credit is not None
    assert (settled.credit.claimant, settled.attempt, month.credited()) == ("run-1", 1, 1)
    assert month.owed() == Decimal(18000)


def test_another_executor_admits_a_stopped_settlements_credit_under_the_claim_as_filed(
    sqlite_app,
):
    """run-1's models give no usable decision, so its attempt ends stopped with nothing admitted;
    run-2 takes the next attempt and admits the credit, filed by run-1 as the settlement opened."""
    beyond = AS_CLAIMED.model_copy(update={"credit": Decimal(40000)})
    answers = iter([beyond] * (1 + REPAIRS))
    month = Month(
        sqlite_app, models=scripted(AS_CLAIMED) | {"llm": lambda op: next(answers, AS_CLAIMED)}
    )
    assert month.result(month.resolve(SLA_CAP, executor="run-1"))["result"] == "stopped"
    second = month.resolve(SLA_CAP, executor="run-2")
    month.decide(second, "approve")
    settled = Settled.model_validate(month.result(second))
    assert settled.credit is not None
    assert (settled.credit.claimant, settled.attempt) == ("run-1", 1)


def test_the_collector_a_resolution_spawns_asks_its_write_off_of_the_policy(sqlite_app):
    """Bob's credit approved, the $18,000 he still owes is supervised by the collector the
    settlement spawned; with no office to offer it to, at the invoice's due date the collector
    proposes writing it off, and the write-off's policy asks Alice before anything
    posts."""
    month = Month(
        sqlite_app,
        models=scripted(AS_CLAIMED),
        supervision=SUPERVISION.model_copy(update={"ladder": ()}),
    )
    task = month.resolve(SLA_CAP)
    month.decide(task, "approve")
    settled = Settled.model_validate(month.result(task))
    assert settled.collector is not None
    month.clock.advance_to(midnight(BOB.due) + timedelta(seconds=1))
    collector = UUID(settled.collector)
    month.app.run_until_result(collector)
    assert [park.task_id for park in month.app.parked()] == [collector]
    asked = month.app.conn.execute("SELECT payload FROM ledger WHERE kind = 'approval_requested'")
    assert f"[{WRITE_OFF}]" in [json.loads(payload) for (payload,) in asked][-1]["request"]
    assert month.owed() == Decimal(18000)
