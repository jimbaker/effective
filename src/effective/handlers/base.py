"""Shared handler machinery: the op key and the Handler protocol.

An op's identity is minted one of **three** ways, and which one depends on what names
the op:

- **the op itself** — ``op_key``, for an arm that carries a name (``Step``) or whose
  content determines it (``StoreArtifact``, content-addressed);
- **the walk** — ``placing`` / ``placed_key``, for an arm whose identity is POSITIONAL
  (``SleepUntil``, and ``Gather``'s branch path). A sleep has no name of its
  own and its wake time is data, so what distinguishes the n-th sleep in a frame from the
  n+1-th is the ordinal a handler assigns while walking (``keys.FramePosition``);
- **an authority layer** — ``placed_key`` again, reached through the walk's published
  name, so an approval and a checkpoint bind the same identity.

All of them require identity to be **injective within a run**: two distinct
op-occurrences must not share a key, or the second silently reuses the first's
checkpoint or approval. That holds because **every arm opens with its own tag, a
``Step``'s included** (``step``, ``event``, ``ledger``, ``artifact``, ``sleep``,
``gather``, ``race``), so the regions are disjoint by SHAPE. A step's name sits under
its op's kind as well: ``ask_llm("x")`` is ``step;llm:x``, which no ``AppendLedgerRow``
and no ``call_tool("x")`` can be. Nothing here rejects a name for the namespace it lands in,
and nothing needs to; a name holding structure is refused for its
structure.

The tagged arms are composed through ``compose_key`` (``effective.keys``), the **single
op-key producer** — the durable handler (``handlers/absurd``) names its ``ctx.step``
checkpoints by calling ``op_key`` too, so the recording and durable paths cannot drift to
two key schemes.
"""

import asyncio
import copy
import inspect
import math
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import partial
from types import MemberDescriptorType
from typing import (
    Any,
    Literal,
    Never,
    NoReturn,
    Protocol,
    assert_never,
    final,
    get_args,
    runtime_checkable,
)

from pydantic_core import to_jsonable_python

from effective.api import Effect, direct_tool_key
from effective.choice import Choice, Ending, Raised, Refusal, Stopped, Unchosen, Won, decide
from effective.config.combinator import Config
from effective.cost import RELEASE, RecordedFormat, holding
from effective.digest import _prepared, _refuse_iterators, _refuse_lossy
from effective.digest import canonical_form as canonical_form
from effective.digest import content_digest as content_digest
from effective.domain import SPAWN_TOOL, AskLLM, CallTool, DomainOp, Judge, OpKind, op_kind
from effective.govern import Refused, all_refusals
from effective.keys import (
    FramePosition,
    Key,
    Name,
    Ordinal,
    Scope,
    Segment,
    Subject,
    carries_structure,
    compose_key,
    scope_prefix,
)
from effective.keys.frame import split_frames
from effective.keys.grammar import PATH_SEPARATOR, KeySyntaxError
from effective.layers import current_op_name, note_on, op_name_scope, run_scope
from effective.markdown import plain
from effective.ops import (
    AppendLedgerRow,
    AwaitEvent,
    ChainPosition,
    FormattedStepName,
    Gather,
    MalformedStepName,
    Minted,
    Named,
    NumberedLedgerId,
    NumberedStepName,
    Race,
    RaceUndecided,
    ReadLedgerRow,
    Respawn,
    Scoped,
    SleepUntil,
    Step,
    StoreArtifact,
    Unretryable,
    WorkflowOp,
    chain_held,
    futile_leaf,
    leaves,
    step_name_text,
)


@contextmanager
def walk_run(*, features: Config = RELEASE) -> Iterator[None]:
    """The per-run ambient every walk establishes at its entry.

    | establishes                   | so that                                                     |
    |-------------------------------|-------------------------------------------------------------|
    | `chain_held(ChainPosition())` | the chain state a `descend` grant name reads starts at this |
    |                               | task, and the caller's returns after it                     |
    | `run_scope()`                 | `layers.layer_run_state` hands out one dict for the run     |
    | no open forward               | a nested run counts its ops afresh, apart from its host's   |
    | `holding(features)`           | the run behaves under the features it was spawned with: a   |
    |                               | durable run's recorded ones, this release's for any other   |

    The ambient is per run, and a drive loop recurses per frame: a gather branch and a scoped body
    are frames of the same run, so they do not enter it again.

        with walk_run():
            return self._drive(program(), "")
    """
    with chain_held(ChainPosition()), run_scope(), _forwards_cleared(), holding(features):
        yield


@contextmanager
def branch_scope() -> Iterator[None]:
    """The ambient a gather or race branch enters: a frame of the run, so it keeps the run's
    chain state and meter.

    | establishes     | so that                                                            |
    |-----------------|--------------------------------------------------------------------|
    | `run_scope()`   | the branch accrues in its own layer dict, apart from its siblings  |
    | no open forward | a branch of a layer's gather places its ops apart from the layer's |
    |                 | forwards, which its thread would otherwise share                   |
    """
    with run_scope(), _forwards_cleared():
        yield


class UnshowableEffect(ValueError, Unretryable):
    """An op holding a value that has no canonical form, or that reading would spend, so a reviewer
    cannot be shown what they would approve. The message gives the reason, and names the first of a
    tool's arguments that has one."""

    def __init__(self, op: WorkflowOp, why: Exception) -> None:
        named = step_name_text(op.name) if isinstance(op, Step) else type(op).__name__
        super().__init__(plain(t"{named} cannot be shown for approval: {why}"))


def _arguments(args: Mapping[str, Any]) -> dict[str, Any]:
    """A tool's arguments as `_shown` gives each, or the first that it refuses, by name."""
    shown: dict[str, Any] = {}
    for name, value in args.items():
        try:
            shown[name] = _shown(value)
        except (ValueError, RecursionError) as why:
            raise ValueError(plain(t"its argument {name!r}: {why}")) from why
    return shown


def effect_of(op: WorkflowOp) -> Any:
    """What ``op`` would do to the world, in canonical form: the value an approval of it is about.

    | op                    | its effect                                                      |
    |-----------------------|-----------------------------------------------------------------|
    | a `Step` over a tool  | the tool's name and its arguments                               |
    | a `Step` over a model | a digest of the request, and the response schema                |
    | `AppendLedgerRow`     | the row                                                         |
    | `ReadLedgerRow`       | the id it reads                                                 |
    | `StoreArtifact`       | the content type, and a digest of the value                     |
    | `SleepUntil`          | the wake time                                                   |
    | `AwaitEvent`          | the event, its addressing, its deadline, and an answer's schema |
    | `Respawn`             | the task, run, generation, grant and params, and a state digest |
    | a structural op       | `None`: each op its body yields is gated on its own             |

    A key reads as its stored text. A prompt is too large to show a reviewer, and its digest still
    tells two requests apart.

    An op holding an iterator or a value with no JSON form is refused (`UnshowableEffect`). A field
    reads as its model's own serializer gives it, so an approval covers what the serializer says,
    and neither what it masks nor a field kept out of the dump."""
    try:
        return _effect(op)
    except (ValueError, RecursionError) as why:
        raise UnshowableEffect(op, why) from why


def effect_digest(op: WorkflowOp) -> Segment:
    """The digest of what `op` would do to the world, which a decision that binds the op names."""
    return digest_atom(effect_of(op))


def _effect(op: WorkflowOp) -> Any:
    match op:
        case Step(op=domain):
            return _domain_effect(domain)
        case AppendLedgerRow(row=row):
            return _shown(row)
        case ReadLedgerRow(event_id=event_id):
            return {"event_id": event_id.stored()}
        case StoreArtifact(value=value, content_type=content_type):
            return {"content_type": content_type, "digest": content_digest(_shown(value))}
        case SleepUntil(when=when):
            return {"when": _instant(when)}
        case AwaitEvent(name=name, schema=schema, addressing=addressing, deadline=deadline):
            return {
                "event": name.stored(),
                "addressing": addressing.value,
                "deadline": None if deadline is None else _instant(deadline),
                "schema": _spelled(schema),
            }
        case Respawn(task=task, generation=generation, state=state, params=params, run_id=run_id):
            return {
                "task": task,
                "run_id": run_id,
                "generation": generation,
                "granted": op.granted,
                "params": _shown(params),
                "state": content_digest(_shown(state)),
            }
        case Gather() | Race() | Scoped():
            return None
        case unreachable:
            assert_never(unreachable)


def _instant(when: datetime) -> Any:
    """`when` as JSON, in UTC: JSON keeps an offset's minutes and drops its seconds, so two
    instants could be spelled alike."""
    return to_jsonable_python(when.astimezone(UTC))


def _domain_effect(op: DomainOp[Any]) -> Any:
    match op:
        case CallTool(name=name, args=args):
            return {"tool": name, "args": _arguments(args)}
        case AskLLM(messages=messages, response_schema=schema, answer_schema=answer, model=route):
            asked: dict[str, Any] = {
                "request": content_digest(_shown(messages)),
                "schema": _spelled(schema),
            }
            if answer is not None:
                asked["answer"] = content_digest(_shown(answer))
            if route is not None:
                asked["model"] = route
            return asked
        case Judge(state=state, questions=questions, response_schema=schema):
            request = content_digest(_shown({"state": state, "questions": questions}))
            return {"request": request, "schema": _spelled(schema)}
        case unreachable:
            assert_never(unreachable)


def _shown(value: Any) -> Any:
    """`value` as JSON, the same in every process: its sets in order."""
    _refuse_iterators(value, "an approval request", "value")
    return to_jsonable_python(_prepared(value, _refuse_lossy))


def _spelled(schema: Any) -> str:
    """A schema as `repr` spells a class inside a generic.

    | schema                 | spelled            |
    |------------------------|--------------------|
    | a builtin class        | `dict`             |
    | another class          | `one.Answer`       |
    | a generic or a union   | `list[one.Answer]` |
    """
    match schema:
        case type() if schema.__module__ == "builtins" and not get_args(schema):
            return schema.__qualname__
        case type() if not get_args(schema):
            return f"{schema.__module__}.{schema.__qualname__}"
        case _:
            return repr(schema)


def artifact_key(op: StoreArtifact[Any]) -> Key:
    """A ``StoreArtifact``'s key, composed STRUCTURALLY — `artifact:{type}/{subtype},{digest}`.

    The composer sees that a MIME type is a two-atom PATH and that the digest is a separate
    coordinate, so the key holds together by its structure rather than by an exemption for
    whatever the last hole happens to contain.

    **A content type must be `type/subtype`.** The grammar has no splat (variable arity within
    one template), so the path is fixed at two atoms, which is what RFC 2045 says a media type
    is. Anything else is refused here rather than composing a key whose SHAPE depends on its
    data."""
    kind, slash, subtype = op.content_type.partition(PATH_SEPARATOR)
    if not slash or not subtype:
        raise ValueError(
            f"StoreArtifact content_type {op.content_type!r} is not `type/subtype`. An artifact "
            f"key carries the media type as a two-atom PATH (RFC 2045), so the shape of the key "
            f"cannot depend on the value."
        )
    digest = digest_atom(op.value)
    return compose_key(t"artifact:{Name(kind)}/{Name(subtype)},{Subject(digest)}")


def digest_atom(value: Any) -> Segment:
    """The digest as an ATOM: algorithm-prefixed, so its kind reads from its bytes.

    Bare hex is not a kind a lexer can name: `9f2c1a` reads equally as a name. The prefix is what
    makes the kind legible from the bytes. `content_digest` keeps returning plain hex — it is a
    hash function, not a key renderer, and its other caller puts it in a ledger FIELD where the
    algorithm is already implied.

    **Public**, because a caller across a package seam digests an external id whose charset it
    cannot constrain. A `_`-private reached from another package would claim that nobody outside
    owns it."""
    return Segment(f"sha256-{content_digest(value)}")


def digest_id(value: str) -> Segment:
    """A foreign IDENTITY as an atom — `digest_atom` with the one guard an identity needs.

    **The distinction is totality.** `digest_atom` content-addresses, and content-addressing is
    total by nature: the empty artifact is an artifact, and `artifact_key(StoreArtifact(value=""))`
    must keep working. An identity is the opposite: the empty id addresses nothing, and there is
    no run it could name.

    A digest ERASES that difference. `Segment("")` refuses, while the empty id hashed is a
    well-formed atom, and every empty-id run would mint the SAME one, so
    `PostgresLedger.append`'s `on_conflict_do_nothing(event_id)` would silently drop the second
    such row from a record whose contract is append-only.

    So: digest CONTENT with `digest_atom`, digest an IDENTITY with this. A total function that
    normalizes into an atom kind normalizes the absence of a value right along with the value."""
    if not value:
        raise ValueError(
            "the empty id addresses nothing, so it cannot name a durable identity. A digest would "
            "hash it into a well-formed atom and every such run would mint the same key: a park "
            "on an address nobody meant, and an append the ledger's idempotency would silently "
            "drop. Supply the id, or refuse upstream where it went missing."
        )
    return digest_atom(value)


def artifact_id(op: StoreArtifact[Any]) -> str:
    """The content-addressed id a ``StoreArtifact`` resolves to: its ``artifact_key`` with the
    ``artifact:`` prefix stripped."""
    return artifact_key(op).stored().removeprefix("artifact:")


@dataclass
class _Forward:
    """One op entering one level of the layer stack, and the names placed below it.

    A re-forward shares its first forward's `names` and reads them from `cursor`.

    | the forward is | when                            | so it                                 |
    |----------------|---------------------------------|---------------------------------------|
    | replaying      | `cursor` is before the end      | hands the name at `cursor`            |
    | recording      | `cursor` is at the end          | appends each name placed below it     |
    | diverged       | a key other than its next name  | takes no part, and its names stay as  |
    |                | was placed while it replayed    | they were, so a later re-forward      |
    |                |                                 | replays the first forward's alone     |
    """

    level: int
    op: WorkflowOp
    names: list[tuple[Key, int]]
    cursor: int
    diverged: bool = False

    @property
    def replaying(self) -> bool:
        return not self.diverged and self.cursor < len(self.names)

    @property
    def recording(self) -> bool:
        return not self.diverged and self.cursor == len(self.names)


@dataclass
class _Reforwards:
    """The forwards one walk op's layer stack made, so a re-forward is placed as its first
    forward was.

    A layer re-forwards by yielding an op object again to the level it went to before, within one
    forward of its own, as `retry` does. Counts only grow.

    When the walk places a key, it visits the open forwards:

    ```
    each open forward, innermost first
    ├── replaying, its next name this key ─── hands its occurrence; the visit ends
    │     └── each recording forward inside it records that occurrence
    ├── replaying, its next name another key ─ diverges; the visit goes on outward
    ├── recording, or diverged ─────────────── the visit goes on outward
    └── past the outermost ─────────────────── the key is counted afresh
          └── every recording forward records the new occurrence
    ```

    The names are the walk's. A layer that numbers its own op per invocation, as `govern`
    numbers its awaits, places a new key on a re-forward; on Absurd the SDK numbers an
    await itself, once per ask."""

    handed: list[_Forward] = field(default_factory=list)
    open: list[_Forward] = field(default_factory=list)

    def entering(self, level: int, op: WorkflowOp) -> None:
        """`op` enters `level` of the stack, `level` being the layers below it.

        ```
        the op entering this level, within the yielding layer's current forward
        ├── an object this level saw before ── a re-forward, replaying that forward's names
        └── an object new to this level ────── a first forward, recording
        ```
        """
        while self.open and self.open[-1].level <= level:
            self.open.pop()
        forward = _Forward(level, op, [], cursor=0)
        for earlier in reversed(self.handed):
            if earlier.level > level:
                break  # the yielding layer's own forward began there
            if earlier.level == level and earlier.op is op:
                forward = _Forward(level, op, earlier.names, cursor=0)
                break
        self.handed.append(forward)
        self.open.append(forward)

    def replayed(self, placed: Key) -> int | None:
        """The occurrence a replaying forward hands `placed`, or `None` when no open forward has
        it next; the class docstring has the visit."""
        for depth in range(len(self.open) - 1, -1, -1):
            forward = self.open[depth]
            if not forward.replaying:
                continue
            key, occurrence = forward.names[forward.cursor]
            if key != placed:
                forward.diverged = True
                continue  # a forward around it may have placed this name first
            forward.cursor += 1
            for inner in self.open[depth + 1 :]:
                if inner.recording:
                    inner.names.append((placed, occurrence))
                    inner.cursor += 1
            return occurrence
        return None

    def counted(self, placed: Key, occurrence: int) -> None:
        """`placed` was counted afresh at `occurrence`."""
        for forward in self.open:
            if forward.recording:
                forward.names.append((placed, occurrence))
                forward.cursor += 1


_FORWARDS: ContextVar[_Reforwards | None] = ContextVar("effective_forwards", default=None)


@contextmanager
def _forwards_cleared() -> Iterator[None]:
    """No forward open, for a run's or a branch's own ops."""
    token = _FORWARDS.set(None)
    try:
        yield
    finally:
        _FORWARDS.reset(token)


@contextmanager
def forwards_held() -> Iterator[_Reforwards]:
    """The forwards the layer stack makes while it drives one walk op, held for that drive."""
    token = _FORWARDS.set(reforwards := _Reforwards())
    try:
        yield reforwards
    finally:
        _FORWARDS.reset(token)


def place_through(position: FramePosition, placed: Key) -> Key:
    """`placed` at its occurrence in this thread of control, as every walk places an op.

    | `placed`                        | placed at                                  |
    |---------------------------------|--------------------------------------------|
    | names an occurrence             | as it stands                               |
    | an open forward replays it next | that forward's first occurrence            |
    | any other                       | counted afresh, and each open forward told |
    """
    if placed.structure().occurrence is not None:
        return placed
    reforwards = _FORWARDS.get()
    if reforwards is not None and (replayed := reforwards.replayed(placed)) is not None:
        return placed.occurrence(replayed)
    here = position.place(placed)
    if reforwards is not None:
        reforwards.counted(placed, here.structure().occurrence or 1)
    return here


def owned[T](value: T) -> T:
    """`copy.deepcopy`'s copy of `value`, or `value` itself when it holds something no copy can
    take, such as a lock. A tape keeps this of an op's data and answer and hands it to each run,
    so a workflow's mutation of a value it was handed changes neither the tape nor another run,
    unless the value could not be copied: then the tape and the run share it, and a mutation by
    one shows in the other. References shared inside the value stay shared within the copy."""
    try:
        return copy.deepcopy(value)
    except TypeError, copy.Error:
        return value


def owned_op(op: WorkflowOp) -> WorkflowOp:
    """What a tape keeps of `op`: a structure (`Gather`, `Race`, `Scoped`) as it is, since its
    branches are the workflow's callables, and any other op's data `owned`."""
    match op:
        case Gather() | Race() | Scoped():
            return op
        case (
            Step()
            | AwaitEvent()
            | AppendLedgerRow()
            | ReadLedgerRow()
            | StoreArtifact()
            | SleepUntil()
            | Respawn()
        ):
            return owned(op)
        case unreachable:
            assert_never(unreachable)  # pragma: no cover - `ty` proves this arm dead


def owned_error(error: BaseException | None) -> BaseException | None:
    """What a tape keeps of a recorded error, and what a run is thrown: `copied_error`'s copy."""
    return None if error is None else copied_error(error)


def copied_error(error: BaseException) -> BaseException:
    """A copy of `error`, or `error` itself when no copy can be made.

    | the error               | its copy                                                        |
    |-------------------------|-----------------------------------------------------------------|
    | a group                 | the group derived over copies of its errors, with its notes     |
    | an exception whose      | `copy.deepcopy`'s, which calls the builtin constructor with its |
    | class defines no        | `args` and keeps state such as `OSError.filename`               |
    | `__init__` or `__new__` |                                                                 |
    | any other exception     | made by its nearest builtin base's `__new__` with copies of its |
    |                         | `args`, attributes and slots, without its class's constructor,  |
    |                         | whose arguments `args` need not hold                            |
    """
    try:
        match error:
            case BaseExceptionGroup():
                copied: BaseException = error.derive(
                    [copied_error(leaf) for leaf in error.exceptions]
                )
                copied.__dict__.update(copy.deepcopy(error.__dict__))
                return copied
            case _ if not _constructs_in_python(type(error)):
                return copy.deepcopy(error)
            case _:
                args = copy.deepcopy(error.args)
                builtin = next(b for b in type(error).__mro__ if b.__module__ == "builtins")
                copied = builtin.__new__(type(error), *args)
                copied.args = args
                copied.__dict__.update(copy.deepcopy(error.__dict__))
                for name in _slot_names(type(error)):
                    if hasattr(error, name):
                        setattr(copied, name, copy.deepcopy(getattr(error, name)))
                return copied
    except Exception:
        return error


def _slot_names(kind: type) -> list[str]:
    """The attributes `kind` and its bases keep in slots: each slot is a member descriptor in its
    class's namespace, under its mangled name."""
    return [
        name
        for base in kind.__mro__
        for name, attribute in vars(base).items()
        if isinstance(attribute, MemberDescriptorType)
    ]


def _constructs_in_python(kind: type) -> bool:
    """Whether `kind`'s `__init__` or `__new__` is a Python function rather than a builtin's."""
    new = inspect.getattr_static(kind, "__new__")
    return inspect.isfunction(kind.__init__) or inspect.isfunction(getattr(new, "__func__", new))


@dataclass(frozen=True)
class TraceEntry:
    """One recorded op. The entry holds its own copy of the op's data, its result and its error
    (`owned`, `owned_error`), taken when it is made, so a later mutation of the op's arguments,
    the result or the error leaves the record as it was, for each value a copy could be made of;
    a reader hands a run `owned(entry.result)` or `owned_error(entry.error)`."""

    key: Key
    op: WorkflowOp
    result: Any
    error: BaseException | None = None  # set when the op was refused/raised, not resolved
    injected: bool = False  # a layer yielded the op, so a walk without the layers never asks it

    def __post_init__(self) -> None:
        object.__setattr__(self, "op", owned_op(self.op))
        object.__setattr__(self, "result", owned(self.result))
        object.__setattr__(self, "error", owned_error(self.error))


def kinded_name(name: str | Key, kind: OpKind) -> Key:
    """A step's name under its op's kind: `tool:search` for an atom, `llm;react:turn` for a
    minter's key.

    Each kind is a literal tag in its own template, so the key registry reads each shape; an
    interpolated `{kind}` would be a hole no decode can name. A tool's atom is `direct_tool_key`'s
    to mint."""
    match name:
        case Key():
            match kind:
                case "llm":
                    return compose_key(t"llm;{name:domain=any}")
                case "judge":
                    return compose_key(t"judge;{name:domain=any}")
                case "tool":
                    return compose_key(t"tool;{name:domain=any}")
                case unreachable:
                    assert_never(unreachable)
        case str():
            match kind:
                case "llm":
                    return compose_key(t"llm:{Name(name)}")
                case "judge":
                    return compose_key(t"judge:{Name(name)}")
                case "tool":
                    return direct_tool_key(name)
                case unreachable:
                    assert_never(unreachable)
        case unreachable:
            assert_never(unreachable)


def step_key(name: str | Key, kind: OpKind) -> Key:
    """A `Step`'s key: the `step` arm term, wrapping the step's name. `kind` is `op_kind` of the
    step's op.

    =============================  ========================  ============================
    the step                       its name                  the key
    =============================  ========================  ============================
    `ask_llm("extract", ...)`      an atom                   `step;llm:extract`
    `call_tool("search", ...)`     an atom                   `step;tool:search`
    a ReAct turn                   `react_key("turn")`       `step;llm;react:turn`
    `ask_llm("tool:search", ...)`  text holding structure    refused: `FormattedStepName`
    a numbered minter's key        `key.occurrence(2)`       refused: `NumberedStepName`
    =============================  ========================  ============================

    The kind keeps two kinds of op apart under one name, and the arm keeps every step name out of
    the substrate's namespaces. Text cannot carry structure injectively, and an occurrence is the
    runtime's to number."""
    match name:
        case Key() if name.structure().occurrence is not None:
            raise NumberedStepName(name.stored())
        case Key():
            pass
        case str() if carries_structure(name):
            raise FormattedStepName(name)
        case str():
            pass
        case unreachable:
            assert_never(unreachable)
    try:
        kinded = kinded_name(name, kind)
    except (ValueError, KeySyntaxError) as exc:
        raise MalformedStepName(step_name_text(name), str(exc)) from exc
    return compose_key(t"step;{kinded:domain=any}")


def _refuse_numbered(event_id: Key) -> None:
    """Refuse a ledger `event_id` that carries an occurrence (`NumberedLedgerId`): the walk places
    a numbered key as written, so two ops on `row#2` would share one key. Checked before the
    composition rather than inside its hole, since the registry names a hole's field by its
    source expression."""
    if event_id.structure().occurrence is not None:
        raise NumberedLedgerId(event_id.stored())


def _await_key(name: Key) -> Key:
    """The `event` arm's key. Text arriving here is turned away by name: `event_name` is the door
    an author's name passes through, and it is where an occurrence the author wrote is refused."""
    match name:
        case Key():
            return compose_key(t"event;{name:domain=address}")
        case str() as text:
            raise TypeError(
                f"an await name is a `Key`, not text: mint it with `event_name({text!r})`, the "
                f"door that refuses an occurrence an author wrote."
            )
        case unreachable:
            assert_never(unreachable)


def op_key(op: WorkflowOp) -> Key:
    """The identity an op carries **in itself** — a name the author gave it, or a function
    of its content. **Every arm opens with its own tag**, a ``Step``'s included: ``step``,
    ``event``, ``ledger``, ``artifact``. Each is composed through ``compose_key``, so an
    interpolated value carrying a delimiter cannot forge one.

    **The POSITIONAL arms raise instead.** A ``Gather`` and a ``SleepUntil`` are identified by
    *where the walk found them*, not by anything the op holds: the g-th gather's
    ``gather:{g},{i};`` frame, the n-th sleep. Returning
    any content function for those means two distinct ops share a key, so this refuses and
    ``placing`` assigns the coordinate.

    **Injectivity across arms is structural, and there is no denylist.** ``step_key`` wraps the
    author's name, so ``step;llm:X`` is not ``ledger:X`` and the two regions are disjoint **by
    construction** rather than by an enumerated set somebody keeps complete. The lookup that would
    make a collision reachable is still there (``RecordingHandler.responses``); it is safe for a
    reason nobody has to maintain.

    **A denylist is bounded by what it enumerates; a tag is bounded by nothing.** That is the
    general rule.

    **An ``AwaitEvent``'s name is a ``Key``**, minted by ``event_name``, which is where author
    text is refused an occurrence. Text reaching the ``event`` arm is turned away by name rather
    than parsed: parsing would take ``depth-grant:r1,0,depth=1#2`` from an author, and that
    suffix is ``Key.occurrence``'s, minted by ``placing`` for a repeated ask."""
    match op:
        case Step(name=name, op=inner):
            return step_key(name, op_kind(inner))
        case AwaitEvent(name=name):
            return _await_key(name)
        case AppendLedgerRow(row=row):
            # The row's `event_id` IS a `Key`, so it splices as one — no `str()` in sight, and
            # no `.get` default to stand in for a missing id, because the model requires it.
            _refuse_numbered(row.event_id)
            return compose_key(t"ledger;{row.event_id:domain=address}")
        case ReadLedgerRow(event_id=event_id):
            _refuse_numbered(event_id)
            return compose_key(t"ledger-read;{event_id:domain=address}")
        case StoreArtifact():
            return artifact_key(op)
        case SleepUntil():
            raise ValueError(
                "a SleepUntil has no standalone op key: its identity is POSITIONAL (the n-th "
                "sleep in its thread of control, the ordinal a handler assigns while walking), "
                "not a content function of one op. Its wake time is DATA, and belongs in a value: "
                "the checkpoint's own state on Absurd, and `available_at` on both engines, "
                "which is what the scheduler reads. Key it at the walk, via `placing`."
            )
        case Gather() | Race():
            raise ValueError(
                f"a {type(op).__name__} has no standalone op key: its identity is positional "
                "(the g-th gather or r-th race, branch i), the `gather:{g},{i};` or "
                "`race:{r},{i};` frame a handler assigns while walking the execution tree, not a "
                "content function of one op. Every handler keys a branch's leaf by that path; "
                "the gather or race itself is pure structure."
            )
        case Scoped():
            raise ValueError(
                "a Scoped has no standalone op key: a scope is a PREFIX the handler applies "
                "to the keys of the ops inside it, never a key of its own. Key the ops in the "
                "body, not the scope."
            )
        case Respawn():
            raise TypeError(
                "a Respawn has no op key, and no PLACED key either — it is terminal: the run "
                "ends and nothing resumes, so there is no checkpoint to name and no trace entry "
                "to key. `placed_key` propagates this `TypeError`, since a Respawn takes no "
                "walk-minted name as the positional ops do, and `replay._named` catches it to "
                "name the op in a diagnostic."
            )
        case unreachable:
            assert_never(unreachable)  # pragma: no cover - `ty` proves this arm dead


@contextmanager
def placing(op: WorkflowOp, position: FramePosition) -> Iterator[None]:
    """Publish the name `position` assigns to `op` — the walk's coordinate, for the arms that
    need one.

    Two kinds of arm reach it, and the distinction is worth keeping straight:

    - **positional identity** — a `SleepUntil` has no key at all until the walk places it
      (`op_key` refuses), so the minted name IS its identity;
    - **a named identity that needs an occurrence** — a `Scope.SETTLEMENT` `AwaitEvent` names
      itself perfectly well, but its name does not say *which ask*. One answer is declared to
      settle ONE occurrence, so the walk qualifies the name with `Key.occurrence`.

    A no-op for everything else, so nothing in the run is perturbed that did not ask to be.

    **Why the occurrence is applied HERE and not by the composer.** Two answerers compose a
    `descend` grant's name independently: the substrate's own arm (`combinators.refill_levels`)
    and an author-supplied `Grantor` (`combinators.human_grant`), agreeing by construction
    because they call the same function. A coordinate added at either site is bypassed by the
    other; only the walk sits above both. That is the measurement that killed the call-site design,
    and it is the same reason
    this function exists for sleeps: an identity every interpreter must agree on has exactly one
    sound home, the one they all pass through.

    **Byte-preserving at the first ask**, because `Key.occurrence` is the identity at n <= 1. A
    name asked once composes what it always composed, so no recorded run is orphaned and the
    change is invisible to every workflow that does not repeat an authority await.

    **`Scope.ACCRUAL` is deliberately untouched** — `budget-grant:`'s first-emit-wins is the
    FEATURE (a grant raises the run's ceiling and must not be re-requested), and `None` is not a
    reach at all. Only a namespace that *declared* it settles one occurrence gets one.

    One function rather than one per interpreter: recording, replay, the durable walk and both
    fork drivers must agree on this numbering exactly as they must agree on `gather:{g}:`, and a
    rule five walks implement separately is a rule five walks can drift on."""
    match op:
        case SleepUntil():
            # `n`, not the call inline: the registry records a hole's SOURCE EXPRESSION as the
            # decoded field name, so `compose_key(t"sleep:{position.next_sleep()}")` would make
            # every sleep key explain itself as `{"position.next_sleep()": "3"}`.
            n = position.next_sleep()
            with op_name_scope(compose_key(t"sleep:{Ordinal(n)}")):
                yield
        case AwaitEvent(name=name) if name.scope is Scope.SETTLEMENT:
            with op_name_scope(name.occurrence(position.next_await(name))):
                yield
        case _:
            yield


def placed_await_name(op: AwaitEvent[Any]) -> Key:
    """The name this await actually waits ON — the walk's occurrence-qualified form where the
    namespace declared `SETTLEMENT`, and `op.name` verbatim everywhere else.

    **The coordinate has to reach the WAIT name, not merely the trace key.** What a human emits
    against, what the engine registers a wait row under, and what a cached event answers are all
    the name — so a coordinate that lived only in the recorded key would leave the aliasing
    exactly where it was and merely relabel it.

    Falls back to `op.name` outside a drive loop, unlike `placed_key`'s refusal one function
    down, and the asymmetry is real: a positional op has NO identity without the walk, so
    inventing one there would alias. An await always has a name; the walk only qualifies it. A
    layer driven directly in a unit test therefore sees the unqualified name, which is the same
    name it saw before this coordinate existed. The walk's name is this await's only when it names
    it: an await a layer or a gate yields while another op is in flight waits on its own name."""
    placed = current_op_name()
    if placed is not None and placed.is_occurrence_of(op.name):
        return placed
    return op.name


def placed_key(op: WorkflowOp) -> Key:
    """An op's identity **as placed** — `op_key` where the arm names itself, the walk's minted
    name where it does not.

    This is what every consumer of an identity wants: the recorded trace key, the replay
    comparison, an approval event, a gate's park. They all have to agree, and a positional arm
    has no key at all until the walk places it — so a caller that sees only the op (an authority
    layer, notably) asks the walk rather than the op.

    **One function rather than a `try/except` at each site.** The obvious local fallback —
    `type(op).__name__` — yields the literal `"SleepUntil"` for every sleep in every run: an
    alias in exactly the namespace where an alias means an answer delivered to the wrong question
    (the $5/$5,000,000 class). A correct fallback has to be the real coordinate, and only the
    walk knows it.

    Outside a drive loop (a layer exercised directly in a unit test) there is no walk, so this
    raises `op_key`'s refusal rather than inventing a name — a layer that needs a positional
    op's identity must be driven by a handler, which is the only place that identity exists.

    **An `AwaitEvent` is handled apart, and it must be**, because `op_key` SUCCEEDS for one —
    `event:{name}` — so the `op_key` arm below would never consult the walk and the
    trace key would keep the unqualified name while the wait used the qualified one. Two names
    for one op is precisely the drift this function exists to prevent, so the key is recomposed
    from `placed_await_name` and the two cannot disagree."""
    match op:
        case AwaitEvent():
            return compose_key(t"event;{placed_await_name(op):domain=address}")
        # Only a positional op takes the walk's name: another op's refusal (a numbered ledger id
        # a layer appends while a sleep is placed) propagates rather than being renamed the sleep.
        case SleepUntil() | Gather() | Race() | Scoped() if minted := current_op_name():
            return minted
        case _:
            return op_key(op)


def keyed_call(op: Step[Any], inner: DomainOp[Any]) -> tuple[CallTool[Any], Minted | Named] | None:
    """The tool call whose args take a key, with the key the step asks for; `None` when the step
    needs none; a refusal for a key nobody but the handler may write. `idempotency_key` is
    reserved in every tool call's args.

    | the step asks | the call                       | answer                              |
    |---------------|--------------------------------|-------------------------------------|
    | a string      | any                            | refused                             |
    | anything      | a spawn                        | `None`: `_spawn_request` keys every |
    |               |                                | spawn and refuses a supplied one    |
    | anything      | a tool call whose args name it | refused, whatever the value         |
    | nothing       | any other                      | `None`                              |
    | `Minted()`    | a tool call                    | the call, and `Minted()`            |
    | `Named(fact)` | a tool call                    | the call, and `Named(fact)`         |
    | either        | a model call                   | refused: it has no args             |"""
    match op.idempotency_key, inner:
        case str() as supplied, _:
            raise Refused(
                op, f"an idempotency key is minted by the handler, not supplied: {supplied!r}"
            )
        case _, CallTool(name=name) if name == SPAWN_TOOL:
            return None
        case _, CallTool(args={"idempotency_key": supplied}):  # the name is reserved
            raise Refused(
                op, f"an idempotency key is minted by the handler, not by its args: {supplied!r}"
            )
        case None, _:
            return None
        case Minted() | Named() as asked, CallTool() as call:
            return call, asked
        case Minted() | Named(), _:
            raise Refused(
                op,
                f"an idempotency key reaches a tool through its args, and "
                f"{type(inner).__name__} has none",
            )
        case unreachable:
            assert_never(unreachable)


@runtime_checkable
class Handler(Protocol):
    def run[T](self, program: Callable[[], Effect[T]]) -> Any: ...


@dataclass(frozen=True)
class Finished:
    """A task's walk returned: ``value`` is its result in durable form."""

    value: Any


@dataclass(frozen=True)
class Continued:
    """A task's walk ended at a generation boundary: a successor carries the chain on, and
    ``result`` is this generation's own task result."""

    result: Any


@dataclass(frozen=True)
class BranchRaised:
    """A gather branch's exception, held as the branch's slot until every branch has finished. In a
    race, `before_choice` says it ended the branch before the race chose, and `replays` whether a
    retry of the branch raises it again. The verdict is the slot's own, since siblings can raise
    one exception instance."""

    error: Exception
    before_choice: bool = False
    replays: bool = False


@dataclass(frozen=True)
class BranchStopped:
    """A branch that stopped at an op admission because a race's saved choice names it a loser,
    held as the branch's slot like `BranchRaised`."""


class EngineSignal(Exception):
    """An engine's signal that ends the walk at an op: a park, a cancel, a run already failed. It
    unwinds to the task boundary past every layer."""


class Stopping(Exception):
    """A handler told to stop declines to admit its next op, and the generator is abandoned.

    Raised by a race loser's handler and caught where the branch runs, which makes it the slot
    `BranchStopped`. A gather inside the loser completes its round first, so a sibling's
    committed ops stay on the record, and then stops the branch that holds it."""


@dataclass(frozen=True)
class Stop:
    """When a branch must stop at its next admission: a race enclosing it has saved a choice
    that names it a loser. One test per enclosing race, outermost first.

    `tree` is the lock every race in one tree of nested races decides under: a race checks
    whether an enclosing choice has stopped it and saves its own choice while holding it, and
    publishes its choice before letting it go, so no inner race saves a choice after its
    enclosing loser's flag."""

    tests: tuple[Callable[[], bool], ...] = ()
    tree: threading.Lock | None = None

    def now(self) -> bool:
        return any(test() for test in self.tests)

    def within(self, test: Callable[[], bool], tree: threading.Lock) -> Stop:
        """The stop for a branch one race deeper, in the race tree `tree`."""
        return Stop((*self.tests, test), tree)

    def tree_lock(self) -> threading.Lock:
        """The race tree's lock for a race this stop encloses: the enclosing tree's, or a new
        tree's when no race encloses it."""
        return self.tree if self.tree is not None else threading.Lock()

    @property
    def racing(self) -> bool:
        """Whether a race encloses this branch at all."""
        return bool(self.tests)


NO_RACE = Stop()
"""The stop of a handler no race encloses: it never stops."""


ABANDONED_JOIN_SECONDS: float = 30.0
"""How long a gather's or race's barrier waits for its branches after it has abandoned them.

A quarter of `engines.CLAIM_TIMEOUT_SECONDS`, so a wait begun soon after the lease was last renewed
ends inside it, and the worker exits before another can claim the task. A branch's checkpoint
renews the lease, so the bound is spent once per attempt: a barrier handed an `IncompleteJoin`
from below passes it up without waiting again. A lease last renewed long before the error can
still expire during the wait, as it can during any op that outlasts it; the next attempt then runs
beside this one's branches until this process exits, and both engines refuse the stale attempt's
checkpoints."""


class IncompleteJoin(BaseException):
    """A gather's or race's barrier gave up on branches still running after it abandoned them.

    A thread cannot be stopped from outside, so those branches run on in this process, and
    nothing they hold has passed to the parent: the barrier takes no count, input or meter from
    them. A `BaseException`, so no `except Exception` on the way out takes it for a failure to
    record. It ends the attempt without a word to the store, and the worker process that ran it
    must exit (`engines.exit_on_incomplete_join`); the claim's lease then expires and the next
    attempt replays from the record."""

    def __init__(self, running: int, started: int) -> None:
        super().__init__(running, started)
        self.running, self.started = running, started

    def __str__(self) -> str:
        return (
            f"{self.running} of {self.started} branches were still running "
            f"{ABANDONED_JOIN_SECONDS:g} seconds after their barrier abandoned them"
        )


@dataclass(frozen=True)
class Abandoned:
    """The barriers enclosing a branch that have abandoned their branches, one flag each.

    A branch stops at its next op admission once any of them is set: the barrier that set it
    raised, and is waiting for its branches to end."""

    flags: tuple[threading.Event, ...] = ()

    def now(self) -> bool:
        return any(flag.is_set() for flag in self.flags)

    def within(self, flag: threading.Event) -> Abandoned:
        """The flags of a branch one barrier deeper, behind `flag`."""
        return Abandoned((*self.flags, flag))


NOT_ABANDONED = Abandoned()
"""The flags of a handler no barrier encloses."""


class BranchThreads:
    """The threads a gather's or race's branches run in, and its barrier's exit.

        async with BranchThreads(n, abandon) as threads:
            ended = threads.start(work)

    Each branch runs in a thread of this barrier's own executor, in a copy of the starting
    context, as `asyncio.to_thread` runs it. Leaving the block normally finds every branch ended,
    since the barrier collects each one. Leaving it with an exception sets `abandon`, so every
    branch under it stops at its next op admission, and then:

    | the exception, and the branches                 | the barrier raises                      |
    |-------------------------------------------------|-----------------------------------------|
    | `IncompleteJoin` from a barrier below           | it, at once                             |
    | any other; an ended branch raised               | that branch's, as soon as the barrier   |
    | `IncompleteJoin`                                | sees it, with the exception noted on it |
    | any other; every branch ends within the wait    | the exception                           |
    | any other; a branch still runs after the wait,  | `IncompleteJoin`, from the exception or |
    | or a cancellation or interrupt cuts it short    | from what cut the wait short            |

    The wait is `ABANDONED_JOIN_SECONDS`. The executor is private so that the `asyncio.run`
    driving the barrier has no branch threads of its own to wait for."""

    def __init__(self, branches: int, abandon: threading.Event) -> None:
        self.abandon = abandon
        self._executor = ThreadPoolExecutor(
            max_workers=max(1, branches), thread_name_prefix="effective-branch"
        )
        self._started: list[asyncio.Future[Any]] = []

    def start[T](self, work: Callable[[], T]) -> asyncio.Future[T]:
        """Run `work` in a branch thread."""
        context = copy_context()
        started = asyncio.get_running_loop().run_in_executor(self._executor, context.run, work)
        self._started.append(started)
        return started

    async def __aenter__(self) -> BranchThreads:
        return self

    async def __aexit__(self, kind: object, raised: BaseException | None, trace: object) -> None:
        try:
            if raised is None:
                return  # the barrier collected every branch
            self.abandon.set()
            if isinstance(raised, IncompleteJoin):
                return
            try:
                await self._wait_out()
            except BaseException as interrupted:
                self._give_up(interrupted)
                raise
            self._give_up(raised)
        finally:
            self._executor.shutdown(wait=False, cancel_futures=True)

    async def _wait_out(self) -> None:
        """Wait up to `ABANDONED_JOIN_SECONDS` for the running branches, until none runs or an
        ended one raised `IncompleteJoin`, which ends the wait at once."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + ABANDONED_JOIN_SECONDS
        while (running := self._running()) and self._given_up() is None:
            left = deadline - loop.time()
            if left <= 0:
                return
            await asyncio.wait(running, timeout=left, return_when=asyncio.FIRST_COMPLETED)

    def _give_up(self, error: BaseException) -> None:
        """Raise an ended branch's `IncompleteJoin` with `error` noted on it, or a new one from
        `error` while a branch still runs; return when every branch ended without one."""
        if (below := self._given_up()) is not None:
            note_on(below, error)
            raise below
        if running := self._running():
            raise IncompleteJoin(len(running), len(self._started)) from error

    def _running(self) -> set[asyncio.Future[Any]]:
        return {started for started in self._started if not started.done()}

    def _given_up(self) -> IncompleteJoin | None:
        """The first `IncompleteJoin` an ended branch raised, having read every ended branch's
        exception so asyncio reports none as unretrieved."""
        errors = [
            started.exception()
            for started in self._started
            if started.done() and not started.cancelled()
        ]
        return next((error for error in errors if isinstance(error, IncompleteJoin)), None)


async def every_branch[T](threads: BranchThreads, works: Iterable[Callable[[], T]]) -> list[T]:
    """Each of `works` run to its end in `threads`, in index order. A branch that raised out of its
    thread, which only an exception no slot holds can do, raises here at once."""
    started = [threads.start(work) for work in works]
    pending: set[asyncio.Future[T]] = set(started)
    while pending:
        done, pending = await asyncio.wait(pending, return_when=asyncio.FIRST_EXCEPTION)
        for ended in done:
            ended.result()
    return [ended.result() for ended in started]


type Settled = Literal["won", "lost", "raised", "stopped"]


def settled(slot: Any) -> Settled:
    """How a race branch's slot counts toward the choice: a value is a success, a refusal a loss,
    any other error a programming error, and a stop none of these."""
    match slot:
        case BranchStopped():
            return "stopped"
        case BranchRaised(error=error) if all_refusals(error):
            return "lost"
        case BranchRaised():
            return "raised"
        case _:
            return "won"


def ending_of(index: int, slot: Any, choice: Choice) -> Ending[Any]:
    """Branch `index`'s ending, read from its slot at the race's barrier."""
    match slot:
        case BranchStopped():
            return Stopped(index)
        case BranchRaised(error=error) if all_refusals(error):
            return Refusal(index, str(next(leaves(error))))
        case BranchRaised(error=error):  # before the choice, or after it an error a retry repeats
            return Raised(index, repr(error))
        case value if index in choice.winners:
            return Won(index, value)
        case value:
            return Unchosen(index, value)


def branch_slot(run: Callable[[Callable[[], Any]], Any], thunk: Callable[[], Any]) -> Any:
    """A branch's slot: its value, its stop as `BranchStopped`, or its exception as
    `BranchRaised`, so every branch ends before the barrier reads any of them."""
    try:
        return run(thunk)
    except Stopping:
        return BranchStopped()
    except Exception as raised:
        return BranchRaised(raised)


def race_time() -> float:
    """The clock a race reads its deadline against, and the only clock a race reads at all.

    A race's branches run where the handler does rather than on the engine, so this is where a
    caller holds a deadline still: replace it and a deadline fires where the test says, which is
    what keeps a deadline out of the business of sleeping. A held clock decides WHETHER the
    deadline has arrived; it does not shorten the wait, so a clock held at or past the deadline
    is what a test uses to fire one."""
    return time.time()


@final
class Unrecorded[T]:
    """A value the substrate read on this attempt that the record does not hold, so a retry may
    read another. It reaches a decision only through an exit naming why the read stays sound:

    | exit        | the value decides only                                                    |
    |-------------|---------------------------------------------------------------------------|
    | `settled()` | what the handler saves before acting on it, and is counted where it saves |
    |             | nothing                                                                   |
    | `elided()`  | whether a read of the record is skipped, which would answer the same      |

    It has no truth value, no equality and no hash, so a branch on one fails rather than deciding.
    `>=` against a float, and a float less one, answer another `Unrecorded`."""

    __slots__ = ("_value",)
    __bool__ = None
    __hash__ = None  # equality is refused, so hashing is too

    def __init__(self, value: T) -> None:
        self._value = value

    def __eq__(self, other: object) -> NoReturn:
        raise TypeError("an unrecorded value decides nothing until an exit names why")

    def __ge__(self: Unrecorded[float], other: float) -> Unrecorded[bool]:
        return Unrecorded(self._value >= other)

    def __rsub__(self: Unrecorded[float], other: float) -> Unrecorded[float]:
        return Unrecorded(other - self._value)

    def settled(self) -> T:
        return self._value

    def elided(self) -> T:
        return self._value


def race_clock() -> Unrecorded[float]:
    """A race's read of `race_time`."""
    return Unrecorded(race_time())


def deadline_of(op: Race) -> float | None:
    """A race's deadline on the clock a handler reads, or `None` where the race waits for its
    branches. The op carries the instant the workflow handed in, so a restart converts the same
    value."""
    return None if op.deadline is None else op.deadline.timestamp()


@dataclass(frozen=True)
class Racing:
    """What a race's batch loop needs from the interpreter running it.

    `run(i)` drives branch `i` to its slot, `choose` saves a decided choice and publishes it,
    `decided` says whether one has been published, and `enclosed` whether an enclosing race's
    choice has stopped this race, which then decides nothing. `tree` is the race tree's lock,
    held from the `enclosed` check through the publish. `abandon` is the flag the branches'
    handlers read at each admission, which the race sets when its batch loop raises
    (`BranchThreads`)."""

    want: int
    branches: int
    run: Callable[[int], Any]
    choose: Callable[[Choice], None]
    decided: Callable[[], bool]
    enclosed: Callable[[], bool]
    tree: threading.Lock
    deadline: float | None = None
    abandon: threading.Event = field(default_factory=threading.Event)

    def expired(self) -> bool:
        """Whether the deadline has arrived. The instant itself counts as arrived."""
        return self.deadline is not None and (race_clock() >= self.deadline).settled()

    def undecidable(self) -> bool:
        """Whether the race can decide nothing further: it has saved a choice, or an enclosing
        race's choice has stopped it. Its wakes need no bound from then on, and a branch that
        raised before any choice joins this from the loop that saw it."""
        return self.decided() or self.enclosed()

    def stamp(self) -> float:
        """When a branch ended, on the clock the deadline is read against. A race with no deadline
        reads no clock, since no branch can end too late for it."""
        return math.inf if self.deadline is None else race_clock().settled()

    def in_time(self, ended_at: float) -> bool:
        """Whether a branch that ended at `ended_at` ended in time to win. The instant itself is
        late, so a race whose only success lands there answers `TimedOut`."""
        return self.deadline is None or ended_at < self.deadline

    def read(
        self,
        batch: list[int],
        slots: list[Any],
        ended_at: list[float],
        earlier: list[int],
        running: int,
        failing: bool,
    ) -> bool:
        """Apply one batch to the choice, and whether the race has failed: a branch raised before
        any choice and no branch is left to win. From then on nothing is decided, so the race fails
        at its barrier with no loser told to stop.

        A branch that raises before the choice counts as a loss while a sibling can still win, so
        the order the branches are written in does not change the answer: its slot is marked
        `before_choice`, and a race that a sibling wins ends it `Raised`. A branch read after the
        choice raises after it, so the order can change which attempt answers.

        A batch can be empty, which is the race waking on its deadline with nothing new to read.

        A branch that ended at or after the deadline is itself evidence the deadline arrived, so
        it counts alongside the clock read: the two are read from different threads and a clock
        that steps back between them would otherwise answer impossible with a success in hand."""
        if failing or self.decided() or self.enclosed():
            return failing
        for i in batch:
            match slots[i]:
                case BranchRaised() as raised if settled(raised) == "raised":
                    slots[i] = replace(raised, before_choice=True)
                case _:
                    pass
        kinds = {i: settled(slots[i]) for i in batch}
        won = [i for i in batch if kinds[i] == "won" and self.in_time(ended_at[i])]
        late = [i for i in batch if kinds[i] == "won" and i not in won]
        lost = set(batch) - set(won)
        choice = decide(self.want, earlier, won, lost, running, self.expired() or bool(late))
        if choice is not None and choice.kind != "winners" and race_errors(slots) is not None:
            return True
        if choice is not None:
            with self.tree:
                if not self.enclosed():
                    self.choose(choice)
        earlier += won
        return False

    def before_any_branch(self, slots: list[Any], ended_at: list[float]) -> None:
        """Read the deadline before a branch runs, so a race whose deadline is already behind it
        decides before it launches one.

        Without this the timeout races each branch's first admission, and which wins is the
        interpreter's business rather than the race's: on free-threaded CPython the wake lands
        first, and under the GIL the branch does. A race restarted after a crash meets this,
        since its deadline can be long gone before the retry starts."""
        self.read([], slots, ended_at, [], self.branches, False)

    async def concurrently(self) -> list[Any]:
        """Every branch in its own thread, read in batches of whatever has ended at each wake.

        A deadline bounds one wake, the one it ends: a wake it cuts short reads an empty batch and
        the race decides on it. Every later wake is the barrier waiting for the branches to end,
        which no deadline shortens.

        The race's branches run in `BranchThreads`, so a race that returns has every branch's
        slot, and one whose loop raises abandons its branches and waits a bounded time for them,
        raising `IncompleteJoin` if any is still running then. Cancelling an asyncio task would not
        stop the thread running its branch, which is why the barrier waits on the threads and not
        on a `TaskGroup`; a `TaskGroup` would also group an ordinary exception from `choose` in an
        `ExceptionGroup`, and on Absurd a checkpoint write raises the SDK's `CancelledTask` or
        `FailedTask`, which its worker catches by class and would then miss."""

        def ended(i: int) -> tuple[Any, float]:
            # Stamped in the branch's own thread: a loaded event loop can reach a finished task
            # well after it finished, and stamping here is what a branch ENDED at either way.
            return self.run(i), self.stamp()

        slots: list[Any] = [None] * self.branches
        ended_at = [math.inf] * self.branches
        self.before_any_branch(slots, ended_at)
        async with BranchThreads(self.branches, self.abandon) as threads:
            tasks = {threads.start(partial(ended, i)): i for i in range(self.branches)}
            pending, earlier, failing = set(tasks), list[int](), False
            bounded = self.deadline is not None and not self.undecidable()
            while pending:
                left = None
                if bounded and self.deadline is not None:
                    left = max(0.0, (self.deadline - race_clock()).settled())
                done, pending = await asyncio.wait(
                    pending, timeout=left, return_when=asyncio.FIRST_COMPLETED
                )
                for task in done:
                    slots[tasks[task]], ended_at[tasks[task]] = task.result()
                batch = sorted(tasks[task] for task in done)
                failing = self.read(batch, slots, ended_at, earlier, len(pending), failing)
                # Disarmed by what the race has become, never by a second look at the clock: an
                # advancing clock crossing the deadline BETWEEN the batch's read and this one
                # would otherwise leave the next wake unbounded with nothing decided, waiting on a
                # completion that may never come.
                bounded = bounded and not (self.undecidable() or failing)
        return slots

    def in_order(self) -> list[Any]:
        """Every branch in index order, each ending a batch of one.

        The deadline is read before the first branch and at each branch boundary after it, which
        is everywhere a sequential interpreter can read it. So a branch already running when the
        deadline arrives finishes, and every branch after it stops at its first admission. This is
        the path a ctx that is not `concurrent_safe` takes, such as Absurd's `SdkCtx`."""
        slots: list[Any] = [None] * self.branches
        ended_at = [math.inf] * self.branches
        earlier: list[int] = []
        failing = False
        self.before_any_branch(slots, ended_at)
        for i in range(self.branches):
            slots[i] = self.run(i)
            ended_at[i] = self.stamp()
            failing = self.read([i], slots, ended_at, earlier, self.branches - i - 1, failing)
        return slots


def race_errors(slots: Iterable[Any]) -> RaceUndecided | None:
    """The group a race raises at its barrier when branches raised before any choice and none was
    left to win, or `None`."""
    raised = [
        slot.error
        for slot in slots
        if isinstance(slot, BranchRaised) and settled(slot) == "raised"
    ]
    return RaceUndecided("race branches raised", raised) if raised else None


class RefusalDiverged(Unretryable):
    """A layer forwarded an op in a race branch that it refused on an earlier attempt.

    The earlier attempt's refusal is on record, and a loser may have been admitted to replay past
    the op on the strength of it, so running the op now would answer the race differently."""


def raise_error(error: Exception) -> Never:
    """`raise` as a call, for a thunk that must end in a raise."""
    raise error


def framed_refusal_record(key: Key) -> Key:
    """`refusal_record` for a key that carries its frames, as a reader of the store sees it: the
    record sits inside the same frames, since the branch wrote it through its framed ctx."""
    frames, identity = split_frames(key.stored())
    within = "".join(scope_prefix(Key.parse(frame)) for frame in frames)
    return refusal_record(Key.parse(identity)).prefixed(within)


def refusal_record(resolved: Key) -> Key:
    """Where a race branch records the domain's refusal of its step at `resolved`, the name the
    engine resolved for it.

    A refused call leaves no checkpoint, so without this a retry would call the domain again. The
    record's `next` says what a later attempt does on the same miss:

    | the domain raised       | `next`  | a later attempt                                      |
    |-------------------------|---------|------------------------------------------------------|
    | `Refused`               | `serve` | raises the recorded refusal without the call         |
    | a subclass of `Refused` | `call`  | calls the domain again, since a record cannot        |
    |                         |         | rebuild the subclass; a stopped loser stops there    |"""
    return compose_key(t"refusal;{resolved:domain=any}")


def gated_record(placed: Key) -> Key:
    """Where a race branch records that a layer refused its walk op at `placed`, the name the walk
    gave it. A later attempt whose layers forward or answer the op fails with `RefusalDiverged`."""
    return compose_key(t"gated;{placed:domain=any}")


type RefusalNext = Literal["serve", "call"]


def refusal_entry(reason: str, next_attempt: RefusalNext) -> dict[str, str]:
    """A refusal record's value."""
    return {"reason": reason, "next": next_attempt}


def served_refusal(stored: Any) -> bool:
    """Whether this refusal record is raised in place of its op, with no call made."""
    match stored:
        case {"next": "serve"}:
            return True
        case _:
            return False


def fails_the_attempt(slot: BranchRaised, choice: Choice) -> bool:
    """Whether a loser's error fails the attempt that raised it, as `transient_errors` tables."""
    diverged = any(isinstance(leaf, RefusalDiverged) for leaf in leaves(slot.error))
    typed = futile_leaf(slot.error, delayed=True) is not None  # an `Unretryable` leaf alone
    if diverged or slot.before_choice:
        return diverged  # the record, or the read before the choice, settled the rest
    return choice.kind != "winners" or not (slot.replays or typed)


def transient_errors(slots: Iterable[Any], choice: Choice) -> ExceptionGroup | None:
    """The group a race raises at its barrier after its choice, or `None`.

    | a loser's error                                | at the barrier                         |
    |------------------------------------------------|----------------------------------------|
    | a `RefusalDiverged`                            | fails the task: the record and the     |
    |                                                | gates disagree                         |
    | any, after a choice of no winners              | fails the attempt, as it would have    |
    |                                                | failed the race had it been read first |
    | raised before a choice of winners              | the loser's `Raised` ending            |
    | one a retry would raise again                  | the loser's `Raised` ending            |
    | any other after the choice                     | fails the attempt; the retry stops the |
    |                                                | loser at the op it never recorded      |"""
    errors = [
        slot.error
        for slot in slots
        if settled(slot) == "raised" and fails_the_attempt(slot, choice)
    ]
    return ExceptionGroup("race branches raised", errors) if errors else None


def barrier_errors(slots: Iterable[Any], *, parked: bool) -> ExceptionGroup | None:
    """The group a gather round raises at its barrier, or `None`. A round with a `parked` branch
    is incomplete, so when every error is a refusal the group waits for the resume that completes
    it; any other error is raised now."""
    errors = [slot.error for slot in slots if isinstance(slot, BranchRaised)]
    if not errors or (parked and all(all_refusals(error) for error in errors)):
        return None
    return ExceptionGroup("gather branches raised", errors)


@dataclass(frozen=True)
class Attempt:
    """One execution of a task: its number, counted from 1, the task's limit (`None` when the
    engine sets none), and whether a retry after it waits before it runs."""

    number: int
    limit: int | None
    delayed: bool = False

    @property
    def final(self) -> bool:
        """No retry follows this execution if it fails."""
        return self.limit is not None and self.number >= self.limit


def failing_leaf(raised: BaseException, attempt: Attempt) -> BaseException | None:
    """The error a task that raised `raised` on `attempt` fails of: a leaf a retry would raise
    again, the first of a failure that is only refusals, or on the last attempt its first leaf.
    `None` while a retry could still succeed.

    | failure                                          | fails of           | when             |
    |--------------------------------------------------|--------------------|------------------|
    | holds an `Unretryable` leaf                      | that leaf          | this attempt     |
    | holds a leaf raised by a frame that ran nothing  | that leaf          | this attempt     |
    | fresh and counted no substrate read the record   |                    |                  |
    | does not hold, and the retry runs at once        |                    |                  |
    | only refusals                                    | the first refusal  | this attempt     |
    | anything else                                    | its first leaf     | the last attempt |

    A refusal beside a crash waits for the retry: once the crash clears, the refusal alone is
    delivered into the workflow, which may catch it."""
    match futile_leaf(raised, delayed=attempt.delayed), all_refusals(raised), attempt.final:
        case (BaseException() as leaf, _, _):
            return leaf
        case (None, True, _) | (None, False, True):
            return next(leaves(raised))
        case _:
            return None


def refuse_a_settled_checkpoint_under(wrapper: str) -> Never:
    """A fork seeds and steers its steps by name, and a settled checkpoint is not a step, so
    neither wrapper can say what a race inside a fork would have chosen."""
    raise NotImplementedError(
        f"a race cannot run under {wrapper}: its choice is a settled checkpoint, which the fork "
        "can neither seed nor steer. Run the race outside the fork."
    )


@runtime_checkable
class TaskContext(Protocol):
    """The durable execution surface a handler interprets ops onto.

    Both ``DurableHandler`` over a real Absurd ``ctx`` (Postgres, 0↔N) and the
    embedded SQLite engine (0↔1) satisfy this. The handler depends on this
    contract alone, so the workflow generator is engine-independent. The
    **durability semantics** below are what the crash-at-every-op /
    suspend-resume conformance suite pins.

    **Optional capability: ``peek_event(name: Key) -> tuple[bool, Any]``** (the
    await-in-gather park's branch-side surface; like ``concurrent_safe``,
    discovered by ``getattr``, deliberately NOT a required member so minimal
    test/script ctxs stay small): a non-suspending probe,
    ``(True, payload)`` iff an ``await_event(name)`` would return without
    suspending right now, else ``(False, None)`` with **no side effects** (no
    wait registration, no run-state change, no replay-bookkeeping perturbation;
    on Absurd, no occurrence-counter burn that would shift the checkpoint
    name a later ``await_event`` computes). A gather branch's await must not
    touch the engine's suspend machinery mid-round (an unsatisfied engine
    await flips the run state and forbids a second await per run), so the
    branch peeks; the single post-barrier re-arm is the only real
    ``await_event`` a run ever issues. A ctx WITHOUT ``peek_event`` keeps the
    legible await-in-gather NotImplementedError wall.

    **Optional capability: ``repark(name) -> None``** (same discovery rules as
    ``peek_event``: ``getattr``, deliberately NOT a required member): park this
    task so it re-queues ~immediately, **burning no attempt**: the no-burn
    resolution of the gather wake race (an emission landing between a branch's
    peek and the barrier leaves every parked branch already satisfied at the
    re-arm; the values are recoverable only by replay). ``name`` must be a
    deterministic step name, unforgeable by author step names, that the caller
    touches at most once per name (the wake CONDITION is part of it: a branch's
    next await may race the same gather again).
    An implementation may legally RETURN without parking (e.g. a stale wake-time
    checkpoint under ``name``), so the caller must keep a loud fallback
    (``GatherWakeRace``) rather than proceed. A ctx without ``repark`` resolves
    the race via that fallback: the engine's ordinary retry, one attempt burned.

    **Optional capabilities: ``peek_step(name: Key) -> tuple[bool, Any]`` and
    ``settle(name: Key, value) -> Any``** (discovered the same way): a race's checkpoint
    surface. ``peek_step`` reads a checkpoint under its full name with no side effects, so no
    occurrence counter moves. ``settle`` writes ``value`` unless the store already holds one
    under ``name``, and returns what the store holds; the write carries the engine's attempt
    fence, so a claim the task has moved past raises rather than writing. Neither applies an
    occurrence suffix: the name a race settles is positional and already unique in its thread.

    **Optional capability: ``await_until(name: Key, deadline: float, decided: Key) ->
    WaitOutcome``** (discovered the same way): ``await_event`` with a clock beside it.
    ``deadline`` is absolute, in epoch seconds, so every attempt waits on the instant the first
    one chose. It answers ``Arrived(payload)`` where an ``await_event`` would have returned, and
    otherwise parks, on both, until the event or the deadline; a park on a deadline already
    passed is due at once, and the claim it wakes answers ``Expired``. The outcome is RECORDED
    under ``decided`` when it is first reached, so a replay serves it and an event landing after
    an expiry leaves that expiry standing: a wait with two possible answers has to say which one
    it gave. A ctx without this meets a named refusal (``DurableHandler._await_bounded``) rather
    than a dropped deadline.
    """

    def recorded_format(self) -> RecordedFormat:
        """The format this run records under. An engine's ctx reads it from its task's stored
        spawn params; an in-process one answers the format it was built with."""
        ...

    def recorded_params(self) -> Mapping[str, Any]:
        """The params this run was spawned with, as its store holds them: the features it records
        under, and what its spawner pinned. An in-process ctx answers this release's marks."""
        ...

    def step(self, name: Key, thunk: Callable[[], Any], /) -> Any:
        """Run ``thunk`` AT MOST ONCE per ``name``; checkpoint its JSON-able
        result; on replay return the recorded value WITHOUT re-running ``thunk``.
        A thunk that returns is checkpointed, a ``Cancelled`` included; one that raises is
        not. A crash after the thunk runs but before commit re-runs it on resume (thunks must
        tolerate re-run until committed). Idempotent by ``name`` within a task.

        Params are positional-only: the contract is structural, so an
        implementation may name them as it likes (e.g. ``fn`` for ``thunk``).

        **``name`` is a ``Key``.** A checkpoint name is the thing replay BINDS to, so an
        f-string here is a `ty` error rather than a convention. The seam is typed, and the call
        sites need not be, because every checkpoint writer already goes through ``op_key``: the
        write side is typed and the read side parses. A name coming back out of a store goes
        through ``Key.parse``, a cast accepted until the writers close.

        A ``str`` here, unwrapped at each call site with ``op_key(op).stored()``, would leave the
        durable identity seam accepting any string at all."""
        ...

    def await_event(self, name: Key, /) -> Any:
        """Suspend the task durably; resume when an external ``emit_event(name,
        payload)`` arrives, returning ``payload``. The payload is recorded so
        replay re-binds BY NAME (deterministically named; no captured
        continuation). Survives worker death + fresh-worker resume.

        **``name`` is a ``Key``**, as ``step``'s argument above is. A park name is what an *answer*
        is delivered to, so the stakes are `step`'s and then some: Absurd delivers by name
        first-emit-wins across the whole queue, so two parks that collide on one name do not merely
        mis-key a checkpoint, they consume each other's answers. Every await writer already funnels
        through ``ops.event_name`` the way every checkpoint writer funnels through ``op_key``, so
        the guarantee is enforced on the write side here too.

        Typing it closes an injectivity hole: with a ``str`` here, a wrapper applying a frame
        prefix could write ``f"{self._prefix}{name}"`` beside a ``step`` arm that writes
        ``name.prefixed(self._prefix)``, and since ``op_key`` refuses ``Step(name="b/c")`` but
        not the await, a scoped await and a nested-scope await could compose one name.
        ``Key.prefixed`` is the named exit and an f-string here is a ``ty`` error."""
        ...

    def sleep_until(self, when: datetime, /, *, name: Key) -> None:
        """Durable timer; does not pin a worker while parked; resumes at/after
        ``when`` across crashes.

        ``name`` is the timer's identity, minted above this seam by the walk: a sleep has no name
        of its own, and its wake time is DATA rather than identity, so the walk's ordinal is what
        distinguishes the n-th sleep in a frame from the n+1-th. It is minted above the seam
        because that is where the frame path exists to qualify it with.

        Either engine keeps the wake time its first call named as a checkpoint under ``name``,
        and a replay waits until that recorded wake time."""
        ...

    def clock(self) -> float:
        """The engine's clock in epoch seconds, which this run's sleeps and bounded waits are
        measured by."""
        ...
