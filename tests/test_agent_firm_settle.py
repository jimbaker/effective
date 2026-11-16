"""`settle_cash`, the firm's one settlement, pinned on the paper's month: Bob's $70,000 against
the $100,000 invoice with the $12,000 credit approved or denied, a deduction then an email claim,
a $5,000 filing repeated, a posting compensated and posted again, and the month's other two
deals, Erin's paid in full and Frank's at its early-payment discount; then two settlements of one
invoice at once, an obligation reopened, and a discount refused or not earned. The ERP is the
scripted Odoo; the gate holds the credit's mandate and the positive-amount policy; Alice rules;
the engine's clock is held on the day Bob paid."""

import json
from collections.abc import Generator
from dataclasses import replace
from datetime import date
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from _month import (
    ALICE,
    BOB,
    PAID,
    Month,
    filing,
)
from _paper import ENTITLED
from pydantic import ValidationError

from effective.engines.sqlite import SqliteLedger
from effective.keys import Subject, compose_key
from effective.layers import op_layer
from effective.ops import AppendLedgerRow, LedgerRow, Named, ReadLedgerRow, WorkflowOp
from examples.agent_firm import settle as settle_module
from examples.agent_firm.ar import key_of
from examples.agent_firm.cases import (
    BOB_CONTRACT,
    BOB_OUTAGE,
    CLEAN,
    DISCOUNT,
    SLA_CAP,
    DiscountTerm,
    SlaTerms,
    Terms,
)
from examples.agent_firm.critic import REVIEW
from examples.agent_firm.erp.port import (
    Unapply,
)
from examples.agent_firm.qtc.events import Remittance, remit_event
from examples.agent_firm.qtc.obligation import State
from examples.agent_firm.settle import (
    SUPERVISOR,
    AlreadyGranted,
    Billed,
    Denied,
    EarlyPaymentDiscount,
    Exhausted,
    InFlight,
    PaidInFull,
    Settled,
    SettlementRestated,
    SlaFiling,
    Stopped,
    Unposted,
    Untermed,
    request_of,
)
from examples.agent_firm.sla.authority import APPROVE_CREDIT, POSITIVE


@pytest.fixture
def month(sqlite_app) -> Month:
    return Month(sqlite_app)


def test_the_approved_credit_leaves_eighteen_thousand_with_accounts_receivable(month):
    task = month.settle(filing("deduction"))
    month.rule(task, "approve")
    settled = Settled.model_validate(month.result(task))
    assert settled.credit is not None
    assert settled.credit.amount == ENTITLED.cents == 1_200_000
    assert settled.balances.model_dump() == {
        "applied": 7_000_000,
        "unapplied": 0,
        "open": 1_800_000,
    }
    assert (settled.obligation.office, settled.obligation.owed) == (
        "accounts-receivable",
        1_800_000,
    )
    assert settled.obligation.state == State.OPEN
    assert settled.collector is not None
    assert month.owed() == Decimal(18000)


def test_the_denied_credit_leaves_thirty_thousand_open_and_the_cash_applied(month):
    task = month.settle(filing("deduction"))
    month.rule(task, "deny")
    denied = Denied.model_validate(month.result(task))
    assert (denied.policy, denied.ruler) == (APPROVE_CREDIT, ALICE)
    assert denied.balances.model_dump() == {
        "applied": 7_000_000,
        "unapplied": 0,
        "open": 3_000_000,
    }
    assert (denied.obligation.office, denied.obligation.owed) == ("accounts-receivable", 3_000_000)
    assert denied.collector is not None
    assert month.credited() == 0


def test_a_deduction_then_an_email_claim_credits_once(month):
    first = month.settle(filing("deduction"))
    month.rule(first, "approve")
    by_email = month.settle(filing("email", paid=False), executor="run-2")
    exhausted = Exhausted.model_validate(month.result(by_email))
    assert (exhausted.entitled, exhausted.granted) == (1_200_000, 1_200_000)
    assert exhausted.collector == Settled.model_validate(month.result(first)).collector
    assert month.owed() == Decimal(18000)
    assert month.credited() == 1


def test_a_five_thousand_filing_repeated_credits_nothing_more(month):
    first = month.settle(filing("email", claimed=500_000, paid=False))
    month.rule(first, "approve")
    again = month.settle(filing("portal", claimed=500_000, paid=False), executor="run-2")
    already = AlreadyGranted.model_validate(month.result(again))
    assert (already.stated, already.granted) == (500_000, 500_000)
    assert month.owed() == Decimal(95000)


def test_a_compensated_posting_is_posted_again_by_the_next_settlement(sqlite_app):
    """The credit memo's application is rejected and the memo reversed; the admission stands, and
    the next settlement, an email claim of the same total, posts that credit in a new generation
    before it finds its own filing adds nothing: one net credit."""
    month = Month(sqlite_app, rejecting="sla-memo:apply-credit")
    first = month.settle(filing("deduction"))
    month.rule(first, "approve")
    unposted = Unposted.model_validate(month.result(first))
    assert (unposted.generation, unposted.credit.amount) == (0, 1_200_000)
    assert month.owed() == Decimal(30000)
    later = month.settle(filing("email", paid=False), executor="run-2")
    exhausted = Exhausted.model_validate(month.result(later))
    assert exhausted.granted == 1_200_000, "the email adds nothing to what was admitted"
    assert (exhausted.obligation.revision, exhausted.obligation.owed) == (1, 1_800_000)
    assert month.owed() == Decimal(18000)
    assert month.credited() == 1
    assert month.endings() == [(0, "compensated"), (1, "completed")]
    (posted,) = exhausted.earlier
    assert (posted.credit, posted.generation) == (unposted.credit, 1)
    assert posted.memo is not None


def test_a_filing_of_nothing_is_refused_before_anyone_is_asked(month):
    task = month.settle(filing("email", claimed=0, paid=False))
    denied = Denied.model_validate(month.result(task))
    assert (denied.policy, denied.ruler) == (POSITIVE, None)
    assert [p for p in month.app.parked() if p.task_id == task] == []


def test_erins_deal_paid_in_full_is_discharged_and_needs_no_supervisor(month):
    erin = Billed(
        id="INV-ERIN-2026-09", issued=date(2026, 9, 1), due=date(2026, 10, 1), amount=5_000_000
    )
    paid = Remittance(
        payment="PAY-ERIN-50", amount=5_000_000, received=date(2026, 9, 20), advice=""
    )
    month.issue(erin)
    month.receive(paid)
    settled = Settled.model_validate(
        month.result(month.settle(PaidInFull(invoice=erin, remittance=paid)))
    )
    assert settled.balances.model_dump() == {"applied": 5_000_000, "unapplied": 0, "open": 0}
    assert (settled.obligation.state, settled.collector) == (State.DISCHARGED, None)


@pytest.mark.parametrize(
    ("received", "discount", "open"),
    [
        (date(2026, 9, 8), 40_000, 0),
        (date(2026, 9, 11), 40_000, 0),
        (date(2026, 9, 12), 0, 40_000),
    ],
    ids=["within-ten-days", "on-the-tenth-day", "the-day-after-the-term"],
)
def test_franks_early_payment_takes_its_discount_only_within_the_term(
    month, received, discount, open
):
    frank = Billed(
        id="INV-FRANK-2026-09", issued=date(2026, 9, 1), due=date(2026, 10, 1), amount=2_000_000
    )
    paid = Remittance(payment="PAY-FRANK-196", amount=1_960_000, received=received, advice="")
    month.issue(frank)
    month.receive(paid)
    request = EarlyPaymentDiscount(
        invoice=frank, remittance=paid, term=DiscountTerm(percent=2, days=10)
    )
    settled = Settled.model_validate(month.result(month.settle(request)))
    assert (settled.discount, settled.balances.open) == (discount, open)
    assert month.owed(frank.id) == Decimal(open) / 100


def test_an_overpayment_leaves_its_excess_unapplied(month):
    erin = Billed(
        id="INV-ERIN-2026-09", issued=date(2026, 9, 1), due=date(2026, 10, 1), amount=5_000_000
    )
    paid = Remittance(
        payment="PAY-ERIN-505", amount=5_050_000, received=date(2026, 9, 20), advice=""
    )
    month.issue(erin)
    month.receive(paid)
    settled = Settled.model_validate(
        month.result(month.settle(PaidInFull(invoice=erin, remittance=paid)))
    )
    assert settled.balances.model_dump() == {"applied": 5_000_000, "unapplied": 50_000, "open": 0}


def test_a_supervisor_another_settlement_holds_is_not_spawned_again(month):
    """Another settlement claimed the obligation's supervisor and has not yet recorded the task
    it spawned: this settlement spawns none, and reports none."""
    SqliteLedger(month.app.conn, "run-0", month.app.write_lock).append(
        LedgerRow(
            event_id=compose_key(t"obligation-supervisor:{Subject(BOB.id)}"),
            kind=SUPERVISOR,
            obligation=BOB.id,
            executor="run-0",
        )
    )
    task = month.settle(filing("deduction"))
    month.rule(task, "deny")
    assert Denied.model_validate(month.result(task)).collector is None
    spawned = month.app.conn.execute("SELECT count(*) FROM tasks WHERE name = 'collect'")
    assert spawned.fetchone()[0] == 0


def test_a_settlement_never_moves_the_obligation_on_a_statement_older_than_it(month):
    """Bob's $70,000 and his last $30,000 settle at once: the $30,000 settles completely as the
    $70,000's settlement reads the obligation, so the $70,000's must read the statement after
    that, and leaves the invoice discharged."""
    rest = Remittance(
        payment="PAY-BOB-30", amount=3_000_000, received=date(2026, 9, 29), advice=""
    )
    month.receive(rest)
    ran: list[Any] = []

    @op_layer
    def the_rest_settles_first(op: WorkflowOp) -> Generator[WorkflowOp, Any, Any]:
        match op:
            case ReadLedgerRow(event_id=key) if key.stored().startswith("obligation:") and not ran:
                ran.append(month.inline(PaidInFull(invoice=BOB, remittance=rest), "run-2"))
            case _:
                pass
        return (yield op)

    first = Settled.model_validate(
        month.inline(PaidInFull(invoice=BOB, remittance=PAID), "run-1", (the_rest_settles_first,))
    )
    assert ran
    assert first.obligation.state == State.DISCHARGED
    assert month.owed() == 0


def test_a_reopened_obligation_gets_a_supervisor_of_its_own(month):
    """The denied credit leaves $30,000 to a supervisor, which collects it and ends. A chargeback
    unapplies that payment, and an email claim's settlement reopens the obligation for what is
    left after its credit: a new supervisor, live, takes it."""
    task = month.settle(filing("deduction"))
    month.rule(task, "deny")
    first = Denied.model_validate(month.result(task)).collector
    assert first is not None
    rest = Remittance(
        payment="PAY-BOB-30", amount=3_000_000, received=date(2026, 9, 29), advice=""
    )
    month.receive(rest)
    month.app.emit_event(remit_event(BOB.id, 1), rest.model_dump(mode="json"))
    month.app.run_until_result(UUID(first))
    assert month.result(UUID(first))["settled"] is True
    applied = Named(compose_key(t"collect:{Subject(BOB.id)},{Subject(rest.payment)}"))
    month.erp.perform(
        Unapply(entry=rest.payment, invoice=BOB.id, undoes=key_of(applied)), "chargeback"
    )
    again = month.settle(filing("email", paid=False), executor="run-2", remitted=2)
    month.rule(again, "approve")
    reopened = Settled.model_validate(month.result(again))
    assert (reopened.obligation.state, reopened.obligation.owed) == (State.OPEN, 1_800_000)
    assert reopened.collector not in (None, first)
    live = month.app.run_until_result(UUID(str(reopened.collector)))
    assert live is not None
    assert live.state == "waiting"


def test_a_discount_whose_application_is_refused_is_reversed_and_left_owed(sqlite_app):
    month = Month(sqlite_app, rejecting="settle-discount:apply")
    frank, paid = _frank(date(2026, 9, 8), 1_960_000)
    month.issue(frank)
    month.receive(paid)
    request = EarlyPaymentDiscount(
        invoice=frank, remittance=paid, term=DiscountTerm(percent=2, days=10)
    )
    settled = Settled.model_validate(month.result(month.settle(request)))
    assert (settled.discount, settled.balances.open) == (0, 40_000)
    assert settled.discount_refused == "the invoice is closed for the period"
    assert month.owed(frank.id) == Decimal(400)


def test_a_payment_short_of_the_discounted_balance_earns_no_discount(month):
    frank, paid = _frank(date(2026, 9, 8), 100)
    month.issue(frank)
    month.receive(paid)
    request = EarlyPaymentDiscount(
        invoice=frank, remittance=paid, term=DiscountTerm(percent=2, days=10)
    )
    settled = Settled.model_validate(month.result(month.settle(request)))
    assert (settled.discount, settled.balances.open) == (0, 1_999_900)


def _frank(received: date, cents: int) -> tuple[Billed, Remittance]:
    frank = Billed(
        id="INV-FRANK-2026-09", issued=date(2026, 9, 1), due=date(2026, 10, 1), amount=2_000_000
    )
    return frank, Remittance(payment="PAY-FRANK-1", amount=cents, received=received, advice="")


def ledger(month: Month) -> list[tuple[str, str]]:
    return list(month.app.conn.execute("SELECT kind, payload FROM ledger ORDER BY seq"))


def kinds(month: Month) -> list[str]:
    rows = month.app.conn.execute(
        "SELECT kind FROM ledger WHERE kind LIKE 'settlement%' ORDER BY seq"
    )
    return [row[0] for row in rows]


def test_a_settlement_records_its_opening_its_attempt_and_its_ending(month):
    task = month.settle(filing("deduction"))
    month.rule(task, "approve")
    first = Settled.model_validate(month.result(task))
    assert (first.attempt, first.final) == (0, True)
    assert kinds(month) == [
        "settlement-opened",
        "settlement-attempt",
        "settlement-attempt-ended",
        "settlement-ended",
    ]
    rows = ledger(month)
    again = Settled.model_validate(month.result(month.settle(filing("deduction"), "run-2")))
    assert again == first, "an ended settlement answers with its ending"
    assert ledger(month) == rows, "and writes nothing"


def test_a_settlement_opened_again_with_another_request_is_refused(month):
    month.rule(month.settle(filing("deduction")), "approve")
    task = month.settle(filing("deduction", claimed=2_000_000))
    done = month.app.fetch_task_result(task)
    assert done is not None
    assert (done.state, done.failure.kind) == ("failed", SettlementRestated.__name__)


def test_the_cash_and_the_obligation_land_before_the_models_and_a_stop_leaves_them(month):
    month.decisions = [{"reason": "no usable answer"}]
    stopped = Stopped.model_validate(month.result(month.settle(filing("deduction"), decide=True)))
    assert (stopped.attempt, stopped.final) == (0, False)
    assert stopped.balances.model_dump() == {
        "applied": 7_000_000,
        "unapplied": 0,
        "open": 3_000_000,
    }
    assert (stopped.obligation.office, stopped.obligation.owed) == (
        "accounts-receivable",
        3_000_000,
    )
    assert month.obligations_seen == [1], "the obligation was on the ledger as the models ran"
    month.decisions = [{"credit": 1_200_000, "cites": ["MSA-BOB"]}]
    task = month.settle(filing("deduction"), decide=True)
    month.rule(task, "approve")
    settled = Settled.model_validate(month.result(task))
    assert (settled.attempt, settled.final) == (1, True)
    assert month.owed() == Decimal(18000)


def test_a_settlement_stopped_at_every_attempt_ends_stopped_as_dissent(month):
    month.decisions = [{"reason": "no usable answer"}] * 2
    first = Stopped.model_validate(
        month.result(month.settle(filing("deduction"), decide=True, bound=2))
    )
    last = Stopped.model_validate(
        month.result(month.settle(filing("deduction"), decide=True, bound=2))
    )
    assert [(r.attempt, r.final) for r in (first, last)] == [(0, False), (1, True)]
    ended = Stopped.model_validate(
        month.result(month.settle(filing("deduction"), decide=True, bound=2))
    )
    assert ended == last, "an ended settlement asks the models no more"


def test_a_decision_moves_no_money(month):
    """The models decide $5,000; the contract decides the credit, $12,000, and the decision is
    recorded beside it."""
    month.decisions = [{"credit": 500_000, "cites": ["CRM-BOB-0926"]}]
    task = month.settle(filing("deduction"), decide=True)
    month.rule(task, "approve")
    credited = Settled.model_validate(month.result(task)).credit
    assert credited is not None
    assert credited.amount == 1_200_000
    rows = month.app.conn.execute("SELECT payload FROM ledger WHERE kind = 'settlement-decision'")
    assert [json.loads(row[0])["credit"] for row in rows] == [500_000]


def test_a_compensated_posting_is_posted_by_the_settlements_next_attempt_without_a_decision(
    sqlite_app,
):
    month = Month(sqlite_app, rejecting="sla-memo:apply-credit")
    month.decisions = [{"credit": 1_200_000, "cites": ["MSA-BOB"]}]
    task = month.settle(filing("deduction"), decide=True)
    month.rule(task, "approve")
    unposted = Unposted.model_validate(month.result(task))
    assert (unposted.attempt, unposted.final) == (0, False)
    later = Settled.model_validate(
        month.result(month.settle(filing("deduction"), "run-2", decide=True))
    )
    assert (later.attempt, later.credit) == (1, unposted.credit)
    assert month.decisions == [], "no second decision was asked"
    assert month.owed() == Decimal(18000)
    assert month.endings() == [(0, "compensated"), (1, "completed")]


def held_by_another(month: Month, request: Any, n: int = 0) -> None:
    """Another run claims `request`'s attempt `n`, and has not ended it."""
    row = LedgerRow(
        event_id=settle_module._attempt_key(request, n),
        kind="settlement-attempt",
        executor="run-0",
        token="another-run",
    )
    SqliteLedger(month.app.conn, "run-0", month.app.write_lock).append(row)


def test_an_attempt_another_run_holds_is_reported_in_flight_and_nothing_is_done(month):
    held_by_another(month, filing("deduction"))
    held = InFlight.model_validate(month.result(month.settle(filing("deduction"))))
    assert (held.held_by, held.final) == ("run-0", False)
    assert month.owed() == Decimal(100000), "the owner applies the cash, not this run"
    spawned = month.app.conn.execute("SELECT count(*) FROM tasks WHERE name = 'collect'")
    assert spawned.fetchone()[0] == 0


def test_another_task_under_the_same_executor_is_not_the_attempts_owner(month):
    """The owner parks at the credit's approval; a second task under the same executor's name
    finds the attempt held by the owner's run, and does nothing."""
    month.decisions = [{"credit": 1_200_000, "cites": ["MSA-BOB"]}]
    owner = month.settle(filing("deduction"), decide=True)
    other = InFlight.model_validate(month.result(month.settle(filing("deduction"), decide=True)))
    assert other.held_by == "run-1"
    month.rule(owner, "approve")
    assert Settled.model_validate(month.result(owner)).final


def test_a_terminal_attempt_ending_ends_the_settlement_and_opens_no_other(sqlite_app):
    """The worker dies after the attempt's terminal ending and before the settlement's, and is not
    retried: the next run ends the settlement from that ending, and opens no other attempt."""
    died: list[str] = []

    @op_layer
    def dies_before_the_ending(op: WorkflowOp) -> Generator[WorkflowOp, Any, Any]:
        match op:
            case AppendLedgerRow(row=row) if row.kind == "settlement-ended" and not died:
                died.append(row.kind)
                raise Crash(row.kind)
            case _:
                return (yield op)

    month = Month(sqlite_app, layers=(dies_before_the_ending,))
    task = month.settle(filing("deduction"), max_attempts=1)
    month.rule(task, "approve")
    assert died
    failed = month.app.fetch_task_result(task)
    assert failed is not None
    assert failed.state == "failed", "the dying run is not retried"
    settled = Settled.model_validate(month.result(month.settle(filing("deduction"), "run-2")))
    assert (settled.attempt, settled.final) == (0, True)
    assert kinds(month).count("settlement-attempt") == 1
    assert kinds(month).count("settlement-ended") == 1


def test_the_settings_a_settlement_opened_with_govern_its_later_attempts(month):
    month.decisions = [{"reason": "no usable answer"}] * 2
    month.settle(filing("deduction"), decide=True, bound=2)
    later = month.result(month.settle(filing("deduction"), decide=True, bound=100))
    assert Stopped.model_validate(later).final, "the bound it opened with is two"


def test_a_filing_by_email_is_its_own_settlement_whatever_its_claimant_is_called(month):
    denied = month.settle(filing("deduction"))
    month.rule(denied, "deny")
    by_email = filing("email", paid=False).model_copy(update={"claimant": PAID.payment})
    task = month.settle(by_email, "run-2")
    month.rule(task, "approve")
    assert Settled.model_validate(month.result(task)).credit is not None


def test_an_earlier_credit_posted_again_still_leaves_the_filing_its_own_admission(sqlite_app):
    """A $6,000 deduction's credit compensates. An email claiming $30,000 posts it first, and it
    compensates again; the email's next attempt posts it, then admits the $6,000 still due, so the
    invoice owes $18,000."""
    month = Month(sqlite_app, rejecting="sla-memo:apply-credit", rejections=2)
    first = month.settle(filing("deduction", claimed=600_000))
    month.rule(first, "approve")
    assert Unposted.model_validate(month.result(first)).credit.amount == 600_000
    month.decisions = [{"credit": 1_200_000, "cites": ["MSA-BOB"]}]
    email = month.settle(filing("email", paid=False), "run-2", decide=True)
    pending = Unposted.model_validate(month.result(email))
    assert (pending.pending, pending.final) == (True, False)
    later = month.settle(filing("email", paid=False), "run-3", decide=True)
    month.rule(later, "approve")
    settled = Settled.model_validate(month.result(later))
    assert settled.credit is not None
    assert settled.credit.amount == 600_000
    assert month.owed() == Decimal(18000)
    assert month.decisions == [], "the email's decision was asked once, in its first attempt"


class Crash(Exception):
    """The worker died."""


def test_a_settlement_interrupted_between_its_cash_and_its_obligation_recovers_both(sqlite_app):
    """The worker dies as the obligation is first written, after the cash: the engine runs the
    task again, its executor's, which resumes the attempt, writes the obligation, and settles."""
    died: list[str] = []

    @op_layer
    def dies_at_the_obligation(op: WorkflowOp) -> Generator[WorkflowOp, Any, Any]:
        match op:
            case AppendLedgerRow(row=row) if row.kind == "obligation" and not died:
                died.append(row.kind)
                raise Crash(row.kind)
            case _:
                return (yield op)

    month = Month(sqlite_app, layers=(dies_at_the_obligation,))
    task = month.settle(filing("deduction"))
    assert died, "the worker died at the obligation"
    month.rule(task, "approve")
    assert Settled.model_validate(month.result(task)).obligation.owed == 1_800_000
    assert month.owed() == Decimal(18000)


def test_an_attempt_interrupted_after_its_claim_is_resumed_by_the_engines_retry(sqlite_app):
    """The worker dies after the attempt is claimed and its decision recorded: the retry is the
    same run, so it owns the attempt, reads the decision it recorded, and settles."""
    died: list[str] = []

    @op_layer
    def dies_after_the_decision(op: WorkflowOp) -> Generator[WorkflowOp, Any, Any]:
        result = yield op
        match op:
            case AppendLedgerRow(row=row) if row.kind == "settlement-decision" and not died:
                died.append(row.kind)
                raise Crash(row.kind)
            case _:
                return result

    month = Month(sqlite_app, layers=(dies_after_the_decision,))
    month.decisions = [{"credit": 1_200_000, "cites": ["MSA-BOB"]}]
    task = month.settle(filing("deduction"), decide=True)
    assert died
    month.rule(task, "approve")
    assert Settled.model_validate(month.result(task)).attempt == 0
    assert month.decisions == [], "the models were asked once"


def test_bobs_case_is_a_filing_by_deduction_of_its_gap_under_its_contract():
    request = request_of(SLA_CAP, "run-1")
    assert isinstance(request, SlaFiling)
    assert request.claim.model_dump() == {
        "customer": "bob",
        "service": "api",
        "period": "sep-2026",
        "invoice": "INV-BOB-2026-09",
        "channel": "deduction",
        "claimed": 3_000_000,
    }
    assert (request.recipient, request.claimant) == ("acct:bob-operating", "run-1")
    assert (request.contract, request.telemetry) == (BOB_CONTRACT, BOB_OUTAGE)
    assert request.invoice.model_dump() == {
        "id": "INV-BOB-2026-09",
        "issued": date(2026, 9, 1),
        "due": date(2026, 10, 1),
        "amount": 10_000_000,
    }
    assert request.remittance is not None
    assert request.remittance.model_dump() == {
        "payment": "PAY-BOB-70",
        "amount": 7_000_000,
        "received": date(2026, 9, 28),
        "advice": "INV-BOB-2026-09 less SLA credit",
    }


@pytest.mark.parametrize(
    ("case", "kind"),
    [(CLEAN, PaidInFull), (DISCOUNT, EarlyPaymentDiscount)],
    ids=["erins-payment-in-full", "franks-early-payment"],
)
def test_erins_and_franks_cases_are_their_own_requests(case, kind):
    assert type(request_of(case, "run-1")) is kind


def test_frank_takes_his_two_percent_from_his_terms(month):
    frank = request_of(DISCOUNT, "run-1")
    assert isinstance(frank, EarlyPaymentDiscount)
    month.issue(frank.invoice)
    month.receive(frank.remittance)
    settled = Settled.model_validate(month.result(month.settle(frank)))
    assert (settled.discount, settled.balances.open) == (40_000, 0)


def test_bobs_case_settles_from_its_request_as_the_paper_says(month):
    task = month.settle(request_of(SLA_CAP, "run-1"))
    month.rule(task, "approve")
    settled = Settled.model_validate(month.result(task))
    assert (settled.credit is not None, settled.balances.open) == (True, 1_800_000)
    assert month.owed() == Decimal(18000)


def test_a_case_without_terms_makes_no_request():
    with pytest.raises(Untermed):
        request_of(SLA_CAP.model_copy(update={"terms": None}), "run-1")


def test_a_case_settles_under_service_levels_or_a_discount_not_both():
    with pytest.raises(ValidationError):
        Terms(
            due=date(2026, 10, 1),
            sla=SLA_CAP.terms.sla if SLA_CAP.terms else None,
            discount=DiscountTerm(percent=2, days=10),
        )


def test_service_level_terms_name_whom_their_credits_are_paid():
    unpayable = BOB_CONTRACT.model_copy(update={"payees": ()})
    with pytest.raises(ValidationError):
        SlaTerms(contract=unpayable, telemetry=BOB_OUTAGE)


@pytest.mark.parametrize(
    ("change", "same"),
    [
        (lambda case: case.model_copy(update={"documents": case.documents[:-1]}), False),
        (
            lambda case: case.model_copy(
                update={"invoice": case.invoice.model_copy(update={"issued": "2026-09-02"})}
            ),
            False,
        ),
        (
            lambda case: case.model_copy(
                update={"terms": case.terms.model_copy(update={"due": date(2026, 11, 1)})}
            ),
            True,
        ),
    ],
    ids=["a-document-a-model-reads", "the-invoice-a-model-reads", "the-firms-terms"],
)
def test_a_reviews_scenario_changes_with_what_a_model_reads_and_not_with_the_terms(change, same):
    changed = replace(REVIEW, case=change(REVIEW.case))
    assert (changed.digest == REVIEW.digest) is same
