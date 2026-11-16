"""`collect`: supervise an obligation in a durable task of its own.

The supervisor runs apart from the run that opened the obligation, so the debt keeps a watcher
whatever happens to that run. Each watch is a level of a `fixpoint` that reads the world once and
writes the obligation's next revision.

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

Before a write-off is asked, and again once it is approved, the supervisor reads the obligation's
latest revision, the invoice's disputes (`qtc.disputes`) and its statement: a revision another
writer made, or a statement owing another amount, hands the next watch that revision, and a
dispute open on the invoice, a filing's settlement not yet ended, stops the supervisor
`disputed`.

An approved write-off's memo and application are keyed by the revision it was asked of. It is kept
only when the memo, applied, has nothing left to match and the invoice owes nothing; otherwise the
memo is unapplied and reversed, and the next watch asks again of what is owed then. A credit
applied before the write-off's application so leaves the write-off undone; one applied after finds
the invoice owing nothing. A memo the ERP will not take back is recorded under its revision, and
every supervisor of the obligation then stops `stranded` short of another write-off. A supervisor
that ends between its memo and its application leaves the memo unapplied until a successor's
write-off of the same revision, asked and approved again, applies it under the same keys.

`Collected(settled=True)` is a settled obligation. `settled=False` is the watch budget spent with
the obligation still open, or the supervisor stopped `disputed`, which a later supervisor, or a
person, has to take up.
"""

from datetime import date, timedelta
from decimal import Decimal
from functools import partial
from typing import Annotated, assert_never

from pydantic import BaseModel, ConfigDict, Field

from effective.api import Effect, claim_ledger, read_ledger, scoped, step
from effective.combinators import Converged, Unconverged, fixpoint
from effective.domain import CallTool
from effective.govern import Policy, Refusal, Refused, Unbound
from effective.keys import Index, Key, Name, Subject, compose_key
from effective.ops import Arrived, Expired, LedgerRow, Named, WaitOutcome

from ..ar import ERP, key_of, performed, statement
from ..erp.port import RESULTS, Applied, Apply, ErpResult, PostMemo, Reverse, Statement, Unapply
from ..erp.port import Refused as Declined
from ..mandate import mandate
from ..saga import Landed, Outcome, Rejected
from ..sla.contract import Cents, amount
from .disputes import unresolved
from .events import OfferAnswer, Remittance, midnight, offer_event, remit_event, world_event_until
from .events import statement_evidence as evidence_of
from .obligation import Obligation, StaleObligation, State, head, settled, written

WRITE_OFF = "approve-write-off"
"""The policy that gates a write-off, and the name its answer comes back under."""

WRITE_OFF_KIND = "write-off"
"""The ledger kind of a proposed write-off."""

DISPUTED = "disputed"
"""The cause a supervisor stops with when its write-off waits on a filing's open settlement."""

MEMO, APPLY, UNAPPLY, REVERSE = (
    "write-off-memo",
    "apply-write-off",
    "unapply-write-off",
    "reverse-write-off",
)
"""The ERP steps of a write-off, each keyed by the obligation and the revision it was asked of."""

NOT_POSTED = "write-off approved and not posted"

STRANDED, STRANDED_KIND = "stranded", "write-off-stranded"
"""The cause a supervisor stops with, and the ledger kind it records, when the ERP will not take
back a write-off's memo: the memo stands for a person, and no supervisor asks another write-off of
the obligation."""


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
    held: bool = False
    """Whether the watch stopped at a write-off a dispute on the invoice holds."""
    stranded: bool = False
    """Whether the watch stopped at a write-off memo the ERP would not take back."""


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


class UnreadableWriteOff(RuntimeError):
    """An ERP answer to a write-off's application that is neither an application nor a
    refusal."""

    def __init__(self, obligation: str, revision: int, answer: object) -> None:
        super().__init__(obligation, revision, answer)
        self.obligation, self.revision, self.answer = obligation, revision, answer

    def __str__(self) -> str:
        return (
            f"the write-off of {self.obligation} at revision {self.revision} was answered "
            f"{self.answer!r}"
        )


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
    until it is settled, the watch budget is spent, or a dispute on the invoice stops its
    write-off."""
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
        converged=lambda _before, after: settled(after.obligation) or after.held or after.stranded,
    )
    match (yield from scoped(compose_key(t"collect:{Subject(id)}"), loop)):
        case Converged(value=Watch(obligation=obligation, stranded=True)):
            return Collected(settled=False, cause=STRANDED, obligation=obligation)
        case Converged(value=Watch(obligation=obligation, held=True)):
            return Collected(settled=False, cause=DISPUTED, obligation=obligation)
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
    """The write-off of `obligation`'s revision: one per revision, so a write-off asked of a
    revision since moved leaves the next one to be asked."""
    at = Index(obligation.revision)
    return LedgerRow(
        event_id=compose_key(t"write-off:{Subject(obligation.id)},rev={at:default=0}"),
        kind=WRITE_OFF_KIND,
        obligation=obligation.id,
        revision=obligation.revision,
        invoice=invoice,
        amount=obligation.owed,
        proposed_by=obligation.office,
    )


def _changed(watch: Watch, invoice: str) -> Effect[Watch | None]:
    """The watch a write-off of the watch's revision gives way to, read again before the ask
    and after the approval; `None` when nothing changed:

    | what is read                                  | the watch it gives way to          |
    |-----------------------------------------------|------------------------------------|
    | another writer moved the obligation past it   | the latest revision                |
    | a write-off memo of it stands, not taken back | this one, stopped `stranded`       |
    | a dispute on the invoice is open              | this one, stopped `disputed`       |
    | the statement shows another amount owed       | the revision that observes it      |

    A dispute opened after the second read is not seen; a credit applied after it is, by the memo
    left something to match, or by the invoice owing nothing when the credit is applied."""
    latest = yield from head(watch.obligation.id)
    if latest is not None and latest.revision != watch.obligation.revision:
        return watch.model_copy(update={"obligation": latest})
    if (yield from _stranded(watch.obligation)):
        return watch.model_copy(update={"stranded": True})
    if (yield from unresolved(invoice)):
        return watch.model_copy(update={"held": True})
    obligation = watch.obligation
    read = yield from statement(invoice)
    owed = _cents(invoice, read)
    if owed == obligation.owed:
        return None
    note = "the statement read before a write-off"
    if owed == 0:
        settled_by = obligation.discharged(obligation.office, 0, evidence_of(read), note, {})
        return (yield from _moved(watch, settled_by))
    return (
        yield from _moved(
            watch, obligation.observed(obligation.office, owed, evidence_of(read), note, {})
        )
    )


def _written_off(watch: Watch, invoice: str) -> Effect[Watch]:
    """The obligation's write-off, asked of its approver and posted only while nothing
    `_changed` reads has changed since the watch read its revision: the revision the latest, no
    dispute open on the invoice, the statement owing what the revision does."""
    if (changed := (yield from _changed(watch, invoice))) is not None:
        return changed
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
    if (changed := (yield from _changed(watch, invoice))) is not None:
        return changed
    return (yield from _posted(watch, invoice))


def _fact(step: str, obligation: str, revision: int) -> Named:
    at = Index(revision)
    return Named(
        compose_key(t"write-off-erp:{Name(step)},{Subject(obligation)},rev={at:default=0}")
    )


def _applied(obligation: Obligation, entry: str, invoice: str) -> Effect[Decimal | None]:
    """The memo `entry` applied to `invoice`: what it has left to match, or `None` when the ERP
    refused the application."""
    op = Apply(entry=entry, invoice=invoice)
    call = CallTool(name=ERP, args=op.model_dump(mode="json"), result_schema=dict)
    fact = _fact(APPLY, obligation.id, obligation.revision)
    result: ErpResult = RESULTS.validate_python(
        (yield from step(APPLY, call, idempotency_key=fact))
    )
    match result:
        case Applied(residual=residual):
            return residual
        case Declined():
            return None
        case _:
            raise UnreadableWriteOff(obligation.id, obligation.revision, result)


def stranded_of(obligation: str, revision: int) -> Key:
    """Where the ledger records a write-off memo of `obligation`'s `revision` left standing."""
    at = Index(revision)
    return compose_key(t"write-off-stranded:{Subject(obligation)},rev={at:default=0}")


def _stranded(obligation: Obligation) -> Effect[bool]:
    """Whether a write-off memo of any revision of `obligation` stands, not taken back."""
    for revision in range(obligation.revision + 1):
        if (yield from read_ledger(stranded_of(obligation.id, revision))) is not None:
            return True
    return False


BREACH_ATTEMPTS = 3
"""How many revisions other writers may claim first before a stranded memo's breach is left to the
row that records it."""


def _left(watch: Watch, entry: str, step: str, reason: str) -> Effect[Watch]:
    """The watch stopped `stranded` at the write-off memo `entry` the ERP refused to take back at
    `step`: recorded under the revision, which no other writer claims, then the obligation breached
    against its office, at the latest revision while one is open."""
    obligation = watch.obligation
    detail = {"memo": entry, "step": step, "reason": reason}
    yield from claim_ledger(
        LedgerRow(
            event_id=stranded_of(obligation.id, obligation.revision),
            kind=STRANDED_KIND,
            obligation=obligation.id,
            revision=obligation.revision,
            **detail,
        )
    )
    note = "write-off memo not taken back"
    for _ in range(BREACH_ATTEMPTS):
        latest = watch.obligation
        if latest.state != State.OPEN:
            break
        watch = yield from _moved(watch, latest.breached(latest.office, note, detail))
        if watch.obligation.state == State.BREACHED:
            break
    return watch.model_copy(update={"stranded": True})


def _posted(watch: Watch, invoice: str) -> Effect[Watch]:
    """The approved write-off of the watch's revision: its memo posted and applied, and kept only
    when the memo has nothing left to match and the invoice owes nothing. Otherwise the memo is
    unapplied and reversed, and the obligation read again at a revision of its own, so the next
    write-off is asked of what is owed then; a memo the ERP will not take back stops every
    supervisor of the obligation short of another write-off (`_left`). Each step is keyed by the
    obligation and the revision."""
    obligation = watch.obligation
    by, keyed = (
        obligation.office,
        partial(_fact, obligation=obligation.id, revision=obligation.revision),
    )
    memo = PostMemo(
        invoice=invoice,
        amount=amount(obligation.owed),
        date=obligation.due.isoformat(),
        reason="write-off",
    )
    posted: Outcome = yield from performed(MEMO, memo, keyed(MEMO))
    match posted:
        case Landed(value=str(entry)):
            pass
        case Rejected(reason=reason):
            return (
                yield from _moved(watch, obligation.breached(by, NOT_POSTED, {"reason": reason}))
            )
        case Landed():
            detail = {"reason": "no memo entry"}
            return (yield from _moved(watch, obligation.breached(by, NOT_POSTED, detail)))
        case unreachable:
            assert_never(unreachable)
    left = yield from _applied(obligation, entry, invoice)
    read = yield from statement(invoice)
    detail = {"memo": entry}
    if left == 0 and _cents(invoice, read) == 0:
        closed = obligation.written_off(by, 0, evidence_of(read), "written off", detail)
        return (yield from _moved(watch, closed))
    undo = Unapply(entry=entry, invoice=invoice, undoes=key_of(keyed(APPLY)))
    reverse = Reverse(entry=entry, reason="the write-off did not match what was owed")
    for name, op in ((UNAPPLY, undo), (REVERSE, reverse)):
        match (yield from performed(name, op, keyed(name))):
            case Rejected(reason=reason):
                return (yield from _left(watch, entry, name, reason))
            case Landed():
                pass
            case unreachable:
                assert_never(unreachable)
    read = yield from statement(invoice)
    owed, evidence = _cents(invoice, read), evidence_of(read)
    note, detail = "write-off undone", detail | {"left": str(left)}
    if owed == 0:
        return (yield from _moved(watch, obligation.discharged(by, 0, evidence, note, detail)))
    return (yield from _moved(watch, obligation.observed(by, owed, evidence, note, detail)))


__all__ = [
    "DISPUTED",
    "STRANDED",
    "STRANDED_KIND",
    "WRITE_OFF",
    "WRITE_OFF_KIND",
    "Collected",
    "FractionalCents",
    "MissingObligation",
    "Supervision",
    "Watch",
    "above",
    "collect",
    "stranded_of",
    "write_off_mandate",
]
