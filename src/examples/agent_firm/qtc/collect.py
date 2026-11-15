"""`collect`: supervise an obligation after the run that opened it has ended.

The supervisor is its own durable task, spawned once for the obligation, so the debt keeps a
watcher whatever happened to the run that opened it. Each watch is a level of a `fixpoint` that
reads the world once and writes the obligation's next revision.

- **Offered:** it waits for the offeree's reply. The offeree's acceptance opens it again with a
  grace period; another office's reply, or none by the deadline, declines it, and the offerer
  still answers for it.
- **Open:** it waits for the next remittance, applies it, and observes or discharges the
  obligation on the statement. With none by the due date, it offers the obligation up the
  ladder, and at its top asks for a write-off.
- **Settled:** it waits for nothing.

An office offered the obligation has `offer_days` to accept, counted from its due date, or from
the deadline of the last offer declined when that is later.

A write-off is gated by `write_off_mandate`: the office proposing it cannot approve it, and an
approver's limit must cover the amount. Approved, it posts and applies a memo, so the books, not
the obligation, say the invoice owes nothing; refused, the obligation is breached and stays on the
record against the office that held it.

`Collected(settled=True)` is a settled obligation. `settled=False` is the watch budget spent with
the obligation still open, which a later supervisor, or a person, has to take up.
"""

from datetime import date, timedelta
from decimal import Decimal
from functools import partial
from typing import Annotated, assert_never

from pydantic import BaseModel, ConfigDict, Field

from effective.api import Effect, claim_ledger, scoped
from effective.combinators import Converged, Unconverged, fixpoint
from effective.govern import Policy, Refusal, Refused, Unbound
from effective.keys import Subject, compose_key
from effective.ops import Arrived, Expired, LedgerRow, Named, WaitOutcome

from ..ar import performed, statement
from ..erp.port import Apply, PostMemo, Statement
from ..mandate import mandate
from ..saga import Landed, Outcome, Rejected
from ..sla.contract import Cents, amount
from .events import OfferAnswer, Remittance, midnight, offer_event, remit_event, world_event_until
from .events import statement_evidence as evidence_of
from .obligation import Obligation, StaleObligation, State, head, settled, written

WRITE_OFF = "approve-write-off"
"""The policy that gates a write-off, and the name its answer comes back under."""

WRITE_OFF_KIND = "write-off"
"""The ledger kind of a proposed write-off."""


class Supervision(BaseModel):
    """How the firm supervises what it is owed."""

    model_config = ConfigDict(frozen=True)

    ladder: tuple[str, ...]
    """Who an overdue obligation is offered to next, in order; at the top, a write-off."""
    grace_days: Annotated[int, Field(ge=0)]
    """How long an office that accepts an overdue obligation has to collect it."""
    offer_days: Annotated[int, Field(ge=1)]
    """How long an office has to accept an obligation offered to it."""
    watches: Annotated[int, Field(ge=1)]
    """How many watches one supervisor makes before it stops unsettled."""


class Watch(BaseModel):
    model_config = ConfigDict(frozen=True)

    obligation: Obligation
    remitted: int
    """How many of the invoice's remittances the firm has read."""
    declined: tuple[str, ...] = ()
    """The offerees whose offers lapsed or were answered by another office."""
    lapsed: date | None = None
    """The deadline of the last offer declined, from which the next office's window runs."""


class Collected(BaseModel):
    settled: bool
    cause: str
    obligation: Obligation


class MissingObligation(LookupError):
    """A supervisor spawned for an obligation the ledger does not hold."""

    def __init__(self, id: str) -> None:
        super().__init__(id)
        self.id = id

    def __str__(self) -> str:
        return f"no obligation {self.id} on the ledger"


class FractionalCents(ValueError):
    """A statement owing an amount that is not a whole number of cents."""

    def __init__(self, invoice: str, owed: Decimal) -> None:
        super().__init__(invoice, owed)
        self.invoice, self.owed = invoice, owed

    def __str__(self) -> str:
        return f"the statement of {self.invoice} owes {self.owed}, not a whole number of cents"


def write_off_mandate(rulers: dict[str, Cents]) -> Policy:
    """Every write-off is asked of a ruler other than the office proposing it whose limit, in
    cents, covers what it forgives."""
    return mandate(
        WRITE_OFF,
        WRITE_OFF_KIND,
        prompt="approve this write-off?",
        measure=lambda row: int(str(row["amount"])),
        rulers=rulers,
        unasked=0,
        terms=lambda row: {
            k: str(row[k]) for k in ("obligation", "invoice", "amount", "revision")
        },
    )


def collect(id: str, invoice: str, remitted: int, supervision: Supervision) -> Effect[Collected]:
    """Watch obligation `id` on `invoice`, whose first `remitted` remittances the firm has read,
    until it is settled or the watch budget is spent."""
    start = yield from head(id)
    if start is None:
        raise MissingObligation(id)

    def watched(watch: Watch) -> Effect[Watch]:
        match watch.obligation.state:
            case State.OFFERED:
                return (yield from _offer(watch, supervision))
            case State.OPEN:
                return (yield from _owed(watch, invoice, supervision))
            case State.DISCHARGED | State.WRITTEN_OFF | State.BREACHED:
                return watch
            case unreachable:
                assert_never(unreachable)

    loop = partial(
        fixpoint,
        Watch(obligation=start, remitted=remitted),
        watched,
        budget=supervision.watches,
        converged=lambda _before, after: settled(after.obligation),
    )
    match (yield from scoped(compose_key(t"collect:{Subject(id)}"), loop)):
        case Converged(value=Watch(obligation=obligation)):
            return Collected(settled=True, cause=obligation.state, obligation=obligation)
        case Unconverged(value=Watch(obligation=obligation), cause=cause):
            return Collected(settled=False, cause=cause, obligation=obligation)
        case unreachable:
            assert_never(unreachable)


def _moved(
    watch: Watch,
    *revisions: Obligation,
    remitted: int | None = None,
    declined: str | None = None,
    lapsed: date | None = None,
) -> Effect[Watch]:
    """Write each revision in turn; a stale one hands the watch the revision the ledger holds."""
    latest = watch.obligation
    for revision in revisions:
        landed: Obligation | StaleObligation = yield from written(revision)
        match landed:
            case Obligation():
                latest = landed
            case StaleObligation(held=held):
                return watch.model_copy(update={"obligation": held})
            case unreachable:
                assert_never(unreachable)
    return Watch(
        obligation=latest,
        remitted=watch.remitted if remitted is None else remitted,
        declined=watch.declined + (() if declined is None else (declined,)),
        lapsed=watch.lapsed if lapsed is None else lapsed,
    )


def _offer(watch: Watch, supervision: Supervision) -> Effect[Watch]:
    obligation = watch.obligation
    match obligation.offered_to, obligation.respond_by:
        case str(offeree), respond_by if respond_by is not None:
            pass
        case _:
            raise ValueError(obligation)
    answer = offer_event(obligation.id, obligation.revision)
    outcome: WaitOutcome[OfferAnswer] = yield from world_event_until(
        answer, OfferAnswer, midnight(respond_by)
    )
    match outcome:
        case Arrived(payload=OfferAnswer(office=office)) if office == offeree:
            took = obligation.accepted(office, "accepted")
            due = respond_by + timedelta(days=supervision.grace_days)
            return (yield from _moved(watch, took, took.extended(office, due, "grace to collect")))
        case Arrived(payload=OfferAnswer(office=office)):
            detail = {"answered by": office, "offered to": offeree}
            lapsed = obligation.declined("another office answered the offer", detail)
            return (yield from _moved(watch, lapsed, declined=offeree, lapsed=respond_by))
        case Expired():
            lapsed = obligation.declined("the offer lapsed", {"offered to": offeree})
            return (yield from _moved(watch, lapsed, declined=offeree, lapsed=respond_by))
        case unreachable:
            assert_never(unreachable)


def _owed(watch: Watch, invoice: str, supervision: Supervision) -> Effect[Watch]:
    obligation = watch.obligation
    remit = remit_event(invoice, watch.remitted)
    outcome: WaitOutcome[Remittance] = yield from world_event_until(
        remit, Remittance, midnight(obligation.due)
    )
    match outcome:
        case Arrived(payload=Remittance() as remittance):
            return (yield from _remitted(watch, invoice, remittance))
        case Expired():
            pass
        case unreachable:
            assert_never(unreachable)
    next_up: str | None = above(supervision.ladder, obligation.office, watch.declined)
    match next_up:
        case str(office):
            since = max(obligation.due, watch.lapsed or obligation.due)
            respond_by = since + timedelta(days=supervision.offer_days)
            offered = obligation.offered(obligation.office, office, respond_by, "overdue")
            return (yield from _moved(watch, offered))
        case None:
            return (yield from _written_off(watch, invoice))
        case unreachable:
            assert_never(unreachable)


def above(ladder: tuple[str, ...], office: str, declined: tuple[str, ...] = ()) -> str | None:
    """Who an obligation `office` holds is offered to when it falls overdue: the next office up
    `ladder` that has not declined it, or `None` at the top. An office off the ladder offers to
    its foot."""
    at = ladder.index(office) + 1 if office in ladder else 0
    return next((up for up in ladder[at:] if up not in declined), None)


def _cents(invoice: str, read: Statement) -> Cents:
    cents = read.owed * 100
    if cents != cents.to_integral_value():
        raise FractionalCents(invoice, read.owed)
    return int(cents)


def _remitted(watch: Watch, invoice: str, remittance: Remittance) -> Effect[Watch]:
    obligation, payment = watch.obligation, remittance.payment
    fact = Named(compose_key(t"collect:{Subject(invoice)},{Subject(payment)}"))
    applied: Outcome = yield from performed(
        "apply-remittance", Apply(entry=payment, invoice=invoice), fact
    )
    read = yield from statement(invoice)
    owed, evidence = _cents(invoice, read), evidence_of(read)
    match applied:
        case Landed():
            note, detail = "remittance applied", {"payment": payment}
        case Rejected(reason=reason):
            note, detail = "remittance not applied", {"payment": payment, "reason": reason}
        case unreachable:
            assert_never(unreachable)
    if owed == 0:
        revision = obligation.discharged(obligation.office, owed, evidence, note, detail)
    else:
        revision = obligation.observed(obligation.office, owed, evidence, note, detail)
    return (yield from _moved(watch, revision, remitted=watch.remitted + 1))


def _proposed(obligation: Obligation, invoice: str) -> LedgerRow:
    return LedgerRow(
        event_id=compose_key(t"write-off:{Subject(obligation.id)}"),
        kind=WRITE_OFF_KIND,
        obligation=obligation.id,
        revision=obligation.revision,
        invoice=invoice,
        amount=obligation.owed,
        proposed_by=obligation.office,
    )


def _written_off(watch: Watch, invoice: str) -> Effect[Watch]:
    obligation = watch.obligation
    try:
        yield from claim_ledger(_proposed(obligation, invoice))
    except Unbound:
        # A ruling on another effect is no denial: the terms changed under it.
        raise
    except Refused as refused:
        # Only the mandate's refusal, alone, breaches the obligation. Any other, a budget's
        # among them, is the run's to answer, and a budget's ends the supervisor governed.
        match refused.refusals:
            case (Refusal(policy=policy, by=by, reason=reason),) if policy == WRITE_OFF:
                detail = {"ruler": str(by or ""), "reason": reason}
                breach = obligation.breached(obligation.office, "write-off refused", detail)
                return (yield from _moved(watch, breach))
            case _:
                raise
    memo = PostMemo(
        invoice=invoice,
        amount=amount(obligation.owed),
        date=obligation.due.isoformat(),
        reason="write-off",
    )
    posted: Outcome = yield from performed(
        "write-off-memo", memo, Named(compose_key(t"write-off-memo:{Subject(invoice)}"))
    )
    match posted:
        case Landed(value=str(entry)):
            pass
        case Rejected(reason=reason):
            note = "write-off approved and not posted"
            breach = obligation.breached(obligation.office, note, {"reason": reason})
            return (yield from _moved(watch, breach))
        case Landed():
            note = "write-off approved and not posted"
            breach = obligation.breached(obligation.office, note, {"reason": "no memo entry"})
            return (yield from _moved(watch, breach))
        case unreachable:
            assert_never(unreachable)
    fact = Named(compose_key(t"apply-write-off:{Subject(invoice)}"))
    yield from performed("apply-write-off", Apply(entry=entry, invoice=invoice), fact)
    read = yield from statement(invoice)
    owed, detail = _cents(invoice, read), {"memo": entry}
    if owed != 0:
        note = "write-off posted and money still owed"
        breach = obligation.breached(obligation.office, note, detail | {"owed": str(read.owed)})
        return (yield from _moved(watch, breach))
    closed = obligation.written_off(obligation.office, 0, evidence_of(read), "written off", detail)
    return (yield from _moved(watch, closed))


__all__ = [
    "WRITE_OFF",
    "WRITE_OFF_KIND",
    "Collected",
    "FractionalCents",
    "MissingObligation",
    "Supervision",
    "Watch",
    "above",
    "collect",
    "write_off_mandate",
]
