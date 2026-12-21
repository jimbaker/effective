"""The authoring surface: typed wrappers over yielded ops.

Workflow authors call these and `yield from` them; they never `yield` a raw
op. Each wrapper carries the result type ``T`` through the ``Any`` send-channel
via a single contained ``cast``, so call sites get full inference. This is the
one place a bare ``yield`` is allowed — the smart-constructor layer; the
ast-grep rule (phase 1) exempts this module and forbids raw yields elsewhere.
"""

from collections.abc import Callable, Generator, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from string.templatelib import Template
from typing import Any, Never, assert_never, cast, overload

from pydantic import BaseModel

from effective.cancel import served
from effective.choice import Answer, Chosen, Stopped
from effective.domain import Answers, AskLLM, CallTool, ChoiceAnswer, DomainOp, Judge
from effective.judgment import (
    NO_MATCH,
    Choice,
    TemplateError,
    checked,
    field_names,
    gathered,
    judgment,
)
from effective.keys import Index, Key, Name, compose_key, scope_prefix
from effective.ops import (
    Addressing,
    AppendLedgerRow,
    AwaitEvent,
    Gather,
    LedgerRow,
    Minted,
    Named,
    Race,
    ReadLedgerRow,
    Respawn,
    Scoped,
    SleepUntil,
    Step,
    StoreArtifact,
    WaitOutcome,
    WorkflowOp,
    event_name,
)

type Effect[T] = Generator[WorkflowOp, Any, T]


def step[T](
    name: str | Key, op: DomainOp[T], idempotency_key: Minted | Named | None = None
) -> Effect[T]:
    """The `Step` primitive, typed: every domain op reaches its handler through here.

    A cancelled op raises `OpCancelled` here, whichever handler recorded it."""
    raw = yield Step(name=name, op=op, idempotency_key=idempotency_key)
    return cast(T, served(name, raw))


def ask_llm[T](
    name: str | Key, messages: Any, schema: type[T], *, model: str | None = None
) -> Effect[T]:
    """A convenience over `step` carrying an `AskLLM`; `name` is the op name, and `model` the
    route it is asked on (`None` for the interpreter's default model)."""
    op = AskLLM(messages=messages, response_schema=schema, model=model)
    return (yield from step(name, op))


def judge[M: BaseModel](name: str, template: Template, output: type[M]) -> Effect[M]:
    """Ask every question in `template` in one `Judge`; `output`'s fields are the question names.

    The step is named `name`, an atom."""
    asked = judgment(template)
    if (fields := field_names(asked.questions)) != set(output.model_fields):
        raise TemplateError(f"questions {sorted(fields)} != fields {sorted(output.model_fields)}")
    op = Judge(state=asked.state, questions=asked.questions, response_schema=Answers)
    answered = yield from step(name, op)
    # A durable handler loads the schema; the recording core hands back the value as canned.
    answers = Answers.model_validate(answered).root
    checked(asked.questions, answers)
    return output.model_validate(gathered(answers))


class _Selection(BaseModel):
    pick: ChoiceAnswer


def select(
    name: str,
    template: Template,
    candidates: Sequence[str] | Mapping[str, str | None],
    no_match: str = NO_MATCH,
) -> Effect[ChoiceAnswer]:
    """Choose among code-found `candidates`, or `no_match`; an answer outside them is refused.

    A mapping gives each candidate a description. The literal text ending `template` is the
    question."""
    match candidates:
        case str():
            raise TemplateError("candidates are a sequence of names, and a str is one name")
        case Mapping():
            options = dict(candidates)
        case Sequence():
            options = dict.fromkeys(candidates)
        case unreachable:
            assert_never(unreachable)
    if not options:
        raise TemplateError("select needs at least one candidate")
    if len(options) != len(candidates) or no_match in options:
        raise TemplateError("candidates must be distinct and exclude the no-match option")
    pick = Choice({**options, no_match: None})
    chosen = yield from judge(name, t"{template}{pick}", _Selection)
    return chosen.pick


def direct_tool_key(name: str) -> Key:
    """A tool call's kinded name, `tool:{name}`, which `step_key` wraps as `step;tool:{name}`; a
    frame around the call, such as a ReAct turn's `d:{i}`, places it.

    `react.tool_key` refuses a model-chosen name this cannot compose."""
    return compose_key(t"tool:{Name(name)}")


def call_tool[T](tool: str, args: dict[str, Any], schema: type[T]) -> Effect[T]:
    """A convenience over `step` carrying a `CallTool`; the step is named for `tool`.

    `args` is read more than once: to show an approver what the call would do, and again by the
    tool and by any retry. An iterator is empty after its first reading, so a call holding one is
    refused (`CompositionRefused`): pass a list. `docs/effective-101.md` §3.1 has the cases."""
    return (yield from step(tool, CallTool(name=tool, args=args, result_schema=schema)))


def await_event[T](
    name: str | Key, schema: type[T], addressing: Addressing = Addressing.RELATIVE
) -> Effect[T]:
    """Park until `name` is delivered, then resume with its payload decoded as `schema`.

    `name` is an identity: a composed `Key`, or one tag as text.

        await_event(compose_key(t"review:{Subject(message_id)}"), Decision)  # parks on review:m1

    Text holding key structure is refused (`FormattedEventName`): the subjects `("x,y", "z")` and
    `("x", "y,z")` would serialize to one name, `ev:x,y,z`, where `Segment` refuses either
    coordinate. A reserved authority namespace and an op's own identity are refused too
    (`ops.event_name`).

    **Scope the name on the run's subject.** A fork re-runs this generator over the base's subject
    under a different run id, so a run-scoped name is one the base never parked on, and the fork
    raises `ForkedPrefixAwait` (`tests/test_fork_sweep.py::decision_wf`). Absurd delivers events by
    name across the queue, so the subject also supplies uniqueness; the substrate frames the rest,
    a forked child at `fork:{child_run_id};{name}` and a gather branch at `gather:{g},{i};{name}`.

    ============  ===============================  ==========================================
    addressing    the wire name                    its emitter
    ============  ===============================  ==========================================
    RELATIVE      `name` under the await's frames  completes it with `qualified_event_name`
    ABSOLUTE      `name` as written                another task, from its own params
    ============  ===============================  ==========================================

    `RELATIVE` is the default, and the one an author passes. The substrate passes `ABSOLUTE` where
    a joining parent awaits a child's answer (`fork.join_fork`, `compose.spawn_subagent_task`)."""
    raw = yield AwaitEvent(name=event_name(name, addressing), schema=schema, addressing=addressing)
    return cast(T, raw)


def await_until[T](
    name: str | Key,
    schema: type[T],
    *,
    deadline: datetime,
    addressing: Addressing = Addressing.RELATIVE,
) -> Effect[WaitOutcome[T]]:
    """Park until `name` is delivered or `deadline` passes, and say which happened.

    `await_event`'s arguments in `await_event`'s order, plus the instant, keyword-only so a
    swapped instant and schema is a type error. Its two rules hold here unchanged: the name is
    fork-stable, scoped on the run's SUBJECT, and `addressing` is almost never the author's to set.

    ``deadline`` is a wall-clock instant the caller already holds, so a workflow reads its clock
    through a `step` and hands the answer in; every attempt then waits on the instant the first
    one chose. The wait answers once — the engine records which ending it reached — so a replay
    serves that answer and an event landing after an expiry leaves it alone.

    ==============================  =========================
    the wait ends at                the answer
    ==============================  =========================
    the event                       ``Arrived(payload)``
    the deadline                    ``Expired()``
    ==============================  =========================

    `match` the two arms: `WaitOutcome` is closed, so a handler for both is the totality check.
    """
    raw = yield AwaitEvent(
        name=event_name(name, addressing),
        schema=schema,
        addressing=addressing,
        deadline=deadline,
    )
    return cast(WaitOutcome[T], raw)


def append_ledger(row: LedgerRow) -> Effect[None]:
    """Append one row to the canonical, append-only record.

    `row` is a `LedgerRow`, not a dict, so the `event_id` is a `Key` that BOTH `ty` and Pydantic
    refuse to accept as a bare string. That is the point: the ledger is `UNIQUE(event_id)` and
    append-only, so a wrong id is committed silently and permanently — the one identity position
    where a mistake neither raises nor can be repaired. Domain fields ride as extras
    (`LedgerRow(event_id=…, kind="reviewed", decision=decision)`), and the stored payload is
    byte-identical to the dict form it replaces."""
    yield AppendLedgerRow(row=row)
    return None


def claim_ledger(row: LedgerRow) -> Effect[dict[str, Any]]:
    """Append `row`, and answer the payload on record under its id: `row`, or the row another run
    appended first. The first to append an id holds it, so every run and every branch that claims
    one id reads the same payload."""
    held = yield AppendLedgerRow(row=row, claim=True)
    return cast(dict[str, Any], held)


def read_ledger(event_id: Key) -> Effect[dict[str, Any] | None]:
    """The payload on record under `event_id`, or `None` when no row holds it. A replay reads what
    the first attempt read, whatever the ledger has gained since."""
    held = yield ReadLedgerRow(event_id=event_id)
    return cast(dict[str, Any] | None, held)


def store_artifact[T](value: T, content_type: str) -> Effect[str]:
    raw = yield StoreArtifact(value=value, content_type=content_type)
    return cast(str, raw)


def sleep_until(when: datetime) -> Effect[None]:
    yield SleepUntil(when=when)
    return None


def respawn_generation(
    *,
    task: str,
    generation: int,
    state: Any,
    params: dict[str, Any],
    run_id: str,
    granted: int = 0,
) -> Effect[Never]:
    """Mint the generation-boundary op — **not the author surface**.

    `effective.combinators.respawn` is what an author calls; this is the typed wrapper it yields
    from, and it exists here for the reason every wrapper does: the determinism boundary requires
    a workflow-role module to `yield from` a wrapper rather than bare-`yield` an op, and
    `combinators.py` is workflow-role. So the one bare `yield` that mints a `Respawn` lives where
    every other op is minted.

    The name is longer than the house op/api-function rule (`gather`/`Gather`) would give,
    deliberately: `respawn` is already taken by the combinator, which IS the author's word for
    the mechanism (one mechanism, one word). Two different `respawn`s one module apart would be
    a near-neighbor collision.

    Returns `Never`: the handler ends the task on this op, so nothing follows it.
    """
    yield Respawn(
        task=task,
        generation=generation,
        state=state,
        params=params,
        run_id=run_id,
        granted=granted,
    )
    raise AssertionError(  # pragma: no cover - a handler that returns here is broken
        "respawn_generation: the handler returned from a Respawn op. That op ENDS the task; a "
        "handler that resumes the generator has not implemented the generation boundary."
    )


type _Branch[T] = Callable[[], Effect[T]]

_NO_BRANCH: Any = object()
"""What `gather()` is given when an empty list of branches is unpacked into it."""


@overload
def gather[T](branches: Sequence[_Branch[T]]) -> Effect[list[T]]: ...
@overload
def gather[A](a: _Branch[A], /) -> Effect[tuple[A]]: ...
@overload
def gather[A, B](a: _Branch[A], b: _Branch[B], /) -> Effect[tuple[A, B]]: ...
@overload
def gather[A, B, C](a: _Branch[A], b: _Branch[B], c: _Branch[C], /) -> Effect[tuple[A, B, C]]: ...
@overload
def gather[A, B, C, D](
    a: _Branch[A], b: _Branch[B], c: _Branch[C], d: _Branch[D], /
) -> Effect[tuple[A, B, C, D]]: ...
@overload
def gather[A, B, C, D, E](
    a: _Branch[A], b: _Branch[B], c: _Branch[C], d: _Branch[D], e: _Branch[E], /
) -> Effect[tuple[A, B, C, D, E]]: ...
@overload
def gather[T](*branches: _Branch[T]) -> Effect[tuple[T, ...]]: ...
def gather(
    branches: Sequence[_Branch[Any]] | _Branch[Any] = _NO_BRANCH, *others: _Branch[Any]
) -> Effect[Any]:
    """Run independent sub-workflows concurrently; join their results in branch order.

    Give the branches one by one when there are a few, each with an answer of its own type, and
    as a list when the data says how many there are:

        email, found = yield from gather(partial(received, id), partial(compared, id))
        pages = yield from gather([partial(fetch, url) for url in urls])

    The first answers a tuple, typed position by position for up to five branches, and the second
    a list. Both place the branches alike, so a run recorded under one form replays under the
    other.

    The applicative combinator: ``results = yield from gather([b0, b1, ...])`` where each
    ``bi`` is a thunk returning an ``Effect``. Results come back indexed by branch position,
    which is also what makes replay independent of completion order. An effect, which the
    handler interprets (RecordingHandler runs the branches under structured concurrency;
    ReplayHandler re-binds the recorded result with no concurrency at all).

    Every branch runs to its end, and the branches' exceptions come out as one
    ``ExceptionGroup`` in branch order. When every leaf is a refusal, the group is thrown into
    this workflow, so ``except* Refused`` around the gather catches it; a parked branch leaves
    the round incomplete, and the refusals arrive on the resume that completes it. Any other
    error is a task-level failure, which retry-with-replay converges.
    """
    if branches is _NO_BRANCH:
        return tuple((yield Gather(branches=())))
    one_by_one = callable(branches)
    if others and not (one_by_one and all(map(callable, others))):
        raise TypeError("gather takes a list of branches, or the branches one by one")
    if one_by_one:
        return tuple((yield Gather(branches=(cast(_Branch[Any], branches), *others))))
    return (yield Gather(branches=tuple(branches)))


def quorum[T](
    want: int,
    branches: Sequence[Callable[[], Effect[T]]],
    *,
    deadline: datetime | None = None,
) -> Effect[Answer[T]]:
    """Run branches concurrently and answer with the first `want` to succeed.

        match (yield from quorum(2, [ask_a, ask_b, ask_c], deadline=at)):
            case Chosen(winners=winners):
                ...
            case TimedOut(endings=endings):
                ...
            case Impossible(endings=endings):
                ...

    A refusal is a loss. Once `want` branches have succeeded the choice is saved and every other
    branch stops at its next op admission; an op already admitted runs to its
    end, and the race returns when every branch has ended. Winners come back in branch-index
    order. Too few successes are impossible once every branch has ended, so a branch that would
    raise always raises. `want` of 0 answers at once without starting a branch, and a `want` above
    the number of branches is refused as a composition error.

    `deadline` is an instant the caller already holds, read through a `step` as `await_until`
    reads one, and it is a third way for the same choice to be decided rather than a second
    authority: reaching it makes the parent decide, and `TimedOut` names what it decided. A
    branch that succeeds at the instant itself is late, so `Chosen` means every winner landed
    strictly before it. Without a deadline a race waits for its branches, and `TimedOut` cannot
    happen."""
    if want == 0:
        return Chosen((), tuple(Stopped(i) for i in range(len(branches))))
    raw = yield Race(want=want, branches=tuple(branches), deadline=deadline)
    return cast(Answer[T], raw)


def race[T](
    branches: Sequence[Callable[[], Effect[T]]], *, deadline: datetime | None = None
) -> Effect[Answer[T]]:
    """`quorum` with one winner: the first branch to succeed, the lowest index among those that
    finish together."""
    return (yield from quorum(1, branches, deadline=deadline))


def scoped[T](scope: Key, body: Callable[[], Effect[T]]) -> Effect[T]:
    """Run `body` with every key it mints namespaced under `scope`.

        total = yield from scoped(compose_key(t"rec:{i}"), lambda: leaf(chunk))

    The *handler* applies a scope, in the same position and by the same mechanism as a gather's
    `gather:{g},{i};` branch coordinate, so the scope grammar needs no policing: no author threads
    one through a callback or splices it onto the front of a name. The author writes the op's own
    name and nothing else.

    **`scope` is a `Key`.** Every scope atom is a tag plus fields (`rec:0`, `fold:1,2`, `d:3`), so
    it is composed by the one composer and is injective by construction. Nesting is nesting:
    `scoped(a, lambda: scoped(b, body))` namespaces under `{a};{b};`, so an `ask_llm("s")` inside
    `scoped(a:1, scoped(b:2, …))` records as `a:1;b:2;step;llm:s`.

    The body is a thunk (like a gather branch) rather than an already-started generator, so the
    handler owns when it runs, which is what lets replay re-enter the scope by re-execution
    instead of resuming a captured frame."""
    raw = yield Scoped(scope=scope, body=body)
    return cast(T, raw)


@dataclass(frozen=True)
class GatherBranch:
    """One gather-branch frame on the path to a park — the coordinate a handler assigns.

    ``gather`` is the gather's 0-based ordinal among the GATHERS of its thread of control: the
    workflow body or an enclosing gather branch, each of which starts the count, and every
    ``scoped`` body inside it, which continues the count. It counts no other ops. ``index`` is the
    branch position."""

    gather: int
    index: int


def gather_frame(g: int, i: int, qualified: Key) -> Key:
    """A gather branch's frame around an inner key — `gather:{g},{i};{qualified}`.

    The handlers prefix a branch's keys with the same coordinate through `gather_prefix`, and
    this function composes the whole framed key for a caller holding the inner key, so the
    coordinate is spelled in one grammar. A frame that drifts is a checkpoint nobody can find
    again.

    **The terse parameter names are deliberate.** A template's hole EXPRESSIONS become the
    registry's field names, so moving a template renames the source map — `explain()` reported
    `{"gather": …, "index": …, "inner": …}` the moment this function existed. Keeping `g`/`i`/
    `qualified` keeps the map byte-identical, so extracting the minter is a pure refactor; they
    are also the names a dozen docstrings already use for this coordinate. Renaming the published
    fields is a separate decision from moving the code, and should look like one."""
    # `domain=any`, because this mints a FRAME and a frame wraps EITHER. `qualified_event_name`
    # hands it a park's wire address; the composition oracle hands it `step;tool:leaf`, an op's own
    # identity, exactly as the handlers do with their `gather_prefix(g, i)`. A frame is not
    # a position that narrows, so there is nothing here for a domain to say — which is what the
    # escape is for, and the only place in the substrate that earns it.
    #
    # Frames appearing INSIDE a narrowed position are a different question and are handled:
    # `grammar.admits` looks past them, so `parked.py` can declare `address` for a value that
    # arrives as `gather:0,0;ev:0,r1`.
    return compose_key(t"gather:{Index(g)},{Index(i)};{qualified:domain=any}")


def qualified_event_name(*path: GatherBranch | Key, name: str | Key) -> Key:
    """The wire name an emitter wakes a park on: the frames around it, then the await's `name`.

        grant = depth_grant_name("r1", generation=0, depth=1)
        qualified_event_name(GatherBranch(0, 1), compose_key(t"rec:{0}"), name=grant)
        # -> Key('gather:0,1;rec:0;depth-grant:r1,0,depth=1')

    ==================  ====================================
    a frame             contributes
    ==================  ====================================
    `GatherBranch`      `gather:{g},{i};`
    a `Key`             a `scoped(...)` atom, as a leading term
    ==================  ====================================

    The handler adds both frames at the await, out of the author's sight, so an emitter of the
    bare `name` misses the park.

    ==================  ====================================================
    `name`              is taken
    ==================  ====================================================
    text                through `await_event`'s door (`ops.event_name`)
    a `Key`             as it stands, a substrate park's stored name included
    ==================  ====================================================

    A second ask of a settlement namespace is the composed
    key's occurrence, as `parked` reports it:

        qualified_event_name(GatherBranch(0, 0), name=grant).occurrence(2)

    A workflow's own awaits are qualified by its handler."""
    match name:
        case Key():
            qualified = name
        case str():
            qualified = event_name(name)
        case unreachable:
            assert_never(unreachable)
    for frame in reversed(path):
        match frame:
            case GatherBranch(gather=g, index=i):
                # The composer, not a hand-built prefix: a `Key` splices in TERMINAL position,
                # which is exactly this shape — and it is the same composition the handler does.
                qualified = gather_frame(g, i, qualified)
            case Key():
                qualified = qualified.prefixed(scope_prefix(frame))
            case unreachable:
                assert_never(unreachable)  # pragma: no cover - `ty` proves this arm dead
    return qualified
