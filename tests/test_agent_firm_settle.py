"""`settle_cash`, the firm's one settlement, pinned on the paper's month: Bob's $70,000 against
the $100,000 invoice with the $12,000 credit approved or denied, a deduction then an email claim,
a $5,000 filing repeated, a posting compensated and posted again, and the month's other two
deals, Erin's paid in full and Frank's at its early-payment discount; then two settlements of one
invoice at once, an obligation reopened, and a discount refused or not earned. The ERP is the
scripted Odoo; the gate holds the credit's mandate and the positive-amount policy; Alice rules;
the engine's clock is held on the day Bob paid."""

import json
from collections.abc import Callable, Generator
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from _clock import HeldClock
from _paper import ENTITLED, OUTAGE, PAPER
from pydantic import TypeAdapter

from effective.domain import SPAWN_TOOL
from effective.engines.sqlite import SqliteApp, SqliteLedger
from effective.govern import govern
from effective.handlers.durable import DurableHandler
from effective.interpreters.tools import spawn_tool
from effective.keys import Segment, Subject, compose_key
from effective.layers import op_layer
from effective.ledgerread import sqlite_payloads
from effective.ops import LedgerRow, Named, ReadLedgerRow, WorkflowOp
from effective.parked import answer
from examples.agent_firm.ar import key_of
from examples.agent_firm.cases import SLA_CAP
from examples.agent_firm.erp.port import (
    Apply,
    Entry,
    ErpOp,
    ErpResult,
    Issue,
    Read,
    Receive,
    Refused,
    Statement,
    Unapply,
)
from examples.agent_firm.erp.scripted import ScriptedOdoo
from examples.agent_firm.qtc.collect import Supervision, collect
from examples.agent_firm.qtc.events import Remittance, remit_event
from examples.agent_firm.qtc.obligation import State
from examples.agent_firm.resolve import announced, bindings, ruled
from examples.agent_firm.settle import (
    SUPERVISOR,
    AlreadyGranted,
    Billed,
    Denied,
    DiscountTerm,
    EarlyPaymentDiscount,
    Exhausted,
    PaidInFull,
    Request,
    Settled,
    Settlement,
    SlaFiling,
    Unposted,
    settle_cash,
)
from examples.agent_firm.sla.authority import APPROVE_CREDIT, POSITIVE, credit_mandate, positive
from examples.agent_firm.sla.claim import CREDIT, Claim
from examples.agent_firm.sla.posting import POSTED
from examples.agent_firm.world import World

ALICE, AGENT = "alice", "claims-agent"
CUSTOMER = SLA_CAP.invoice.customer
"""The ERP's partner the books are seeded with."""
BOB = Billed(
    id="INV-BOB-2026-09", issued=date(2026, 9, 1), due=date(2026, 10, 1), amount=10_000_000
)
PAID = Remittance(payment="PAY-BOB-70", amount=7_000_000, received=date(2026, 9, 28), advice="")
SUPERVISION = Supervision(
    ladder=("collections", "collections-lead"), grace_days=14, offer_days=3, watches=8
)


def filing(channel: str, claimed: int = 3_000_000, paid: bool = True) -> SlaFiling:
    return SlaFiling(
        invoice=BOB,
        contract=PAPER,
        telemetry=OUTAGE,
        claim=Claim(
            customer=PAPER.customer,
            service=PAPER.service,
            period=OUTAGE.period,
            invoice=BOB.id,
            channel=channel,
            claimed=claimed,
        ),
        claimant=f"run-{channel}",
        recipient="acct:bob-operating",
        remittance=PAID if paid else None,
    )


@dataclass
class RejectingFirstApply:
    """The scripted Odoo, rejecting the first application of a memo whose key names `leg`."""

    inner: Any
    leg: str = "sla-memo:apply-credit"
    rejected: list[str] = field(default_factory=list)

    def perform(self, op: ErpOp, key: str) -> ErpResult:
        match op:
            case Apply() if self.leg in key and not self.rejected:
                self.rejected.append(key)
                return Refused(reason="the invoice is closed for the period")
            case _:
                return self.inner.perform(op, key)

    def entries(self, invoice: str) -> list[Entry]:
        return self.inner.entries(invoice)

    def residual(self, document: str) -> Decimal:
        return self.inner.residual(document)

    def keyed(self, invoice: str) -> int:
        return self.inner.keyed(invoice)


@dataclass
class Month:
    """The paper's books on the scripted Odoo, a gate with Alice's mandate, and settlements
    run as tasks, each by its own executor."""

    sqlite_app: Callable[..., SqliteApp]
    rejecting: str | None = None
    """The key of the memo application the ERP rejects the first time, if any."""

    def __post_init__(self) -> None:
        self.clock = HeldClock(datetime(2026, 9, 28, tzinfo=UTC))
        """The engine's clock, held on the day Bob's payment arrived."""
        self.app = self.sqlite_app(":memory:", clock=self.clock)
        odoo = ScriptedOdoo.seeded([SLA_CAP]).erp()
        self.erp = odoo if self.rejecting is None else RejectingFirstApply(odoo, self.rejecting)
        self.issue(BOB)
        self.receive(PAID)

        def spawner(
            task_name: str,
            params: dict,
            idempotency_key: str,
            queue: str,
            *,
            max_attempts: int | None = None,
        ) -> str:
            return str(self.app.spawn(task_name, params, idempotency_key=idempotency_key))

        self.world = World(erp=self.erp, operations={SPAWN_TOOL: spawn_tool(spawner)})

        def gate(run: str) -> Any:
            """The firm's gate for one run: Alice's mandate and the positive-amount policy."""
            return govern(
                credit_mandate({ALICE: 5_000_000}),
                positive(frozenset({CREDIT})),
                gate="firm",
                run_id=run,
                announce=announced,
                ruled=ruled,
            )

        def task(params: dict[str, Any], ctx: Any) -> Any:
            ledger = SqliteLedger(self.app.conn, str(ctx.task_id), self.app.write_lock)
            request, settlement = params["request"], Settlement.model_validate(params["as"])
            layers = (gate(settlement.executor),)
            handler = DurableHandler(ctx, self.world.domain(), ledger=ledger, op_layers=layers)
            return handler.run(lambda: settle_cash(_request(request), settlement))

        def supervisor(params: dict[str, Any], ctx: Any) -> Any:
            ledger = SqliteLedger(self.app.conn, str(ctx.task_id), self.app.write_lock)
            handler = DurableHandler(ctx, self.world.domain(), ledger=ledger)
            terms = Supervision.model_validate(params["supervision"])
            return handler.run(
                lambda: collect(params["obligation"], params["invoice"], params["remitted"], terms)
            )

        self.gate = gate
        self.app.register_task("settle")(task)
        self.app.register_task("inline")(lambda params, ctx: None)
        self.app.register_task("collect")(supervisor)

    def issue(self, invoice: Billed) -> None:
        self.erp.perform(
            Issue(
                document=invoice.id,
                customer=CUSTOMER,
                amount=Decimal(invoice.amount) / 100,
                date=invoice.issued.isoformat(),
                due=invoice.due.isoformat(),
                reason="the month's service",
            ),
            invoice.id,
        )

    def receive(self, remittance: Remittance) -> None:
        self.erp.perform(
            Receive(
                document=remittance.payment,
                customer=CUSTOMER,
                amount=Decimal(remittance.amount) / 100,
                date=remittance.received.isoformat(),
            ),
            remittance.payment,
        )

    def settle(self, request: Any, executor: str = "run-1", remitted: int = 1) -> UUID:
        settlement = Settlement(
            executor=executor,
            proposer=AGENT,
            attempts=4,
            supervision=SUPERVISION,
            remitted=remitted,
        )
        params = {"request": request.model_dump(mode="json"), "as": settlement.model_dump()}
        task = self.app.spawn("settle", params)
        self.app.run_until_result(task)
        return task

    def inline(self, request: Any, executor: str, layers: tuple[Any, ...] = ()) -> Any:
        """A settlement run on this thread, in a task of its own, so it can run inside another
        settlement's op."""
        task = self.app.spawn("inline", {})
        settlement = Settlement(
            executor=executor, proposer=AGENT, attempts=4, supervision=SUPERVISION, remitted=1
        )
        ledger = SqliteLedger(self.app.conn, str(task), self.app.write_lock)
        handler = DurableHandler(
            self.app.context(task),
            self.world.domain(),
            ledger=ledger,
            op_layers=(self.gate(executor), *layers),
        )
        return handler.run(lambda: settle_cash(request, settlement))

    def rule(self, task: UUID, decision: str, ruler: str = ALICE) -> None:
        (park,) = [p for p in self.app.parked() if p.task_id == task]
        effect = bindings(sqlite_payloads(self.app.conn, str(task)), park.wake_event)
        ruling = {
            "answers": {APPROVE_CREDIT: {"decision": decision, "effect": effect[APPROVE_CREDIT]}}
        }
        answer(self.app, park, ruling, by=Segment(ruler))
        self.app.run_until_result(task)

    def result(self, task: UUID) -> Any:
        done = self.app.fetch_task_result(task)
        assert done is not None
        assert done.state == "completed", done
        return done.result

    def owed(self, invoice: str = BOB.id) -> Decimal:
        read = self.erp.perform(Read(invoice=invoice), "read")
        assert isinstance(read, Statement)
        return read.owed

    def endings(self) -> list[tuple[int, str]]:
        rows = self.app.conn.execute("SELECT payload FROM ledger WHERE kind = ?", (POSTED,))
        return [(json.loads(r[0])["generation"], json.loads(r[0])["ending"]) for r in rows]

    def credited(self) -> int:
        rows = self.app.conn.execute("SELECT count(*) FROM ledger WHERE kind = ?", (CREDIT,))
        return rows.fetchone()[0]


REQUEST: TypeAdapter[Request] = TypeAdapter(Request)


def _request(params: dict[str, Any]) -> Request:
    return REQUEST.validate_python(params)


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
