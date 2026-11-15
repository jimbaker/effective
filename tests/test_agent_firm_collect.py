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
from _clock import HeldClock

from effective.engines.sqlite import SqliteApp, SqliteLedger
from effective.govern import Exceeded, GateState, Proceed, govern, refuse
from effective.handlers.durable import DurableHandler
from effective.keys import Segment
from effective.ledgerread import sqlite_payloads
from effective.ops import AppendLedgerRow
from effective.parked import answer
from examples.agent_firm.cases import SLA_CAP
from examples.agent_firm.erp.port import Issue, Read, Receive, Statement
from examples.agent_firm.erp.scripted import ScriptedOdoo
from examples.agent_firm.qtc.collect import (
    WRITE_OFF,
    WRITE_OFF_KIND,
    Collected,
    Supervision,
    above,
    collect,
    write_off_mandate,
)
from examples.agent_firm.qtc.events import (
    Remittance,
    midnight,
    offer_event,
    remit_event,
)
from examples.agent_firm.qtc.obligation import Obligation, State, chains, opened, written
from examples.agent_firm.resolve import announced, bindings, ruled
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
            handler = DurableHandler(ctx, self.world.domain(), ledger=ledger, op_layers=(gate,))
            if params.get("extend"):
                return handler.run(lambda: written(self.chain()[-1].extended(AR, DUE, "agreed")))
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

        self.app.register_task("desk")(task)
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
