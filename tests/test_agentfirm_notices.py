"""What the firm tells Bob about his invoice, and how each notice reaches him.

A settlement logs its notice before its ending and hands it to the obligation's collector, which
sends it, and its own reminders, from the log (`qtc.notices`). The tests drive Bob's month: the
deduction's credit approved leaves $18,000 open, its collector watches it, and the clock is held
on the day Bob paid, so a reminder comes only once the test moves the clock past the due date.
"""

import json
from datetime import date, timedelta
from typing import Any
from uuid import UUID

import pytest
from _month import BOB, PAID, Month, filing

from effective.domain import SPAWN_TOOL, CallTool
from effective.engines.sqlite import SqliteLedger
from effective.handlers.durable import idempotency_key_for
from effective.keys import Key, Subject, compose_key
from effective.ops import LedgerRow, Writer
from examples.agentfirm.cases import DiscountTerm
from examples.agentfirm.qtc.events import Remittance, midnight, remit_event
from examples.agentfirm.qtc.notices import LOGGED, NOTIFY, OUTCOME, TRIED, logged_key
from examples.agentfirm.settle import (
    SUPERVISED,
    SUPERVISOR,
    TAKEOVER,
    Billed,
    Denied,
    EarlyPaymentDiscount,
    Settled,
)


@pytest.fixture
def month(sqlite_app) -> Month:
    return Month(sqlite_app)


class Channel:
    """The customer's channel, answering each call in turn from `answers` and then `{"ok":
    True}`, and keeping every call: its delivery key and what it was sent."""

    def __init__(self, *answers: dict[str, Any]) -> None:
        self.answers = list(answers)
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def __call__(self, op: CallTool[Any]) -> dict[str, Any]:
        self.calls.append((op.args["idempotency_key"], dict(op.args)))
        return self.answers.pop(0) if self.answers else {"ok": True}

    def told(self, result: str) -> list[str]:
        """The keys each notice of a settlement ending `result` was sent under."""
        return [
            key
            for key, args in self.calls
            if args["what"] == "notice" and args["content"]["result"] == result
        ]


def _channel(month: Month, channel: Channel) -> Channel:
    month.world.operations = {**month.world.operations, NOTIFY: channel}
    return channel


def _rows(month: Month, kind: str) -> list[dict[str, Any]]:
    rows = month.app.conn.execute(
        "SELECT payload FROM ledger WHERE kind = ? ORDER BY seq", (kind,)
    )
    return [json.loads(row[0]) for row in rows]


def _outcomes(month: Month, position: int) -> list[str]:
    return [row["outcome"] for row in _rows(month, OUTCOME) if row["position"] == position]


def _approved(month: Month) -> Settled:
    task = month.settle(filing("deduction"))
    month.decide(task, "approve")
    return Settled.model_validate(month.result(task))


def _past_due(month: Month) -> None:
    """Move the clock past Bob's due date, and let every task run."""
    month.clock.advance_to(midnight(BOB.due) + timedelta(seconds=1))
    while month.app.work_batch():
        pass


def test_a_notice_handed_to_a_running_collector_is_sent_on_its_next_watch(month):
    """The approval's notice waits in the log while the collector waits on Bob; once the due date
    passes, the collector sends it once, with what is still owed, and then its reminder."""
    channel = _channel(month, Channel())
    settled = _approved(month)
    assert channel.calls == []
    _past_due(month)
    sent = [(args["what"], args["content"]) for _, args in channel.calls]
    assert sent == [
        (
            "notice",
            {
                "result": "settled",
                "credited": 1_200_000,
                "discount": 0,
                "earlier": [],
                "open": 1_800_000,
            },
        ),
        ("reminder", {"invoice": BOB.id, "owed": 1_800_000, "due": BOB.due.isoformat()}),
    ]
    assert settled.collector is not None


def test_a_refused_notice_is_sent_again_under_a_new_key(month):
    channel = _channel(month, Channel({"ok": False, "reason": "bounced"}))
    _approved(month)
    _past_due(month)
    first, again = channel.told("settled")
    assert first != again
    assert _outcomes(month, 0) == ["refused", "sent"]


def test_a_notice_whose_outcome_is_unknown_is_asked_again_under_the_same_key(month):
    channel = _channel(month, Channel({"ok": None}))
    _approved(month)
    _past_due(month)
    first, again = channel.told("settled")
    assert first == again
    assert _outcomes(month, 0) == ["unknown", "sent"]


def test_a_notice_refused_at_every_try_is_left_undelivered_after_its_tries(month):
    """The process tries a notice three times; each try is refused and on the ledger."""
    bounced = {"ok": False, "reason": "bounced"}
    channel = _channel(month, Channel(bounced, bounced, bounced))
    _approved(month)
    _past_due(month)
    assert len(set(channel.told("settled"))) == 3
    assert _outcomes(month, 0) == ["refused", "refused", "refused"]
    assert [row["position"] for row in _rows(month, TRIED)].count(0) == 3


def test_a_notice_handed_to_an_ended_collector_is_sent_once_by_its_successor(month):
    """Bob pays the rest and the collector, its obligation discharged, ends. The email filing's
    settlement then hands its notice to a successor, which sends it and ends; the approval's
    notice, sent by the first collector, is not sent again."""
    channel = _channel(month, Channel())
    first = _approved(month)
    rest = Remittance(payment="PAY-BOB-30", amount=3_000_000, received=PAID.received, advice="")
    month.receive(rest)
    month.app.emit_event(remit_event(BOB.id, 1), rest.model_dump(mode="json"))
    assert first.collector is not None
    assert month.app.run_until_result(UUID(first.collector)).state == "completed"
    later = month.settle(filing("email", paid=False), executor="run-2")
    ended = month.result(later)
    successor = ended["collector"]
    assert successor not in (None, first.collector)
    assert month.app.run_until_result(UUID(successor)).state == "completed"
    assert len(channel.told("settled")) == 1
    assert len(channel.told(ended["result"])) == 1
    assert [row.get("ended") for row in _rows(month, SUPERVISED)] == [None, "completed"]
    logged = [(row["what"], row.get("number")) for row in _rows(month, LOGGED)]
    assert logged == [("notice", None), ("closed", 0), ("notice", None), ("closed", 1)]


def test_a_notice_handed_while_another_settlement_spawns_the_collector_is_sent_once(month):
    """A claim row stands in for another settlement that claimed the obligation's collector and
    has not spawned it: this settlement names no collector, and a collector the test then spawns
    in the claim's place sends this notice once."""
    channel = _channel(month, Channel())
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
    assert channel.calls == []
    params = {
        "obligation": BOB.id,
        "invoice": BOB.id,
        "remitted": 1,
        "supervision": month.supervision.model_dump(mode="json"),
        "episode": 0,
    }
    month.app.spawn("collect", params)
    _past_due(month)
    assert len(channel.told("denied")) == 1


def test_a_notice_logged_after_the_collector_closed_is_handed_to_a_successor(month):
    """The collector closed the log after the approval's notice and has not yet ended: the
    email filing's notice lands after it, so its settlement spawns a successor, recorded as
    replacing a collector that closed, which sends the notice once."""
    channel = _channel(month, Channel())
    first = _approved(month)
    SqliteLedger(month.app.conn, "run-0", month.app.write_lock).append(
        LedgerRow(
            event_id=logged_key(BOB.id, 1),
            kind=LOGGED,
            obligation=BOB.id,
            what="closed",
            by="closed:the-first-collector",
            episode=0,
            number=0,
        )
    )
    ended = month.result(month.settle(filing("email", paid=False), executor="run-2"))
    assert ended["collector"] not in (None, first.collector)
    assert [row.get("ended") for row in _rows(month, SUPERVISED)] == [None, "closed"]
    _past_due(month)
    assert len(channel.told(ended["result"])) == 1


def test_a_discount_the_settlement_applied_is_in_its_notice(month):
    """Frank pays the discounted balance within the term: his notice tells him of the $400."""
    frank = Billed(id="frank", issued=date(2026, 9, 1), due=date(2026, 10, 1), amount=2_000_000)
    paid = Remittance(payment="frank-paid", amount=1_960_000, received=date(2026, 9, 8), advice="")
    month.issue(frank)
    month.receive(paid)
    request = EarlyPaymentDiscount(
        invoice=frank, remittance=paid, term=DiscountTerm(percent=2, days=10)
    )
    result = month.result(month.settle(request))
    assert month.app.run_until_result(UUID(result["collector"])).state == "completed"
    assert [sent["content"] for sent in month.world.sent] == [
        {"result": "settled", "credited": None, "discount": 40_000, "earlier": [], "open": 0}
    ]


def test_an_earlier_credit_the_settlement_posted_is_in_its_notice(sqlite_app):
    """The deduction's credit is approved and its application rejected, so it is left unposted;
    the email filing's settlement posts it and ends exhausted, and its notice names the
    $12,000 it posted."""
    month = Month(sqlite_app, rejecting="sla-memo:apply-credit")
    first = month.settle(filing("deduction"))
    month.decide(first, "approve")
    assert month.result(first)["result"] == "unposted"
    later = month.result(month.settle(filing("email", paid=False), executor="run-2"))
    assert later["result"] == "exhausted"
    (logged,) = _rows(month, LOGGED)
    assert logged["content"] == {
        "result": "exhausted",
        "credited": None,
        "discount": 0,
        "earlier": [1_200_000],
        "open": 1_800_000,
    }


def test_a_notice_handed_after_another_settlement_failed_before_spawning_is_sent_once(month):
    """The deduction's settlement claims the collector and fails before it spawns one, on its
    last attempt. The email filing's settlement finds that claim abandoned, takes it over, and
    spawns the collector, which sends its notice once."""
    channel = _channel(month, Channel())
    spawn = month.world.operations[SPAWN_TOOL]

    def unavailable(op: CallTool[Any]) -> Any:
        raise RuntimeError("the spawn service is unavailable")

    month.world.operations = {**month.world.operations, SPAWN_TOOL: unavailable}
    owner = month.settle(filing("deduction"), max_attempts=1)
    assert month.app.fetch_task_result(owner).state == "failed"
    month.world.operations = {**month.world.operations, SPAWN_TOOL: spawn}
    task = month.settle(filing("email", paid=False), executor="run-2")
    month.decide(task, "reject")
    collector = Denied.model_validate(month.result(task)).collector
    assert collector is not None
    assert [row["abandoned"] for row in _rows(month, TAKEOVER)] != []
    _past_due(month)
    assert len(channel.told("denied")) == 1


def test_a_later_call_hands_a_notice_whose_collector_claim_was_since_abandoned(month):
    """The claim's holder is still running when the deduction's settlement ends, so it names no
    collector. The holder then ends without spawning one, and the next call on the ended
    settlement takes the claim over, so its notice is sent once."""
    channel = _channel(month, Channel())
    release = Key.parse("release")
    month.app.register_task("holding")(lambda params, ctx: ctx.await_event(release))
    holder = month.app.spawn("holding", {})
    token = idempotency_key_for(Writer(task=str(holder), placement=Key.parse("claimant")))
    SqliteLedger(month.app.conn, str(holder), month.app.write_lock).append(
        LedgerRow(
            event_id=compose_key(t"obligation-supervisor:{Subject(BOB.id)}"),
            kind=SUPERVISOR,
            obligation=BOB.id,
            executor="run-0",
            token=token.stored(),
        )
    )
    task = month.settle(filing("deduction"))
    month.decide(task, "reject")
    assert Denied.model_validate(month.result(task)).collector is None
    assert month.app.fetch_task_result(holder).state == "waiting"
    month.app.emit_event(release, {})
    assert month.app.run_until_result(holder).state == "completed"
    again = Denied.model_validate(month.result(month.settle(filing("deduction"))))
    assert again.collector is not None
    _past_due(month)
    assert len(channel.told("denied")) == 1


def test_an_abandoned_claim_another_settlement_took_over_is_left_to_it(month):
    """Another settlement holds the takeover of the abandoned claim: this settlement spawns no
    collector of its own."""
    spawn = month.world.operations[SPAWN_TOOL]

    def unavailable(op: CallTool[Any]) -> Any:
        raise RuntimeError("the spawn service is unavailable")

    month.world.operations = {**month.world.operations, SPAWN_TOOL: unavailable}
    month.settle(filing("deduction"), max_attempts=1)
    month.world.operations = {**month.world.operations, SPAWN_TOOL: spawn}
    SqliteLedger(month.app.conn, "run-9", month.app.write_lock).append(
        LedgerRow(
            event_id=compose_key(t"obligation-supervisor-takeover:{Subject(BOB.id)}"),
            kind=TAKEOVER,
            obligation=BOB.id,
            executor="run-9",
            token="another-takers-token",
        )
    )
    task = month.settle(filing("email", paid=False), executor="run-2")
    month.decide(task, "reject")
    assert Denied.model_validate(month.result(task)).collector is None
    spawned = month.app.conn.execute("SELECT count(*) FROM tasks WHERE name = 'collect'")
    assert spawned.fetchone()[0] == 0


def test_a_dispute_open_on_the_invoice_holds_the_reminder(month):
    """The deduction's credit waits on Alice past the due date, its dispute open on the invoice:
    the collector, which spawned before the approval park, reminds Bob of nothing."""
    channel = _channel(month, Channel())
    task = month.settle(filing("deduction"))
    _past_due(month)
    assert [args["what"] for _, args in channel.calls] == []
    month.decide(task, "approve")
    assert Settled.model_validate(month.result(task)).credit is not None


def test_a_takeover_whose_owner_also_failed_is_taken_over_in_turn(month):
    """The deduction's settlement claims the collector and fails before it spawns; the email
    filing's settlement takes the claim over and fails too. The portal filing's settlement takes
    over the takeover, spawns the collector, and its notice is sent once."""
    channel = _channel(month, Channel())
    spawn = month.world.operations[SPAWN_TOOL]

    def unavailable(op: CallTool[Any]) -> Any:
        raise RuntimeError("the spawn service is unavailable")

    month.world.operations = {**month.world.operations, SPAWN_TOOL: unavailable}
    first = month.settle(filing("deduction"), max_attempts=1)
    second = month.settle(filing("email", paid=False), executor="run-2", max_attempts=1)
    assert [month.app.fetch_task_result(t).state for t in (first, second)] == ["failed", "failed"]
    month.world.operations = {**month.world.operations, SPAWN_TOOL: spawn}
    third = month.settle(filing("portal", paid=False), executor="run-3")
    month.decide(third, "reject")
    assert Denied.model_validate(month.result(third)).collector is not None
    assert len(_rows(month, TAKEOVER)) == 2
    _past_due(month)
    assert len(channel.told("denied")) == 1
