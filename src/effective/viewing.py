"""`ViewingCtx` — a durable ctx that can be READ through and never written to.

A viewer wants what a run DECIDED, and a decision is not on the tape. `Checkpoint` is `(key,
state)`, so verdicts and prompts are absent by construction — and that is the substrate working
rather than a gap, because both are a **function of the tape**: re-run the deterministic loop with
the recorded results replayed and it rebuilds them itself. Replay is therefore the read, and on a
COMPLETE run it adds nothing: no checkpoint key, no ledger row
(`test_conformance.py::test_a_viewer_replays_a_complete_run_without_touching_it`).

**On an INCOMPLETE run it is not, and the exposure is what this module closes.** A replay driven
past the last recorded op runs the ops that follow and commits their checkpoints, because
`ctx.step`'s contract is to record a thunk it had to run. Bound to a task the process does not own,
that advances somebody else's run: the checkpoints commit, a ledger-less handler suppresses the
canonical appends, and when the real run resumes it finds the checkpoints present, honors
at-most-once, skips the thunks, and the appends never happen. Measured end to end on SQLite; the
run completed with zero ledger rows.

**Both engines are exposed wherever a task still takes a write.** SQLite hands out a public
`SqliteApp.context(task_id)`. Both refuse a write into a failed or cancelled task: Absurd's SQL
guard (`absurd.set_task_checkpoint_state`) raises on those and on a run id absent from
`r_{queue}`, and silently skips a stale attempt, and SQLite's refuses the same two. **Claim
ownership is among none of them**, so a viewer reusing the real `owner_run_id`, which any reader
obtains with one `SELECT`, writes successfully against a completed run on Absurd, as any
`SqliteApp.context` does on SQLite.

**So the guard is here, in one wrapper over both engines.** One wrapper serves both because
**both engines are read-first**: `SqliteTaskContext.step` returns a found checkpoint without
writing, and the SDK's `begin_step`/`complete_step` pair does the same; only a MISS persists. A ctx
that refuses the miss therefore cannot write on either engine, needs no engine change, and leaves
the co-versioned `absurd.sql` alone (the pin at `engines/absurd_schema/PIN.txt` is what a SQL edit
would break).

The precondition this makes enforceable:

> **A replay must not outrun the tape's frontier.** A PARKED run satisfies it without being
> complete — it reaches its await and stops. A crashed or mid-flight run does not.

`OutranTheTape` is that sentence as a raised exception, and it is a *viewer* limit rather than a
defect: reaching it means the answer the pane wanted is not derivable from what has been recorded
yet, which is a thing to render, not to fix.

**The sibling module is `effective.steering`**, and the pair is worth reading together: both wrap a
`TaskContext` and intercept `step`, both count occurrences the way `SeedingCtx` documents, and both
leave the engines untouched. `SteeringCtx` substitutes a value the run has not computed;
this one refuses to let a value be computed at all.
"""

from collections.abc import Callable, Collection, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime
from types import MappingProxyType
from typing import Any, Never
from uuid import UUID

from effective.checkpoints import is_engine_internal
from effective.cost import RecordedFormat
from effective.engines import clock_in_force
from effective.handlers.base import (
    Attempt,
    TaskContext,
    framed_refusal_record,
    owned,
    served_refusal,
)
from effective.keys import Key
from effective.ops import LedgerRow, WaitOutcome, leaves, settled_wait
from effective.permission import UNPINNED, Governing, Unpinned, declaring
from effective.story import recorded

DELEGATED: frozenset[str] = frozenset(
    {"attempt", "concurrent_safe", "event_rename", "peek_event", "task_id"}
)
"""Ctx members a viewer may reach unchanged — every one a READ.

An ALLOWLIST, and the shape is the argument. The obvious spelling is `__getattr__` delegating
everything and a refusal list for the writers, which is a denylist bounded by what it enumerates:
a capability added to `TaskContext` later would be delegated silently, and the viewer's one
guarantee would be quietly false. Naming what may pass makes a new member arrive as a loud
`AttributeError` naming this set, which is the failure a reader can act on.

`peek_event`'s contract is what makes it safe to include rather than merely convenient: it
promises `(True, payload)` iff an `await_event` would return right now, *with no side effects* —
no wait registration, no run-state change, no occurrence-counter burn. That is a viewer's read,
specified by somebody solving a different problem."""


class ViewingLimit(Exception):
    """A viewer reached the edge of what the record supports. Never a corruption — the base type
    exists so a pane can catch both arms and render, since neither is an error in the run."""


class OutranTheTape(ViewingLimit):
    """The replay reached an op the tape has no record of, and stopping is the whole point.

    Continuing would run the op and commit its checkpoint into a run this process does not own.
    Carries the occurrence-resolved key so a pane can say where the record ends."""

    def __init__(self, key: Key) -> None:
        super().__init__(
            f"the tape has no record of {key.display()!r}: a replay must not outrun the "
            f"tape's frontier, so this viewer stops rather than committing the op"
        )
        self.key = key


class ReachedThePark(ViewingLimit):
    """The run is SUSPENDED here — an unanswered await, or a sleep that has not come due.

    Distinct from `OutranTheTape` because it is the ordinary end of a healthy parked run rather
    than the edge of a partial record: the pane renders *"parked here"*, and a viewer that reaches
    it has read everything there is."""

    def __init__(self, name: Key) -> None:
        super().__init__(f"the run is parked at {name.display()!r}")
        self.name = name


class ViewingCtx:
    """A `TaskContext` that serves what was recorded and refuses to record anything.

    `tape` is the set of committed keys, occurrence-resolved, exactly as a reader returns them
    (`{c.key for c in read_sqlite_task(...)}` or its Absurd twin). `Key` rather than `str` on
    purpose: this is a durability guard, not a projection, so it compares the identity the engines
    bind to rather than the text a renderer draws. `checkpoints.keys()` is the projection exit and
    is the wrong door for this.

    Stack it where a driver would take the real ctx::

        handler = DurableHandler(ViewingCtx(ctx, tape), ledger=None)

    `ledger=None` stays right and stays necessary — it is the durable no-commit mode, not a test
    affordance — but it was never sufficient, because it suppresses the canonical append and says
    nothing about the checkpoints. This is the half that was missing.
    """

    def __init__(self, ctx: TaskContext, tape: Collection[Key]) -> None:
        self._ctx = ctx
        self._tape = frozenset(tape)
        self._reached: list[Key] = []

    def step(self, name: Key, thunk: Callable[[], Any], /) -> Any:
        """Serve a recorded step; refuse one the tape does not have.

        | the tape holds                     | this                                           |
        |------------------------------------|------------------------------------------------|
        | the step's checkpoint              | the inner ctx returns it without the thunk     |
        | a race branch's served refusal     | the inner ctx runs the thunk, which raises the |
        |                                    | refusal, and writes nothing                    |
        | neither                            | raises before the inner ctx is reached         |
        """
        self._reach(name)
        return self._ctx.step(name, thunk)

    def _reach(self, name: Key) -> None:
        """Note what the tape holds for `name`, or raise `OutranTheTape`."""
        if name in self._tape:
            self._reached.append(name)
            return
        if (record := framed_refusal_record(name)) in self._tape and served_refusal(
            self.peek_step(record)[1]
        ):
            # A race branch's recorded refusal: its thunk raises it and writes nothing, and the
            # walk places the next ask of this name as the next occurrence, with its own record.
            self._reached.append(record)
            return
        raise OutranTheTape(name)

    def await_event(self, name: Key, /) -> Any:
        """Return an already-delivered payload; otherwise report the park.

        PEEKED rather than delegated, and the difference is the whole reason this method exists.
        A real `await_event` on an undelivered name suspends by raising the engine's own signal —
        `sqlite._Suspend`, which is private to that module and has no Absurd twin — so a pane
        that let it escape would be catching one engine's internals to render a state both
        engines have. Peeking asks the same question with a public answer and no side effect.
        """
        peek = getattr(self._ctx, "peek_event", None)
        if not callable(peek):
            raise NotImplementedError(
                f"{type(self._ctx).__name__} has no `peek_event`, so this viewer cannot tell a "
                f"delivered event from a park without suspending the run it is reading"
            )
        found, payload = peek(name)
        if not found:
            raise ReachedThePark(name)
        return payload

    def await_until(self, name: Key, deadline: float, decided: Key, /) -> WaitOutcome[Any]:
        """Report what a bounded wait settled, or that the run is parked at it.

        A viewer reads; a wait DECIDES, and both of its endings are writes — the arrival and the
        expiry are each recorded the first time they are reached. So the record is read and
        nothing else: a settled wait renders its outcome, and an open one is a park like any
        other. Deciding here would mean a pane's clock, rather than the run's, chose the answer
        a later reader sees.

        Defined rather than delegated, for the reason `DELEGATED` gives: the allowlist names
        reads, `await_until` is not one, and a member left to `__getattr__` would be an
        `AttributeError` several frames into a pane while `_supports_await_until` reported the
        capability present.
        """
        peek = getattr(self._ctx, "peek_step", None)
        if not callable(peek):
            raise NotImplementedError(
                f"{type(self._ctx).__name__} has no `peek_step`, so this viewer cannot tell a "
                f"settled wait from a park without deciding {name.display()!r} itself"
            )
        settled, stored = peek(decided)
        if not settled:
            raise ReachedThePark(name)
        return settled_wait(stored)

    def sleep_until(self, when: datetime, /, *, name: Key) -> None:
        """A read of the wake time the run recorded, so viewing writes nothing. It returns once
        the wake time is due on the viewer's clock and raises `ReachedThePark` while it is ahead.
        The wake time is the one recorded under `name`; a SQLite sleep recorded before that engine
        kept a wake time has none, and is measured by `when`."""
        found, stored = self.peek_step(name)
        if found:
            if self._ctx.clock() >= datetime.fromisoformat(stored).timestamp():
                return
            raise ReachedThePark(name)
        if self._ctx.clock() >= when.timestamp():
            return
        raise ReachedThePark(name)

    def peek_step(self, name: Key, /) -> tuple[bool, Any]:
        """A race's read of its choice or of a loser's op: a read, so it is delegated."""
        inner: Any = self._ctx
        return inner.peek_step(name)

    def settle(self, name: Key, value: Any, /) -> Any:
        """Serve a race's settled checkpoint; refuse one the tape does not have, since settling it
        would write the choice of a run this viewer does not own."""
        if name not in self._tape:
            raise OutranTheTape(name)
        self._reached.append(name)
        return self.peek_step(name)[1]

    def emit_event(self, name: str | Key, payload: Any, /) -> Never:
        """Always refuses. An emission is a durable write and the one a viewer is most likely to
        reach for, since answering a park looks like the natural thing to do from a pane holding a
        ctx. It is not this seam's to make: `effective.parked.answer` takes the park a reader
        READ, and that matters because a wake registration carries coordinates no caller can
        reconstruct — the enclosing frames and `Key.occurrence`'s `#N`. A ctx-side emit would
        compose a name instead of answering one."""
        raise ViewingLimit(
            f"a viewer may not emit {name!r}: answer a park with `effective.parked.answer`, "
            f"which settles the name a reader read rather than one composed here"
        )

    @property
    def reached(self) -> tuple[Key, ...]:
        """The recorded keys this viewer re-bound, in order — how far the read actually got.

        Empty after a replay that raised on its first op, which is the case worth distinguishing:
        a pane showing nothing because the run has no record yet reads identically to one showing
        nothing because the viewer was pointed at the wrong task."""
        return tuple(self._reached)

    def clock(self) -> float:
        """The engine's clock: a read, so it is delegated."""
        return self._ctx.clock()

    def recorded_format(self) -> RecordedFormat:
        """The format the viewed run records under: a read, and the one a replay needs."""
        return self._ctx.recorded_format()

    def recorded_params(self) -> Mapping[str, Any]:
        """The params the viewed run was spawned with, read as its format is."""
        return self._ctx.recorded_params()

    def __getattr__(self, item: str) -> Any:
        """Delegate the reads in `DELEGATED`; refuse everything else by name.

        Reached only for attributes this class does not define, so the methods it intercepts never
        arrive here."""
        if item in DELEGATED:
            return getattr(self._ctx, item)
        raise AttributeError(
            f"{item!r} is not delegated by a viewing ctx: only {sorted(DELEGATED)} pass through, "
            f"because a member that is not a read may write to a run this process does not own"
        )


# ── a run viewed through the body its system registered ─────────────────────

_VIEWING_BODY: ContextVar[bool] = ContextVar("effective_viewing_body", default=False)


@contextmanager
def viewing_body() -> Iterator[None]:
    """Run a registered body to view a run. Inside it the body's ledger holds nothing
    (`effective.engines.ledger`), its claim leaves no span (`claim_traced`), and its handler ends
    the body with `Viewed` where its workflow ends.

    | what the body does                                       | for a viewer         |
    |----------------------------------------------------------|----------------------|
    | before its workflow begins                               | done again           |
    | an op of its workflow                                    | read from the record |
    | after its workflow                                       | left out             |
    | in a `finally` or a context manager around its workflow  | done again           |"""
    token = _VIEWING_BODY.set(True)
    try:
        yield
    finally:
        _VIEWING_BODY.reset(token)


def is_viewing_body() -> bool:
    """Whether the body now running is run to view a run (`viewing_body`)."""
    return _VIEWING_BODY.get()


class Viewed(BaseException):
    """A viewed body's workflow has ended: what it returned, or the error it raised.

    A `BaseException`, so a body that handles its workflow's errors does not handle this one."""

    def __init__(self, result: Any = None, error: Exception | None = None) -> None:
        super().__init__(result, error)
        self.result, self.error = result, error

    @property
    def limits(self) -> tuple[ViewingLimit, ...]:
        """Where the record stopped the walk: one limit, or one for each branch it stopped."""
        if self.error is None:
            return ()
        return tuple(leaf for leaf in leaves(self.error) if isinstance(leaf, ViewingLimit))


class LedgerOutsideAStep(ViewingLimit):
    """A viewed body reached for the ledger itself, where no step records what it does."""

    def __init__(self, event_id: Key) -> None:
        super().__init__(event_id)
        self.event_id = event_id

    def __str__(self) -> str:
        return f"a viewer may not reach the ledger row {self.event_id.display()!r} itself"


class ViewedLedger:
    """The ledger a viewed body is given: its handler writes none, and a body that writes one
    itself is refused."""

    def append(self, row: LedgerRow, *, writer: Any = None, fence: Any = None) -> Never:
        raise LedgerOutsideAStep(row.event_id)

    def read(self, event_id: Key) -> Never:
        raise LedgerOutsideAStep(event_id)


class StoredCtx:
    """A `TaskContext` that answers from what a store's reader returned, and holds no store.

    `ViewingCtx` stands over it, so a step the tape lacks is refused before it is asked here.

    An event may have been delivered after its run was `cancelled`, and then nothing read it. So,
    of a cancelled run, a delivered event is taken for an answer by the first of these that holds:

    | the event                                                           | is an answer |
    |---------------------------------------------------------------------|--------------|
    | is awaited while the tape holds a later step                        | yes          |
    | is awaited before `last_wait`, the one the run was cancelled at     | yes          |
    | is that one, or is awaited after it, or the store names none        | no           |"""

    concurrent_safe = False
    """Branches are read one after another: nothing is waited for."""

    def __init__(
        self,
        task_id: UUID,
        params: Mapping[str, Any],
        tape: Mapping[Key, Any],
        delivery: Callable[[str], tuple[bool, Any]],
        *,
        cancelled: bool = False,
        last_wait: str | None = None,
    ) -> None:
        self.task_id = task_id
        self.attempt = Attempt(number=1, limit=None)
        """The first, whichever attempt recorded a step: the reading starts where the run did."""
        self._params = MappingProxyType(dict(params))
        self._tape = tape
        self._delivery = delivery
        self._cancelled = cancelled
        self._ahead = last_wait
        """The event a cancelled run ended waiting on, until the reading reaches it."""
        self._read: set[Key] = set()

    @property
    def unread(self) -> tuple[str, ...]:
        """The steps the tape holds that nothing has asked for, less the engine's own rows."""
        names = (key.stored() for key in self._tape if key not in self._read)
        return tuple(name for name in names if not is_engine_internal(name))

    def step(self, name: Key, thunk: Callable[[], Any], /) -> Any:
        found, state = self.peek_step(name)
        # A race branch's served refusal is raised by its thunk (`ViewingCtx.step`).
        return state if found else thunk()

    def peek_step(self, name: Key, /) -> tuple[bool, Any]:
        if name not in self._tape:
            return False, None
        if name not in self._read:
            self._read.add(name)
            recorded(name)
        return True, owned(self._tape[name])

    def peek_event(self, name: Key, /) -> tuple[bool, Any]:
        if self._cancelled and not self.unread:
            if self._ahead == name.stored():
                self._ahead = None
            if self._ahead is None:
                return False, None
        return self._delivery(name.stored())

    def await_event(self, name: Key, /) -> Any:
        raise ReachedThePark(name)

    def await_until(self, name: Key, deadline: float, decided: Key, /) -> Never:
        raise ReachedThePark(name)

    def sleep_until(self, when: datetime, /, *, name: Key) -> None:
        raise ReachedThePark(name)

    def clock(self) -> float:
        return clock_in_force()()

    def recorded_format(self) -> RecordedFormat:
        return RecordedFormat.from_params(self._params)

    def recorded_params(self) -> Mapping[str, Any]:
        return self._params


class ViewingEngine:
    """An engine for a registration to register on, which keeps each workflow's body by name and
    runs none."""

    def __init__(self) -> None:
        self.bodies: dict[str, Callable[[dict[str, Any], Any], Any]] = {}

    def register_task(
        self,
        name: str,
        *,
        default_max_attempts: int | None = None,
        governance: Governing | Unpinned = UNPINNED,
    ) -> Callable[[Any], Any]:
        def keep(body: Any) -> Any:
            self.bodies[name] = declaring(governance, body)
            return body

        return keep
