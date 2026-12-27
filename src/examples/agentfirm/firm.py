"""`firm`: settle a book's cases until two passes agree on where each stands.

A case's state is its settlement's records (`settle_cash`), and each pass advances every case
still open by what they say:

| the settlement's records say             | the pass               | the case is        |
|------------------------------------------|------------------------|--------------------|
| not opened, the invoice owing nothing    | settles nothing        | closed, paid       |
| not opened                               | settles it             | as it ends         |
| ended                                    | reads the ending       | closed, or dissent |
| an attempt another run holds, not ended  | does nothing           | open, in flight    |
| the last attempt stopped or contended,   | opens the next attempt | as it ends         |
| within the bound                         |                        |                    |
| the credit unposted, its posting undone  | posts it again         | as it ends         |
| the credit unposted, another run posting | does nothing           | open, in flight    |

A closed case names its invoice's obligation: its state, what it still owes and the supervisor
of its episode. A denied settlement, and one stopped or contended at every attempt, have ended and
stay open as the firm's dissent; the pass reads their ending and asks nobody.

`firm` runs passes until two in a row leave every case where it was and no case is one the run
can advance, each pass a level of the substrate's `fixpoint` under the books' own scope, its cases
advanced concurrently. `Converged` with open cases is the firm's dissent and what other runs hold;
`Unconverged` is the pass budget ending before two passes agreed.
"""

from collections.abc import Sequence
from enum import StrEnum
from functools import partial
from typing import assert_never

from pydantic import BaseModel

from effective import story
from effective.api import Effect, gather, scoped
from effective.combinators import Settled, fixpoint
from effective.keys import Name, compose_key

from .ar import INVARIANTS, statement
from .cases import Case
from .knowledge import NO_RULES, Knowledge
from .qtc.obligation import State
from .resolve import resolve
from .settle import (
    AlreadyGranted,
    Contended,
    Denied,
    Exhausted,
    InFlight,
    Result,
    Stopped,
    Unposted,
    has_opened,
    request_of,
)
from .settle import Settled as SettledCash
from .settle import Settlement as Process
from .sla.claim import Credit
from .sla.contract import Cents
from .words import listed, spoken


class Last(StrEnum):
    """What keeps an open case open."""

    STOPPED = "stopped"
    """The models gave no usable decision."""
    DENIED = "denied"
    """The credit's policy refused it, or it moved no money."""
    CONTENDED = "contended"
    """Other runs held the period's credit chain past the admission's retries."""
    UNPOSTED = "unposted"
    """The credit is admitted and its posting compensated; the next pass posts it again."""
    IN_FLIGHT = "in-flight"
    """Another run holds the settlement's attempt, or the credit's posting."""


ADVANCEABLE = frozenset({Last.STOPPED, Last.CONTENDED, Last.UNPOSTED})
"""What keeps a case open that a later pass of this run moves, until its settlement ends."""


class Standing(BaseModel, frozen=True):
    """Where a case's settlement left it: the attempt that answered, the credit's revision and
    its posting generation where it has a credit, and the invoice's obligation, its state, what it
    still owes and the task supervising its episode."""

    case: str
    attempt: int | None
    """`None` for an invoice that owed nothing, which no settlement opened for."""
    revision: int | None = None
    generation: int | None = None
    obligation: State | None
    owed: Cents | None
    collector: str | None


class Open(Standing, frozen=True):
    """A case the firm has not settled: what it breaks, why it is open, and whether its
    settlement has ended, which leaves it as the firm's dissent."""

    broken: tuple[str, ...]
    last: Last
    ended: bool


class Closed(Standing, frozen=True):
    """A case the firm has settled, or whose invoice owed nothing."""


PASSES = 4
"""How many passes the firm makes before it answers `Unconverged`."""


class Books(BaseModel, frozen=True):
    """The firm's books after `passes` passes: each case still open and what keeps it, `None`
    before the first pass, and each case closed."""

    passes: int
    open: dict[str, Open | None]
    closed: dict[str, Closed] = {}


class TwoCases(ValueError):
    """A book holding two cases for one invoice: a pass keys its cases by invoice, so the second
    would overwrite the first."""

    def __init__(self, invoice: str) -> None:
        super().__init__(invoice)
        self.invoice = invoice

    def __str__(self) -> str:
        return f"the books hold two cases for invoice {self.invoice}"


def _after(books: Books, before: Books) -> story.Outcome:
    if not books.open:
        return story.Outcome(t"Every case is closed", standing="confirmed")
    return story.Outcome(t"Still open: {listed(sorted(books.open))}", standing="confirmed")


def firm(
    books: str,
    cases: Sequence[Case],
    *,
    critic: bool,
    settlement: Process,
    knowledge: Knowledge = NO_RULES,
    budget: int = PASSES,
) -> Effect[Settled[Books]]:
    """Pass over `cases` in `books` under `settlement`'s settings until two passes leave every
    case where it was and none is one a pass can advance, or until `budget` passes have run. A
    pass keys its cases by invoice, so books holding two cases for one invoice are refused."""
    named: dict[str, Case] = {}
    for case in cases:
        if case.invoice.id in named:
            raise TwoCases(case.invoice.id)
        named[case.invoice.id] = case

    @story.step(
        "Go over the open cases",
        reason="A case that could not move may move now that the books have changed",
        outcome=_after,
    )
    def passed(before: Books) -> Effect[Books]:
        steps = [
            partial(advance, named[id], critic=critic, settlement=settlement, knowledge=knowledge)
            for id in before.open
        ]
        advanced = yield from gather(steps)
        still = {case.case: case for case in advanced if isinstance(case, Open)}
        closed = {case.case: case for case in advanced if isinstance(case, Closed)}
        return Books(passes=before.passes + 1, open=still, closed=before.closed | closed)

    def settled(before: Books, after: Books) -> bool:
        movable = any(
            o is not None and o.last in ADVANCEABLE and not o.ended for o in after.open.values()
        )
        return before == after.model_copy(update={"passes": before.passes}) and not movable

    first = Books(passes=0, open={id: None for id in named})
    loop = partial(fixpoint, first, passed, budget=budget, converged=settled, kind="reconcile")
    return (yield from scoped(compose_key(t"firm:{Name(books)}"), loop))


def _left(
    left: Open | Closed,
    case: Case,
    *,
    critic: bool,
    settlement: Process,
    knowledge: Knowledge,
) -> story.Outcome:
    match left:
        case Closed():
            return story.Outcome(t"{left.case} is closed", standing="confirmed")
        case Open(last=why):
            return story.Outcome(t"{left.case} stays open: {spoken(why)}", standing="refused")
        case unreachable:
            assert_never(unreachable)


@story.step(
    "Take one case as far as it will go",
    reason="Each case moves on its own, so one that is stuck holds up no other",
    outcome=_left,
)
def advance(
    case: Case, *, critic: bool, settlement: Process, knowledge: Knowledge = NO_RULES
) -> Effect[Open | Closed]:
    """One pass over `case`: its settlement's next attempt, or its ending."""
    opened = yield from has_opened(request_of(case, settlement.executor))
    if not opened and (yield from statement(case.invoice.id)).owed == 0:
        return Closed(case=case.invoice.id, attempt=None, obligation=None, owed=0, collector=None)
    resolved = yield from resolve(
        case, critic=critic, settlement=settlement, knowledge=knowledge
    )()
    return disposition(case, resolved)


def disposition(case: Case, result: Result) -> Open | Closed:
    """Where `result` leaves `case`."""
    broken = tuple(name for name, holds in INVARIANTS.items() if not holds(case))
    obligation = result.obligation
    state = None if obligation is None else obligation.state
    owed = None if obligation is None else obligation.owed
    collector = result.collector

    def closed(credit: Credit | None = None, generation: int | None = None) -> Closed:
        return Closed(
            case=case.invoice.id,
            attempt=result.attempt,
            revision=None if credit is None else credit.revision,
            generation=generation,
            obligation=state,
            owed=owed,
            collector=collector,
        )

    def opened(
        why: Last, ended: bool, credit: Credit | None = None, generation: int | None = None
    ) -> Open:
        return Open(
            case=case.invoice.id,
            attempt=result.attempt,
            revision=None if credit is None else credit.revision,
            generation=generation,
            obligation=state,
            owed=owed,
            collector=collector,
            broken=broken,
            last=why,
            ended=ended,
        )

    match result:
        case SettledCash(credit=credit, generation=generation):
            return closed(credit, generation)
        case AlreadyGranted() | Exhausted():
            return closed()
        case Denied():
            return opened(Last.DENIED, True)
        case Stopped():
            return opened(Last.STOPPED, result.final)
        case Contended():
            return opened(Last.CONTENDED, result.final)
        case Unposted(held_by=held_by, credit=credit, generation=generation):
            why = Last.UNPOSTED if held_by is None else Last.IN_FLIGHT
            return opened(why, result.final, credit, generation)
        case InFlight(credit=credit, generation=generation):
            return opened(Last.IN_FLIGHT, False, credit, generation)
        case unreachable:
            assert_never(unreachable)
