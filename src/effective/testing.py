"""What a system's tests need from Effective beyond its handlers: a clock the test holds.

A run that waits for a deadline (`await_until`) or sleeps (`sleep_until`) is tested by holding the
clock and moving it. Inside `with HeldClock() as clock:`, every SQLite store the operating commands
open decides about time by `clock`: `operating.start` records when a run was started,
`operating.send` whether a reply came in time, `operating.work` which runs are ready and which
waits have expired, and the park readers (`runread.parks`, `Reads.parks`) which waits are still
answerable. A registration `register` supplies a workflow `replied` that waits for a `reply` event
until its `due` parameter:

    with HeldClock() as clock:
        due = clock.at + timedelta(days=14)
        run = operating.start(store, register, "replied", {"due": due})
        operating.work(store, register, until_empty=True)          # the run waits
        clock.advance(timedelta(days=14))
        operating.work(store, register, until_empty=True)          # the run ends, unanswered

`until_empty=True` returns once no run is ready, so the test moves the clock on its next line.

An engine takes the clock in force when it is opened and keeps it, unless its caller passes a clock
of its own (`engines.open(..., clock=)`); a park reader reads it at each call. The scope is
Python's execution context: a task or a thread that copies the context inside the block keeps
reading the held clock, and one copied outside it reads the wall clock. A race's deadline reads the
handler's clock (`handlers.base.race_time`), and a Postgres store its server's: inside the scope,
the operating commands refuse one with `ValueError` before they connect.
"""

import datetime as dt
import threading
from contextlib import AbstractContextManager
from contextvars import ContextVar
from types import TracebackType
from typing import Self

from effective import engines
from effective.ops import refuse_a_naive_instant


class MovedBack(ValueError):
    """A held clock asked to move to an instant before the one it reads."""

    def __init__(self, at: dt.datetime, held: dt.datetime) -> None:
        super().__init__(at, held)
        self.at, self.held = at, held

    def __str__(self) -> str:
        return f"a held clock moves forward: {self.at} is before {self.held}"


class BeforeTheEpoch(ValueError):
    """A held clock's start at or before 1970-01-01 UTC. SQLite keeps 0 for a wait with no
    deadline, and stores a deadline at or before the epoch as the smallest positive timestamp,
    which a clock reading 0 or less has not reached, so such a wait would never expire."""

    def __init__(self, at: dt.datetime) -> None:
        super().__init__(at)
        self.at = at

    def __str__(self) -> str:
        return f"a held clock starts after 1970-01-01 UTC: {self.at}"


_entered: ContextVar[tuple[tuple[HeldClock, AbstractContextManager[None]], ...]] = ContextVar(
    "effective.testing.entered", default=()
)
"""The scopes this execution context has entered, innermost last, each with its clock."""


class HeldClock:
    """A clock that reads `at` until the test moves it, and only moves forward; as a context
    manager, the clock in force for every SQLite store the block opens."""

    def __init__(self, at: dt.datetime | None = None) -> None:
        """Hold the clock at `at`, an aware instant after 1970-01-01 UTC, or at the moment it is
        made. A run is ready from the instant it is started on this clock, so an instant behind
        real time serves as well as one ahead of it."""
        if at is not None:
            refuse_a_naive_instant(at, "a held clock's instant")
            if at.timestamp() <= 0:
                raise BeforeTheEpoch(at)
        self._at = dt.datetime.now(dt.UTC) if at is None else at.astimezone(dt.UTC)
        self._lock = threading.Lock()

    def __enter__(self) -> Self:
        scope = engines.holding(self)
        scope.__enter__()
        _entered.set((*_entered.get(), (self, scope)))
        return self

    def __exit__(
        self,
        kind: type[BaseException] | None,
        raised: BaseException | None,
        trace: TracebackType | None,
    ) -> None:
        *outer, (clock, scope) = _entered.get()
        assert clock is self, "a held clock's scopes are left innermost first"
        _entered.set(tuple(outer))
        scope.__exit__(kind, raised, trace)

    @property
    def at(self) -> dt.datetime:
        """The instant the clock reads, in UTC."""
        with self._lock:
            return self._at

    def __call__(self) -> float:
        """The instant the clock reads, in epoch seconds, as an engine reads a clock."""
        return self.at.timestamp()

    def advance(self, by: dt.timedelta) -> None:
        """Move the clock forward `by`."""
        with self._lock:
            self._move(self._at + by)

    def advance_to(self, at: dt.datetime) -> None:
        """Move the clock forward to `at`, an aware instant.

        Raises `MovedBack` for an instant before the one it reads."""
        refuse_a_naive_instant(at, "a held clock's instant")
        with self._lock:
            self._move(at.astimezone(dt.UTC))

    def _move(self, at: dt.datetime) -> None:
        """Set the instant, the lock held; a subclass that holds other clocks moves them here."""
        if at < self._at:
            raise MovedBack(at, self._at)
        self._at = at
