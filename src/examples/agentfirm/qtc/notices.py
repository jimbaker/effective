"""`notices`: what the firm tells a customer about an invoice, and how each notice is delivered.

Each obligation keeps a log of what it tells its customer, one ledger row per position, each
position claimed in order:

| kind      | written by                                | holds                                 |
|-----------|-------------------------------------------|---------------------------------------|
| `notice`  | a settlement, before its ending           | the settlement, and what it tells     |
| `reminder`| a collector, once per amount and due date | what is owed, and by when             |
| `closed`  | a collector, as it ends                   | the collector's episode and number    |

A position is claimed, so of two writers at one position one holds it and the other takes the
next. A collector reads the log from its start on each watch and delivers what is unsent. As it
ends, it delivers once more and claims the next free position as `closed`: it has tried each
notice at an earlier position until it was sent or out of tries, and it never reads a notice at a
later one. A settlement whose notice lands after the latest collector's `closed` row hands the
notice to a successor.

Each delivery try is two rows: the try, with its delivery key, claimed before the channel is
asked, and the try's outcome, claimed after the channel answers.

| the notice's last try                     | the next try               |
|-------------------------------------------|----------------------------|
| none                                      | under a new key            |
| sent                                      | none: the notice is sent   |
| refused by the channel                    | under a new key            |
| without an outcome, or with `unknown`     | under the same key         |

A try without an outcome is one whose collector has not yet asked the channel, is asking it, or
stopped while asking it; whatever the channel did, it did under that key, so asking again under it
sends the notice at most once. The channel answers `{"ok": true}` for a notice sent and
`{"ok": false, "reason": ...}` for one it refused; any other answer is `unknown`, a delivery the
channel neither confirmed nor refused. A notice tried `deliveries` times and not confirmed sent is
left for a person, its tries on the ledger.
"""

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict

from effective import story
from effective.api import Effect, claim_ledger, read_ledger, step
from effective.domain import CallTool
from effective.keys import Index, Key, Subject, compose_key
from effective.ops import LedgerRow, Named

NOTIFY = "notify"
"""The step, and the tool it calls, that sends the customer a notice."""

NOTICE, REMINDER, CLOSED = "notice", "reminder", "closed"
"""What a position of the log holds."""

LOGGED, TRIED, OUTCOME = "notice-logged", "notice-tried", "notice-outcome"
"""The ledger kinds of a position of the log, a delivery try, and the try's outcome."""


class Outcome(StrEnum):
    SENT = "sent"
    REFUSED = "refused"
    UNKNOWN = "unknown"


class UnreadableLog(ValueError):
    """A position of an obligation's notice log holding no kind the log writes."""

    def __init__(self, obligation: str, position: int, what: object) -> None:
        super().__init__(obligation, position, what)
        self.obligation, self.position, self.what = obligation, position, what

    def __str__(self) -> str:
        return f"position {self.position} of {self.obligation}'s notice log holds {self.what!r}"


class Told(BaseModel):
    """Where a notice landed in its obligation's log, and the collectors that closed the log at
    an earlier position, each as `(episode, number)`: none of them delivers it."""

    model_config = ConfigDict(frozen=True)

    position: int
    closed_before: tuple[tuple[int, int], ...]


def logged_key(obligation: str, position: int) -> Key:
    """The ledger id of the obligation's log at `position`."""
    return compose_key(t"notice:{Subject(obligation)},n={Index(position):default=0}")


def _tried_key(obligation: str, position: int, attempt: int) -> Key:
    return compose_key(
        t"notice-try:{Subject(obligation)},n={Index(position):default=0},"
        t"try={Index(attempt):default=0}"
    )


def _outcome_key(obligation: str, position: int, attempt: int) -> Key:
    return compose_key(
        t"notice-outcome:{Subject(obligation)},n={Index(position):default=0},"
        t"try={Index(attempt):default=0}"
    )


def delivery_key(obligation: str, position: int, minted: int) -> Key:
    """The channel's key for the notice at `position`, first used by try `minted` and reused by
    each later try that asks again under it."""
    return compose_key(
        t"notice-key:{Subject(obligation)},n={Index(position):default=0},"
        t"key={Index(minted):default=0}"
    )


def _closing(row: dict[str, Any]) -> tuple[int, int] | None:
    match row:
        case {"what": "closed", "episode": int(episode), "number": int(number)}:
            return episode, number
        case _:
            return None


def _waits(where: Told, obligation: str, what: str, by: str, content: Any) -> story.Outcome:
    return story.Outcome(t"A {what} waits to be sent", standing="confirmed")


@story.step(
    "Leave word for the customer",
    reason="What is written down first is never sent twice, whichever worker sends it",
    outcome=_waits,
)
def told(obligation: str, what: str, by: str, content: dict[str, Any]) -> Effect[Told]:
    """Log `content` as `what` by `by` at the obligation's first free position, or answer the
    position `by` already holds: a writer's retry finds its own row and logs nothing more."""
    position, closed = 0, []
    while True:
        held = yield from read_ledger(logged_key(obligation, position))
        if held is None:
            held = yield from claim_ledger(
                LedgerRow(
                    event_id=logged_key(obligation, position),
                    kind=LOGGED,
                    obligation=obligation,
                    what=what,
                    by=by,
                    content=content,
                )
            )
        if held.get("by") == by:
            return Told(position=position, closed_before=tuple(closed))
        if (closing := _closing(held)) is not None:
            closed.append(closing)
        position += 1


def found(obligation: str, by: str) -> Effect[Told | None]:
    """Where `by` logged its notice in the obligation's log, read without logging one, or `None`
    when it logged none."""
    position, closed = 0, []
    while (held := (yield from read_ledger(logged_key(obligation, position)))) is not None:
        if held.get("by") == by:
            return Told(position=position, closed_before=tuple(closed))
        if (closing := _closing(held)) is not None:
            closed.append(closing)
        position += 1
    return None


def _tries(obligation: str, position: int) -> Effect[list[tuple[int, Outcome | None]]]:
    """The notice's tries in order, each as the try that minted its key and its outcome."""
    tries: list[tuple[int, Outcome | None]] = []
    while tried := (yield from read_ledger(_tried_key(obligation, position, len(tries)))):
        outcome = yield from read_ledger(_outcome_key(obligation, position, len(tries)))
        tries.append(
            (int(tried["minted"]), None if outcome is None else Outcome(outcome["outcome"]))
        )
    return tries


def _next_key(tries: list[tuple[int, Outcome | None]]) -> int | None:
    """The try that minted the key the next try is asked under, or `None` once one was sent."""
    match tries[-1:]:
        case []:
            return 0
        case [(_, Outcome.SENT)]:
            return None
        case [(_, Outcome.REFUSED)]:
            return len(tries)
        case [(minted, Outcome.UNKNOWN | None)]:
            return minted
        case unreachable:
            raise AssertionError(unreachable)


def _answered(answer: Any) -> tuple[Outcome, str | None]:
    match answer:
        case {"ok": True}:
            return Outcome.SENT, None
        case {"ok": False, "reason": str(reason)}:
            return Outcome.REFUSED, reason
        case _:
            return Outcome.UNKNOWN, None


def _sent(
    answer: tuple[Outcome, str | None], obligation: str, notice: dict[str, Any], key: Key
) -> story.Outcome:
    what = notice["what"]
    match answer:
        case Outcome.SENT, _:
            return story.Outcome(t"The {what} was sent", standing="confirmed")
        case Outcome.REFUSED, reason:
            return story.Outcome(t"The {what} was not accepted: {reason}", standing="refused")
        case _:
            said = (
                t"No answer says whether the {what} was sent, so any new try asks for the same one"
            )
            return story.Outcome(said, standing="refused")


@story.step(
    "Send word to the customer",
    reason="The customer hears how it ended, and what is still owed",
    outcome=_sent,
)
def _asked_to_send(
    obligation: str, notice: dict[str, Any], key: Key
) -> Effect[tuple[Outcome, str | None]]:
    """Ask the channel to send `notice` under `key`: how it answered."""
    call = CallTool(
        name=NOTIFY,
        args={"what": notice["what"], "content": notice["content"]},
        result_schema=dict,
    )
    return _answered((yield from step(NOTIFY, call, idempotency_key=Named(key))))


def _delivered_one(
    obligation: str, position: int, notice: dict[str, Any], deliveries: int
) -> Effect[bool]:
    """Try the notice at `position` until it is sent or tried `deliveries` times; whether it was
    sent."""
    while True:
        tries = yield from _tries(obligation, position)
        if any(outcome is Outcome.SENT for _, outcome in tries):
            return True
        if len(tries) >= deliveries:
            return False
        minted = _next_key(tries)
        if minted is None:
            return True
        attempt = len(tries)
        held = yield from claim_ledger(
            LedgerRow(
                event_id=_tried_key(obligation, position, attempt),
                kind=TRIED,
                obligation=obligation,
                position=position,
                minted=minted,
            )
        )
        if held.get("minted") != minted:
            continue  # another collector took this try; read what it left
        key = delivery_key(obligation, position, minted)
        outcome, reason = yield from _asked_to_send(obligation, notice, key)
        yield from claim_ledger(
            LedgerRow(
                event_id=_outcome_key(obligation, position, attempt),
                kind=OUTCOME,
                obligation=obligation,
                position=position,
                outcome=outcome,
                reason=reason,
            )
        )


def delivered(obligation: str, deliveries: int) -> Effect[int]:
    """Deliver every notice and reminder in the obligation's log, each until it is sent or tried
    `deliveries` times; the first free position after them."""
    position = 0
    while (row := (yield from read_ledger(logged_key(obligation, position)))) is not None:
        match row["what"]:
            case "notice" | "reminder":
                yield from _delivered_one(obligation, position, row, deliveries)
            case "closed":
                pass
            case other:
                raise UnreadableLog(obligation, position, other)
        position += 1
    return position


def closed(obligation: str, episode: int, number: int, deliveries: int) -> Effect[int]:
    """Deliver the log, then claim its next free position as closed by collector `number` of
    `episode`, delivering again whatever a writer claimed first; the position closed."""
    by = compose_key(
        t"closed:{Subject(obligation)},episode={Index(episode):default=0},"
        t"number={Index(number):default=0}"
    ).stored()
    while True:
        free = yield from delivered(obligation, deliveries)
        held = yield from claim_ledger(
            LedgerRow(
                event_id=logged_key(obligation, free),
                kind=LOGGED,
                obligation=obligation,
                what=CLOSED,
                by=by,
                episode=episode,
                number=number,
            )
        )
        if held.get("by") == by:
            return free
