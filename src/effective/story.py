"""What a run's steps were for, said by the functions that run them.

    def review_outcome(result, case, proposal, knowledge) -> story.Outcome:
        return story.Outcome(t"Recommended {result.credit}", standing="checked")

    @story.step(
        "Review the credit against the contract",
        reason="A model can accept what the customer claims",
        outcome=review_outcome,
    )
    def engage(case, proposal, knowledge): ...

| given     | says                                     | from                                  |
|-----------|------------------------------------------|---------------------------------------|
| the step  | what this part of the work does          | the program                           |
| `reason`  | why it is done                           | the program                           |
| `outcome` | what came of it, for a person to read    | the function's result and its inputs  |

Any function a workflow calls can be a step: one that yields ops, a loop's body, or plain code
that yields nothing. A step holds the steps called inside it. Each pass of a loop is a step of its
own where the loop's body is declared one.

**Declaring a step changes no record.** It yields no op, so no key and no checkpoint moves, and a
run recorded before the declaration has a story too: `effective.storyread.reading` runs the
workflow again over its record and collects the steps. Only a reading calls `outcome`, so a
mistake in one cannot fail a run. While a run works, `effective.telemetry` puts the steps around
an op, and their reasons, on its span. Those are literals of the program, so they hold no
customer's data; an outcome can, and goes on no span."""

import functools
import inspect
from collections.abc import Callable, Generator, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from string.templatelib import Template
from types import GeneratorType
from typing import Any, Literal, LiteralString

from effective.keys import Key
from effective.markdown import plain

type Standing = Literal["claimed", "checked", "decided", "confirmed", "refused"]
"""How far an outcome can be relied on.

| standing      | the outcome is                                                  |
|---------------|-----------------------------------------------------------------|
| `claimed`     | what someone says, a model or a customer                        |
| `checked`     | held against a rule or a document, by code or by a second party |
| `decided`     | what a person with the authority chose                          |
| `confirmed`   | what the system it happened in shows, such as the books         |
| `refused`     | turned away, by a rule, a check, or a person                    |"""


@dataclass(frozen=True)
class Outcome:
    """What came of a step, for a person to read."""

    said: Template
    standing: Standing | None = None
    holds: Mapping[str, str] = field(default_factory=dict)
    """What each party's records say once the step has ended, by the party:
    `{"the books": "$18,000 owed"}`."""

    @functools.cached_property
    def text(self) -> str:
        """What came of it as text, written the first time it is asked for."""
        return plain(self.said)


type LoopKind = Literal["retry", "reconcile", "watch"]
"""Why a loop takes another pass.

| kind        | another pass runs because          | a loop that goes well takes      |
|-------------|------------------------------------|----------------------------------|
| `retry`     | the last try failed                | one pass                         |
| `reconcile` | the last pass changed something    | two or more, the last to confirm |
| `watch`     | the awaited event is still to come | as many as the wait lasts        |"""


@dataclass(eq=False)
class Loop:
    """One loop a workflow ran (`effective.combinators.fixpoint`)."""

    kind: LoopKind | None
    budget: int
    passes: int = 0
    """How many passes it began, those a grant added among them."""
    ended: Literal["open", "converged", "levels", "governed"] = "open"
    """`converged`, or which budget ran out first, as `Unconverged` names it."""


@dataclass(frozen=True, eq=False)
class Branch:
    """One branch of a `gather` or a race, which `work` tells from the branches of any other."""

    work: object


@dataclass(eq=False)
class StoryStep:
    """One call of a function declared a step."""

    does: str
    reason: str = ""
    resolves: bool = False
    """Whether its work is to undo or repair, and so to resolve an issue, which no result can
    show."""
    parts: list[StoryStep | Key] = field(default_factory=list)
    """What ran inside it, in order: other steps, and the recorded steps of its own by key."""
    ended: Literal["open", "done", "raised"] = "open"
    """`open` while it works, and for good where the record ends inside it."""
    outcome: Outcome | None = None
    branch: tuple[Branch, ...] = ()
    """The branches of parallel work it ran in, outermost first."""
    call: tuple[Callable[..., Any], tuple[Any, ...], Mapping[str, Any]] | None = None
    """Its function, and the inputs as its caller spelled them."""
    turn: tuple[Loop, int] | None = None
    """The innermost loop it ran in, and which pass, from 1."""
    loops: list[Loop] = field(default_factory=list)
    """The loops it ran itself, in no step inside it."""
    error: Exception | None = None
    """What it raised; or, when it is done and has no outcome, what kept its outcome from being
    told."""

    def inputs(self) -> inspect.BoundArguments:
        """Its function's inputs, each under its parameter's name, the defaults filled in."""
        assert self.call is not None
        function, args, kwargs = self.call
        given = inspect.signature(function).bind(*args, **kwargs)
        given.apply_defaults()
        return given


_UNDER: ContextVar[tuple[StoryStep, ...] | None] = ContextVar(
    "effective_story_under", default=None
)
"""The steps the code now running is inside, or `None` outside a walk, where a function's step is
not entered: a caller that steps a generator by hand may never finish it."""
_PARTS: ContextVar[list[StoryStep | Key] | None] = ContextVar(
    "effective_story_parts", default=None
)


_BRANCH: ContextVar[tuple[Branch, ...]] = ContextVar("effective_story_branch", default=())
"""The branches of parallel work the code now running is in, outermost first."""


@contextmanager
def in_branch(work: object) -> Iterator[None]:
    """Run one branch of the parallel `work`. A step done in one is no other try of the same step
    done in another."""
    token = _BRANCH.set((*_BRANCH.get(), Branch(work)))
    try:
        yield
    finally:
        _BRANCH.reset(token)


_LOOP: ContextVar[tuple[Loop, int] | None] = ContextVar("effective_story_loop", default=None)
"""The innermost loop the code now running is in, and which pass, from 1."""


def turn() -> tuple[Loop, int] | None:
    """The innermost loop the code now running is in, and which pass, from 1."""
    return _LOOP.get()


def looping(loop: Loop) -> None:
    """Say that `loop` begins, in the step now running."""
    if around := under():
        around[-1].loops.append(loop)


def in_pass[T](loop: Loop, body: Callable[[], Generator[Any, Any, T]]) -> Generator[Any, Any, T]:
    """Run `body`, its ops unchanged, as the next pass of `loop`. As a step's does, its place holds
    while the walk runs an op, and only a walk enters it."""
    loop.passes += 1
    if _UNDER.get() is None:
        return (yield from body())
    around = _LOOP.get()
    _LOOP.set((loop, loop.passes))
    try:
        result = yield from body()
    except GeneratorExit:
        if _LOOP.get() == (loop, loop.passes):
            _LOOP.set(around)
        raise
    except Exception:
        _LOOP.set(around)
        raise
    _LOOP.set(around)
    return result


def under() -> tuple[StoryStep, ...]:
    """The steps the code now running is inside, outermost first."""
    return _UNDER.get() or ()


@contextmanager
def collecting() -> Iterator[list[StoryStep | Key]]:
    """Collect the story of the workflow run inside this block, for a reader. It starts in no step,
    whichever its caller is in."""
    parts: list[StoryStep | Key] = []
    collected, around, turned = _PARTS.set(parts), _UNDER.set(()), _LOOP.set(None)
    try:
        yield parts
    finally:
        _LOOP.reset(turned)
        _UNDER.reset(around)
        _PARTS.reset(collected)


@dataclass(frozen=True)
class Place:
    """Where in its story a walk is: the steps it is inside, and the loop and pass."""

    under: tuple[StoryStep, ...] | None
    turn: tuple[Loop, int] | None

    @staticmethod
    def current() -> Place:
        return Place(_UNDER.get(), _LOOP.get())


@contextmanager
def held_at(place: Place) -> Iterator[None]:
    """Continue a walk where it stopped, as a recorded workflow does once its event comes."""
    around, turned = _UNDER.set(place.under), _LOOP.set(place.turn)
    try:
        yield
    finally:
        _LOOP.reset(turned)
        _UNDER.reset(around)


@contextmanager
def walked() -> Iterator[None]:
    """One walk of a workflow's generator. A walk that ends early leaves its generator, and the
    steps it was in, unfinished; the code after the walk is in none of them."""
    around, turned = _UNDER.get(), _LOOP.get()
    _UNDER.set(around or ())
    try:
        yield
    finally:
        _UNDER.set(around)
        _LOOP.set(turned)


def recorded(key: Key) -> None:
    """Add a recorded step to the step around it, in a story being collected."""
    if (parts := _here()) is not None:
        parts.append(key)


def _here() -> list[StoryStep | Key] | None:
    """Where the next part of the story goes, or `None` when none is being collected."""
    if (parts := _PARTS.get()) is None:
        return None
    return around[-1].parts if (around := _UNDER.get()) else parts


type Telling = Callable[..., Outcome]


def step[**P, R](
    does: LiteralString,
    *,
    reason: LiteralString = "",
    outcome: Telling | None = None,
    resolves: bool = False,
) -> Callable[[Callable[P, R]], Callable[P, R]]:
    """Declare a function one step of its workflow's story.

    `outcome` is called with the function's result and then its inputs, each in the place its
    parameter has and its default filled in, however the caller spelled them. A function that
    returns an `Effect` begins its step when the effect is run, and its result is the effect's.
    What it raises, and what it waits on, the story says without an `outcome`."""

    def declare(function: Callable[P, R]) -> Callable[P, R]:
        def telling(args: tuple[Any, ...], kwargs: Mapping[str, Any]) -> _Telling:
            call = (function, args, kwargs)
            return _Telling(StoryStep(does, reason, resolves, call=call), outcome)

        if inspect.isgeneratorfunction(function):

            @functools.wraps(function)
            def yielding(*args: P.args, **kwargs: P.kwargs) -> Any:
                running = function(*args, **kwargs)
                return (yield from telling(args, kwargs).effect(running))

            return yielding

        @functools.wraps(function)
        def called(*args: P.args, **kwargs: P.kwargs) -> Any:
            told = telling(args, kwargs)
            parts, around = _here(), _UNDER.get()
            told.begin()
            try:
                result = function(*args, **kwargs)
            except Exception as raised:
                told.end(raised=raised)
                raise
            if not isinstance(result, GeneratorType):
                told.end(result)
                return result
            # An effect it built and has not run: its step begins when the effect does.
            _UNDER.set(around)
            if parts is not None:
                parts.remove(told.step)
            return told.effect(result)

        return called

    return declare


@dataclass
class _Telling:
    step: StoryStep
    outcome: Telling | None
    around: tuple[StoryStep, ...] | None = None

    def begin(self) -> None:
        self.step.branch, self.step.turn = _BRANCH.get(), _LOOP.get()
        if (parts := _here()) is not None:
            parts.append(self.step)
        if (around := _UNDER.get()) is not None:
            self.around = around
            _UNDER.set((*around, self.step))

    def end(self, result: Any = None, raised: Exception | None = None) -> None:
        if self.around is not None:
            _UNDER.set(self.around)
        if raised is not None:
            self.step.ended, self.step.error = "raised", raised
            return
        self.step.ended = "done"
        if self.outcome is None or _PARTS.get() is None:
            return
        try:
            given = self.step.inputs()
            said = self.outcome(result, *given.args, **given.kwargs)
            _ = said.text  # one that cannot be written is told as the step's error
            self.step.outcome = said
        except Exception as untold:
            self.step.error = untold

    def leave(self) -> None:
        """Leave the step where its generator is closed before it ends, as a layer may close one.
        The step stays open. Code that has since gone elsewhere stays where it is."""
        if self.around is not None and (now := _UNDER.get()) and now[-1] is self.step:
            _UNDER.set(self.around)

    def effect(self, running: Generator[Any, Any, Any]) -> Any:
        """`running`, its ops unchanged. The step is around each op it yields, since the walk runs
        an op while the generator that yielded it is stopped there."""
        self.begin()
        try:
            result = yield from running
        except GeneratorExit:
            self.leave()
            raise
        except Exception as raised:
            self.end(raised=raised)
            raise
        self.end(result)
        return result
