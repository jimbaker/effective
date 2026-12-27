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

A write-off is gated by `write_off_policy`: the office proposing it cannot approve it, and an
approver's limit must cover the amount. Approved, it posts and applies a memo, so the books, not
the obligation, say the invoice owes nothing; refused, the obligation is breached and stays on the
record against the office that held it.

Before a write-off is asked, and again once it is approved, the supervisor reads the obligation's
latest revision, the invoice's disputes (`qtc.disputes`) and its statement: a revision another
writer made, or a statement owing another amount, hands the next watch that revision, and a
dispute open on the invoice, a filing's settlement not yet ended, stops the supervisor
`disputed`.

Approval of revision `r` lands a `writing-off` revision `w` on `r`, or nothing when another writer
moved `r` first. The memo, its application and their undo use keys derived from `w`, and a
settlement leaves `w` to the supervisor. The write-off is kept only when the memo, applied, has
nothing left to match and the invoice owes nothing; otherwise the memo is unapplied and reversed,
`w` taken back to what the statement then shows owed, and the next watch asks again.

A supervisor that reads a `writing-off` revision another supervisor left takes that write-off
back, whatever the other had done, and never keeps it. It first lands a revision of its own on the
head, keyed as `w`, so a revision the other was landing when it ended lands nothing after. It then
retires the memo's key at the ERP, which answers the memo the key posted or holds the key so that
no memo posts under it later, unapplies and reverses a memo that stands, and takes its revision
back. A memo the ERP will not take back is recorded under the revision held, which is then
breached; a supervisor that reads that record under a `writing-off` head breaches it.

Each supervisor watches the episode of its obligation it was spawned for, and stops `superseded`
once it reads a revision of another: the obligation reopened, and that episode's supervisor
answers for it.

Each watch first delivers what the obligation's log tells the customer (`qtc.notices`): the notices
settlements handed it and its own reminders. A watch that finds the due date passed reads the
obligation's latest revision and, when no other writer moved it and no dispute is open on the
invoice, reminds the customer of what it owes, once per amount owed and due date. As it ends, the
supervisor delivers the log once more and closes it.

`Collected(settled=True)` is a settled obligation. `settled=False` is the watch budget spent with
the obligation still open, or the supervisor stopped `disputed`, `stranded` or `superseded`, which
a later supervisor, or a person, has to take up.
"""

from datetime import date, timedelta
from decimal import Decimal
from functools import partial
from typing import Annotated, Any, assert_never

from pydantic import BaseModel, ConfigDict, Field

from effective import story
from effective.api import Effect, claim_ledger, read_ledger, scoped
from effective.combinators import Converged, Unconverged, fixpoint
from effective.govern import Refusal, Refused, Unbound
from effective.keys import Index, Key, Name, Subject, compose_key
from effective.ops import Arrived, Expired, LedgerRow, Named, WaitOutcome
from effective.permission import ApprovalPolicy

from ..ar import answered, key_of, performed, retired, statement
from ..erp.port import (
    Applied,
    Apply,
    ErpResult,
    PostMemo,
    Retire,
    Retired,
    Reverse,
    Unapply,
)
from ..erp.port import Refused as Declined
from ..erp.port import (
    Refused as ErpRefused,
)
from ..saga import Landed, Outcome, Rejected
from ..sla.contract import Cents, amount, cents_of
from ..words import day, figure, spoken
from . import notices
from .disputes import unresolved
from .events import OfferAnswer, Remittance, midnight, offer_event, remit_event, world_event_until
from .events import statement_evidence as evidence_of
from .obligation import Obligation, StaleObligation, State, head, settled, written

WRITE_OFF = "approve-write-off"
"""The policy that gates a write-off, and the name its answer comes back under."""

WRITTEN_OFF = "write-off"
"""The reason the books give for a memo that forgives what an invoice still owes."""

WRITE_OFF_KIND = "write-off"
"""The ledger kind of a proposed write-off."""

DISPUTED = "disputed"
"""The cause a supervisor stops with when its write-off waits on a filing's open settlement."""

SUPERSEDED = "superseded"
"""The cause a supervisor stops with once it reads a revision of a later episode of its
obligation."""

MEMO, APPLY, UNAPPLY, REVERSE, RETIRE = (
    "write-off-memo",
    "apply-write-off",
    "unapply-write-off",
    "reverse-write-off",
    "retire-write-off",
)
"""The ERP steps of a write-off, each keyed by the obligation and its `writing-off` revision."""

NOT_POSTED = "write-off approved and not posted"
UNDONE = "write-off undone"

STRANDED, STRANDED_KIND = "stranded", "write-off-stranded"
"""The cause a supervisor stops with, and the ledger kind it records, when the ERP will not take
back a write-off's memo: the memo stands for a person, and the obligation is breached."""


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
    deliveries: Annotated[int, Field(ge=1)] = 3
    """How many times a notice is tried before it is left, unconfirmed, for a person."""


class Watch(BaseModel):
    model_config = ConfigDict(frozen=True)

    obligation: Obligation
    episode: int
    """The episode of the obligation the supervisor watches."""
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
    superseded: bool = False
    """Whether the watch read a revision of a later episode."""

    def seeing(self, revision: Obligation) -> Watch:
        """This watch at `revision`, which another writer landed."""
        superseded = revision.episode != self.episode
        return self.model_copy(update={"obligation": revision, "superseded": superseded})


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
    """An ERP answer to a write-off's application or its retire that is neither what the step
    asks nor a refusal."""

    def __init__(self, obligation: str, revision: int, answer: object) -> None:
        super().__init__(obligation, revision, answer)
        self.obligation, self.revision, self.answer = obligation, revision, answer

    def __str__(self) -> str:
        return (
            f"the write-off of {self.obligation} at revision {self.revision} was answered "
            f"{self.answer!r}"
        )


def write_off_policy(approvers: dict[str, Cents]) -> ApprovalPolicy:
    """Every write-off of a cent or more is asked of an approver other than the office proposing it
    whose limit, in cents, covers what it forgives."""
    return ApprovalPolicy(
        policy=WRITE_OFF,
        row=WRITE_OFF_KIND,
        prompt="approve this write-off?",
        measure="amount",
        approvers=approvers,
        threshold=1,
        terms=("obligation", "invoice", "amount", "revision"),
    )


def collect(
    id: str,
    invoice: str,
    remitted: int,
    supervision: Supervision,
    episode: int,
    number: int = 0,
) -> Effect[Collected]:
    """Watch episode `episode` of obligation `id` on `invoice`, whose first `remitted` remittances
    the firm has read, until it is settled, the watch budget is spent, a dispute on the invoice
    stops its write-off, or it reads a revision of another episode; then deliver the obligation's
    notices and close its log as the episode's collector `number` (`qtc.notices`)."""
    start = yield from head(id)
    if start is None:
        raise MissingObligation(id)
    watch = Watch(obligation=start, episode=episode, remitted=remitted).seeing(start)
    if watch.superseded:
        ended: Converged[Watch] | Unconverged[Watch] = Converged(value=watch)
    else:
        loop = partial(
            fixpoint,
            watch,
            partial(_watched, invoice=invoice, supervision=supervision),
            budget=supervision.watches,
            converged=lambda _before, after: _stopped(after),
            kind="watch",
        )
        ended = yield from scoped(compose_key(t"collect:{Subject(id)}"), loop)
    yield from notices.closed(id, episode, number, supervision.deliveries)
    return _collected(ended)


def _stands(watch: Watch, *_given: Any) -> story.Outcome:
    """Where the debt stands after a step that answers with the watch."""
    debt = watch.obligation
    owed, office = figure(debt.owed), spoken(debt.office)
    if watch.held:
        return story.Outcome(t"Left alone: a claim on {debt.subject} is open", standing="checked")
    match debt.state:
        case State.OPEN:
            said = t"{owed} is owed by {day(debt.due)}, and {office} answers for it"
            return story.Outcome(said, standing="confirmed")
        case State.OFFERED:
            to, by = spoken(debt.offered_to), day(debt.respond_by)
            said = t"{owed} is overdue, and offered to {to} until {by}"
            return story.Outcome(said, standing="confirmed")
        case State.WRITING_OFF:
            return story.Outcome(t"{owed} is being written off", standing="decided")
        case State.DISCHARGED:
            return story.Outcome(t"Nothing is owed", standing="confirmed")
        case State.WRITTEN_OFF:
            return story.Outcome(t"The debt is written off", standing="confirmed")
        case State.BREACHED:
            said = t"{owed} is still owed, and {office} must decide what to do: {debt.note}"
            return story.Outcome(said, standing="refused")
        case unreachable:
            assert_never(unreachable)


@story.step(
    "Watch the debt",
    reason="It is watched until it is settled, disputed, or watched by another run",
    outcome=_stands,
)
def _watched(watch: Watch, invoice: str, supervision: Supervision) -> Effect[Watch]:
    yield from notices.delivered(watch.obligation.id, supervision.deliveries)
    match watch.obligation.state:
        case State.OFFERED:
            return (yield from _offer(watch, supervision))
        case State.OPEN:
            return (yield from _owed(watch, invoice, supervision))
        case State.WRITING_OFF:
            return (yield from _taken_back(watch, invoice))
        case State.DISCHARGED | State.WRITTEN_OFF | State.BREACHED:
            return watch
        case unreachable:
            assert_never(unreachable)


def _stopped(watch: Watch) -> bool:
    return settled(watch.obligation) or watch.held or watch.stranded or watch.superseded


def _collected(ended: Converged[Watch] | Unconverged[Watch]) -> Collected:
    match ended:
        case Converged(value=Watch(obligation=obligation, superseded=True)):
            return Collected(settled=False, cause=SUPERSEDED, obligation=obligation)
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
                return watch.seeing(held)
            case unreachable:
                assert_never(unreachable)
    return Watch(
        obligation=latest,
        episode=watch.episode,
        remitted=watch.remitted if remitted is None else remitted,
        declined=watch.declined + (() if declined is None else (declined,)),
        lapsed=watch.lapsed if lapsed is None else lapsed,
    )


@story.step(
    "Wait for the office to take it on",
    reason="An overdue debt moves up until someone answers for it",
    outcome=_stands,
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


@story.step(
    "Wait for the payment, and act when it is late",
    reason="The customer has until the due date, and someone must answer for it after",
    outcome=_stands,
)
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
            # Another writer may have moved the obligation while the watch waited; remind of
            # what the latest revision owes, on the next watch, rather than of this one.
            latest = yield from head(obligation.id)
            if latest is not None and latest.revision != obligation.revision:
                return watch.seeing(latest)
            # A dispute open on the invoice holds the reminder, as it holds a write-off.
            if not (yield from unresolved(invoice)):
                yield from notices.told(
                    obligation.id,
                    notices.REMINDER,
                    compose_key(
                        t"reminder:{Index(obligation.owed)},{Index(obligation.due.toordinal())}"
                    ).stored(),
                    {
                        "invoice": invoice,
                        "owed": obligation.owed,
                        "due": obligation.due.isoformat(),
                    },
                )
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


@story.step(
    "Apply what the customer sent",
    reason="What is still owed is what the payment leaves",
    outcome=_stands,
)
def _remitted(watch: Watch, invoice: str, remittance: Remittance) -> Effect[Watch]:
    obligation, payment = watch.obligation, remittance.payment
    fact = Named(compose_key(t"collect:{Subject(invoice)},{Subject(payment)}"))
    applied: Outcome = yield from performed(
        "apply-remittance", Apply(entry=payment, invoice=invoice), fact
    )
    read = yield from statement(invoice)
    owed, evidence = cents_of(invoice, read.owed), evidence_of(read)
    match applied:
        case Landed(value=left):
            note = "remittance applied"
            unapplied = str(cents_of(invoice, left))
            detail = {"payment": payment, "amount": str(remittance.amount), "unapplied": unapplied}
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


def _moved_on(changed: Watch | None, watch: Watch, invoice: str) -> story.Outcome:
    if changed is None:
        return story.Outcome(t"The debt is as it was", standing="checked")
    return story.Outcome(t"It has changed, so it is not written off", standing="refused")


@story.step(
    "Check that the debt is still as it was",
    reason="It may have been paid or disputed since it was last read",
    outcome=_moved_on,
)
def _changed(watch: Watch, invoice: str) -> Effect[Watch | None]:
    """The watch a write-off of the watch's revision gives way to, read again before the
    request and after the approval; `None` when nothing changed:

    | what is read                                  | the watch it gives way to          |
    |-----------------------------------------------|------------------------------------|
    | another writer moved the obligation past it   | the latest revision                |
    | a dispute on the invoice is open              | this one, stopped `disputed`       |
    | the statement shows another amount owed       | the revision that observes it      |

    A dispute opened after the second read is not seen; a credit applied after it is, by the memo
    left something to match, or by the invoice owing nothing when the credit is applied."""
    latest = yield from head(watch.obligation.id)
    if latest is not None and latest.revision != watch.obligation.revision:
        return watch.seeing(latest)
    if (yield from unresolved(invoice)):
        return watch.model_copy(update={"held": True})
    obligation = watch.obligation
    read = yield from statement(invoice)
    owed = cents_of(invoice, read.owed)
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


@story.step(
    "Ask to give the debt up",
    reason="No office is left to offer it to, and only an approver can forgive it",
    outcome=_stands,
)
def _written_off(watch: Watch, invoice: str) -> Effect[Watch]:
    """The obligation's write-off, asked of its approver and landed as a `writing-off` revision
    only while nothing `_changed` reads has changed since the watch read its revision: the
    revision the latest, no dispute open on the invoice, the statement owing what the revision
    does."""
    if (changed := (yield from _changed(watch, invoice))) is not None:
        return changed
    obligation = watch.obligation
    try:
        yield from claim_ledger(_proposed(obligation, invoice))
    except Unbound:
        # A decision on another effect is no denial: the terms changed under it.
        raise
    except Refused as refused:
        # Only the approval policy's refusal, alone, breaches the obligation. Any other, a budget's
        # among them, is the run's to answer, and a budget's ends the supervisor governed.
        match refused.refusals:
            case (Refusal(policy=policy, by=by, reason=reason),) if policy == WRITE_OFF:
                detail = {"approver": str(by or ""), "reason": reason}
                breach = obligation.breached(obligation.office, "write-off refused", detail)
                return (yield from _moved(watch, breach))
            case _:
                raise
    if (changed := (yield from _changed(watch, invoice))) is not None:
        return changed
    detail = {"approved": str(obligation.revision)}
    writing = obligation.writing_off(obligation.office, "write-off approved", detail)
    moved = yield from _moved(watch, writing)
    if moved.obligation != writing:
        return moved
    return (yield from _posted(moved, invoice))


def _applied(writing: Obligation, entry: str, invoice: str) -> Effect[Decimal | None]:
    """The memo `entry` applied to `invoice`: what it has left to match, or `None` when the ERP
    refused the application."""
    op = Apply(entry=entry, invoice=invoice)
    result: ErpResult = yield from answered(APPLY, op, _keyed(writing, APPLY))
    match result:
        case Applied(residual=residual):
            return residual
        case Declined():
            return None
        case _:
            raise UnreadableWriteOff(writing.id, writing.revision, result)


def _keyed(writing: Obligation, step: str) -> Named:
    """The idempotency key of a write-off's ERP `step`, derived from the `writing-off` revision
    that began the write-off."""
    if writing.keys is None:
        raise ValueError(writing)
    at = Index(writing.keys)
    return Named(
        compose_key(t"write-off-erp:{Name(step)},{Subject(writing.id)},rev={at:default=0}")
    )


def _retired(writing: Obligation) -> Effect[Retired]:
    """The memo key of the write-off `writing` retired: the memo it posted, or none, and none will
    post under it after."""
    op = Retire(retires=key_of(_keyed(writing, MEMO)))
    match (yield from retired(RETIRE, op, _keyed(writing, RETIRE))):
        case Retired() as found:
            return found
        case ErpRefused() as refused:
            raise UnreadableWriteOff(writing.id, writing.revision, refused)
        case unreachable:
            assert_never(unreachable)


def stranded_of(obligation: str, revision: int) -> Key:
    """Where the ledger records a write-off memo of `obligation`'s `writing-off` `revision` left
    standing."""
    at = Index(revision)
    return compose_key(t"write-off-stranded:{Subject(obligation)},rev={at:default=0}")


STRANDED_NOTE = "write-off memo not taken back"


def _left(watch: Watch, entry: str, step: str, reason: str) -> Effect[Watch]:
    """The watch stopped `stranded` at the write-off memo `entry` the ERP refused to take back at
    `step`: recorded under the `writing-off` revision, then that revision breached."""
    writing = watch.obligation
    detail = {"memo": entry, "step": step, "reason": reason}
    yield from claim_ledger(
        LedgerRow(
            event_id=stranded_of(writing.id, writing.revision),
            kind=STRANDED_KIND,
            obligation=writing.id,
            revision=writing.revision,
            **detail,
        )
    )
    moved = yield from _moved(watch, writing.breached(writing.office, STRANDED_NOTE, detail))
    return moved.model_copy(update={"stranded": True})


@story.step(
    "Write the debt off in the books",
    reason="It is forgiven only once the books show nothing owed",
    outcome=_stands,
)
def _posted(watch: Watch, invoice: str) -> Effect[Watch]:
    """The write-off of the watch's `writing-off` revision: its memo posted and applied, and kept
    only when the memo has nothing left to match and the invoice owes nothing; otherwise taken
    back (`_undone`). A memo the ERP refuses is taken back as one another supervisor left
    (`_cleared`): an earlier attempt's post of it may still be in flight under the same key."""
    writing = watch.obligation
    by = writing.office
    memo = PostMemo(
        invoice=invoice,
        amount=amount(writing.owed),
        date=writing.due.isoformat(),
        reason=WRITTEN_OFF,
    )
    posted: Outcome = yield from performed(MEMO, memo, _keyed(writing, MEMO))
    match posted:
        case Landed(value=str(entry)):
            pass
        case Rejected():
            return (yield from _cleared(watch, invoice))
        case Landed():
            detail = {"reason": "no memo entry"}
            return (yield from _moved(watch, writing.breached(by, NOT_POSTED, detail)))
        case unreachable:
            assert_never(unreachable)
    left = yield from _applied(writing, entry, invoice)
    read = yield from statement(invoice)
    if left == 0 and cents_of(invoice, read.owed) == 0:
        kept = writing.written_off(by, 0, evidence_of(read), "written off", {"memo": entry})
        return (yield from _moved(watch, kept))
    return (yield from _undone(watch, invoice, entry, {"memo": entry, "left": str(left)}))


@story.step(
    "Take the write-off back",
    reason="It no longer matched what was owed",
    outcome=_stands,
    resolves=True,
)
def _undone(watch: Watch, invoice: str, entry: str, detail: dict[str, str]) -> Effect[Watch]:
    """The write-off memo `entry` unapplied and reversed under the `writing-off` revision's keys,
    and the revision taken back; a step the ERP refuses leaves the memo standing (`_left`)."""
    writing = watch.obligation
    keyed = partial(_keyed, writing)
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
    return (yield from _closed(watch, invoice, detail))


def _closed(watch: Watch, invoice: str, detail: dict[str, str]) -> Effect[Watch]:
    """The `writing-off` revision taken back to what the statement shows owed, so the next watch
    asks again of that."""
    writing = watch.obligation
    read = yield from statement(invoice)
    back = writing.taken_back(
        writing.office, cents_of(invoice, read.owed), evidence_of(read), UNDONE, detail
    )
    return (yield from _moved(watch, back))


@story.step(
    "Take back a write-off another collector left",
    reason="Its collector ended before it was finished",
    outcome=_stands,
    resolves=True,
)
def _taken_back(watch: Watch, invoice: str) -> Effect[Watch]:
    """A `writing-off` revision another supervisor left, taken back whatever it had done: held
    again by a revision of this supervisor's own, its memo key retired, a memo that stands
    unapplied and reversed, and the revision held taken back. One whose memo is on record as left
    standing is breached instead."""
    writing = watch.obligation
    left = yield from read_ledger(stranded_of(writing.id, writing.revision))
    if left is not None:
        detail = {k: str(left[k]) for k in ("memo", "step", "reason") if k in left}
        moved = yield from _moved(watch, writing.breached(writing.office, STRANDED_NOTE, detail))
        return moved.model_copy(update={"stranded": True})
    held = writing.held_again(
        writing.office, "write-off taken back", {"from": str(writing.revision)}
    )
    watch = yield from _moved(watch, held)
    if watch.obligation != held:
        return watch
    return (yield from _cleared(watch, invoice))


@story.step(
    "Make sure no write-off is left behind",
    reason="A refused write-off may still have reached the books",
    outcome=_stands,
    resolves=True,
)
def _cleared(watch: Watch, invoice: str) -> Effect[Watch]:
    """The watch's `writing-off` revision taken back once its memo key is retired, so no post
    lands under the key after: the memo the key names unapplied and reversed if it stands."""
    match (yield from _retired(watch.obligation)):
        case Retired(entry=str(entry), standing=True):
            return (yield from _undone(watch, invoice, entry, {"memo": entry}))
        case Retired(entry=str(entry)):
            return (yield from _closed(watch, invoice, {"memo": entry}))
        case Retired():
            return (yield from _closed(watch, invoice, {}))
        case unreachable:
            assert_never(unreachable)


__all__ = [
    "DISPUTED",
    "STRANDED",
    "STRANDED_KIND",
    "SUPERSEDED",
    "WRITE_OFF",
    "WRITE_OFF_KIND",
    "Collected",
    "MissingObligation",
    "Supervision",
    "Watch",
    "above",
    "collect",
    "stranded_of",
    "write_off_policy",
]
