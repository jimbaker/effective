"""`collect` supervising what an invoice still owes after the run that opened its obligation ended:
remittances observed and discharging it, an overdue debt offered up the ladder and accepted or
declined, a write-off at the top of the ladder approved or refused, and the watch budget spent.
The engine's clock is held, so a deadline passes when the test moves it; the ERP is the scripted
Odoo, and each remittance is received by it before the bank's event names it."""

import json
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

import pytest
from _cash import CONTROLLER, driven, fresh, gate, replayed, settlement, world
from _clock import HeldClock
from _conformance import Fault, FaultPosition, SqliteBackend

from effective import MeteredInterpreter
from effective.api import claim_ledger
from effective.domain import CallTool
from effective.engines.sqlite import SqliteApp, SqliteLedger
from effective.govern import Exceeded, GateState, Proceed, govern, refuse
from effective.handlers.durable import DurableHandler
from effective.keys import Segment, Subject, compose_key
from effective.layers import DomainLayer, op_layer
from effective.ledgerread import sqlite_payloads
from effective.ops import AppendLedgerRow, LedgerRow, Named, Step
from effective.parked import answer
from effective.permission import REQUESTED, announced, bindings, decided
from examples.agentfirm.ar import key_of
from examples.agentfirm.cases import SLA_CAP
from examples.agentfirm.erp.port import (
    OPS,
    Apply,
    Issue,
    Kind,
    Posted,
    PostMemo,
    Read,
    Receive,
    Statement,
    Unapplied,
    Unapply,
)
from examples.agentfirm.erp.scripted import ScriptedOdoo
from examples.agentfirm.qtc import disputes
from examples.agentfirm.qtc.collect import (
    DISPUTED,
    STRANDED,
    STRANDED_KIND,
    SUPERSEDED,
    WRITE_OFF,
    WRITE_OFF_KIND,
    Collected,
    Supervision,
    above,
    collect,
    stranded_of,
    write_off_policy,
)
from examples.agentfirm.qtc.events import (
    Remittance,
    midnight,
    offer_event,
    remit_event,
)
from examples.agentfirm.qtc.obligation import (
    OBLIGATION,
    Obligation,
    State,
    chains,
    head,
    opened,
    written,
)
from examples.agentfirm.settle import Billed, _owed, _supervisor
from examples.agentfirm.world import World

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
    approvers: dict[str, int] = field(default_factory=lambda: {ALICE: 5_000_000})
    policies: tuple[Any, ...] = ()
    """Policies the gate holds besides the write-off policy."""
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
            write_off_policy(self.approvers),
            *self.policies,
            gate="firm",
            run_id="collect",
            announce=announced,
            decided=decided,
        )
        supervision = self.supervision

        def task(params: dict[str, Any], ctx: Any) -> Any:
            ledger = SqliteLedger(self.app.conn, str(ctx.task_id), self.app.write_lock)
            layers = (gate, *self.layers)
            handler = DurableHandler(ctx, self.world.domain(), ledger=ledger, op_layers=layers)
            if params.get("extend"):
                return handler.run(lambda: written(self.chain()[-1].extended(AR, DUE, "agreed")))
            if params.get("stranded"):
                writing = self.chain()[-1].writing_off(AR, "write-off approved", {})
                row = LedgerRow(
                    event_id=stranded_of(INVOICE, writing.revision),
                    kind=STRANDED_KIND,
                    obligation=INVOICE,
                    revision=writing.revision,
                    memo="MEMO-LEFT",
                )
                return handler.run(lambda: _both_rows(writing, row))
            if params.get("reopen"):
                paid = self.chain()[-1].discharged(AR, 0, {"source": "erp-statement"}, "paid", {})
                again = paid.reopened(AR, 1_800_000, {}, "a chargeback", {})
                return handler.run(lambda: _both(paid, again))
            if params.get("settle"):
                billed = Billed(id=INVOICE, issued=date(2026, 10, 1), due=DUE, amount=1_800_000)
                return handler.run(lambda: _owed(billed, "a credit's settlement", 3))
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
            return handler.run(lambda: collect(INVOICE, INVOICE, 0, supervision, 0))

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

    def decide(self, decision: str, approver: str) -> None:
        (park,) = self.app.parked()
        effect = bindings(sqlite_payloads(self.app.conn, str(self.task)), park.wake_event)
        resolution = {"answers": {WRITE_OFF: {"decision": decision, "effect": effect[WRITE_OFF]}}}
        answer(self.app, park, resolution, by=Segment(approver))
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
        return [row["detail"][0]["amount"] for row in self.rows() if row["kind"] == REQUESTED]

    def owed(self) -> Decimal:
        read = self.erp.perform(Read(invoice=INVOICE), "read")
        assert isinstance(read, Statement)
        return read.owed


def _both(first: Obligation, second: Obligation) -> Any:
    yield from written(first)
    return (yield from written(second))


def _both_rows(revision: Obligation, row: LedgerRow) -> Any:
    yield from written(revision)
    return (yield from claim_ledger(row))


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
    desk.decide("approve", LEAD)
    assert desk.app.parked(), "its proposer's approval does not count"
    desk.decide("approve", ALICE)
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
    desk.decide("approve", ALICE)
    assert desk.owed() == Decimal(12000), "the stale write-off posted no memo"
    asked = [row["detail"][0]["amount"] for row in desk.rows() if row["kind"] == REQUESTED]
    assert asked == ["1800000", "1200000"]
    desk.decide("approve", ALICE)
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
    asked = [row["detail"][0]["amount"] for row in desk.rows() if row["kind"] == REQUESTED]
    assert asked == ["1200000"]


TIMEOUT = 10.0
"""How long a thread of a test waits on another before the test fails."""
TOP = SUPERVISION.model_copy(update={"ladder": ()})
"""A process with no office to offer to: the write-off is asked at the due date."""


def at_step(name: str, act: Callable[[], None], *, after: bool = False) -> Any:
    """An op layer that runs `act` once, as the step `name` is about to be sent, or `after` it is
    answered."""
    done: list[bool] = []

    @op_layer
    def layer(op: Any) -> Any:
        ours = isinstance(op, Step) and op.name == name and not done
        if ours:
            done.append(True)
        if ours and not after:
            act()
        answered = yield op
        if ours and after:
            act()
        return answered

    return layer


def at_apply(act: Callable[[], None]) -> Any:
    """An op layer that runs `act` once, as the write-off's memo is about to be applied."""
    return at_step("apply-write-off", act)


def test_a_credit_applied_before_the_write_off_undoes_it_and_the_rest_is_asked(sqlite_app):
    """Alice approves the write-off of $18,000, and a credit of $6,000 lands between its memo and
    the memo's application: the memo, left $6,000 to match, is unapplied and reversed, and the
    write-off of the $12,000 left is asked and posted."""
    desk = Desk(sqlite_app, supervision=TOP, layers=(at_apply(lambda: desk.credit(6000)),))
    desk.after(DUE)
    desk.decide("approve", ALICE)
    assert (desk.chain()[-1].owed, desk.owed()) == (1_200_000, Decimal(12000))
    desk.decide("approve", ALICE)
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
    desk.decide("approve", ALICE)
    desk.decide("approve", ALICE)
    assert desk.asked() == ["1800000", "1800000"]
    assert (desk.chain()[-1].state, desk.owed()) == (State.WRITTEN_OFF, 0)
    assert set(desk.memos_left()) == {Decimal(0)}


def test_a_write_off_whose_memo_is_refused_is_taken_back_and_asked_again(sqlite_app):
    """The ERP refuses to post the approved write-off's memo: nothing stands to undo, so the
    obligation is taken back to the $18,000 owed rather than breached, and the write-off asked
    again, approved and posted."""
    desk = Desk(sqlite_app, supervision=TOP, layers=(refusing("write-off-memo"),))
    desk.after(DUE)
    desk.decide("approve", ALICE)
    desk.decide("approve", ALICE)
    assert desk.asked() == ["1800000", "1800000"]
    assert State.BREACHED not in [revision.state for revision in desk.chain()]
    assert (desk.chain()[-1].state, desk.owed()) == (State.WRITTEN_OFF, 0)


class HeldLoad:
    """The ERP's transport, holding the first memo load until released, as an expired attempt's
    call still in flight, and refusing the second, as the ERP's own validation would."""

    def __init__(self, transport: Any) -> None:
        self.transport, self.loads = transport, 0
        self.sent, self.release = threading.Event(), threading.Event()

    def call(self, model: str, method: str, *args: Any, **kwargs: Any) -> Any:
        if (model, method) == ("account.move", "load"):
            self.loads += 1
            if self.loads == 1:
                self.sent.set()
                assert self.release.wait(TIMEOUT)
            elif self.loads == 2:
                return {"ids": False, "messages": [{"message": "the period is locked"}]}
        return self.transport.call(model, method, *args, **kwargs)


class Workers(World):
    """A World whose every worker holds one of its own over the one ERP, as two processes would,
    so one worker's call does not wait on another's lock."""

    def domain(self, layers: Sequence[DomainLayer[Any]] = ()) -> MeteredInterpreter:
        return World(erp=self.erp).domain(layers)


def test_a_refused_memo_leaves_no_key_for_its_expired_attempt_to_post_under(sqlite_app):
    """Alice approves the write-off and the collector's memo post stalls past its lease; its retry
    posts under the same key and the ERP refuses. The write-off is taken back and approved again,
    and the stalled post, landing last, posts nothing: no $18,000 memo stands unmatched."""
    desk = Desk(sqlite_app, supervision=TOP)
    desk.world = Workers(erp=desk.erp)
    desk.app.conn.execute("UPDATE tasks SET max_attempts=2 WHERE task_id=?", (str(desk.task),))
    load = HeldLoad(desk.erp.transport)
    desk.erp.transport = load
    desk.after(DUE)
    stalled = threading.Thread(target=lambda: desk.decide("approve", ALICE))
    stalled.start()
    try:
        assert load.sent.wait(TIMEOUT)
        desk.clock.advance(timedelta(days=1))
        desk.drained()
        assert stalled.is_alive()
        assert desk.chain()[-1].state == State.OPEN
        desk.decide("approve", ALICE)
        assert (desk.chain()[-1].state, desk.owed()) == (State.WRITTEN_OFF, 0)
    finally:
        load.release.set()
        stalled.join(TIMEOUT)
    assert set(desk.memos_left()) == {Decimal(0)}


PENDING = compose_key(t"test-decision:{Subject(INVOICE)}")
"""Where the dispute a test opens on the invoice would be resolved."""


def test_a_dispute_waiting_on_its_decision_stops_the_supervisor_short_of_a_write_off(sqlite_app):
    """A credit on the invoice waits for its decision at the top of the ladder: the supervisor asks
    no write-off and stops disputed, the $18,000 still owed."""
    desk = Desk(sqlite_app, supervision=SUPERVISION.model_copy(update={"ladder": ()}))
    desk.drained(desk.app.spawn("desk", {"dispute": True}))
    desk.after(DUE)
    collected = desk.collected()
    assert collected is not None
    assert (collected.settled, collected.cause) == (False, DISPUTED)
    assert [row for row in desk.rows() if row["kind"] in (REQUESTED, WRITE_OFF_KIND)] == []
    assert desk.owed() == Decimal(18000)


def test_a_dispute_opened_while_a_write_off_waits_on_its_approval_holds_the_memo(sqlite_app):
    """A credit is filed on the invoice while Alice weighs the write-off of $18,000: her approval
    posts nothing, and the supervisor stops disputed."""
    desk = Desk(sqlite_app, supervision=SUPERVISION.model_copy(update={"ladder": ()}))
    desk.after(DUE)
    assert desk.app.parked(), "the write-off waits for an approver"
    desk.drained(desk.app.spawn("desk", {"dispute": True}))
    desk.decide("approve", ALICE)
    collected = desk.collected()
    assert collected is not None
    assert (collected.cause, desk.owed()) == (DISPUTED, Decimal(18000))


def test_a_write_off_approved_while_a_dispute_opened_holds_on_either_engine(backend):
    """The supervisor parks on its write-off on its engine, and a dispute opens before Alice's
    approval: the engine's run of it after her decision posts nothing."""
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
        return (yield from collect(invoice, invoice, 0, terms, 0))

    run = driven(backend, scripted, program, approvers=(), finished=False)
    (park,) = backend.parked(run.task_id)
    decision = compose_key(t"test-decision:{Subject(invoice)}")
    driven(backend, scripted, lambda _: disputes.opened(invoice, decision))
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
    desk.decide("reject", ALICE)
    breached = desk.chain()[-1]
    assert (breached.state, breached.office, breached.detail["approver"]) == (
        State.BREACHED,
        LEAD,
        ALICE,
    )
    assert desk.owed() == Decimal(18000)


def test_a_write_off_no_policy_covers_is_refused_unasked_and_breaches(sqlite_app):
    desk = Desk(sqlite_app, approvers={"controller": 250_000})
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


def test_a_payment_larger_than_what_is_owed_records_what_is_left_of_it(desk):
    desk.remit(20000)
    paid = desk.chain()[-1]
    assert (paid.note, paid.owed) == ("remittance applied", 0)
    assert (paid.detail["amount"], paid.detail["unapplied"]) == ("2000000", "200000")


def refuse_every_write_off(op: Any, state: GateState) -> Any:
    match op:
        case AppendLedgerRow(row=row) if row.kind == WRITE_OFF_KIND:
            return refuse("write-offs are frozen this quarter", policy="freeze")
        case _:
            return Proceed()


def test_a_write_off_refused_by_another_policy_too_is_not_taken_as_the_policys(sqlite_app):
    """The approval policy refuses the write-off unasked, and a freeze refuses it as well: the
    supervisor does not record the breach as the approval policy's, and the refusal ends its
    task."""
    desk = Desk(
        sqlite_app,
        supervision=SUPERVISION.model_copy(update={"ladder": ()}),
        approvers={},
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
    """The run's budget, not the approval policy, refuses the write-off: the obligation is not
    breached, and the supervisor ends unsettled, its loop governed."""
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
    desk.decide("approve", ALICE)
    breached = desk.chain()[-1]
    assert (breached.state, breached.detail["step"]) == (State.BREACHED, "reverse-write-off")
    assert breached.detail["memo"] in {e.id for e in desk.erp.entries(INVOICE)}
    assert desk.asked() == ["1800000"]


def test_a_stranded_write_off_memo_is_breached_though_another_writer_tries_to_move_it(backend):
    """A credit of $6,000 lands before the approved write-off's memo is applied, and as the memo
    is reversed another writer tries to record the $12,000 left on the revision the write-off was
    approved at; the ERP refuses the reversal. The write-off's revision holds the obligation, so
    the other writer lands nothing; the supervisor breaches the write-off and stops stranded, and
    its successor asks nothing."""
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
            lambda _: collect(invoice, invoice, 0, TOP, 0),
            inner=layers,
            approvers=(),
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
    assert (stopped.obligation.revision, stopped.obligation.owed) == (2, 1_800_000), (
        "opened, writing off, breached: the other writer's revision landed nothing"
    )
    successor = supervised()
    assert Collected.model_validate(successor.snapshot.result).cause == State.BREACHED
    assert backend.parked(successor.task_id) == []


def test_a_successor_breaches_a_write_off_its_predecessor_left_stranded(sqlite_app):
    """A collector recorded its write-off's memo as left standing and died before breaching the
    obligation: the collector that next reads the obligation breaches it, asks no write-off, and
    stops stranded."""
    desk = Desk(sqlite_app, supervision=TOP)
    desk.drained(desk.app.spawn("desk", {"stranded": True}))
    desk.after(DUE)
    collected = desk.collected()
    assert collected is not None
    assert (collected.cause, desk.chain()[-1].state) == (STRANDED, State.BREACHED)
    assert (desk.asked(), desk.owed()) == ([], Decimal(18000))


def after_apply(act: Callable[[], None]) -> Any:
    """An op layer that runs `act` once, as the write-off's memo has just been applied."""
    done: list[bool] = []

    @op_layer
    def layer(op: Any) -> Any:
        result = yield op
        if isinstance(op, Step) and op.name == "apply-write-off" and not done:
            done.append(True)
            act()
        return result

    return layer


def test_the_settlement_records_nothing_over_a_write_off_in_flight(sqlite_app):
    """A credit's settlement reads the obligation and the statement as the approved write-off's
    memo has just been applied, the invoice owing nothing: it ends at the write-off under way,
    writing no revision over it, and the write-off is kept."""
    settled: list[Any] = []
    settles = after_apply(
        lambda: settled.append(desk.drained(desk.app.spawn("desk", {"settle": True})))
    )
    desk = Desk(sqlite_app, supervision=TOP, layers=(settles,))
    desk.after(DUE)
    desk.decide("approve", ALICE)
    ((done,),) = [settled]
    assert done.state == "completed", done
    (left, owed) = done.result
    assert (Obligation.model_validate(left).state, owed) == (State.WRITING_OFF, 0)
    assert [o.state for o in desk.chain()] == [State.OPEN, State.WRITING_OFF, State.WRITTEN_OFF]
    assert desk.owed() == 0


def before_claim(act: Callable[[], None]) -> Any:
    """An op layer that runs `act` once, as an approved write-off's revision is about to land."""
    done: list[bool] = []

    @op_layer
    def layer(op: Any) -> Any:
        writing = isinstance(op, AppendLedgerRow) and op.row.kind == OBLIGATION
        if writing and op.row.get("state") == State.WRITING_OFF and not done:
            done.append(True)
            act()
        return (yield op)

    return layer


def test_a_write_off_lands_only_on_the_revision_approved(sqlite_app):
    """A credit of $6,000 is recorded after Alice's approval was checked and before the write-off
    lands: the approved write-off of $18,000 lands nothing and posts no memo, and the write-off of
    the $12,000 left is asked, approved and kept."""

    def credited() -> None:
        desk.credit(6000)
        desk.drained(desk.app.spawn("desk", {"credited": 600_000}))

    desk = Desk(sqlite_app, supervision=TOP, layers=(before_claim(credited),))
    desk.after(DUE)
    desk.decide("approve", ALICE)
    assert (desk.memos_left(), desk.asked()) == ([Decimal(0)], ["1800000", "1200000"])
    desk.decide("approve", ALICE)
    assert (desk.chain()[-1].state, desk.owed()) == (State.WRITTEN_OFF, 0)


def test_a_collector_of_an_earlier_episode_stops_once_the_obligation_reopens(sqlite_app):
    """The obligation is paid and reopened while its collector waits on Alice's approval: the
    reopening is another episode's, so her approval posts nothing and the collector stops
    superseded, the $18,000 left to the episode's own collector."""
    desk = Desk(sqlite_app, supervision=TOP)
    desk.after(DUE)
    desk.drained(desk.app.spawn("desk", {"reopen": True}))
    desk.decide("approve", ALICE)
    collected = desk.collected()
    assert collected is not None
    assert (collected.settled, collected.cause) == (False, SUPERSEDED)
    assert (desk.memos_left(), desk.owed()) == ([], Decimal(18000))


@dataclass
class Dies:
    """An op layer under which a collector dies at every op `at` matches, before sending it: its
    task fails once its attempts are spent. A step or a row it dies at is kept, to land late."""

    at: Callable[[Any], bool]
    sent: list[Step] = field(default_factory=list)
    rows: list[LedgerRow] = field(default_factory=list)

    def layer(self) -> Any:
        @op_layer
        def dying(op: Any) -> Any:
            if self.at(op):
                if isinstance(op, Step) and not self.sent:
                    self.sent.append(op)
                if isinstance(op, AppendLedgerRow) and not self.rows:
                    self.rows.append(op.row)
                raise RuntimeError("the collector died")
            return (yield op)

        return dying


def _step(name: str) -> Callable[[Any], bool]:
    return lambda op: isinstance(op, Step) and op.name == name


def _revision(note: str) -> Callable[[Any], bool]:
    return lambda op: (
        isinstance(op, AppendLedgerRow)
        and op.row.kind == OBLIGATION
        and op.row.get("note") == note
    )


DEATHS: dict[str, tuple[Callable[[Any], bool], bool]] = {
    "before its memo": (_step("write-off-memo"), False),
    "before its memo's application": (_step("apply-write-off"), False),
    "before the write-off is kept": (_revision("written off"), False),
    "before the memo is unapplied": (_step("unapply-write-off"), True),
    "before the memo is reversed": (_step("reverse-write-off"), True),
    "before what is owed is recorded": (_revision("write-off undone"), True),
}
"""Where a collector dies in its approved write-off of $18,000, and whether a credit of $6,000
lands before the memo's application, so the write-off is taken back."""


@dataclass
class Collection:
    """Bob's invoice of $18,000 on the scripted Odoo, its obligation opened, and collectors of it
    run as tasks on `backend`, each write-off they ask approved by the controller."""

    backend: Any

    def __post_init__(self) -> None:
        bob = fresh(SLA_CAP)
        bob = bob.model_copy(
            update={"invoice": bob.invoice.model_copy(update={"amount": Decimal(18000)})}
        )
        self.invoice = bob.invoice.id
        self.world = world(self.backend, [bob])
        owed = opened(
            self.invoice,
            self.invoice,
            "the invoice owes nothing",
            AR,
            DUE,
            1_800_000,
            {},
            "opened",
        )
        driven(self.backend, self.world, lambda _: written(owed))

    def credit(self) -> None:
        """A credit memo of $6,000 posted and applied outside the collector."""
        memo = self.world.erp.perform(
            PostMemo(
                invoice=self.invoice, amount=Decimal(6000), date="2026-10-30", reason="credit"
            ),
            "credit",
        )
        assert isinstance(memo, Posted)
        self.credited = memo.entry
        self.world.erp.perform(Apply(entry=memo.entry, invoice=self.invoice), "apply-credit")

    def charge_back(self) -> None:
        """The credit memo unapplied, so the invoice owes its $6,000 again."""
        undo = Unapply(entry=self.credited, invoice=self.invoice, undoes="apply-credit")
        assert isinstance(self.world.erp.perform(undo, "charge-back"), Unapplied)

    def collector(self, *layers: Any, fault: Fault | None = None) -> tuple[Any, Any]:
        """A collector's task run to its end, every write-off it asks approved."""
        backend = self.backend
        run = driven(
            backend,
            self.world,
            lambda _: collect(self.invoice, self.invoice, 0, TOP, 0),
            inner=layers,
            fault=fault,
            approvers=(),
            finished=False,
        )
        while parked := backend.parked(run.task_id):
            for park in parked:
                bound = bindings(backend.ledger_payloads(run.run_id), park.wake_event)
                approve = {"decision": "approve", "effect": bound[WRITE_OFF]}
                answer(backend.engine, park, {"answers": {WRITE_OFF: approve}}, by=CONTROLLER)
            backend.run_until_result(run.task_id)
        return backend.run_until_result(run.task_id), run

    def asked(self, run: Any) -> list[str]:
        rows = self.backend.ledger_payloads(run.run_id)
        return [row["detail"][0]["amount"] for row in rows if row["kind"] == REQUESTED]

    def memos_left(self) -> set[Decimal]:
        """What each credit memo on the invoice's account has left to match."""
        erp = self.world.erp
        return {
            erp.residual(e.id) for e in erp.entries(self.invoice) if e.kind == Kind.CREDIT_MEMO
        }

    def owed(self) -> Decimal:
        read = self.world.erp.perform(Read(invoice=self.invoice), "read")
        assert isinstance(read, Statement)
        return read.owed

    def latest(self) -> Obligation:
        snapshot = driven(self.backend, self.world, lambda _: head(self.invoice)).snapshot
        return Obligation.model_validate(snapshot.result)


@pytest.mark.parametrize("death", DEATHS)
def test_a_successor_takes_back_a_dead_collectors_write_off_and_its_late_call_lands_nothing(
    backend, death
):
    """A collector dies, for good, partway through its approved write-off. Its successor takes
    the write-off back, whatever it had done, and asks again of what is owed; that write-off is
    approved and kept. The ERP call the dead collector was sending then lands: it moves nothing,
    and every write-off memo is matched in full or reversed."""
    at, credited = DEATHS[death]
    books, dies = Collection(backend), Dies(at)
    dead, _ = books.collector(*((at_apply(books.credit),) if credited else ()), dies.layer())
    assert dead.state == "failed", dead
    done, run = books.collector()
    assert done.state == "completed", done
    assert books.asked(run) == ["1200000" if credited else "1800000"]
    assert (books.latest().state, books.owed()) == (State.WRITTEN_OFF, 0)
    for late in dies.sent:
        assert isinstance(late.op, CallTool)
        assert isinstance(late.idempotency_key, Named)
        books.world.erp.perform(OPS.validate_python(late.op.args), key_of(late.idempotency_key))
    assert (books.owed(), books.memos_left()) == (0, {Decimal(0)})


def test_a_write_off_whose_statement_still_owes_is_taken_back_though_its_memo_is_spent(backend):
    """A $6,000 payment is taken back after the $12,000 memo is applied in full and before the
    statement is read. The memo has nothing left to match and the invoice owes $6,000, so the
    write-off is taken back, and the write-off of $18,000 asked."""
    books = Collection(backend)
    books.credit()
    charged = at_step("apply-write-off", books.charge_back, after=True)
    done, run = books.collector(charged)
    assert done.state == "completed", done
    assert books.asked(run) == ["1200000", "1800000"]
    assert (books.latest().state, books.owed()) == (State.WRITTEN_OFF, 0)


def test_a_dead_collectors_late_keep_lands_nothing_over_the_take_back_of_its_memo(backend):
    """A collector dies as it is about to keep its write-off. The row it would have written is
    claimed by a task of its own as its successor is about to reverse the memo. No engine lets the
    dead attempt write it, and the successor's own hold on the write-off came first, so the row
    would land nothing if one did."""
    books, dies = Collection(backend), Dies(_revision("written off"))
    dead, _ = books.collector(dies.layer())
    assert dead.state == "failed", dead
    (keep,) = dies.rows

    def lands() -> None:
        driven(books.backend, books.world, lambda _: claim_ledger(keep))

    done, run = books.collector(at_step("reverse-write-off", lands))
    assert done.state == "completed", done
    assert books.asked(run) == ["1800000"]
    assert (books.latest().state, books.owed()) == (State.WRITTEN_OFF, 0)
    assert books.memos_left() == {Decimal(0)}


CRASHES = [
    "ledger;obligation:",
    "step;tool:write-off-memo",
    "step;tool:apply-write-off",
    "step;tool:unapply-write-off",
    "step;tool:reverse-write-off",
]
"""The ops of a write-off taken back and asked again an engine crashes a collector at: its
`writing-off` revision, then each ERP step."""


@pytest.mark.parametrize("position", list(FaultPosition))
@pytest.mark.parametrize("target", CRASHES)
def test_a_collector_crashed_at_a_write_off_op_resumes_its_own_write_off(
    backend, position, target
):
    """A credit of $6,000 lands before the approved write-off's memo is applied, and the engine
    crashes the collector at one op of the write-off, before the op or after it committed: the
    collector's next attempt finishes its own write-off where its journal left off, takes it back,
    and the write-off of the $12,000 left is kept. A replay of the finished run calls nothing."""
    books, fault = Collection(backend), Fault(on_name=target, position=position)
    done, run = books.collector(at_apply(books.credit), fault=fault)
    assert fault.fired == 1, target
    assert done.state == "completed", done
    assert books.asked(run) == ["1800000", "1200000"]
    assert (books.latest().state, books.owed(), books.memos_left()) == (
        State.WRITTEN_OFF,
        0,
        {Decimal(0)},
    )
    replayed(backend, run, lambda: collect(books.invoice, books.invoice, 0, TOP, 0), gated=gate)


def test_a_collector_past_its_lease_lands_nothing_over_its_successors_take_back(sqlite_app):
    """Alice approves the write-off of $18,000; its memo is applied, the invoice owes nothing,
    and the collector pauses before keeping it while its lease runs out and its task fails. Its
    successor holds the write-off with a revision of its own and takes it back. The first
    collector then sends its keep: it lands on the revision the successor holds, so nothing, and
    the successor records the $18,000 owed again."""
    keeping, closing = threading.Event(), threading.Event()
    keep, close = threading.Event(), threading.Event()

    @op_layer
    def paused(op: Any) -> Any:
        if isinstance(op, AppendLedgerRow) and op.row.kind == OBLIGATION:
            if op.row.get("note") == "written off":
                keeping.set()
                assert keep.wait(TIMEOUT)
            elif op.row.get("note") == "write-off undone":
                closing.set()
                assert close.wait(TIMEOUT)
        return (yield op)

    desk = Desk(sqlite_app, supervision=TOP, layers=(paused,))
    desk.after(DUE)
    first = threading.Thread(target=lambda: desk.decide("approve", ALICE))
    first.start()
    successor = None
    try:
        assert keeping.wait(TIMEOUT)
        desk.clock.advance(timedelta(days=1))
        desk.app.work_batch()
        expired = desk.app.fetch_task_result(desk.task)
        assert expired is not None
        assert expired.state == "failed"
        desk.task = desk.app.spawn("desk", {})
        successor = threading.Thread(target=desk.drained)
        successor.start()
        assert closing.wait(TIMEOUT)
        assert desk.owed() == Decimal(18000), "the successor reversed the memo"
        keep.set()
        first.join(TIMEOUT)
        close.set()
        successor.join(TIMEOUT)
    finally:
        keep.set()
        close.set()
        first.join(TIMEOUT)
        if successor is not None:
            successor.join(TIMEOUT)
    latest = desk.chain()[-1]
    assert (latest.state, latest.owed, desk.owed()) == (State.OPEN, 1_800_000, Decimal(18000))
    assert "written off" not in {o.note for o in desk.chain()}


def test_a_collector_started_late_watches_the_episode_it_was_spawned_for():
    """The first episode's collector is spawned and held back. The obligation is paid and reopened,
    and the second episode's collector applies its approved write-off's memo and pauses before
    keeping it. The held-back collector then starts: it stops superseded, touching nothing, and
    the write-off is kept."""
    backend = SqliteBackend()
    keeping, keep = threading.Event(), threading.Event()
    threads: list[threading.Thread] = []
    try:
        books = Collection(backend)
        initial = books.latest()
        billed = Billed(id=books.invoice, issued=DUE, due=DUE, amount=1_800_000)

        @op_layer
        def paused(op: Any) -> Any:
            if isinstance(op, AppendLedgerRow) and op.row.get("note") == "written off":
                keeping.set()
                assert keep.wait(TIMEOUT)
            return (yield op)

        def collecting(params: dict[str, Any], ctx: Any) -> Any:
            with backend.ledger(str(ctx.task_id)) as ledger:
                layers = (gate(str(ctx.task_id)), paused)
                handler = DurableHandler(
                    ctx, books.world.domain(), ledger=ledger, op_layers=layers
                )
                watched = params["obligation"], params["invoice"], params["remitted"]
                return handler.run(lambda: collect(*watched, TOP, params["episode"]))

        backend.register_body("collect", collecting)

        def supervised(obligation: Obligation) -> UUID:
            def spawned(run: str) -> Any:
                process = settlement(run).model_copy(update={"supervision": TOP})
                return _supervisor(obligation, billed, process)

            return UUID(driven(backend, books.world, spawned).result)

        held_back = supervised(initial)
        backend.app.conn.execute(
            "UPDATE tasks SET available_at=? WHERE task_id=?", (1e20, str(held_back))
        )
        paid = initial.discharged(initial.office, 0, {}, "paid", {})
        reopened = paid.reopened(initial.office, initial.owed, {}, "a chargeback", {})
        driven(backend, books.world, lambda _: _both(paid, reopened))
        current = supervised(reopened)
        backend.run_until_result(current)
        (park,) = backend.parked(current)
        bound = bindings(backend.ledger_payloads(str(current)), park.wake_event)
        approve = {"decision": "approve", "effect": bound[WRITE_OFF]}
        answer(backend.engine, park, {"answers": {WRITE_OFF: approve}}, by=CONTROLLER)
        threads.append(threading.Thread(target=lambda: backend.run_until_result(current)))
        threads[-1].start()
        assert keeping.wait(TIMEOUT)
        backend.app.conn.execute(
            "UPDATE tasks SET available_at=0 WHERE task_id=?", (str(held_back),)
        )
        late = backend.run_until_result(held_back)
        assert Collected.model_validate(late.result).cause == SUPERSEDED
        keep.set()
        threads[-1].join(TIMEOUT)
        assert (books.latest().state, books.owed()) == (State.WRITTEN_OFF, 0)
        assert books.memos_left() == {Decimal(0)}
    finally:
        keep.set()
        for thread in threads:
            thread.join(TIMEOUT)
        backend.close()
