"""An obligation's transitions, who may make each and on what evidence; its revisions on the
ledger, two from one revision landing one; the chain the host reads back and draws; and the events
the world sends about it."""

import json
from collections.abc import Callable
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any

import pytest
from pydantic import ValidationError

from effective.api import Effect
from effective.engines.sqlite import SqliteApp, SqliteLedger
from effective.graph.view import Link, to_chain
from effective.handlers.durable import DurableHandler
from examples.agentfirm.erp.port import Statement
from examples.agentfirm.qtc.events import (
    Remittance,
    midnight,
    offer_event,
    remit_event,
    statement_evidence,
)
from examples.agentfirm.qtc.obligation import (
    Bar,
    IllegalTransition,
    Obligation,
    StaleObligation,
    State,
    chains,
    current,
    head,
    links,
    opened,
    settled,
    written,
)

AR, COLLECTIONS = "accounts-receivable", "collections"
READ = {"source": "erp-statement", "digest": "sha256-1"}
OWED = opened(
    id="INV-BOB-2026-09",
    subject="INV-BOB-2026-09",
    condition="the invoice owes nothing",
    office=AR,
    due=date(2026, 10, 30),
    owed=1_800_000,
    evidence=READ,
    note="the settlement left $18,000",
)
"""The paper's $18,000 left to collect from Bob after the $12,000 credit."""
OFFERED = OWED.offered(AR, COLLECTIONS, date(2026, 11, 2), "overdue")
WRITING = OWED.writing_off(AR, "write-off approved", {"approved": "0"})
"""A write-off of the $18,000 approved, its memo not yet posted."""


def test_an_offer_leaves_the_offerer_accountable_until_the_offeree_accepts():
    assert (OFFERED.state, OFFERED.office, OFFERED.offered_to) == (State.OFFERED, AR, COLLECTIONS)
    took = OFFERED.accepted(COLLECTIONS, "accepted")
    assert (took.state, took.office, took.offered_to, took.respond_by) == (
        State.OPEN,
        COLLECTIONS,
        None,
        None,
    )


def test_a_lapsed_offer_returns_the_obligation_to_the_offerer():
    lapsed = OFFERED.declined("no answer by the deadline", {"offered to": COLLECTIONS})
    assert (lapsed.state, lapsed.office, lapsed.offered_to) == (State.OPEN, AR, None)
    assert lapsed.detail == {"offered to": COLLECTIONS}


def test_each_revision_follows_the_last_and_says_who_made_it():
    later = OWED.observed(AR, 600_000, READ, "PAY-BOB-120 applied", {"payment": "PAY-BOB-120"})
    paid = later.discharged(AR, 0, READ, "PAY-BOB-60 applied", {"payment": "PAY-BOB-60"})
    assert [o.revision for o in (OWED, later, paid)] == [0, 1, 2]
    assert [(o.owed, o.by) for o in (later, paid)] == [(600_000, AR), (0, AR)]
    assert settled(paid)
    assert not settled(later)


def test_a_discharged_obligation_reopens_on_evidence_of_money_owed_in_an_episode_of_its_own():
    paid = OWED.discharged(AR, 0, READ, "paid", {})
    again = paid.reopened(AR, 500_000, READ, "a chargeback", {"payment": "PAY-BOB-60"})
    assert (again.state, again.office, again.owed) == (State.OPEN, AR, 500_000)
    assert [o.episode for o in (OWED, paid, again)] == [0, 0, 1]


@pytest.mark.parametrize(
    ("ended", "state", "owed"),
    [
        (lambda: WRITING.written_off(AR, 0, READ, "written off", {}), State.WRITTEN_OFF, 0),
        (lambda: WRITING.taken_back(AR, 600_000, READ, "undone", {}), State.OPEN, 600_000),
        (lambda: WRITING.taken_back(AR, 0, READ, "undone", {}), State.DISCHARGED, 0),
        (lambda: WRITING.breached(AR, "memo not taken back", {}), State.BREACHED, 1_800_000),
    ],
    ids=["kept", "taken back owing", "taken back owing nothing", "breached"],
)
def test_a_write_off_in_flight_holds_its_revision_until_it_is_kept_or_taken_back(
    ended, state, owed
):
    """The approved write-off's revision is unsettled, and ends kept, taken back to what the
    statement then shows, or breached, in the episode it began in."""
    assert (WRITING.state, settled(WRITING), WRITING.owed) == (State.WRITING_OFF, False, 1_800_000)
    after = ended()
    assert (after.state, after.owed, after.episode) == (state, owed, 0)


ILLEGAL: dict[str, tuple[Callable[[], Obligation], str, Bar]] = {
    "discharged-while-owed": (lambda: OWED.discharged(AR, 100, READ, "x", {}), AR, Bar.STILL_OWED),
    "written-off-while-owed": (
        lambda: WRITING.written_off(AR, 100, READ, "x", {}),
        AR,
        Bar.STILL_OWED,
    ),
    "written-off-unapproved": (lambda: OWED.written_off(AR, 0, READ, "x", {}), AR, Bar.STATE),
    "writing-off-by-another-office": (
        lambda: OWED.writing_off(COLLECTIONS, "x", {}),
        COLLECTIONS,
        Bar.OFFICE,
    ),
    "writing-off-while-offered": (lambda: OFFERED.writing_off(AR, "x", {}), AR, Bar.STATE),
    "taken-back-while-open": (lambda: OWED.taken_back(AR, 100, READ, "x", {}), AR, Bar.STATE),
    "taken-back-by-another-office": (
        lambda: WRITING.taken_back(COLLECTIONS, 100, READ, "x", {}),
        COLLECTIONS,
        Bar.OFFICE,
    ),
    "observed-while-writing-off": (
        lambda: WRITING.observed(AR, 100, READ, "x", {}),
        AR,
        Bar.STATE,
    ),
    "discharged-while-writing-off": (
        lambda: WRITING.discharged(AR, 0, READ, "x", {}),
        AR,
        Bar.STATE,
    ),
    "observed-with-nothing-owed": (
        lambda: OWED.observed(AR, 0, READ, "x", {}),
        AR,
        Bar.NOTHING_OWED,
    ),
    "observed-owing-less-than-nothing": (
        lambda: OWED.observed(AR, -1, READ, "x", {}),
        AR,
        Bar.NOTHING_OWED,
    ),
    "reopened-owing-less-than-nothing": (
        lambda: OWED.discharged(AR, 0, READ, "x", {}).reopened(AR, -1, READ, "x", {}),
        AR,
        Bar.NOTHING_OWED,
    ),
    "reopened-with-nothing-owed": (
        lambda: OWED.discharged(AR, 0, READ, "x", {}).reopened(AR, 0, READ, "x", {}),
        AR,
        Bar.NOTHING_OWED,
    ),
    "observed-by-another-office": (
        lambda: OWED.observed(COLLECTIONS, 100, READ, "x", {}),
        COLLECTIONS,
        Bar.OFFICE,
    ),
    "extended-by-another-office": (
        lambda: OWED.extended(COLLECTIONS, date(2026, 12, 1), "x"),
        COLLECTIONS,
        Bar.OFFICE,
    ),
    "offered-to-itself": (lambda: OWED.offered(AR, AR, date(2026, 11, 2), "x"), AR, Bar.ITSELF),
    "accepted-by-another-office": (
        lambda: OFFERED.accepted("collections-lead", "x"),
        "collections-lead",
        Bar.OFFEREE,
    ),
    "discharged-while-offered": (
        lambda: OFFERED.discharged(AR, 0, READ, "x", {}),
        AR,
        Bar.STATE,
    ),
    "accepted-while-open": (lambda: OWED.accepted(COLLECTIONS, "x"), COLLECTIONS, Bar.STATE),
    "breached-once-discharged": (
        lambda: OWED.discharged(AR, 0, READ, "x", {}).breached(AR, "x", {}),
        AR,
        Bar.STATE,
    ),
    "reopened-while-open": (lambda: OWED.reopened(AR, 100, READ, "x", {}), AR, Bar.STATE),
}
"""A transition its state, its office or its evidence bars, who tried it, and the bar."""


@pytest.mark.parametrize("case", ILLEGAL)
def test_a_barred_transition_raises_naming_its_bar(case):
    transition, by, bar = ILLEGAL[case]
    with pytest.raises(IllegalTransition) as raised:
        transition()
    assert (raised.value.bar, raised.value.by) == (bar, by)


class Untouched:
    """A world these tasks must not reach."""

    def run(self, op: Any) -> Any:
        raise AssertionError("the obligation reached the world", op)


def ran(app: SqliteApp, program: Callable[[], Effect[Any]]) -> Any:
    def task(params: dict[str, Any], ctx: Any) -> Any:
        ledger = SqliteLedger(app.conn, str(ctx.task_id), app.write_lock)
        return DurableHandler(ctx, Untouched(), ledger=ledger).run(program)

    app.register_task("p")(task)
    done = app.run_until_result(app.spawn("p", {}))
    assert done is not None
    assert done.state == "completed", done
    return done.result


def test_two_transitions_from_one_revision_land_one(sqlite_app):
    """A discharge and an observation read from the first revision: the first claims the next
    revision, and the second, holding stale evidence, lands nothing."""
    paid = OWED.discharged(AR, 0, READ, "paid", {})
    seen = OWED.observed(AR, 600_000, READ, "part paid", {})

    def program() -> Effect[list[Any]]:
        yield from written(OWED)
        landed = [(yield from written(paid)), (yield from written(seen))]
        return [*landed, (yield from head(OWED.id))]

    first, second, latest = ran(sqlite_app(":memory:"), program)
    assert Obligation.model_validate(first) == paid == Obligation.model_validate(latest)
    assert StaleObligation.model_validate(second).held == paid


@pytest.mark.parametrize("held", [OWED, OFFERED], ids=["first", "second"])
def test_the_latest_revision_read_up_from_one_held_is_the_head(sqlite_app, held):
    """A settlement that already holds a revision reads the chain on from it, and finds the
    revision a read from the first finds."""
    took = OFFERED.accepted(COLLECTIONS, "accepted")

    def program() -> Effect[list[Any]]:
        for revision in (OWED, OFFERED, took):
            yield from written(revision)
        return [(yield from current(held)), (yield from head(OWED.id))]

    found = ran(sqlite_app(":memory:"), program)
    assert [Obligation.model_validate(one) for one in found] == [took, took]


def test_the_host_reads_each_chain_back_in_revision_order(sqlite_app):
    other = opened("INV-ERIN-2026-09", "INV-ERIN-2026-09", "paid", AR, OWED.due, 100, READ, "x")
    took = OFFERED.accepted(COLLECTIONS, "accepted")

    def program() -> Effect[None]:
        for revision in (OWED, other, OFFERED, took):
            yield from written(revision)

    app = sqlite_app(":memory:")
    ran(app, program)
    rows = app.conn.execute("SELECT payload FROM ledger ORDER BY seq DESC")
    found = chains(json.loads(row[0]) for row in rows)
    assert found == {OWED.id: [OWED, OFFERED, took], other.id: [other]}


def test_the_chain_draws_each_revision_with_its_office_owed_and_evidence():
    took = OFFERED.accepted(COLLECTIONS, "accepted")
    drawn = to_chain(links([OWED, OFFERED, took]))
    assert drawn.splitlines() == [
        "graph LR",
        '  c0["open<br/>revision: 0<br/>episode: 0<br/>office: accounts-receivable'
        "<br/>owed: 18000.00<br/>due: 2026-10-30<br/>evidence: erp-statement"
        '<br/>by: accounts-receivable<br/>note: the settlement left $18,000"]',
        '  c1["offered<br/>revision: 1<br/>episode: 0<br/>office: accounts-receivable'
        "<br/>offered to: collections<br/>owed: 18000.00<br/>due: 2026-10-30"
        '<br/>evidence: erp-statement<br/>by: accounts-receivable<br/>note: overdue"]',
        '  c2["open<br/>revision: 2<br/>episode: 0<br/>office: collections<br/>owed: 18000.00'
        "<br/>due: 2026-10-30<br/>evidence: erp-statement<br/>by: collections"
        '<br/>note: accepted"]',
        "  c0 --> c1",
        "  c1 --> c2",
    ]


@pytest.mark.parametrize(
    ("written", "drawn"),
    [
        ('he said "hi"', "he said #quot;hi#quot;"),
        ("#quot; as typed", "#35;quot; as typed"),
        ("<b>paid</b>", "#lt;b#gt;paid#lt;/b#gt;"),
        ("x <invoice> y", "x #lt;invoice#gt; y"),
        ("&lt; as typed", "#amp;lt; as typed"),
        ("two\nlines", "two<br/>lines"),
    ],
)
def test_a_chain_writes_its_labels_text_as_entities(written, drawn):
    """Mermaid reads `"`, `#`, `<`, `>` and `&` in a label as markup or as an entity: each is
    written as the entity for itself, so the label shows the text as written."""
    (_, node) = to_chain([Link(written, (("note", written),))]).splitlines()
    assert node == f'  c0["{drawn}<br/>note: {drawn}"]'


def test_the_chain_tells_apart_revisions_whose_note_is_the_same():
    """Two payments applied: one note, and the payment each applied in its detail."""
    first = OWED.observed(AR, 1_000_000, READ, "payment applied", {"payment": "PAY-BOB-80"})
    second = first.observed(AR, 400_000, READ, "payment applied", {"payment": "PAY-BOB-60"})
    _, one, two, _ = to_chain(links([first, second])).splitlines()
    assert "<br/>payment: PAY-BOB-80" in one
    assert "<br/>payment: PAY-BOB-60" in two


def test_a_revision_is_validated_as_the_first_is():
    """A transition's revision is checked against the model, so the ledger never holds a
    revision `head` cannot read back."""
    with pytest.raises(ValidationError):
        OWED.extended(AR, "not a date", "x")  # ty: ignore[invalid-argument-type]


def test_each_remittance_and_each_offer_has_its_own_event():
    names = [
        remit_event("INV-BOB-2026-09", 0),
        remit_event("INV-BOB-2026-09", 1),
        remit_event("INV-ERIN-2026-09", 0),
        offer_event("INV-BOB-2026-09", 1),
        offer_event("INV-BOB-2026-09", 3),
    ]
    assert len(set(names)) == len(names)


def test_a_remittance_moves_money():
    with pytest.raises(ValidationError):
        Remittance(payment="PAY-BOB-0", amount=0, received=date(2026, 10, 1), advice="")


def test_an_observation_rests_on_the_statement_it_read():
    owed = Statement(owed=Decimal("18000.00"), entries=[])
    paid = Statement(owed=Decimal("0.00"), entries=[])
    assert statement_evidence(owed) != statement_evidence(paid)
    assert statement_evidence(owed) == statement_evidence(owed.model_copy())


def test_midnight_is_the_first_instant_of_the_given_day_in_utc():
    assert midnight(date(2026, 10, 30)) == datetime(2026, 10, 30, tzinfo=UTC)


@pytest.mark.parametrize(
    ("state", "ended"),
    [
        (State.OPEN, False),
        (State.OFFERED, False),
        (State.WRITING_OFF, False),
        (State.DISCHARGED, True),
        (State.WRITTEN_OFF, True),
        (State.BREACHED, True),
    ],
)
def test_the_supervisor_stops_at_a_settled_state(state, ended):
    assert settled(OWED.model_copy(update={"state": state})) is ended
