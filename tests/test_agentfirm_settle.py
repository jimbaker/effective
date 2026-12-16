"""`settle_cash`, the firm's one settlement, pinned on the paper's month: Bob's $70,000 against the
$100,000 invoice with the $12,000 credit approved or denied, a deduction then an email claim, a
$5,000 filing repeated, a posting compensated and posted again, and the month's other two deals,
Erin's paid in full and Frank's at its early-payment discount; then two settlements of one invoice
at once, an obligation reopened, and a discount refused or not earned. The ERP is the scripted
Odoo; the gate holds the credit's policy and the positive-amount policy; Alice decides; the
engine's clock is held on the day Bob paid."""

import json
import threading
from collections.abc import Callable, Generator
from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Decimal
from functools import partial
from typing import Any
from uuid import UUID, uuid4

import pytest
from _cash import CONTROLLER, POLICIES, driven, fresh, settlement, world
from _month import (
    ALICE,
    BOB,
    PAID,
    Month,
    filing,
)
from _paper import ENTITLED
from pydantic import ValidationError

from effective.api import gather
from effective.domain import CallTool
from effective.engines.sqlite import SqliteLedger
from effective.keys import Segment, Subject, compose_key
from effective.layers import op_layer
from effective.ledgerread import sqlite_payloads
from effective.ops import AppendLedgerRow, LedgerRow, Named, ReadLedgerRow, Step, WorkflowOp
from effective.parked import answer
from effective.permission import REQUESTED, bindings
from examples.agentfirm import settle as settle_module
from examples.agentfirm.ar import key_of
from examples.agentfirm.assembly import register
from examples.agentfirm.cases import (
    BOB_CONTRACT,
    BOB_OUTAGE,
    CLEAN,
    DISCOUNT,
    SLA_CAP,
    Case,
    DiscountTerm,
    SlaTerms,
    Terms,
    Untermed,
)
from examples.agentfirm.critic import REVIEW
from examples.agentfirm.erp.port import (
    Apply,
    Kind,
    Unapply,
)
from examples.agentfirm.firm import Open, disposition
from examples.agentfirm.qtc import disputes
from examples.agentfirm.qtc.collect import DISPUTED, WRITE_OFF, collect
from examples.agentfirm.qtc.events import Remittance, remit_event
from examples.agentfirm.qtc.obligation import Obligation, State, head, opened, written
from examples.agentfirm.settle import (
    SUPERVISED,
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
    has_opened,
    request_of,
    settle_cash,
)
from examples.agentfirm.sla.authority import APPROVE_CREDIT, POSITIVE
from examples.agentfirm.sla.claim import CREDIT
from examples.agentfirm.sla.posting import POSTED


@pytest.fixture
def month(sqlite_app) -> Month:
    return Month(sqlite_app)


def test_the_approved_credit_leaves_eighteen_thousand_with_accounts_receivable(month):
    task = month.settle(filing("deduction"))
    month.decide(task, "approve")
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
    month.decide(task, "reject")
    denied = Denied.model_validate(month.result(task))
    assert (denied.policy, denied.approver) == (APPROVE_CREDIT, ALICE)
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
    month.decide(first, "approve")
    by_email = month.settle(filing("email", paid=False), executor="run-2")
    exhausted = Exhausted.model_validate(month.result(by_email))
    assert (exhausted.entitled, exhausted.granted) == (1_200_000, 1_200_000)
    assert exhausted.collector == Settled.model_validate(month.result(first)).collector
    assert month.owed() == Decimal(18000)
    assert month.credited() == 1


def test_a_five_thousand_filing_repeated_credits_nothing_more(month):
    first = month.settle(filing("email", claimed=500_000, paid=False))
    month.decide(first, "approve")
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
    month.decide(first, "approve")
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


def test_a_later_settlement_posts_an_earlier_credit_on_the_date_its_approval_holds(sqlite_app):
    """Alice approved the deduction's credit to post on the day Bob paid. Its application is
    rejected, and the email's settlement, which has no remittance and would date its own credit
    on the invoice's day, posts that credit again on the day Bob paid."""
    dates: list[str] = []

    @op_layer
    def memos(op: WorkflowOp) -> Generator[WorkflowOp, Any, Any]:
        match op:
            case Step(op=CallTool(name="erp", args={"op": "post-memo", "date": str(day)})):
                dates.append(day)
            case _:
                pass
        return (yield op)

    month = Month(sqlite_app, rejecting="sla-memo:apply-credit", layers=(memos,))
    first = month.settle(filing("deduction"))
    month.decide(first, "approve")
    Unposted.model_validate(month.result(first))
    later = month.settle(filing("email", paid=False), executor="run-2")
    Exhausted.model_validate(month.result(later))
    assert month.endings() == [(0, "compensated"), (1, "completed")]
    assert dates == [PAID.received.isoformat()] * 2


def test_the_credits_approver_reads_the_date_and_the_plan_it_posts_by(month):
    """Alice is asked with the day Bob paid and the digest of the plan the credit's row then
    carries."""
    task = month.settle(filing("deduction"))
    (request,) = [
        row for row in sqlite_payloads(month.app.conn, str(task)) if row["kind"] == REQUESTED
    ]
    (detail,) = request["detail"]
    month.decide(task, "approve")
    (credit,) = [
        row for row in sqlite_payloads(month.app.conn, str(task)) if row["kind"] == CREDIT
    ]
    assert (detail["dated"], detail["plan"]) == (PAID.received.isoformat(), credit["plan"])


def test_a_filing_of_nothing_is_refused_before_anyone_is_asked(month):
    task = month.settle(filing("email", claimed=0, paid=False))
    denied = Denied.model_validate(month.result(task))
    assert (denied.policy, denied.approver) == (POSITIVE, None)
    assert [p for p in month.app.parked() if p.task_id == task] == []


def test_erins_deal_paid_in_full_is_discharged_and_its_collector_only_sends_the_notice(month):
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
    assert settled.obligation.state == State.DISCHARGED
    assert settled.collector is not None
    assert month.app.run_until_result(UUID(settled.collector)).state == "completed"
    assert [sent["content"] for sent in month.world.sent] == [
        {"result": "settled", "credited": None, "discount": 0, "earlier": [], "open": 0}
    ]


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


@pytest.mark.parametrize(
    ("cents", "left"), [(2_500_000, 700_000), (3_000_000, 1_200_000)], ids=["part", "all"]
)
def test_a_credit_larger_than_what_is_owed_records_what_is_left_of_it(month, cents, left):
    """Bob pays more while his $12,000 credit waits: $25,000, which leaves room for $5,000 of it,
    or the whole $30,000, which leaves room for none. The memo stands, and what is left of it is on
    record, in the posting's row and in the settlement's result."""
    task = month.settle(filing("deduction"))
    late = Remittance(payment="PAY-LATE", amount=cents, received=date(2026, 10, 5), advice="")
    month.receive(late)
    month.erp.perform(Apply(entry=late.payment, invoice=BOB.id), "apply-late")
    month.decide(task, "approve")
    settled = Settled.model_validate(month.result(task))
    assert settled.memo is not None
    assert (settled.unapplied, settled.balances.open) == (left, 0)
    assert month.erp.residual(settled.memo) == left // 100
    memos = [entry for entry in month.erp.entries(BOB.id) if entry.kind == Kind.CREDIT_MEMO]
    assert [entry.id for entry in memos] == [settled.memo]
    rows = sqlite_payloads(month.app.conn, str(task))
    (posting,) = [row for row in rows if row["kind"] == POSTED]
    assert posting["unapplied"] == left


@pytest.mark.parametrize(
    ("cents", "left"), [(1_980_000, 20_000), (2_000_000, 40_000)], ids=["part", "all"]
)
def test_a_discount_larger_than_what_is_owed_records_what_is_left_of_it(month, cents, left):
    """Frank pays within his term: $19,800 of $20,000, which leaves room for $200 of his $400
    discount, or all of it, which leaves room for none. The discount is his either way."""
    frank, paid = _frank(date(2026, 9, 8), cents)
    month.issue(frank)
    month.receive(paid)
    request = EarlyPaymentDiscount(
        invoice=frank, remittance=paid, term=DiscountTerm(percent=2, days=10)
    )
    settled = Settled.model_validate(month.result(month.settle(request)))
    assert (settled.discount, settled.unapplied, settled.balances.open) == (40_000, left, 0)
    (memo,) = [entry for entry in month.erp.entries(frank.id) if entry.kind == Kind.CREDIT_MEMO]
    assert month.erp.residual(memo.id) == left // 100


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
    month.decide(task, "reject")
    assert Denied.model_validate(month.result(task)).collector is None
    spawned = month.app.conn.execute("SELECT count(*) FROM tasks WHERE name = 'collect'")
    assert spawned.fetchone()[0] == 0


def supervised(month: Month) -> list[dict[str, Any]]:
    """The rows recording each collector a settlement spawned, oldest first."""
    rows = month.app.conn.execute(
        "SELECT payload FROM ledger WHERE kind = ? ORDER BY seq", (SUPERVISED,)
    )
    return [json.loads(row[0]) for row in rows]


def collectors(month: Month) -> dict[str, str]:
    """Each spawned collector's task, by id, and the state it is in."""
    rows = month.app.conn.execute("SELECT task_id, state FROM tasks WHERE name = 'collect'")
    return {
        str(UUID(bytes=task) if isinstance(task, bytes) else task): state for task, state in rows
    }


def test_a_filing_waiting_on_its_approval_has_a_live_collector(month):
    """The deduction parks on Alice's approval with $30,000 open: its collector is spawned and
    waits for the next remittance until the due date."""
    task = month.settle(filing("deduction"))
    assert [p for p in month.app.parked() if p.task_id == task], "the credit waits for Alice"
    (row,) = supervised(month)
    assert collectors(month) == {row["task"]: "waiting"}


class Died(Exception):
    """The collector's worker died, and the engine had no attempt left."""


@pytest.mark.parametrize(
    ("ended", "cause"),
    [("exhausted", "levels"), ("disputed", "disputed"), ("failed", None)],
)
def test_an_ended_collector_of_an_open_obligation_is_replaced(month, ended, cause):
    """The deduction's collector ends while the credit waits for Alice, and her denial leaves
    $30,000 open: the settlement spawns a successor in its place as its attempt returns. The
    successor is the firm's own collector and watches, so the email's settlement names it and
    spawns none."""

    def collect(params: dict[str, Any], ctx: Any) -> Any:
        if cause is None:
            raise Died(params["obligation"])
        rows = month.app.conn.execute(
            "SELECT payload FROM ledger WHERE kind = 'obligation' ORDER BY seq DESC LIMIT 1"
        )
        held = Obligation.model_validate(json.loads(rows.fetchone()[0]))
        return {"settled": False, "cause": cause, "obligation": held.model_dump(mode="json")}

    month.app.register_task("collect", default_max_attempts=1)(collect)
    first = month.settle(filing("deduction"))
    month.decide(first, "reject")
    month.collected()
    later = month.settle(filing("email", paid=False), executor="run-2")
    month.decide(later, "reject")
    spawned = supervised(month)
    assert [(row.get("replaces"), row.get("ended")) for row in spawned] == [
        (None, None),
        (spawned[0]["task"], ended),
    ]
    successor = spawned[1]["task"]
    assert [Denied.model_validate(month.result(task)).collector for task in (first, later)] == [
        successor,
        successor,
    ]
    gone = "failed" if cause is None else "completed"
    assert collectors(month) == {spawned[0]["task"]: gone, successor: "waiting"}


def test_a_credit_posted_while_the_obligation_is_offered_is_left_out_of_its_write_off(month):
    """The collector offers the $30,000 up the ladder while Alice weighs the credit; her approval
    posts $12,000, and once the offers lapse the write-off it asks is of the $18,000 left."""
    task = month.settle(filing("deduction"))
    collector = UUID(supervised(month)[0]["task"])
    month.clock.advance_to(datetime(2026, 10, 2, tzinfo=UTC))
    month.app.run_until_result(collector)
    month.decide(task, "approve")
    assert Settled.model_validate(month.result(task)).obligation.state == State.OFFERED
    month.clock.advance_to(datetime(2026, 11, 15, tzinfo=UTC))
    month.app.run_until_result(collector)
    (park,) = month.app.parked()
    rows = sqlite_payloads(month.app.conn, str(collector))
    assert [row["detail"][0]["amount"] for row in rows if row["kind"] == REQUESTED] == ["1800000"]
    bound = bindings(rows, park.wake_event)
    approved = {"answers": {WRITE_OFF: {"decision": "approve", "effect": bound[WRITE_OFF]}}}
    answer(month.app, park, approved, by=Segment(ALICE))
    assert month.app.run_until_result(collector).state == "completed"
    memos = [entry.amount for entry in month.erp.entries(BOB.id) if entry.kind is Kind.CREDIT_MEMO]
    assert (memos, month.owed()) == ([Decimal(12000), Decimal(18000)], 0)


def test_two_branches_finding_one_collector_ended_spawn_one_successor(backend):
    """Two gather branches of one executor find the obligation's collector ended and reach the
    successor's claim together: one spawns and names its task, and the other names none, as it
    would for another settlement's claim."""
    tag = f"two-{uuid4().hex[:8]}"
    owed = opened(
        tag,
        tag,
        "the invoice owes nothing",
        "accounts-receivable",
        date(2026, 12, 1),
        1_800_000,
        {},
        "opened",
    )
    invoice = Billed(id=tag, issued=date(2026, 9, 1), due=date(2026, 12, 1), amount=1_800_000)
    scripted = world(backend, [])
    backend.register_body("collect", lambda params, ctx: None)

    def first(run: str) -> Any:
        yield from written(owed)
        return (yield from settle_module._supervisor(owed, invoice, settlement(run)))

    def spawned() -> list[UUID]:
        return [
            task for task, params in backend.enqueued("collect") if params["obligation"] == tag
        ]

    driven(backend, scripted, first)
    (ended,) = spawned()
    assert backend.run_until_result(ended).state == "completed"
    barrier = threading.Barrier(2)

    @op_layer
    def together(op: WorkflowOp) -> Generator[WorkflowOp, Any, Any]:
        if isinstance(op, AppendLedgerRow) and op.row.kind == SUPERVISOR:
            barrier.wait(10)
        return (yield op)

    def both(run: str) -> Any:
        claim = partial(settle_module._supervisor, owed, invoice, settlement(run))
        return (yield from gather([claim, claim]))

    run = driven(backend, scripted, both, inner=(together,))
    (_, successor) = spawned()
    assert sorted(run.result, key=str) == sorted([str(successor), None], key=str)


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
    left after its credit: a new supervisor, live, takes it, and the denied settlement, asked
    again, names it."""
    task = month.settle(filing("deduction"))
    month.decide(task, "reject")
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
    month.decide(again, "approve")
    reopened = Settled.model_validate(month.result(again))
    assert (reopened.obligation.state, reopened.obligation.owed) == (State.OPEN, 1_800_000)
    assert reopened.collector not in (None, first)
    live = month.app.run_until_result(UUID(str(reopened.collector)))
    assert live is not None
    assert live.state == "waiting"
    ended = Denied.model_validate(month.result(month.settle(filing("deduction"))))
    assert ended.collector == reopened.collector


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
    month.decide(task, "approve")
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
    month.decide(month.settle(filing("deduction")), "approve")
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
    month.decide(task, "approve")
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
    month.decide(task, "approve")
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
    month.decide(task, "approve")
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
    month.decide(owner, "approve")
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
    month.decide(task, "approve")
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
    month.decide(denied, "reject")
    by_email = filing("email", paid=False).model_copy(update={"claimant": PAID.payment})
    task = month.settle(by_email, "run-2")
    month.decide(task, "approve")
    assert Settled.model_validate(month.result(task)).credit is not None


def test_an_earlier_credit_posted_again_still_leaves_the_filing_its_own_admission(sqlite_app):
    """A $6,000 deduction's credit compensates. An email claiming $30,000 posts it first, and it
    compensates again; the email's next attempt posts it, then admits the $6,000 still due, so the
    invoice owes $18,000."""
    month = Month(sqlite_app, rejecting="sla-memo:apply-credit", rejections=2)
    first = month.settle(filing("deduction", claimed=600_000))
    month.decide(first, "approve")
    assert Unposted.model_validate(month.result(first)).credit.amount == 600_000
    month.decisions = [{"credit": 1_200_000, "cites": ["MSA-BOB"]}]
    email = month.settle(filing("email", paid=False), "run-2", decide=True)
    pending = Unposted.model_validate(month.result(email))
    assert (pending.pending, pending.final) == (True, False)
    later = month.settle(filing("email", paid=False), "run-3", decide=True)
    month.decide(later, "approve")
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
    month.decide(task, "approve")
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
    month.decide(task, "approve")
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
    month.decide(task, "approve")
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


DISAGREEING: dict[str, Callable[[SlaFiling], dict[str, Any]]] = {
    "another customer": lambda f: {"claim": f.claim.model_copy(update={"customer": "erin"})},
    "another service than the contract's": lambda f: {
        "claim": f.claim.model_copy(update={"service": "batch"}),
        "telemetry": f.telemetry.model_copy(update={"service": "batch"}),
    },
    "another service's telemetry": lambda f: {
        "telemetry": f.telemetry.model_copy(update={"service": "batch"})
    },
    "another spelling of the period": lambda f: {
        "claim": f.claim.model_copy(update={"period": "september-2026"})
    },
    "another invoice": lambda f: {"claim": f.claim.model_copy(update={"invoice": "INV-ERIN"})},
    "more than was deducted": lambda f: {
        "claim": f.claim.model_copy(update={"claimed": 3_000_001})
    },
    "a deduction from no payment": lambda f: {"remittance": None},
    "a payment claimed by email": lambda f: {
        "claim": f.claim.model_copy(update={"channel": "email"})
    },
    "an account the contract does not name": lambda f: {"recipient": "acct:mallory"},
}
"""What a filing says otherwise than the records it carries."""


@pytest.mark.adversarial
@pytest.mark.parametrize("change", DISAGREEING.values(), ids=DISAGREEING.keys())
def test_a_filing_that_disagrees_with_its_own_records_is_refused_when_it_is_made(change):
    filed = filing("deduction")
    fields = {name: getattr(filed, name) for name in SlaFiling.model_fields}
    assert SlaFiling(**fields) == filed
    with pytest.raises(ValidationError):
        SlaFiling(**fields | change(filed))


@pytest.mark.adversarial
def test_a_filing_changed_since_it_was_made_is_refused_before_the_settlement_does_anything():
    """`model_copy` checks nothing, and an opening cannot be taken back: one that held the changed
    filing would refuse the corrected one for good."""
    filed = filing("deduction")
    changed = filed.model_copy(update=DISAGREEING["another spelling of the period"](filed))
    with pytest.raises(ValidationError):
        next(settle_cash(changed, settlement("r")))
    next(settle_cash(filed, settlement("r")))


@pytest.mark.adversarial
@pytest.mark.filterwarnings("ignore:Pydantic serializer warnings")
def test_a_settlement_opens_under_the_payment_its_filing_holds_however_it_was_copied():
    """A copy may hold the payment as its JSON. Opened under its claimant's name in place of the
    payment's, it would let a second filing settle the one payment."""
    filed = filing("deduction")
    assert filed.remittance is not None
    paid = filed.remittance.model_dump(mode="json")
    for held in (paid, paid | {"amount": str(paid["amount"])}):
        copied = filed.model_copy(update={"remittance": held})
        rows = [next(settle_cash(one, settlement("r"))) for one in (filed, copied)]
        assert rows[0] == rows[1]
        assert next(has_opened(filed)) == next(has_opened(copied))


@pytest.mark.adversarial
def test_a_case_copied_with_another_customer_s_invoice_is_not_settled():
    invoice = SLA_CAP.invoice.model_copy(update={"customer": "erin"})
    with pytest.raises(ValidationError, match="customer its invoice bills"):
        request_of(SLA_CAP.model_copy(update={"invoice": invoice}), "run-1")


@pytest.mark.adversarial
@pytest.mark.parametrize(
    ("held", "field", "other"),
    [
        (filing("deduction"), "recipient", "acct:mallory"),
        (SLA_CAP.invoice, "customer", "erin"),
        (SLA_CAP.payment, "customer", "erin"),
        (SLA_CAP, "terms", None),
    ],
    ids=["filing", "invoice", "payment", "case"],
)
def test_what_was_checked_when_it_was_made_is_not_changed_after(held, field, other):
    with pytest.raises(ValidationError, match="frozen"):
        setattr(held, field, other)


@pytest.mark.adversarial
def test_a_case_under_another_customer_s_contract_is_refused():
    """Erin's invoice and payment, under the contract the firm holds with Bob."""
    theirs = {
        "invoice": SLA_CAP.invoice.model_copy(update={"customer": "erin"}),
        "payment": SLA_CAP.payment.model_copy(update={"customer": "erin"}),
    }
    with pytest.raises(ValidationError, match="contract"):
        Case.model_validate(dict(SLA_CAP) | theirs)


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


def without_offices(run: str) -> Any:
    """The settlement's process with no office to offer to, so its collector asks the write-off
    at the due date."""
    held = settlement(run)
    return held.model_copy(
        update={"supervision": held.supervision.model_copy(update={"ladder": ()})}
    )


def test_a_credit_whose_posting_was_undone_holds_the_write_off_until_it_posts(backend):
    """The ERP refuses the approved $12,000 credit's application once, so the deduction's attempt
    ends unposted with its dispute open: the collector, due at once, asks no write-off of the
    $30,000 and stops disputed, the next attempt posts the credit, and its successor watches the
    $18,000 left."""
    case = fresh(SLA_CAP)
    scripted = world(backend, [case], refused=1)
    register(backend.engine, backend.ledger, scripted, POLICIES)

    def settled(run: str) -> Any:
        return settle_module.settle_cash(request_of(case, run), without_offices(run))

    first = driven(backend, scripted, settled)
    assert (first.result["result"], first.result["final"]) == ("unposted", False)
    collector = UUID(first.result["collector"])
    held = backend.run_until_result(collector)
    assert held.state == "completed", held
    assert held.result["cause"] == DISPUTED
    assert backend.parked(collector) == []
    second = driven(backend, scripted, settled)
    assert (second.result["result"], second.result["balances"]["open"]) == ("settled", 1_800_000)
    assert second.result["collector"] != str(collector)


def test_a_credit_left_unposted_when_its_invoice_is_written_off_ends_the_settlement(backend):
    """The credit's posting is undone, a person resolves its dispute, and a collector the person
    runs writes the $30,000 off: the settlement's next attempt posts nothing and ends, its credit
    unposted for good, every memo on the invoice matched."""
    case = fresh(SLA_CAP)
    scripted = world(backend, [case], refused=1)
    register(backend.engine, backend.ledger, scripted, POLICIES)
    request = request_of(case, "deduction")
    process = without_offices("deduction")

    def settled(run: str) -> Any:
        return settle_module.settle_cash(request, without_offices(run))

    first = driven(backend, scripted, settled)
    assert first.result["result"] == "unposted"
    invoice = case.invoice.id
    driven(backend, scripted, lambda _: disputes.resolved(settle_module.resolution_of(request)))
    collector = driven(
        backend,
        scripted,
        lambda _: collect(invoice, invoice, 1, process.supervision, 0),
        approvers=(),
        finished=False,
    )
    (park,) = backend.parked(collector.task_id)
    bound = bindings(backend.ledger_payloads(collector.run_id), park.wake_event)[WRITE_OFF]
    decision = {"answers": {WRITE_OFF: {"decision": "approve", "effect": bound}}}
    answer(backend.engine, park, decision, by=CONTROLLER)
    collected = backend.run_until_result(collector.task_id)
    assert collected.result["cause"] == State.WRITTEN_OFF
    entries = len(scripted.erp.entries(invoice))
    ended = driven(backend, scripted, settled)
    answered = Unposted.model_validate(ended.result)
    assert (answered.final, answered.reason) == (True, settle_module.WRITTEN_OFF)
    left = disposition(case, answered)
    assert isinstance(left, Open)
    assert left.ended, "no later pass can advance it"
    assert len(scripted.erp.entries(invoice)) == entries, "nothing more posted"
    assert {
        scripted.erp.residual(entry.id)
        for entry in scripted.erp.entries(invoice)
        if entry.kind == Kind.CREDIT_MEMO
    } == {Decimal(0)}
    assert driven(backend, scripted, settled).result == ended.result


def test_an_ended_settlement_answers_with_its_obligation_as_it_stands_now(backend):
    """The settlement ends settled with $18,000 open, and its collector writes the $18,000 off: a
    later call answers with the same ending, its obligation written off and owing nothing."""
    case = fresh(SLA_CAP)
    scripted = world(backend, [case])
    register(backend.engine, backend.ledger, scripted, POLICIES)

    def settled(run: str) -> Any:
        return settle_module.settle_cash(request_of(case, run), without_offices(run))

    first = Settled.model_validate(driven(backend, scripted, settled).result)
    assert (first.obligation.state, first.obligation.owed) == (State.OPEN, 1_800_000)
    assert first.collector is not None
    collector = UUID(first.collector)
    backend.run_until_result(collector)
    (park,) = backend.parked(collector)
    bound = bindings(backend.ledger_payloads(str(collector)), park.wake_event)[WRITE_OFF]
    decision = {"answers": {WRITE_OFF: {"decision": "approve", "effect": bound}}}
    answer(backend.engine, park, decision, by=CONTROLLER)
    assert backend.run_until_result(collector).result["cause"] == State.WRITTEN_OFF
    later = Settled.model_validate(driven(backend, scripted, settled).result)
    assert (later.obligation.state, later.obligation.owed) == (State.WRITTEN_OFF, 0)
    assert later.model_copy(update={"obligation": first.obligation}) == first


def test_a_filing_under_the_same_executor_finds_anothers_generation_held(backend):
    """The deduction's posting is refused its application and, as it reverses its memo, the
    email's filing runs under the same executor and reaches the same credit: it finds the posting
    generation held and posts nothing, and the deduction's compensation stands, so every memo on
    the invoice is matched."""
    case = fresh(SLA_CAP)
    scripted = world(backend, [case], refused=1)
    register(backend.engine, backend.ledger, scripted, POLICIES)
    deduction = request_of(case, "shared")
    assert isinstance(deduction, SlaFiling)
    email = deduction.model_copy(
        update={
            "remittance": None,
            "claimant": "email",
            "claim": deduction.claim.model_copy(update={"channel": "email"}),
        }
    )
    inside: list[Any] = []

    @op_layer
    def the_email_before_the_reversal(op: Any) -> Any:
        reversing = isinstance(op, Step) and isinstance(op.op, CallTool)
        if reversing and op.op.args.get("op") == "reverse" and not inside:
            inside.append(
                driven(
                    backend,
                    scripted,
                    lambda _: settle_module.settle_cash(email, without_offices("shared")),
                )
            )
        return (yield op)

    first = driven(
        backend,
        scripted,
        lambda _: settle_module.settle_cash(deduction, without_offices("shared")),
        inner=(the_email_before_the_reversal,),
    )
    held = Unposted.model_validate(inside[0].result)
    assert (held.reason, held.held_by) == ("another invocation holds the posting", "shared")
    assert Unposted.model_validate(first.result).reason != held.reason
    assert {
        scripted.erp.residual(entry.id)
        for entry in scripted.erp.entries(case.invoice.id)
        if entry.kind == Kind.CREDIT_MEMO
    } == {Decimal(0)}


def test_a_credit_posted_before_its_invoice_is_written_off_is_answered_as_posted(backend):
    """The deduction's posting is undone, an email's settlement posts its $12,000, and a collector
    writes the rest off: the deduction's next attempt finds its credit posted."""
    case = fresh(SLA_CAP)
    scripted = world(backend, [case], refused=1)
    register(backend.engine, backend.ledger, scripted, POLICIES)
    request = request_of(case, "deduction")
    assert isinstance(request, settle_module.SlaFiling)
    claim = request.claim.model_copy(update={"channel": "email"})
    email = request.model_copy(update={"claim": claim, "remittance": None})

    def settling(filed: Any) -> Any:
        return lambda run: settle_module.settle_cash(filed, without_offices(run))

    assert driven(backend, scripted, settling(request)).result["result"] == "unposted"
    driven(backend, scripted, settling(email))
    invoice = case.invoice.id
    owed = Obligation.model_validate(driven(backend, scripted, lambda _: head(invoice)).result)
    forgiven = {"state": State.WRITTEN_OFF, "revision": owed.revision + 1}
    driven(backend, scripted, lambda _: written(owed.model_copy(update=forgiven)))
    again = driven(backend, scripted, settling(request)).result
    assert (again["result"], again["generation"]) == ("settled", 1), again
