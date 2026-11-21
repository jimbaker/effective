"""An obligation: what the firm still owes or is owed after the run that created it has ended.

A settlement can complete with money still owed, and a collection notice can land while the debt
stands. So the firm keeps what it is accountable for apart from what its runs did: an obligation
names its subject, the condition that discharges it, the office answerable for it, the date it
falls due, and the evidence of its last observation, and each transition is a new revision on the
ledger.

| transition    | from        | to          | who may make it                        | barred if  |
|---------------|-------------|-------------|----------------------------------------|------------|
| `opened`      |             | open        | the office creating the debt           |            |
| `observed`    | open        | open        | the accountable office                 | none owed  |
| `extended`    | open        | open        | the accountable office                 |            |
| `offered`     | open        | offered     | the accountable office                 | to itself  |
| `accepted`    | offered     | open        | the office offered to                  | by another |
| `declined`    | offered     | open        | the supervisor, on expiry or bad reply |            |
| `discharged`  | open        | discharged  | the accountable office                 | money owed |
| `reopened`    | discharged  | open        | the office that discharged it          | none owed  |
| `writing_off` | open        | writing-off | the accountable office, ruled on       |            |
| `held_again`  | writing-off | writing-off | the accountable office                 |            |
| `written_off` | writing-off | written-off | the accountable office                 | money owed |
| `taken_back`  | writing-off | open        | the accountable office                 |            |
| `taken_back`  | writing-off | discharged  | the accountable office                 |            |
| `breached`    | open        | breached    | the accountable office                 |            |
| `breached`    | writing-off | breached    | the accountable office                 |            |

Approval of revision `r` lands a `writing-off` revision `w` on it, which holds the write-off while
its memo is posted and applied under keys derived from `w`: kept, it is `written_off`; otherwise
`taken_back` to what the statement then shows owed, open, or discharged when nothing is. A
successor `held_again` it, keyed as `w`, before taking it back. A reopening starts a new episode of
the obligation, which each revision carries.

A transition the state or the office does not permit raises `IllegalTransition`, naming its bar.
An offer does not move accountability: the offering office answers for the obligation until the
office it offered to accepts. A transition claims the obligation's next revision on the ledger, so
of two transitions from one revision exactly one lands, and the other reads as `StaleObligation`:
old evidence cannot discharge a revision someone else has since written.
"""

from collections import defaultdict
from collections.abc import Iterable, Mapping
from datetime import date
from enum import StrEnum
from typing import Annotated, Any, assert_never

from pydantic import BaseModel, ConfigDict, Field

from effective.api import Effect, claim_ledger, read_ledger
from effective.graph.view import Link
from effective.handlers.base import content_digest
from effective.keys import Index, Key, Subject, compose_key
from effective.ops import LedgerRow

from ..sla.contract import Cents, amount

OBLIGATION = "obligation"
"""The ledger kind of an obligation's revision."""


class State(StrEnum):
    OPEN = "open"
    OFFERED = "offered"
    WRITING_OFF = "writing-off"
    DISCHARGED = "discharged"
    WRITTEN_OFF = "written-off"
    BREACHED = "breached"


class Bar(StrEnum):
    """What keeps a transition from being made."""

    STATE = "its state does not permit it"
    OFFICE = "another office answers for it"
    OFFEREE = "it was offered to another office"
    ITSELF = "an office cannot offer it to itself"
    NOTHING_OWED = "the evidence shows nothing owed"
    STILL_OWED = "the evidence shows money owed"


class IllegalTransition(ValueError):
    """A transition the obligation's state, its office or its evidence does not permit."""

    def __init__(self, id: str, transition: str, bar: Bar, state: State, by: str) -> None:
        super().__init__(id, transition, bar, state, by)
        self.id, self.transition, self.bar, self.state, self.by = id, transition, bar, state, by

    def __str__(self) -> str:
        return f"{self.by} may not make {self.id} {self.transition} while {self.state}: {self.bar}"


class Obligation(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    subject: str
    """The record whose condition discharges it, such as an invoice."""
    condition: str
    office: str
    """Who answers for it now."""
    offered_to: str | None = None
    respond_by: date | None = None
    """When the office it is offered to must accept by."""
    due: date
    state: State = State.OPEN
    revision: int = 0
    episode: int = 0
    """How many times the obligation reopened after it was discharged, as of this revision."""
    keys: int | None = None
    """The revision whose keys a write-off under way sends its ERP steps under: the `writing-off`
    revision that began it, which a successor's hold keeps."""
    owed: Annotated[Cents, Field(ge=0)]
    """What the last observation found owed, in cents."""
    evidence: dict[str, str]
    """What the last observation rests on: the source and the digest of what it read."""
    by: str
    """Who made this revision."""
    note: str
    detail: dict[str, str] = {}
    """What this revision's note refers to, such as the payment it applied."""

    @property
    def digest(self) -> str:
        return content_digest(self.model_dump(mode="json"))

    def _next(self, by: str, note: str, detail: dict[str, str], **changes: Any) -> Obligation:
        """The next revision, validated as the first is."""
        update = {"revision": self.revision + 1, "by": by, "note": note, "detail": detail}
        return Obligation.model_validate(self.model_dump() | update | changes)

    def _require(self, transition: str, by: str, *states: State) -> None:
        if self.state not in states:
            raise IllegalTransition(self.id, transition, Bar.STATE, self.state, by)

    def _accountable(self, transition: str, by: str) -> None:
        if by != self.office:
            raise IllegalTransition(self.id, transition, Bar.OFFICE, self.state, by)

    def _open_and_held(self, transition: str, by: str) -> None:
        self._require(transition, by, State.OPEN)
        self._accountable(transition, by)

    def observed(
        self, by: str, owed: Cents, evidence: dict[str, str], note: str, detail: dict[str, str]
    ) -> Obligation:
        """A new reading of what is owed, while something still is."""
        self._open_and_held("observed", by)
        if owed <= 0:
            raise IllegalTransition(self.id, "observed", Bar.NOTHING_OWED, self.state, by)
        return self._next(by, note, detail, owed=owed, evidence=evidence)

    def extended(self, by: str, due: date, note: str) -> Obligation:
        """A new due date, set by the office that now answers for it."""
        self._open_and_held("extended", by)
        return self._next(by, note, {}, due=due)

    def offered(self, by: str, to: str, respond_by: date, note: str) -> Obligation:
        self._open_and_held("offered", by)
        if to == self.office:
            raise IllegalTransition(self.id, "offered", Bar.ITSELF, self.state, by)
        return self._next(by, note, {}, state=State.OFFERED, offered_to=to, respond_by=respond_by)

    def accepted(self, by: str, note: str) -> Obligation:
        self._require("accepted", by, State.OFFERED)
        if by != self.offered_to:
            raise IllegalTransition(self.id, "accepted", Bar.OFFEREE, self.state, by)
        return self._next(
            by, note, {}, state=State.OPEN, office=by, offered_to=None, respond_by=None
        )

    def declined(self, note: str, detail: dict[str, str]) -> Obligation:
        """The offer lapsed: the obligation stays with the office that offered it."""
        self._require("declined", self.office, State.OFFERED)
        return self._next(
            self.office, note, detail, state=State.OPEN, offered_to=None, respond_by=None
        )

    def discharged(
        self, by: str, owed: Cents, evidence: dict[str, str], note: str, detail: dict[str, str]
    ) -> Obligation:
        self._open_and_held("discharged", by)
        return self._nothing_owed("discharged", State.DISCHARGED, by, owed, evidence, note, detail)

    def writing_off(self, by: str, note: str, detail: dict[str, str]) -> Obligation:
        """The write-off of this revision, approved, under way: what is owed stands until it is
        kept or taken back."""
        self._open_and_held("writing_off", by)
        return self._next(by, note, detail, state=State.WRITING_OFF, keys=self.revision + 1)

    def held_again(self, by: str, note: str, detail: dict[str, str]) -> Obligation:
        """A successor's hold on the write-off under way, before it takes it back: a revision the
        supervisor that began it was landing follows a head that has moved, and lands nothing."""
        self._require("held_again", by, State.WRITING_OFF)
        self._accountable("held_again", by)
        return self._next(by, note, detail)

    def written_off(
        self, by: str, owed: Cents, evidence: dict[str, str], note: str, detail: dict[str, str]
    ) -> Obligation:
        self._require("written_off", by, State.WRITING_OFF)
        self._accountable("written_off", by)
        return self._nothing_owed(
            "written_off", State.WRITTEN_OFF, by, owed, evidence, note, detail
        )

    def taken_back(
        self, by: str, owed: Cents, evidence: dict[str, str], note: str, detail: dict[str, str]
    ) -> Obligation:
        """The write-off under way undone: the obligation is open for what the statement shows
        owed, or discharged when it shows nothing."""
        self._require("taken_back", by, State.WRITING_OFF)
        self._accountable("taken_back", by)
        state = State.OPEN if owed > 0 else State.DISCHARGED
        return self._next(by, note, detail, state=state, owed=owed, evidence=evidence)

    def _nothing_owed(
        self,
        transition: str,
        state: State,
        by: str,
        owed: Cents,
        evidence: dict[str, str],
        note: str,
        detail: dict[str, str],
    ) -> Obligation:
        if owed != 0:
            raise IllegalTransition(self.id, transition, Bar.STILL_OWED, self.state, by)
        return self._next(by, note, detail, state=state, owed=owed, evidence=evidence)

    def reopened(
        self, by: str, owed: Cents, evidence: dict[str, str], note: str, detail: dict[str, str]
    ) -> Obligation:
        """A later observation finds the discharged condition broken, as a chargeback after a
        refund does: the obligation is open again with the office that discharged it."""
        self._require("reopened", by, State.DISCHARGED)
        self._accountable("reopened", by)
        if owed <= 0:
            raise IllegalTransition(self.id, "reopened", Bar.NOTHING_OWED, self.state, by)
        return self._next(
            by,
            note,
            detail,
            state=State.OPEN,
            owed=owed,
            evidence=evidence,
            episode=self.episode + 1,
        )

    def breached(self, by: str, note: str, detail: dict[str, str]) -> Obligation:
        self._require("breached", by, State.OPEN, State.WRITING_OFF)
        self._accountable("breached", by)
        return self._next(by, note, detail, state=State.BREACHED)


def opened(
    id: str,
    subject: str,
    condition: str,
    office: str,
    due: date,
    owed: Cents,
    evidence: dict[str, str],
    note: str,
) -> Obligation:
    """An obligation's first revision, made by the office that creates the debt."""
    return Obligation(
        id=id,
        subject=subject,
        condition=condition,
        office=office,
        due=due,
        owed=owed,
        evidence=evidence,
        by=office,
        note=note,
    )


def revision_of(id: str, revision: int) -> Key:
    return compose_key(t"obligation:{Subject(id)},rev={Index(revision):default=0}")


def _row(obligation: Obligation) -> LedgerRow:
    return LedgerRow(
        event_id=revision_of(obligation.id, obligation.revision),
        kind=OBLIGATION,
        digest=obligation.digest,
        **obligation.model_dump(mode="json"),
    )


class StaleObligation(BaseModel):
    """A transition from a revision someone else has already moved on from: it landed nothing."""

    tried: Obligation
    held: Obligation


def written(obligation: Obligation) -> Effect[Obligation | StaleObligation]:
    """Claim `obligation`'s revision on the ledger: it lands, or another transition holds it."""
    held = yield from claim_ledger(_row(obligation))
    if held.get("digest") == obligation.digest:
        return obligation
    return StaleObligation(tried=obligation, held=_loaded(held))


def _loaded(row: Mapping[str, Any]) -> Obligation:
    fields = Obligation.model_fields
    return Obligation.model_validate({k: v for k, v in row.items() if k in fields})


def head(id: str) -> Effect[Obligation | None]:
    """The obligation's latest revision, read upward from the first."""
    first = yield from read_ledger(revision_of(id, 0))
    return None if first is None else (yield from current(_loaded(first)))


def current(obligation: Obligation) -> Effect[Obligation]:
    """`obligation`'s latest revision, read upward from it to the first revision not yet written.
    Each revision is claimed once and never changes, so the chain below a revision already held
    needs no second read: against a ledger nobody is writing, this finds the revision `head` finds.
    While another task appends, either walk returns the latest revision it saw."""
    latest = obligation
    while (
        row := (yield from read_ledger(revision_of(latest.id, latest.revision + 1)))
    ) is not None:
        latest = _loaded(row)
    return latest


def settled(obligation: Obligation) -> bool:
    match obligation.state:
        case State.DISCHARGED | State.WRITTEN_OFF | State.BREACHED:
            return True
        case State.OPEN | State.OFFERED | State.WRITING_OFF:
            return False
        case unreachable:
            assert_never(unreachable)


def chains(rows: Iterable[Mapping[str, Any]]) -> dict[str, list[Obligation]]:
    """Each obligation's revisions in order, from ledger rows of any kind: the host's reading of
    the store, across runs."""
    held: dict[str, list[Obligation]] = defaultdict(list)
    for row in rows:
        if row.get("kind") == OBLIGATION:
            held[str(row["id"])].append(_loaded(row))
    return {id: sorted(revisions, key=lambda o: o.revision) for id, revisions in held.items()}


def links(revisions: Iterable[Obligation]) -> list[Link]:
    """An obligation's chain for `effective.graph.view.to_chain`: each revision by its state, with
    its episode, who answers for it, what it found owed, what that rests on, and who wrote it."""
    return [
        Link(
            title=revision.state,
            facts=(
                ("revision", str(revision.revision)),
                ("episode", str(revision.episode)),
                ("office", revision.office),
                *((("offered to", revision.offered_to),) if revision.offered_to else ()),
                ("owed", str(amount(revision.owed))),
                ("due", revision.due.isoformat()),
                ("evidence", revision.evidence.get("source", "none")),
                ("by", revision.by),
                ("note", revision.note),
                *revision.detail.items(),
            ),
        )
        for revision in revisions
    ]
