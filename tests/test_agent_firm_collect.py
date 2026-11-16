"""`collect` supervising what an invoice still owes after the run that opened its obligation ended:
remittances observed and discharging it, an overdue debt offered up the ladder and accepted or
declined, a write-off at the top of the ladder approved or refused, and the watch budget spent.
The engine's clock is held, so a deadline passes when the test moves it; the ERP is the scripted
Odoo, and each remittance is received by it before the bank's event names it."""

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from _cash import CONTROLLER, driven, fresh, world
from _clock import HeldClock

from effective.api import claim_ledger
from effective.engines.sqlite import SqliteApp, SqliteLedger
from effective.govern import Exceeded, GateState, Proceed, govern, refuse
from effective.handlers.durable import DurableHandler
from effective.keys import Segment, Subject, compose_key
from effective.layers import op_layer
from effective.ledgerread import sqlite_payloads
from effective.ops import AppendLedgerRow, LedgerRow, Step
from effective.parked import answer
from examples.agent_firm.cases import SLA_CAP
from examples.agent_firm.erp.port import (
    Apply,
    Issue,
    Kind,
    Posted,
    PostMemo,
    Read,
    Receive,
    Statement,
)
from examples.agent_firm.erp.scripted import ScriptedOdoo
from examples.agent_firm.qtc import disputes
from examples.agent_firm.qtc.collect import (
    DISPUTED,
    STRANDED,
    STRANDED_KIND,
    WRITE_OFF,
    WRITE_OFF_KIND,
    Collected,
    Supervision,
    above,
    collect,
    stranded_of,
    write_off_mandate,
)
from examples.agent_firm.qtc.events import (
    Remittance,
    midnight,
    offer_event,
    remit_event,
)
from examples.agent_firm.qtc.obligation import Obligation, State, chains, opened, written
from examples.agent_firm.resolve import ASKED, announced, bindings, ruled
from examples.agent_firm.world import World

AR, COLLECTIONS, LEAD, ALICE = "accounts-receivable", "collections", "collections-lead", "alice"
INVOICE, CUSTOMER = "INV-2026-10", SLA_CAP.invoice.customer
DUE = date(2026, 10, 30)
SUPERVISION = Supervision(ladder=(COLLECTIONS, LEAD), grace_days=14, offer_days=3, watches=8)
"""The paper's process: collections, then its lead, fourteen days' grace, three days to accept."""


@dataclass
class Desk:
    """One invoice of $18,000 on the scripted Odoo, its obligation opened by accounts
    receivable, and its supervisor's task on an engine whose clock the test holds."""

    sqlite_app: Callable[..., SqliteApp]
    supervision: Supervision = SUPERVISION
    rulers: dict[str, int] = field(default_factory=lambda: {ALICE: 5_000_000})
    policies: tuple[Any, ...] = ()
    """Policies the gate holds besides the write-off mandate."""
    layers: tuple[Any, ...] = ()
    """Op layers under the gate, nearest the ops: a crash or a credit at a chosen step."""
    paid_before: bool = False
    """Whether the obligation is discharged before its supervisor starts."""
    clock: HeldClock = field(default_factory=lambda: HeldClock(datetime(2026, 10, 1, tzinfo=UTC)))

    def __post_init__(self) -> None:
        self.app = self.sqlite_app(":memory:", clock=self.clock)
        self.erp = ScriptedOdoo.seeded([SLA_CAP]).erp()
        self.erp.perform(
            Issue(
                document=INVOICE,
                customer=CUSTOMER,
                amount=Decimal(18000),
                date="2026-10-01",
                due=DUE.isoformat(),
                reason="the balance after the service credit",
            ),
            "issue",
        )
        self.world = World(erp=self.erp)
        gate = govern(
            write_off_mandate(self.rulers),
            *self.policies,
            gate="firm",
            run_id="collect",
            announce=announced,
            ruled=ruled,
        )
        supervision = self.supervision

        def task(params: dict[str, Any], ctx: Any) -> Any:
            ledger = SqliteLedger(self.app.conn, str(ctx.task_id), self.app.write_lock)
            layers = (gate, *self.layers)
            handler = DurableHandler(ctx, self.world.domain(), ledger=ledger, op_layers=layers)
            if params.get("extend"):
                return handler.run(lambda: written(self.chain()[-1].extended(AR, DUE, "agreed")))
            if params.get("stranded"):
                row = LedgerRow(
                    event_id=stranded_of(INVOICE, 0),
                    kind=STRANDED_KIND,
                    obligation=INVOICE,
                    revision=0,
                    memo="MEMO-LEFT",
                )
                return handler.run(lambda: claim_ledger(row))
            if params.get("dispute"):
                return handler.run(lambda: disputes.opened(INVOICE, PENDING))
            if (credited := params.get("credited")) is not None:
                owed = self.chain()[-1].owed - credited
                read = {"source": "erp-statement"}
                landed = self.chain()[-1].observed(AR, owed, read, "a credit posted", {})
                return handler.run(lambda: written(landed))
            if params.get("open"):
                owed = opened(
                    INVOICE,
                    INVOICE,
                    "the invoice owes nothing",
                    AR,
                    DUE,
                    1_800_000,
                    {"source": "erp-statement"},
                    "opened at the invoice",
                )
                if self.paid_before:
                    paid = owed.discharged(AR, 0, {"source": "erp-statement"}, "paid", {})
                    return handler.run(lambda: _both(owed, paid))
                return handler.run(lambda: written(owed))
            return handler.run(lambda: collect(INVOICE, INVOICE, 0, supervision))

        self.app.register_task("desk", default_max_attempts=1)(task)
        self.drained(self.app.spawn("desk", {"open": True}))
        self.task = self.app.spawn("desk", {})
        self.paid = 0
        self.drained()

    def drained(self, task: UUID | None = None) -> Any:
        return self.app.run_until_result(task or self.task)

    def remit(self, dollars: int) -> None:
        """The bank receives a payment, the ERP holds it, and the bank names it to the firm."""
        payment = f"PAY-2026-10-{self.paid}"
        self.erp.perform(
            Receive(
                document=payment, customer=CUSTOMER, amount=Decimal(dollars), date="2026-10-20"
            ),
            payment,
        )
        remittance = Remittance(
            payment=payment, amount=dollars * 100, received=date(2026, 10, 20), advice=""
        )
        self.app.emit_event(remit_event(INVOICE, self.paid), remittance.model_dump(mode="json"))
        self.paid += 1
        self.drained()

    def after(self, day: date) -> None:
        """Move the clock past the first instant of `day`, and let the supervisor run."""
        self.clock.advance_to(midnight(day) + timedelta(seconds=1))
        self.drained()

    def answer_offer(self, office: str) -> None:
        self.app.emit_event(offer_event(INVOICE, self.chain()[-1].revision), {"office": office})
        self.drained()

    def rule(self, decision: str, ruler: str) -> None:
        (park,) = self.app.parked()
        effect = bindings(sqlite_payloads(self.app.conn, str(self.task)), park.wake_event)
        ruling = {"answers": {WRITE_OFF: {"decision": decision, "effect": effect[WRITE_OFF]}}}
        answer(self.app, park, ruling, by=Segment(ruler))
        self.drained()

    def chain(self) -> list[Obligation]:
        rows = self.app.conn.execute("SELECT payload FROM ledger ORDER BY seq")
        return chains(json.loads(row[0]) for row in rows)[INVOICE]

    def collected(self) -> Collected | None:
        done = self.app.fetch_task_result(self.task)
        assert done is not None
        return Collected.model_validate(done.result) if done.state == "completed" else None

    def rows(self) -> list[dict[str, Any]]:
        return list(sqlite_payloads(self.app.conn, str(self.task)))

    def credit(self, dollars: int) -> None:
        """A credit memo posted and applied on the invoice outside the supervisor."""
        memo = self.erp.perform(
            PostMemo(invoice=INVOICE, amount=Decimal(dollars), date="2026-10-30", reason="credit"),
            f"credit-{dollars}",
        )
        assert isinstance(memo, Posted)
        self.erp.perform(Apply(entry=memo.entry, invoice=INVOICE), f"apply-credit-{dollars}")

    def memos_left(self) -> list[Decimal]:
        """What each credit memo on the invoice's account has left to match."""
        return [
            self.erp.residual(entry.id)
            for entry in self.erp.entries(INVOICE)
            if entry.kind == Kind.CREDIT_MEMO
        ]

    def asked(self) -> list[str]:
        return [row["detail"][0]["amount"] for row in self.rows() if row["kind"] == ASKED]

    def owed(self) -> Decimal:
        read = self.erp.perform(Read(invoice=INVOICE), "read")
        assert isinstance(read, Statement)
        return read.owed


def _both(first: Obligation, second: Obligation) -> Any:
    yield from written(first)
    return (yield from written(second))


@pytest.fixture
def desk(sqlite_app) -> Desk:
    return Desk(sqlite_app)


def states(desk: Desk) -> list[tuple[State, str, int]]:
    return [(o.state, o.office, o.owed) for o in desk.chain()]


def test_a_part_payment_is_observed_and_the_rest_discharges_without_the_deal(desk):
    desk.remit(12000)
    assert desk.collected() is None
    desk.remit(6000)
    assert states(desk) == [
        (State.OPEN, AR, 1_800_000),
        (State.OPEN, AR, 600_000),
        (State.DISCHARGED, AR, 0),
    ]
    assert [o.detail.get("payment") for o in desk.chain()] == [
        None,
        "PAY-2026-10-0",
        "PAY-2026-10-1",
    ]
    collected = desk.collected()
    assert collected is not None
    assert (collected.settled, collected.cause) == (True, State.DISCHARGED)


def test_a_payment_remitted_twice_applies_once(desk):
    """The bank names the first payment again as its second remittance: the supervisor applies it
    under the same key, the books are unchanged, and the next payment discharges the debt."""
    desk.remit(12000)
    again = Remittance(
        payment="PAY-2026-10-0", amount=1_200_000, received=date(2026, 10, 20), advice=""
    )
    desk.app.emit_event(remit_event(INVOICE, 1), again.model_dump(mode="json"))
    desk.paid = 2
    desk.drained()
    assert desk.owed() == Decimal(6000)
    assert desk.chain()[-1].owed == 600_000
    desk.remit(6000)
    assert (desk.chain()[-1].state, desk.owed()) == (State.DISCHARGED, 0)


def test_an_overdue_debt_is_offered_up_and_the_offeree_collects_it_in_its_grace(desk):
    desk.after(DUE)
    offered = desk.chain()[-1]
    assert (offered.state, offered.office, offered.offered_to) == (State.OFFERED, AR, COLLECTIONS)
    assert offered.respond_by == DUE + timedelta(days=3)
    desk.answer_offer(COLLECTIONS)
    held = desk.chain()[-1]
    assert (held.state, held.office, held.due) == (State.OPEN, COLLECTIONS, date(2026, 11, 16))
    desk.remit(18000)
    assert states(desk)[-1] == (State.DISCHARGED, COLLECTIONS, 0)


@pytest.mark.parametrize(
    ("lapse", "note"),
    [
        (lambda desk: desk.after(DUE + timedelta(days=3)), "the offer lapsed"),
        (lambda desk: desk.answer_offer(LEAD), "another office answered the offer"),
    ],
    ids=["no-answer-by-the-deadline", "another-office-answers"],
)
def test_a_declined_offer_stays_with_the_offerer_and_goes_to_the_next_office_up(lapse, note, desk):
    desk.after(DUE)
    lapse(desk)
    declined, next_up = desk.chain()[-2:]
    assert (declined.state, declined.office, declined.note) == (State.OPEN, AR, note)
    assert (next_up.state, next_up.offered_to) == (State.OFFERED, LEAD)
    assert next_up.respond_by == DUE + timedelta(days=6), "the lead's own three days"


def test_at_the_top_of_the_ladder_an_approved_write_off_closes_the_books(desk):
    """No one collects: the lead accepts and lets the grace lapse, and its write-off of $18,000,
    which it cannot approve itself, is approved by Alice and posted as a memo."""
    desk.after(DUE)
    desk.after(DUE + timedelta(days=3))
    desk.answer_offer(LEAD)
    desk.after(desk.chain()[-1].due)
    assert desk.app.parked(), "the write-off waits for an approver"
    desk.rule("approve", LEAD)
    assert desk.app.parked(), "its proposer's approval does not count"
    desk.rule("approve", ALICE)
    closed = desk.chain()[-1]
    assert (closed.state, closed.office, closed.owed) == (State.WRITTEN_OFF, LEAD, 0)
    assert desk.owed() == 0


def test_a_write_off_asked_of_a_revision_since_moved_posts_nothing_and_is_asked_again(sqlite_app):
    """The write-off of $18,000 waits for Alice when a credit of $6,000 lands: her approval of
    it posts no memo, and the write-off of the $12,000 left is asked, approved and posted."""
    desk = Desk(sqlite_app, supervision=SUPERVISION.model_copy(update={"ladder": ()}))
    desk.after(DUE)
    assert desk.app.parked(), "the write-off of $18,000 waits for an approver"
    memo = desk.erp.perform(
        PostMemo(invoice=INVOICE, amount=Decimal(6000), date="2026-10-30", reason="credit"),
        "credit",
    )
    assert isinstance(memo, Posted)
    desk.erp.perform(Apply(entry=memo.entry, invoice=INVOICE), "apply-credit")
    desk.drained(desk.app.spawn("desk", {"credited": 600_000}))
    desk.rule("approve", ALICE)
    assert desk.owed() == Decimal(12000), "the stale write-off posted no memo"
    asked = [row["detail"][0]["amount"] for row in desk.rows() if row["kind"] == ASKED]
    assert asked == ["1800000", "1200000"]
    desk.rule("approve", ALICE)
    closed = desk.chain()[-1]
    assert (closed.state, closed.owed, desk.owed()) == (State.WRITTEN_OFF, 0, 0)


def test_a_write_off_after_a_revision_moved_under_the_watch_is_asked_of_the_latest(sqlite_app):
    """A credit of $6,000 lands while the supervisor waits for the due date: the write-off it then
    asks is of the $12,000 left."""
    desk = Desk(sqlite_app, supervision=SUPERVISION.model_copy(update={"ladder": ()}))
    memo = desk.erp.perform(
        PostMemo(invoice=INVOICE, amount=Decimal(6000), date="2026-10-20", reason="credit"),
        "credit",
    )
    assert isinstance(memo, Posted)
    desk.erp.perform(Apply(entry=memo.entry, invoice=INVOICE), "apply-credit")
    desk.drained(desk.app.spawn("desk", {"credited": 600_000}))
    desk.after(DUE)
    asked = [row["detail"][0]["amount"] for row in desk.rows() if row["kind"] == ASKED]
    assert asked == ["1200000"]


TOP = SUPERVISION.model_copy(update={"ladder": ()})
"""A process with no office to offer to: the write-off is asked at the due date."""


def at_apply(act: Callable[[], None]) -> Any:
    """An op layer that runs `act` once, as the write-off's memo is about to be applied."""
    done: list[bool] = []

    @op_layer
    def layer(op: Any) -> Any:
        if isinstance(op, Step) and op.name == "apply-write-off" and not done:
            done.append(True)
            act()
        return (yield op)

    return layer


def test_a_credit_applied_before_the_write_off_undoes_it_and_the_rest_is_asked(sqlite_app):
    """Alice approves the write-off of $18,000, and a credit of $6,000 lands between its memo and
    the memo's application: the memo, left $6,000 to match, is unapplied and reversed, and the
    write-off of the $12,000 left is asked and posted."""
    desk = Desk(sqlite_app, supervision=TOP, layers=(at_apply(lambda: desk.credit(6000)),))
    desk.after(DUE)
    desk.rule("approve", ALICE)
    assert (desk.chain()[-1].owed, desk.owed()) == (1_200_000, Decimal(12000))
    desk.rule("approve", ALICE)
    assert desk.asked() == ["1800000", "1200000"]
    assert (desk.chain()[-1].state, desk.owed()) == (State.WRITTEN_OFF, 0)
    assert set(desk.memos_left()) == {Decimal(0)}


def refusing(name: str) -> Any:
    """An op layer under which the ERP refuses the write-off's first step called `name`."""
    refused: list[Any] = []

    @op_layer
    def layer(op: Any) -> Any:
        if isinstance(op, Step) and op.name == name and not refused:
            refused.append(op)
            return {"result": "refused", "reason": "the period is locked", "about": {}}
        return (yield op)

    return layer


def test_a_write_off_whose_application_is_refused_is_undone_and_asked_again(sqlite_app):
    """The ERP refuses to apply the approved write-off's memo: the memo is reversed, the
    obligation read again at a revision of its own, and the write-off of the same $18,000 asked
    of that revision, approved and posted."""
    desk = Desk(sqlite_app, supervision=TOP, layers=(refusing("apply-write-off"),))
    desk.after(DUE)
    desk.rule("approve", ALICE)
    desk.rule("approve", ALICE)
    assert desk.asked() == ["1800000", "1800000"]
    assert (desk.chain()[-1].state, desk.owed()) == (State.WRITTEN_OFF, 0)
    assert set(desk.memos_left()) == {Decimal(0)}


PENDING = compose_key(t"test-ruling:{Subject(INVOICE)}")
"""Where the dispute a test opens on the invoice would be resolved."""


def test_a_dispute_waiting_on_its_ruling_stops_the_supervisor_short_of_a_write_off(sqlite_app):
    """A credit on the invoice waits for its ruling at the top of the ladder: the supervisor asks
    no write-off and stops disputed, the $18,000 still owed."""
    desk = Desk(sqlite_app, supervision=SUPERVISION.model_copy(update={"ladder": ()}))
    desk.drained(desk.app.spawn("desk", {"dispute": True}))
    desk.after(DUE)
    collected = desk.collected()
    assert collected is not None
    assert (collected.settled, collected.cause) == (False, DISPUTED)
    assert [row for row in desk.rows() if row["kind"] in (ASKED, WRITE_OFF_KIND)] == []
    assert desk.owed() == Decimal(18000)


def test_a_dispute_opened_while_a_write_off_waits_on_its_approval_holds_the_memo(sqlite_app):
    """A credit is filed on the invoice while Alice weighs the write-off of $18,000: her approval
    posts nothing, and the supervisor stops disputed."""
    desk = Desk(sqlite_app, supervision=SUPERVISION.model_copy(update={"ladder": ()}))
    desk.after(DUE)
    assert desk.app.parked(), "the write-off waits for an approver"
    desk.drained(desk.app.spawn("desk", {"dispute": True}))
    desk.rule("approve", ALICE)
    collected = desk.collected()
    assert collected is not None
    assert (collected.cause, desk.owed()) == (DISPUTED, Decimal(18000))


def test_a_write_off_approved_while_a_dispute_opened_holds_on_either_engine(backend):
    """The supervisor parks on its write-off on its engine, and a dispute opens before Alice's
    approval: the engine's run of it after her ruling posts nothing."""
    bob = fresh(SLA_CAP)
    bob = bob.model_copy(
        update={"invoice": bob.invoice.model_copy(update={"amount": Decimal(18000)})}
    )
    invoice = bob.invoice.id
    scripted = world(backend, [bob])
    owed = opened(invoice, invoice, "the invoice owes nothing", AR, DUE, 1_800_000, {}, "opened")
    terms = SUPERVISION.model_copy(update={"ladder": ()})

    def program(run: str) -> Any:
        yield from written(owed)
        return (yield from collect(invoice, invoice, 0, terms))

    run = driven(backend, scripted, program, rulers=(), finished=False)
    (park,) = backend.parked(run.task_id)
    ruling = compose_key(t"test-ruling:{Subject(invoice)}")
    driven(backend, scripted, lambda _: disputes.opened(invoice, ruling))
    bound = bindings(backend.ledger_payloads(run.run_id), park.wake_event)
    approved = {"answers": {WRITE_OFF: {"decision": "approve", "effect": bound[WRITE_OFF]}}}
    answer(backend.engine, park, approved, by=CONTROLLER)
    done = backend.run_until_result(run.task_id)
    assert done.state == "completed", done
    assert Collected.model_validate(done.result).cause == DISPUTED
    read = scripted.erp.perform(Read(invoice=invoice), "read")
    assert isinstance(read, Statement)
    assert read.owed == Decimal(18000)


def test_a_refused_write_off_breaches_against_the_office_that_held_it(desk):
    desk.after(DUE)
    desk.answer_offer(COLLECTIONS)
    desk.after(desk.chain()[-1].due)
    desk.answer_offer(LEAD)
    desk.after(desk.chain()[-1].due)
    desk.rule("deny", ALICE)
    breached = desk.chain()[-1]
    assert (breached.state, breached.office, breached.detail["ruler"]) == (
        State.BREACHED,
        LEAD,
        ALICE,
    )
    assert desk.owed() == Decimal(18000)


def test_a_write_off_no_mandate_covers_is_refused_unasked_and_breaches(sqlite_app):
    desk = Desk(sqlite_app, rulers={"controller": 250_000})
    desk.after(DUE)
    desk.after(DUE + timedelta(days=3))
    desk.after(DUE + timedelta(days=6))
    assert desk.app.parked() == ()
    assert desk.chain()[-1].state == State.BREACHED


def test_a_supervisor_out_of_watches_ends_unsettled(sqlite_app):
    desk = Desk(sqlite_app, supervision=SUPERVISION.model_copy(update={"watches": 1}))
    desk.remit(12000)
    collected = desk.collected()
    assert collected is not None
    assert (collected.settled, collected.obligation.owed) == (False, 600_000)


def test_another_process_runs_its_own_ladder_and_grace(sqlite_app):
    """Three offices and a week's grace: an overdue debt goes to the first, and its grace is
    seven days past the offer's deadline."""
    process = Supervision(
        ladder=("dunning", COLLECTIONS, LEAD), grace_days=7, offer_days=5, watches=8
    )
    desk = Desk(sqlite_app, supervision=process)
    desk.after(DUE)
    assert desk.chain()[-1].offered_to == "dunning"
    desk.answer_offer("dunning")
    assert desk.chain()[-1].due == DUE + timedelta(days=12)


@pytest.mark.parametrize(
    ("office", "declined", "next_up"),
    [
        (AR, (), COLLECTIONS),
        (COLLECTIONS, (), LEAD),
        (LEAD, (), None),
        (AR, (COLLECTIONS,), LEAD),
        (AR, (COLLECTIONS, LEAD), None),
    ],
)
def test_an_overdue_debt_goes_to_the_next_office_up_that_has_not_declined_it(
    office, declined, next_up
):
    assert above(SUPERVISION.ladder, office, declined) == next_up


def test_a_supervisor_of_a_settled_obligation_ends_at_once(sqlite_app):
    desk = Desk(sqlite_app, paid_before=True)
    collected = desk.collected()
    assert collected is not None
    assert (collected.settled, collected.cause) == (True, State.DISCHARGED)
    assert [o.revision for o in desk.chain()] == [0, 1]


def test_a_revision_written_under_the_supervisor_is_read_before_its_own_lands(desk):
    """While the supervisor waits, accounts receivable writes the next revision itself. The
    supervisor's observation of the remittance finds that revision held, reads it, and lands
    its observation after it."""
    desk.drained(desk.app.spawn("desk", {"extend": True}))
    desk.remit(12000)
    assert [(o.revision, o.note, o.owed) for o in desk.chain()] == [
        (0, "opened at the invoice", 1_800_000),
        (1, "agreed", 1_800_000),
        (2, "remittance applied", 600_000),
    ]
    assert desk.owed() == Decimal(6000)


def refuse_every_write_off(op: Any, state: GateState) -> Any:
    match op:
        case AppendLedgerRow(row=row) if row.kind == WRITE_OFF_KIND:
            return refuse("write-offs are frozen this quarter", policy="freeze")
        case _:
            return Proceed()


def test_a_write_off_refused_by_another_policy_too_is_not_taken_as_the_mandates(sqlite_app):
    """The mandate refuses the write-off unasked, and a freeze refuses it as well: the supervisor
    does not record the breach as the mandate's, and the refusal ends its task."""
    desk = Desk(
        sqlite_app,
        supervision=SUPERVISION.model_copy(update={"ladder": ()}),
        rulers={},
        policies=(refuse_every_write_off,),
    )
    desk.after(DUE)
    done = desk.app.fetch_task_result(desk.task)
    assert done is not None
    assert done.state == "failed"
    assert [o.state for o in desk.chain()] == [State.OPEN]


def out_of_budget(op: Any, state: GateState) -> Any:
    match op:
        case AppendLedgerRow(row=row) if row.kind == WRITE_OFF_KIND:
            return refuse("spent", policy="budget", exceeded=Exceeded(spent=1.0, ceiling=1.0))
        case _:
            return Proceed()


def test_a_write_off_the_budget_refuses_ends_the_supervisor_governed(sqlite_app):
    """The run's budget, not the mandate, refuses the write-off: the obligation is not breached,
    and the supervisor ends unsettled, its loop governed."""
    desk = Desk(
        sqlite_app,
        supervision=SUPERVISION.model_copy(update={"ladder": ()}),
        policies=(out_of_budget,),
    )
    desk.after(DUE)
    collected = desk.collected()
    assert collected is not None
    assert (collected.settled, collected.cause) == (False, "governed")
    assert [o.state for o in desk.chain()] == [State.OPEN]


def test_a_write_off_memo_the_erp_will_not_reverse_breaches_the_obligation(sqlite_app):
    """A credit of $6,000 lands before the approved write-off's memo is applied, and the ERP then
    refuses to reverse the memo: the obligation is breached, naming the memo left standing, and
    no other write-off is asked."""
    credit = at_apply(lambda: desk.credit(6000))
    desk = Desk(sqlite_app, supervision=TOP, layers=(credit, refusing("reverse-write-off")))
    desk.after(DUE)
    desk.rule("approve", ALICE)
    breached = desk.chain()[-1]
    assert (breached.state, breached.detail["step"]) == (State.BREACHED, "reverse-write-off")
    assert breached.detail["memo"] in {e.id for e in desk.erp.entries(INVOICE)}
    assert desk.asked() == ["1800000"]


def test_a_stranded_write_off_memo_stops_every_supervisor_though_its_revision_moved(backend):
    """A credit of $6,000 lands before the approved write-off's memo is applied, and as the memo
    is reversed another writer records the $12,000 left; the ERP refuses the reversal. The
    supervisor breaches the latest revision and stops stranded, and its successor asks nothing."""
    bob = fresh(SLA_CAP)
    bob = bob.model_copy(
        update={"invoice": bob.invoice.model_copy(update={"amount": Decimal(18000)})}
    )
    invoice = bob.invoice.id
    scripted = world(backend, [bob])
    owed = opened(invoice, invoice, "the invoice owes nothing", AR, DUE, 1_800_000, {}, "opened")
    driven(backend, scripted, lambda _: written(owed))
    moved: list[bool] = []

    def credited() -> None:
        memo = scripted.erp.perform(
            PostMemo(invoice=invoice, amount=Decimal(6000), date="2026-10-30", reason="credit"),
            "credit",
        )
        assert isinstance(memo, Posted)
        scripted.erp.perform(Apply(entry=memo.entry, invoice=invoice), "apply-credit")

    @op_layer
    def another_writer(op: Any) -> Any:
        if isinstance(op, Step) and op.name == "reverse-write-off" and not moved:
            moved.append(True)
            observed = owed.observed(AR, 1_200_000, {}, "a credit observed", {})
            driven(backend, scripted, lambda _: written(observed))
        return (yield op)

    def supervised(*layers: Any) -> Any:
        return driven(
            backend,
            scripted,
            lambda _: collect(invoice, invoice, 0, TOP),
            inner=layers,
            rulers=(),
            finished=False,
        )

    run = supervised(at_apply(credited), another_writer, refusing("reverse-write-off"))
    (park,) = backend.parked(run.task_id)
    bound = bindings(backend.ledger_payloads(run.run_id), park.wake_event)
    approved = {"answers": {WRITE_OFF: {"decision": "approve", "effect": bound[WRITE_OFF]}}}
    answer(backend.engine, park, approved, by=CONTROLLER)
    done = backend.run_until_result(run.task_id)
    assert moved
    stopped = Collected.model_validate(done.result)
    assert (stopped.cause, stopped.obligation.state) == (STRANDED, State.BREACHED)
    successor = supervised()
    assert Collected.model_validate(successor.snapshot.result).cause == State.BREACHED
    assert backend.parked(successor.task_id) == []


def test_a_write_off_memo_left_standing_stops_a_supervisor_of_the_open_obligation(sqlite_app):
    """A write-off memo of the obligation is on record as left standing while the obligation is
    still open: its supervisor, at the top of the ladder, asks no write-off and stops stranded."""
    desk = Desk(sqlite_app, supervision=TOP)
    desk.drained(desk.app.spawn("desk", {"stranded": True}))
    desk.after(DUE)
    collected = desk.collected()
    assert collected is not None
    assert (collected.cause, desk.asked(), desk.owed()) == (STRANDED, [], Decimal(18000))
