"""DurableHandler — interpret the op stream onto Absurd's durable TaskContext.

Runs *inside* an Absurd task (``def task(params, ctx): ...``) and maps:

    Step             -> ctx.step(name, thunk)           checkpointed, JSON-stored
    AwaitEvent       -> ctx.await_event(name)           durable suspend/resume
    AppendLedgerRow  -> ctx.step("ledger:<id>", ...)    durable, idempotent by name
    StoreArtifact    -> ctx.step("artifact:<ct>:<digest>", ...)  content-addressed
    SleepUntil       -> ctx.sleep_until(when)

Every ``ctx.step`` checkpoint name is ``op_key(op)`` (``handlers/base``) at its occurrence, the
same key the recording and replay walks record, so for an op the workflow yields the durable key
and the replay-trace key are the same string. An op a layer injects is placed on the durable walk
alone. Every walk counts a repeated key on its
``FramePosition`` and places the n-th at ``key#n``; the engine checkpoints at exactly that name.

Absurd checkpoints are JSON, so a step result round-trips through ``dict``.
Serde is managed by Pydantic: every value is dumped to JSON-able data with
``to_jsonable_python`` before the checkpoint (schema-agnostic — handles models,
``Decimal``, ``datetime``, ``list[...]``, dataclasses), and loaded back into the
op's schema with a ``TypeAdapter`` after, so the workflow sees a typed object on
a fresh run and on replay alike.

This module imports no ``absurd_sdk``. The handler depends only on the ``TaskContext``
protocol (``step``/``await_event``/``sleep_until``, plus optional capabilities such as
``peek_event`` discovered by ``getattr``) that the Absurd engine's ctx
(`effective.engines.absurd`) and the embedded SQLite engine both satisfy, so the
recording/replay core never pulls the SDK and the handler is engine-independent.

When a ``LedgerWriter`` is provided, ``AppendLedgerRow`` writes to the dedicated
append-only ledger table (idempotent by ``event_id``); the ``ctx.step`` wrapper
skips it on replay. Without one, the row is just checkpointed (still works for
tests). Absurd checkpoints and the ledger stay separate: neither is ever derived
from the other.
"""

import asyncio
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from functools import cache, partial
from types import MappingProxyType
from typing import Any, Never, Protocol, assert_never

from pydantic import TypeAdapter, ValidationError
from pydantic_core import to_jsonable_python

from effective.api import Effect
from effective.budget import (
    BUDGET_DEPTH_PARAM,
    Budget,
    Cleared,
    Exceeded,
    Grant,
    MeasuredBudget,
    Parked,
    enforce_measured,
    refuse_an_unmetered_measured_budget,
)
from effective.cancel import Cancelled, ReservedShape, dump_cancelled, load_cancelled
from effective.choice import (
    Answer,
    Choice,
    EndingLost,
    WinnerLost,
    answer,
    endings_from_stored,
    stored_endings,
)
from effective.config.combinator import Config
from effective.cost import Feature, MeteredDomain, RecordedFormat, Usage, has, marked, told
from effective.counterfactual import ForkedDeadline, ForkedPrefixAwait, ForkedSleep
from effective.decision import load_answer
from effective.digest import as_stored
from effective.domain import (
    SPAWN_TOOL,
    AsksModel,
    CallTool,
    DomainOp,
    Identity,
    SpawnArgs,
    Spawned,
    SpawnResult,
)
from effective.engines.absurd import _adapt_ctx, sdk_signals
from effective.govern import (
    REFUSALS,
    WHOLE,
    BudgetRefused,
    Share,
    all_refusals,
    delivered,
)
from effective.handlers.admission import (
    Cursor,
    Halt,
    RaceState,
    digest,
    drive_racing,
    observed,
    observed_error,
)
from effective.handlers.base import (
    NO_RACE,
    NOT_ABANDONED,
    BranchRaised,
    BranchStopped,
    BranchThreads,
    Continued,
    EngineSignal,
    Finished,
    IncompleteJoin,
    Racing,
    RefusalDiverged,
    Stop,
    Stopping,
    TaskContext,
    Unrecorded,
    artifact_id,
    barrier_errors,
    branch_scope,
    branch_slot,
    content_digest,
    deadline_of,
    ending_of,
    every_branch,
    forwards_held,
    gated_record,
    keyed_call,
    op_key,
    owned,
    place_through,
    placed_await_name,
    placed_key,
    placing,
    race_errors,
    refusal_entry,
    refusal_record,
    refuse_a_settled_checkpoint_under,
    served_refusal,
    settled,
    transient_errors,
    walk_run,
)
from effective.keys import (
    RECORDED,
    AuthorityTag,
    FramePosition,
    Index,
    Key,
    Run,
    Scope,
    Segment,
    Subject,
    compose_key,
    frame_path,
    gather_prefix,
    race_choice,
    race_endings,
    race_prefix,
    scope_prefix,
)
from effective.keys.grammar import TERM_SEPARATOR
from effective.layers import (
    CHECKPOINTED_OPS,
    OpLayer,
    check_seam,
    closed_after,
    current_op_name,
    current_placement,
    drive_through,
    layer_routing,
    placement_scope,
)
from effective.ops import (
    ACCRUAL_PARAM,
    CARRY_PARAM,
    CONFIG_PARAM,
    DONE_EVENT_PARAM,
    FEATURES_PARAM,
    GENERATION_PARAM,
    GOVERNANCE_PARAM,
    ON_RECORD,
    ROOT_PARAM,
    SUBSTRATE_PARAMS,
    AppendLedgerRow,
    Arrived,
    AwaitEvent,
    CompositionRefused,
    Expired,
    Gather,
    LedgerFence,
    LedgerRow,
    Minted,
    Named,
    Race,
    ReadLedgerRow,
    RecordedValueRejected,
    Respawn,
    Scoped,
    SleepUntil,
    Step,
    StoreArtifact,
    UnreadFormat,
    UnreadLedger,
    Unretryable,
    WaitOutcome,
    WorkflowOp,
    Writer,
    awaits_an_absolute_name,
    leaves,
    mark_rederived,
    refuse_a_park_in_a_race_branch,
    refuse_absolute_await_in_branch,
    refuse_absolute_await_under_a_rename,
    refuse_respawn_in_branch,
    refuse_respawn_under_a_rename,
    settled_wait,
)
from effective.permission import (
    UNPINNED,
    Governance,
    RecordedGovernance,
    Refused,
    RootScope,
    Unpinned,
    conjoined,
    registered_over,
)
from effective.steering import SteeringCtx
from effective.story import in_branch, walked
from effective.telemetry import Sink, event
from effective.viewing import Viewed, ViewingCtx, ViewingLimit, is_viewing_body

FORK = AuthorityTag("fork", scope=Scope.QUALIFIED)
"""A fork child's event world — a base's answer must never resolve a child's park."""


def fork_event_name(child_run_id: str, name: Key) -> Key:
    """The fully-qualified event name an EMITTER uses to answer a fork child's await — the
    importable anchor of the fork's qualified-emitter contract (`api.qualified_event_name` is
    same idea for gather branches).

    A child re-runs the base workflow in its OWN event world: `RenamedAwaitCtx` rescopes every
    await to `fork:{child_run_id};{name}`, so the base's recorded answer can never resolve the
    child's park and two sibling forks can never share one answer. The rescoping is handler-side
    and invisible at the await's call site, which means anyone *delivering* an answer — a driver
    emitting the delta, an operator answering a promoted fork by hand, `run_fork_as_task`
    pre-delivering its own substitution — has to compose the same name. Composing it in ONE
    place is what keeps the emitter and the awaiter from drifting apart.

    Returns a ``Key``: spending a composed key to satisfy a ``str`` is the laundering
    `ops.event_name` names. Take ``.stored()`` at the wire boundary where the emitting API wants
    text.

    **``name`` is a ``Key``, and that is `Scope.QUALIFIED`'s obligation.** This namespace
    identifies no occurrence of its own: it relocates one, so the occurrence question recurses to
    the name it wraps, and that recursion is only checkable if the wrapped name came out of
    ``compose_key``. A ``str`` would let a hand-rolled identity be laundered into a child's event
    world. Its ``hyp:`` twin (``counterfactual.fork_scoped``) takes a ``Key`` too, and the two are
    one grammar apart."""
    return compose_key(t"{FORK}:{Run(child_run_id)};{name:domain=address}")


def respawn_name(run_id: str, generation: int) -> Key:
    """The step key for the generation cut a `respawn` performs."""
    return compose_key(t"respawn:{Run(run_id)},{Index(generation)}")


def idempotency_key_for(writer: Writer) -> Key:
    """A step's idempotency key: the task that runs it, and where it was placed. A retry
    re-executes the same placement, so a receiver that remembers the key does nothing new."""
    return compose_key(t"idempotency:{Run(writer.task)};{writer.placement:domain=any}")


def named_idempotency_key(fact: Key) -> Key:
    """A step's idempotency key by the business fact its effect is about: the same in every task
    that names the fact, and apart from every key `idempotency_key_for` mints."""
    return compose_key(t"idempotency;{fact:domain=address}")


def keyed(op: Step[Any], inner: DomainOp[Any], writer: Writer | None) -> DomainOp[Any]:
    """`inner`, with the idempotency key the step asks for in its args. `writer` is the task and
    placement running the step, `None` where no task runs it."""
    if (asked := keyed_call(op, inner)) is None:
        return inner
    call, kind = asked
    match kind, writer:
        case Named(fact=fact), _:
            key = named_idempotency_key(fact)
        case Minted(), Writer() as placed:
            key = idempotency_key_for(placed)
        case Minted(), None:
            raise Refused(
                op,
                "an idempotency key is minted from the task and the step's placement, and no "
                "task runs this step",
            )
        case unreachable:
            assert_never(unreachable)
    return replace(call, args={**call.args, "idempotency_key": key.stored()})


def spawn_done_name(writer: Writer) -> Key:
    """The event a spawned child answers its parent on: the spawn's own coordinates under a tag of
    their own, so an answer reaches only the task and placement that spawned it.

    The placement's occurrence is a coordinate here, where it is a ``#N`` suffix on the spawn: a
    child composes this name into its emit step's key, where a trailing ``#N`` would read as that
    step's own occurrence."""
    placement = writer.placement.unnumbered()
    occurrence = writer.placement.structure().occurrence
    return compose_key(
        t"spawn-done:{Run(writer.task)},{Index(occurrence or 1)};{placement:domain=any}"
    )


def respawned_name(run_id: str, generation: int) -> Key:
    """The ledger id for the row that RECORDS the cut — a sibling namespace, not a variant.

    Named minters for both, so the two spellings live one line apart where a reader meets them
    together, and so a test can ask for either instead of restating its bytes."""
    return compose_key(t"respawned:{Run(run_id)},{Index(generation)}")


def epoch_atom(when: datetime) -> Segment:
    """A wake TIME as an atom: ``epoch-{seconds}``, algorithm-prefixed like a digest.

    **The prefix is doing real work, not decorating.** An atom is an integer, a uuid, a
    ``sha256-`` digest, or a name matching ``^[A-Za-z][A-Za-z0-9_.@-]*$`` — and a stringified
    float matches none of them, because a name must OPEN WITH A LETTER and an integer admits no
    ``.``. Measured, not assumed: ``1767225600.0``, ``1786196706.123456`` and ``-14182940.0`` are
    all refused bare. `epoch-` makes each a NAME, and makes the encoding legible from the bytes
    the way `sha256-` does for a digest.

    **`repr`, so the value is the shortest string that round-trips** — Python's float repr is
    ULP-aware, so ``float(repr(x)) == x`` exactly and two wake times that differ at all give two
    different atoms. Injectivity is what the caller needs, and it holds at the precision a
    `datetime` actually carries: one microsecond apart stays distinct out to year 2262 (a float's
    ULP near 1.8e9 is ~2.4e-7 s, comfortably finer than 1e-6).

    `isoformat()` is **not in the language at all**: a timestamp reads
    ``2026-01-01T00:00:00+00:00``, whose ``:`` are separators, so it would compose a checkpoint
    name no producer could mint."""
    return Segment(f"epoch-{when.timestamp()!r}")


def wake_race_on_event(gather_index: int, branch_index: int, event: Key) -> Key:
    """The `repark` step name for a wake race whose lowest raced branch waits on an EVENT.

    The condition is a `Key`, so it extends the sequence as its own term rather than being
    flattened into a coordinate — an await name may itself be structured
    (`govern:g,r1;step;tool:x`), and a structured value spliced into a coordinate is the
    flattening this grammar exists to refuse.

    Carrying the condition is the point: `_join` re-arms only at top level, so a branch's NEXT
    await can race the same gather again, and a name that omitted the condition would find the
    first race's checkpoint stale."""
    return compose_key(
        t"gather:{Index(gather_index)};wake-race:{Index(branch_index)};{event:domain=any}"
    )


def wake_race_at_time(gather_index: int, branch_index: int, until: datetime) -> Key:
    """The `repark` step name for a wake race whose lowest raced branch waits on a SLEEP.

    A time is a VALUE, not a key, so it rides as a coordinate atom — which is what separates this
    variant from `wake_race_on_event`'s trailing term rather than a literal discriminator having
    to be invented for it."""
    return compose_key(
        t"gather:{Index(gather_index)};wake-race:{Index(branch_index)},{Subject(epoch_atom(until))}"
    )


_PREFIX_PROBE = Key.parse("probe")
"""Any well-formed key. `fork_event_prefix` composes a real qualified name around it and keeps the
frame term, so the probe's own bytes never reach a caller."""


def fork_event_prefix(child_run_id: str) -> str:
    """The frame FRAGMENT ``fork:{child_run_id};`` that `fork_event_name` prepends.

    Not an identity — it names no event. It is the left half of every name `fork_event_name`
    composes, which is what `RenamedAwaitCtx.event_rename` reports so a refusal can name the
    right half of a mismatch.

    Rendered from decided segments, which is the f-string's correct position (a processor's
    backend, once the structure is settled). Calling the identity composer with an EMPTY name,
    ``fork_event_name(child_run_id, '').stored()``, would use it as a string builder; its ``name``
    is a ``Key``, so that call is unwritable **in a `ty`-clean tree**. The guard is the type: at
    runtime `fork_event_name("r1", "")` still composes, because the terminal hole is exempt from
    ``Segment``'s non-empty rule.

    **Derived by CALLING `fork_event_name`**, so the prefix cannot drift from the composer's
    bytes: a hand-respelled `fork:c1:` beside a composer rendering `fork:c1;` would leave the
    rename correct and the refusal message wrong."""
    head, *_ = fork_event_name(child_run_id, _PREFIX_PROBE).terms()
    return f"{head.render()}{TERM_SEPARATOR}"


def _prior_accrual(params: Mapping[str, Any]) -> tuple[float, float, int]:
    """`(spent, granted, trips)` carried from earlier generations, or a zero start.

    The substrate's own carry (`ops.ACCRUAL_PARAM`), written by `_respawn` and read here. It is
    a plain triple rather than a model because it crosses as JSON and has exactly one reader."""
    carried = params.get(ACCRUAL_PARAM)
    if not carried:
        return (0.0, 0.0, 0)
    spent, granted, trips = carried
    return (float(spent), float(granted), int(trips))


class _ChainContinues(BaseException):
    """A `Respawn` unwinding to the task boundary — control flow, not failure.

    A `BaseException` for the same reason `_GatherPark` is one: it must cross the workflow
    generator without an author's `except Exception` swallowing it. There is no other way to
    COMPLETE a task from inside the drive loop (`_run` exits only by `StopIteration`, an
    exception, or the ctx's suspend), which is why `Respawn` had to be an op at all."""

    def __init__(self, result: Any) -> None:
        self.result = result


class _GatherPark(BaseException):
    """Control signal: a gather branch wants to park.

    Raised at the op arm (a branch's unsatisfied await peek / undue sleep) and at a
    NESTED gather's barrier (with the path-composed relative name); caught by the
    branch handler's ``run``, which returns a ``BranchParked`` sentinel — so no
    exception ever crosses the barrier and the round completes. A
    ``BaseException`` deliberately: a layer's or workflow's broad ``except
    Exception`` must never swallow a park mid-flight. ``event`` is the
    branch-RELATIVE name (the parent re-adds its ``gather:{g},{i};`` prefix when
    re-arming); ``until`` is a sleep's wake time and ``name`` its branch-relative identity,
    carried for the same reason and re-prefixed the same way — a park that travels as a value
    must carry everything the re-arm needs, and a sleep's name is minted in the branch's frame,
    not the parent's."""

    def __init__(
        self,
        *,
        event: Key | None = None,
        until: datetime | None = None,
        name: Key | None = None,
    ) -> None:
        self.event = event
        self.until = until
        self.name = name


@dataclass(frozen=True)
class BranchParked:
    """A parked branch's slot value at the round barrier (never leaves _run_gather)."""

    event: Key | None = None
    until: datetime | None = None
    name: Key | None = None


class GatherWakeRace(Exception):
    """Every parked branch's wake condition was already satisfied at the re-arm, so nothing is
    left to park on, and a parked branch cannot be re-run in-process: the occurrence counters
    would shift its committed checkpoint names.

    On a ctx with the optional ``repark`` capability (both production adapters) the race
    re-queues through the engine's park path and spends no attempt. This is the fallback for a
    peek-capable ctx without ``repark``, and for the stale-checkpoint edge where ``repark``
    returns without parking. The re-arm read events the round's peeks did not, which the record
    does not hold, so the engine's retry runs and replays every branch from the record. That
    retry spends an attempt, so a task with ``max_attempts=1`` that meets this fails although
    healthy."""


class _StoreCalls:
    """A ctx whose calls report an error they raise, other than a refusal or the handler's own
    signal: the store failing is an outcome no record holds, and a retry can find it working.

    A call reports no error a callable it was handed raised, such as a step's thunk: that error is
    the domain's, and it is the call's own, whichever branch raised the same instance elsewhere."""

    def __init__(self, ctx: Any, failed: Callable[[Exception], None]) -> None:
        self._ctx = ctx
        self._failed = failed

    def __getattr__(self, name: str) -> Any:
        try:
            attr = getattr(self._ctx, name)
        except AttributeError:
            raise  # an optional capability the ctx lacks
        except Exception as raised:  # a property that reads the store
            self._failed(raised)
            raise
        if not callable(attr):
            return attr

        def call(*args: Any, **kwargs: Any) -> Any:
            handed: list[BaseException] = []
            watched = [_watched(arg, handed) if callable(arg) else arg for arg in args]
            try:
                return attr(*watched, **kwargs)
            except Exception as raised:
                if not any(seen is raised for seen in handed):
                    self._failed(raised)
                raise

        return call


def _watched(thunk: Callable[..., Any], raised: list[BaseException]) -> Callable[..., Any]:
    """`thunk`, noting in `raised` what it raises."""

    def watched(*args: Any, **kwargs: Any) -> Any:
        try:
            return thunk(*args, **kwargs)
        except BaseException as error:
            raised.append(error)
            raise

    return watched


def _supports_peek(ctx: Any) -> bool:
    """Whether the ctx (unwrapping name-decorating wrappers) offers the optional
    ``peek_event`` capability — without it the await-in-gather wall stays up,
    legibly (``SdkCtx``, which offers none).

    Unwraps EVERY ctx wrapper (``_PrefixedCtx`` for a gather branch, and
    ``RenamedAwaitCtx`` + ``SeedingCtx`` for a fork child) before probing the real
    ctx — each defines or delegates ``peek_event``, so probing a wrapper directly
    would falsely report support over a base ctx that has none, and the legible
    ``NotImplementedError`` wall in ``_branch_await`` would be replaced by an
    ``AttributeError`` from inside a gather branch.

    ``SeedingCtx`` shows why: ``run_fork`` stacks it OUTERMOST
    (``SeedingCtx(RenamedAwaitCtx(ctx, cid), …)``), so a probe that stopped there would find
    ``RenamedAwaitCtx.peek_event`` through ``__getattr__`` (it is always defined on the class)
    and report support for a peek-less base ctx. **Extend this tuple whenever a ctx wrapper is
    added.** At five names the list is itself the hazard: the structural form is
    ``while (inner := getattr(ctx, "_ctx", None)) is not None``, which every wrapper here
    already satisfies."""
    while isinstance(ctx, _WRAPPERS):
        ctx = ctx._ctx
    return callable(getattr(ctx, "peek_event", None))


def _supports_await_until(ctx: Any) -> bool:
    """Whether `ctx` can wait on an event and a deadline together.

    The same unwrap `_supports_peek` makes, and for the reason its docstring gives: a wrapper
    always defines the method, so probing the outermost ctx reports support the base ctx lacks.
    Both engines' ctxs answer it; a caller that needs it asks here so a ctx that lacks it is
    refused legibly rather than met as an `AttributeError` from inside a branch.
    """
    while isinstance(ctx, _WRAPPERS):
        ctx = ctx._ctx
    return callable(getattr(ctx, "await_until", None))


def _unframed(placed: Key, ctx: Any) -> Key:
    """`placed`, a fully placed name, in `ctx`'s coordinates: the name `ctx` frames back into it.
    `Key.prefixed` is concatenation, so taking the frames' prefix off is its exact inverse."""
    prefix, spelled = getattr(ctx, "prefix", ""), placed.stored()
    assert spelled.startswith(prefix), (spelled, prefix)
    return Key.parse(spelled.removeprefix(prefix))


def _refuse_a_deadline_in_a_forked_tail(ctx: Any, name: Key, deadline: datetime) -> None:
    """A fork's rule for a deadline (`SeedingCtx.refuse_a_deadline_in_the_tail`), asked wherever
    in the wrapper stack the fork's ctx sits."""
    node = ctx
    while isinstance(node, _WRAPPERS):
        if isinstance(node, SeedingCtx):
            node.refuse_a_deadline_in_the_tail(name, deadline.timestamp())
        node = node._ctx


AWAIT_ARM = "event"
"""The arm `op_key(AwaitEvent)` opens with: a bounded wait's record is placed under it."""


def _is_a_wait_record(name: Key) -> bool:
    """Whether `name` is a bounded wait's record: a placed `event;` key, frames and all.

    A race branch's gate and refusal records (`gated;…`, `refusal;…`) wrap a placed name and can
    carry an `event` term too, but none reaches a fork's ctx: a race reads its choice before any
    branch runs (`_run_race`), and `SeedingCtx` refuses that read."""
    return any(term.tag == AWAIT_ARM for term in name.terms())


def _require_await_until(at: Any, name: Key, deadline: datetime) -> None:
    """Refuse a wait with a deadline on a ctx that waits on an event alone, by name, rather than
    meet an `AttributeError` several frames down; dropping the deadline would park for good."""
    if not _supports_await_until(at):
        raise NotImplementedError(
            f"this ctx ({type(at).__name__}) waits on an event alone, so it cannot "
            f"answer the deadline {deadline.isoformat()} that {name.display()!r} named. "
            "Await the event without a deadline, or run on an engine whose ctx offers "
            "`await_until` (the embedded SQLite engine and the Absurd SDK both do)."
        )


def _attempt_of(ctx: Any) -> Unrecorded[int | None]:
    """The attempt `ctx` runs as, or `None` when it cannot tell, which a viewer never can: it
    replays another attempt's tape."""
    node = ctx
    while node is not None:
        if isinstance(node, ViewingCtx):
            return Unrecorded(None)
        node = vars(node).get("_ctx") if hasattr(node, "__dict__") else None
    try:
        return Unrecorded(ctx.attempt.number)
    except AttributeError, LookupError, NotImplementedError:
        return Unrecorded(None)


def _diverged(slots: list[Any]) -> ExceptionGroup | None:
    """The group a race raises when a branch's gate decided differently than on an earlier
    attempt, which fails the task even in a loser."""
    errors = [
        slot.error
        for slot in slots
        if isinstance(slot, BranchRaised)
        and any(isinstance(leaf, RefusalDiverged) for leaf in leaves(slot.error))
    ]
    return ExceptionGroup("race gates diverged", errors) if errors else None


def _race_capable(ctx: Any) -> Any:
    """`ctx`, once the engine beneath its wrappers offers `peek_step` and `settle`, the race's
    checkpoint surface; a legible refusal otherwise. Each wrapper states its own answer to both
    (`_PrefixedCtx` frames them, a fork refuses them), so this probes only the engine."""
    base = ctx
    while isinstance(base, _WRAPPERS):
        base = base._ctx
    if not all(callable(getattr(base, name, None)) for name in ("peek_step", "settle")):
        raise NotImplementedError(
            f"a race needs a ctx that can peek and settle a checkpoint, and "
            f"{type(base).__name__} cannot: run it on SQLite, or on Absurd through `SdkCtx` or "
            "`ConcurrentAbsurdCtx`"
        )
    return ctx


def _mark(raised: BaseException, replays: bool) -> None:
    """Mark each leaf of `raised` that is not a refusal with whether a retry raises it again."""
    for leaf in leaves(raised):
        if not isinstance(leaf, REFUSALS):
            mark_rederived(leaf, replays)


def _mark_replayed_losers(children: list[DurableHandler], slots: list[Any]) -> None:
    """Set on each loser's slot whether its branch would raise its error again on a retry; a loser
    whose error replays ends `Raised`."""
    for i, (child, slot) in enumerate(zip(children, slots, strict=True)):
        if isinstance(slot, BranchRaised):
            slots[i] = replace(slot, replays=child._replays(slot.error))


class _Unreplayed:
    """What a handler and the branches under it did on this attempt that a retry might not do the
    same way.

    | count  | each one is                                                                |
    |--------|----------------------------------------------------------------------------|
    | `ran`  | a domain call that returned or raised, or a value recorded for the first   |
    |        | time; a call the domain refused, alone or in a group, is a refusal again   |
    | `read` | a value the substrate read that the record does not hold: an error a store |
    |        | call raised, a race's clock before its deadline, or a gather's re-arm that |
    |        | found events its peeks did not                                             |

    The workflow, its layers and its schemas are deterministic in what they are handed, so with
    both counts at zero the attempt is a function of the record. All it wrote there is decisions a
    retry reads back alike, a race's choice and endings and a refusal, so a retry runs it again to
    the same end. Branches run on their own threads, so each count is taken under its lock and
    climbs to every enclosing handler's.

    The attempt's root count also keeps which counts each store error reached, so nothing is
    written on an error a race may witness, and a new attempt starts with none."""

    def __init__(self, enclosing: _Unreplayed | None = None) -> None:
        self._lock = threading.Lock()
        self._enclosing = enclosing
        self.ran = 0
        self.read = 0
        self._reached: list[tuple[BaseException, set[_Unreplayed]]] = []

    @property
    def root(self) -> _Unreplayed:
        """The count of the attempt this one belongs to: the task's handler's."""
        here = self
        while here._enclosing is not None:
            here = here._enclosing
        return here

    @property
    def replays(self) -> bool:
        """Whether a retry runs this attempt again to the same end."""
        return self.ran == 0 and self.read == 0

    def counting(self, thunk: Callable[[], Any]) -> Callable[[], Any]:
        """`thunk`, counted when it ends other than refused: an engine runs it only on a miss."""

        def counted() -> Any:
            try:
                value = thunk()
            except BaseException as raised:
                if not all_refusals(raised):
                    self._add(ran=1)
                raise
            self._add(ran=1)
            return value

        return counted

    def unrecorded(self, raised: BaseException | None = None) -> None:
        """Count a value handed to the workflow that the record does not hold.

        Given the store error that is that value, count it here and in each enclosing count it
        has not reached: a branch's ctx stacks its handler's store wrapper over its parent's, and
        an error can cross both on its way out."""
        root, chain = self.root, []
        here: _Unreplayed | None = self
        while here is not None:
            chain.append(here)
            here = here._enclosing
        if raised is None:
            fresh = chain
        else:
            with root._lock:
                reached = next((counts for seen, counts in root._reached if seen is raised), None)
                if reached is None:
                    reached = set()
                    root._reached.append((raised, reached))
                fresh = [count for count in chain if count not in reached]
                reached.update(fresh)
        for count in fresh:
            with count._lock:
                count.read += 1

    def _add(self, *, ran: int = 0, read: int = 0) -> None:
        here: _Unreplayed | None = self
        while here is not None:
            with here._lock:
                here.ran += ran
                here.read += read
            here = here._enclosing


class _PrefixedCtx:
    """A ``TaskContext`` that namespaces a gather branch's durable keys under a prefix.

    Branch *i* of the *g*-th gather runs over ``_PrefixedCtx(ctx, "gather:{g},{i};")`` so its
    ``step``/``await_event`` names can never collide: not with a sibling branch, and (the
    ``{g}`` discriminator) not with a *different* gather elsewhere in the same workflow that
    happens to share branch count and inner step names. On replay each branch re-binds its
    own committed checkpoints by name, independent of order. The underlying ctx (and the
    determinism boundary) is unchanged; only the key is decorated.

    ``__getattr__`` delegates everything else (e.g. ``concurrent_safe``) to the wrapped ctx,
    so a *nested* gather still sees the backend's concurrency capability one level down.
    """

    def __init__(self, ctx: TaskContext, prefix: str) -> None:
        self._ctx = ctx
        self._prefix = prefix

    @property
    def prefix(self) -> str:
        """The frames this ctx applies, read-only — for diagnostics that must NAME the frame.

        A refusal whose message cannot say what the branch rescoped the name to leaves the
        author looking at the half of the mismatch they can already see. Read through
        `__getattr__` by anything wrapping this ctx (a test's `FaultCtx`, `SeedingCtx`).

        **Composes the whole chain, not this wrapper's own segment.** Nested frames nest the
        wrapper (`_run_scoped` pushes one per scope), so returning `self._prefix` alone reported
        `'b:0;'` for a ctx that actually applies `'a:0;b:0;'`, and the two interpreters'
        messages would differ, since the recorder's `_prefix` accumulates."""
        return f"{getattr(self._ctx, 'prefix', '')}{self._prefix}"

    def step(self, name: Key, thunk: Callable[[], Any], /) -> Any:
        # `prefixed`: the scope is applied to an IDENTITY through a named method, so the call
        # site is greppable.
        return self._ctx.step(name.prefixed(self._prefix), thunk)

    def await_event(self, name: Key, /) -> Any:
        # `prefixed`, the same call the `step` arm above makes: one frame prefix, one spelling,
        # on both sides.
        return self._ctx.await_event(name.prefixed(self._prefix))

    def await_until(self, name: Key, deadline: float, decided: Key, /) -> Any:
        # The ADDRESS takes the frame, as `await_event` does. `decided` does not: it arrives
        # from `current_placement`, which is the fully placed name, frames already applied.
        inner: Any = self._ctx  # an optional capability, forwarded as `peek_event` is
        return inner.await_until(name.prefixed(self._prefix), deadline, decided)

    def peek_event(self, name: Key, /) -> tuple[bool, Any]:
        # peek is an OPTIONAL ctx capability (see TaskContext's docstring — not a
        # protocol member); the handler probes support via _supports_peek before
        # calling, so the dynamic access here never raises in practice.
        inner: Any = self._ctx
        return inner.peek_event(name.prefixed(self._prefix))

    def sleep_until(self, when: datetime, /, *, name: Key) -> None:
        # The same composition its `step`/`await_event`/`peek_event` arms make: applying a frame
        # to a finished identity goes through the named exit, never an f-string. A sleep whose
        # name skipped this would record under the frame
        # on the recorder and outside it here, so the two interpreters would disagree.
        return self._ctx.sleep_until(when, name=name.prefixed(self._prefix))

    def clock(self) -> float:
        return self._ctx.clock()

    def peek_step(self, name: Key, /) -> tuple[bool, Any]:
        inner: Any = self._ctx
        return inner.peek_step(name.prefixed(self._prefix))

    def settle(self, name: Key, value: Any, /) -> Any:
        inner: Any = self._ctx
        return inner.settle(name.prefixed(self._prefix), value)

    def recorded_format(self) -> RecordedFormat:
        return self._ctx.recorded_format()

    def recorded_params(self) -> Mapping[str, Any]:
        return self._ctx.recorded_params()

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._ctx, attr)


class RenamedAwaitCtx:
    """A ``TaskContext`` that gives a fork child its own EVENT WORLD.

    A fork child re-runs the base workflow under a FRESH run id, and a fresh run id rescopes only
    the names the *substrate* mints (a gate's ``pass_n``, a grant's ``trip_n``). A name the
    *workflow* authors embeds no run id: a ticket workflow awaits ``review:{ticket_id}``. On
    Absurd events are queue-global and first-emit-wins, so without rescoping the child's await
    would absorb the BASE's answer (the substitution at ``at`` lost), the tail await would not
    re-park, and two sweep forks would collide on one answer. SQLite events are keyed by name
    too, so the same holds there. This wrapper rescopes every workflow-authored event name to
    ``fork:{child_run_id};{name}`` on ``await_event``/``peek_event``, so the child parks and
    resolves in its own namespace.

    Only EVENT names are rescoped. ``step`` (durable checkpoints, already child-task-scoped) and
    ``sleep_until`` pass through unchanged: renaming a step key would break the prefix seeding
    that makes the fork's tail durable. ``peek_event`` is re-implemented explicitly rather than
    left to ``__getattr__``, so ``_supports_peek`` (which unwraps this wrapper) probes the real
    ctx and the rename applies on the gather-branch read path too. Everything else
    (``concurrent_safe``, ``repark``, ``task_id``) delegates untouched.
    """

    def __init__(self, ctx: TaskContext, child_run_id: str) -> None:
        self._ctx = ctx
        # A `Segment` (delimiter-free by type) so `fork:{cid};{name}` is injective and
        # two sibling forks cannot park on one queue-global event, while `name` rides the terminal
        # position verbatim and the wire name stays readable: `fork:r-fork;review:m1`.
        self._child_run_id = Segment(child_run_id)

    @property
    def event_rename(self) -> str:
        """The rescoping this ctx applies to EVENT names, read-only — the sibling of
        `_PrefixedCtx.prefix`, and named apart from it because the axes differ: a prefix frames
        steps *and* events, this frames events only.

        It exists so a guard can SEE this frame. The absolute-await refusal probes `prefix`, which
        `__getattr__` reports as `''` here, so without this property a fork child spawning and
        joining a counterfactual of its own would pass every check and park forever.
        The property is what `ops.refuse_absolute_await_under_a_rename` reads, and it composes
        through the wrappers above it (`SeedingCtx`, `_PrefixedCtx`) by ordinary delegation.

        **Composes the whole chain, not this wrapper's own segment** — the same property
        `_PrefixedCtx.prefix` has, for the same reason. A fork inside a fork stacks two renames,
        so reporting only the innermost would name the wrong half of a mismatch. The nested stack
        is reachable by following the refusal's own advice."""
        # A frame FRAGMENT (`fork:c1;fork:c2;`), not an identity, so the f-string is the render
        # backend — and the fragment now comes from `fork_event_prefix` rather than from calling
        # the identity composer with an empty name.
        outer = getattr(self._ctx, "event_rename", "")
        return f"{outer}{fork_event_prefix(self._child_run_id)}"

    def step(self, name: Key, thunk: Callable[[], Any], /) -> Any:
        return self._ctx.step(name, thunk)  # steps are child-task-scoped — do NOT rename

    def _scoped(self, name: Key) -> Key:
        return fork_event_name(self._child_run_id, name)

    def await_event(self, name: Key, /) -> Any:
        return self._ctx.await_event(self._scoped(name))

    def await_until(self, name: Key, deadline: float, decided: Key, /) -> Any:
        # `_scoped`, as `await_event` above: a child re-running the base workflow parks in its
        # own event world, or it absorbs the base's answer.
        inner: Any = self._ctx
        return inner.await_until(self._scoped(name), deadline, decided)

    def peek_event(self, name: Key, /) -> tuple[bool, Any]:
        inner: Any = self._ctx
        return inner.peek_event(self._scoped(name))

    def sleep_until(self, when: datetime, /, *, name: Key) -> None:
        return self._ctx.sleep_until(when, name=name)

    def clock(self) -> float:
        return self._ctx.clock()

    def peek_step(self, name: Key, /) -> tuple[bool, Any]:
        inner: Any = self._ctx
        return inner.peek_step(name)  # checkpoints are child-task-scoped, like `step`

    def settle(self, name: Key, value: Any, /) -> Any:
        inner: Any = self._ctx
        return inner.settle(name, value)

    def recorded_format(self) -> RecordedFormat:
        return self._ctx.recorded_format()

    def recorded_params(self) -> Mapping[str, Any]:
        return self._ctx.recorded_params()

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._ctx, attr)


class SeedBoundaryError(RuntimeError):
    """The fork's seed boundary is wrong.

    Raised when a seed key matches a TAIL op (a ``step`` in the ``Live`` phase, after the fork
    point), so the driver's ``fork_seed`` ``through`` reached past the fork point and a divergent
    row would be silently dropped; or when ``unconsumed()`` is non-empty at the boundary (a
    stale/bogus seed key, or a ``name#k`` occurrence the child never re-yielded). Both silently
    corrupt the counterfactual, so the fork refuses loudly."""


@dataclass(frozen=True)
class Seeding:
    """Fork phase: replaying the recorded prefix, where a step consults the seed."""


@dataclass(frozen=True)
class Live:
    """Fork phase: past the fork point — the tail runs live; a seed match here is a boundary
    error."""


type Phase = Seeding | Live


_BASE_MARKS = frozenset(
    {FEATURES_PARAM, GOVERNANCE_PARAM, ROOT_PARAM, CONFIG_PARAM, ACCRUAL_PARAM}
)
"""The spawn params a fork takes from its base rather than from its own task: it replays its
base's run, so it runs under the base's features, pin, root, and config, and starts from what the
base's chain had spent."""


def over_base(own: Mapping[str, Any], base: Mapping[str, Any]) -> dict[str, Any]:
    """A fork task's `own` params with its base's `_BASE_MARKS` in place of its own: the params
    the fork runs under."""
    kept = {k: v for k, v in own.items() if k not in _BASE_MARKS}
    return {**kept, **{k: v for k, v in base.items() if k in _BASE_MARKS}}


class SeedingCtx:
    """A ``TaskContext`` that seeds a fork child's PREFIX from the base's recorded RAW state.

    A durable fork re-runs the base workflow. For the prefix region (ops before the fork point) the
    child must NOT call the domain: it replays the base's already-recorded results. It seeds the
    **raw** checkpoint value, because the v1 metered arm folds usage from the raw
    ``{result, usage}`` envelope *after* ``ctx.step`` returns, so a decoded seed would replay green
    while the meter under-derives.

    Two decisions, expressed as data rather than booleans (cf. ``Inspection``/``TripOutcome``): a
    **phase** (``Seeding | Live``) and a per-step ``match``.

    - ``await_event(name)`` is the ONE named boundary. When ``name == fork_point`` the phase
      crosses ``Seeding → Live`` (the tail begins). Every OTHER await (a ``budget-grant:`` park, a
      permission gate, a tail await) is ``≠ fork_point``, so a mid-prefix budget park cannot seal
      the prefix: the boundary is the named fork point, never "the first await" inferred by
      prefix.
    - ``step(name, thunk)`` is a ``match`` over ``(phase, key ∈ seed)``, one arm per corner of the
      square, which makes the boundary bidirectional.

    | phase     | seeded | the step                                                        |
    |-----------|--------|-----------------------------------------------------------------|
    | `Seeding` | yes    | replays the base's value THROUGH the inner ctx; no domain call  |
    | `Live`    | yes    | raises: the seed reached PAST the fork point                    |
    | `Seeding` | no     | raises: a prefix op the seed does not cover would run live      |
    | `Live`    | no     | runs live: the tail                                             |

    Replaying THROUGH the inner ctx means the child's own checkpoint holds the value, so a crash
    mid-tail replays from the CHILD and never re-reads the base.

    OCCURRENCE-AWARE: the handler names each occurrence of a repeated op ``name#k``, and
    ``read_sqlite_task`` returns seed keys carrying the same suffixes, so a workflow that repeats
    a step name (any agent loop) seeds each occurrence with ITS OWN base value.
    ``unconsumed()`` is the complementary check the driver asserts. Only ``step`` is seeded;
    ``sleep_until`` (and ``peek_event`` etc. via ``__getattr__``) delegate UNCHANGED.

    **The prefix-await transplant is UNBUILT, and REFUSED.** A workflow whose prefix contains an
    ``await_event`` before the fork point is not forkable: the base's recorded answer is not
    re-emitted under the child's renamed name, so a pass-through would park the child forever,
    with no exception and no attempt burned. ``await_event`` raises ``ForkedPrefixAwait`` there
    instead. ``transplanted`` names the awaits a caller has delivered into the child's namespace:
    the opt-out, and the seam the transplant will land behind. The case covers more than
    workflow-authored awaits: a handler-internal ``budget-grant:`` park is re-yielded BY THE
    REPLAY itself (the seeded prefix re-folds usage, so the meter re-crosses the same ceiling).
    """

    def __init__(
        self,
        ctx: TaskContext,
        seed: Mapping[Key, Any],
        *,
        fork_point: Key,
        base_params: Mapping[str, Any] = MappingProxyType({}),
        transplanted: frozenset[Key] = frozenset(),
    ) -> None:
        self._ctx = ctx
        self._seed = seed
        self._fork_point = fork_point
        # The base's: a fork replays the base's record, so it runs under what the base did.
        self._base_params = base_params
        self._transplanted = transplanted
        self.consumed: set[Key] = set()
        self._phase: Phase = Seeding()

    def step(self, name: Key, thunk: Callable[[], Any], /) -> Any:
        match self._phase, name in self._seed:
            case Live(), True:  # a tail op is seeded — the seed reached past the fork point
                self._refuse_a_seeded_tail(name)
            case Seeding(), True:  # replay the base; the domain thunk is dead
                self.consumed.add(name)
                value = owned(self._seed[name])  # the base's RAW checkpoint state, undecoded
                return self._ctx.step(name, lambda: value)
            case Seeding(), False:
                # A step in the PREFIX that the seed does not cover. By the phase's own definition
                # every op before the fork point is a recorded op, so this cannot legitimately
                # happen. Run LIVE, it would call the domain inside the free prefix (so the fork's
                # marginal bills prefix work) and re-append the base's rows to the hypothetical
                # lineage: a copy of history. The other three boundary checks cannot see it,
                # because `unconsumed()`-empty is NECESSARY, NOT SUFFICIENT: it cannot see an
                # INSERTION.
                raise SeedBoundaryError(
                    f"step {name!r} ran LIVE during the Seeding phase, before the fork point "
                    f"{self._fork_point!r}, where every op must come from the seed. One of three "
                    f"things is wrong: `fork_seed`'s `through` stopped SHORT of the fork point "
                    f"(so "
                    f"the gap between them is unseeded); the child diverged from the base prefix "
                    f"(a workflow edited between the two runs); or {self._fork_point!r} never "
                    f"fires, so the phase never crossed and TAIL ops are being judged as prefix. "
                    f"Seeded so far: {sorted(k.display() for k in self.consumed)}."
                )
            case _:  # Live and unseeded — the tail, running live as it should
                return self._ctx.step(name, thunk)

    def _refuse_a_seeded_tail(self, name: Key) -> Never:
        """A tail op or wait the seed holds: the seed reached past the fork point."""
        raise SeedBoundaryError(
            f"seed key {name!r} matched a TAIL op (past the fork point "
            f"{self._fork_point!r}) — `fork_seed`'s `through` reached into the tail."
        )

    def unconsumed(self) -> frozenset[Key]:
        """Seed keys the child never reached — a leftover means the child diverged from the base
        prefix (a stale/bogus key, or a `name#k` occurrence the child never re-yielded). `run_fork`
        asserts this is empty."""
        return frozenset(self._seed) - self.consumed

    @property
    def phase(self) -> Phase:
        """The seeding phase as a marker (`Seeding` before the fork point, `Live` after) — for the
        caller to `match`. A completed decision fork MUST be `Live`; a completed fork still
        `Seeding` means `fork_point` never fired (a wrong `fork_point`), so the `Live` guard was
        inert. `run_fork` matches this on completion, validating the last input."""
        return self._phase

    @property
    def transplanted(self) -> frozenset[Key]:
        """The awaits whose answers the caller HAS delivered under the CHILD's names, read-only.

        Exposed for the same reason `phase` is: the absolute-await guard in `DurableHandler`
        consults it, so every refusal in the fork family honors the opt-out."""
        return self._transplanted

    def await_event(self, name: Key, /) -> Any:
        """The ONE named boundary, and before it the one place a fork can deadlock silently.

        `name == fork_point` crosses `Seeding → Live`: the tail begins, and the park that follows
        is the designed one (the driver emits the delta there). Any OTHER await *in the `Seeding`
        phase* is refused (`ForkedPrefixAwait`). The named fork point settles the SEAL, and the
        refusal settles LIVENESS: a pass-through would park the child in its own event namespace,
        where the base's answer does not exist and no driver emits, so the task would wait forever
        without raising. The motivating case is a mid-prefix `budget-grant:` park, which the
        replay re-yields by itself; `transplanted` is how a caller who HAS delivered the answer
        says so.

        **Name-keyed with no occurrence coordinate, unlike `step` above, because that is what the
        ENGINE does.** A step carries an occurrence because a repeated step name gets a `name#k`
        checkpoint per occurrence. An event name is a FACT: on the SQLite engine, a workflow
        awaiting one name twice with a single `emit_event` completes, both awaits returning the
        same payload. So two awaits of one name are one question answered once, and there is no
        k-th occurrence to key on.

        The reachable edge this costs: a `fork_point` naming a
        repeated await crosses on the FIRST occurrence, so ops between the two are judged tail.
        A fork at "the second `review:m1`" is inexpressible. Pinned in
        `tests/test_fork_seeding.py`.

        A `Live` await is untouched: the tail may legitimately park and be answered."""
        # `Key` is a frozen dataclass, so `==` and `in` are structural over the composed text —
        # the same comparison this made as a `str`, now over the typed identity.
        if name == self._fork_point:
            self._phase = Live()  # crossed THE fork point — the tail begins
        else:
            # Over the PHASE rather than a condition: an `elif isinstance(self._phase, Seeding)`
            # would leave every other phase to an implicit else, so a third arm of `Phase` would
            # silently be treated as `Live` and skip the refusal. Naming `Live` makes that a `ty`
            # error.
            match self._phase:
                case Seeding() if name not in self._transplanted:
                    # The name the child would actually park on — `RenamedAwaitCtx`'s rescoped
                    # form when one is beneath us — so the message carries the string an operator
                    # would grep for.
                    scoped = (
                        self._ctx._scoped(name) if isinstance(self._ctx, RenamedAwaitCtx) else name
                    )
                    raise ForkedPrefixAwait(name, fork_point=self._fork_point, scoped_name=scoped)
                case Seeding() | Live():
                    pass
                case unreachable:
                    assert_never(unreachable)  # pragma: no cover - `ty` proves this arm dead
        return self._ctx.await_event(name)

    def await_until(self, name: Key, deadline: float, decided: Key, /) -> WaitOutcome[Any]:
        """`sleep_until`'s rule for the other clock: a deadline in the forked TAIL is refused,
        except `ON_RECORD`'s, which asks only what is on record. In the PREFIX the base's record
        of the wait answers, as a seeded step does.

        A bounded wait IS a clock wearing an event's name, so the phase split below is the same
        one, for the same reason. Without this arm the refusal would reach the two in-process
        drivers (`sandbox.inspect_only`) and miss the durable one."""
        self.refuse_a_deadline_in_the_tail(name, deadline)
        if (seeded := self._seeded_wait(decided)) is not None:
            return settled_wait(seeded)
        inner: Any = self._ctx
        return inner.await_until(name, deadline, decided)

    def refuse_a_deadline_in_the_tail(self, name: Key, deadline: float) -> None:
        """Refuse a wait with a deadline once the fork has crossed into its tail, except
        `ON_RECORD`'s: the rule `await_until` keeps here, and a gather branch's wait asks before
        it reads its record."""
        match self._phase:
            case Live() if deadline > ON_RECORD.timestamp():
                raise ForkedDeadline(name, datetime.fromtimestamp(deadline, tz=UTC))
            case Live() | Seeding():
                # `ON_RECORD` asks only what is on record now, so the answer does not depend on
                # when the fork runs; a prefix wait happened in reality.
                return None
            case unreachable:
                assert_never(unreachable)  # pragma: no cover - `ty` proves this arm dead

    def sleep_until(self, when: datetime, /, *, name: Key) -> None:
        """On the DURABLE path, a sleep in the forked TAIL is refused rather than slept.

        The phase is what distinguishes the two cases, which is why the refusal lives here and
        not in `DurableHandler` (which cannot tell a fork from a base run):

        - ``Live``: the counterfactual's own tail. Sleeping would park a *hypothetical* branch
          against the *real* wall clock: the true run is sedated for a day so the dream can reach
          its own morning, and an N-fork sweep suspends N real days. Refuse (`ForkedSleep`).
        - ``Seeding``: the replayed prefix. That sleep happened in reality, so its wake time is
          always already past and the delegate is a no-op. Pass through, exactly as `fork_at`
          replays a recorded prefix sleep structurally.
        """
        match self._phase:
            case Live():
                raise ForkedSleep(when)
            case Seeding():
                return self._ctx.sleep_until(when, name=name)
            case unreachable:
                assert_never(unreachable)  # pragma: no cover - `ty` proves this arm dead

    def peek_step(self, name: Key, /) -> tuple[bool, Any]:
        """A wait's record, read: the base's in the prefix, the child's own in the tail. Any other
        settled checkpoint, a race's choice, is refused: the fork can neither seed nor steer it."""
        if not _is_a_wait_record(name):
            refuse_a_settled_checkpoint_under("SeedingCtx")
        if (seeded := self._seeded_wait(name)) is not None:
            return True, seeded
        inner: Any = self._ctx
        return inner.peek_step(name)

    def settle(self, name: Key, value: Any, /) -> Any:
        """A wait's record, written to the child's own; any other settled checkpoint is refused."""
        if not _is_a_wait_record(name):
            refuse_a_settled_checkpoint_under("SeedingCtx")
        inner: Any = self._ctx
        return inner.settle(name, value)

    def _seeded_wait(self, name: Key) -> Any:
        """The base's record of the wait settled at `name`, written into the child's and counted
        consumed, in the prefix; `None` where the seed holds none or the fork is in its tail."""
        match self._phase, name in self._seed:
            case Live(), True:
                self._refuse_a_seeded_tail(name)
            case Seeding(), True:
                self.consumed.add(name)
                inner: Any = self._ctx
                return inner.settle(name, owned(self._seed[name]))
            case _:
                return None

    def recorded_format(self) -> RecordedFormat:
        return self._ctx.recorded_format()

    def recorded_params(self) -> Mapping[str, Any]:
        """The fork task's own params, its depth among them, with its base's features, pin and
        carried spend in place of its own: the fork replays its base's record."""
        return over_base(self._ctx.recorded_params(), self._base_params)

    def clock(self) -> float:
        return self._ctx.clock()

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._ctx, attr)


_WRAPPERS = (_StoreCalls, _PrefixedCtx, RenamedAwaitCtx, SeedingCtx, SteeringCtx, ViewingCtx)
"""Every ctx wrapper the handler stacks over an engine's ctx, each holding the next as `_ctx`."""


class DomainInterpreter(Protocol):
    """Executes a DomainOp for real, returning a typed result (e.g. a pydantic model)."""

    def run(self, op: DomainOp[Any]) -> Any: ...


class LedgerWriter(Protocol):
    """Appends one event to the durable, append-only decision ledger.

    `writer` says WHO is appending — the task and the placed op (`effective.ops.Writer`). It is
    optional because two legitimate callers have no answer: a direct append that bypasses
    `ctx.step` (a fork's genesis and seal) is not placed at all, and a writer exercised outside a
    drive loop has no walk above it. A store treats `None` as *unknown* and allows, which is what
    keeps the crash-window re-append and the cross-generation idempotency feature working.

    A store that ignores it stays correct and stays BLIND: the placed-writer collision is only
    detectable by reading back who already holds the row. `ForkLedger` passes it straight through
    because it rescopes the id BEFORE the store, so one check at the store covers the canonical
    and hypothetical lineages alike.

    It answers the payload on record under the row's id: the row, or the row another task
    appended first. A store that does not read the record back answers `None`.

    `fence` is the claim the append runs under, read from the ctx's optional `ledger_fence`. A
    store given one appends only while that claim still holds, the condition the engine writes a
    checkpoint under, and raises the engine's lost-claim error otherwise: the handler appends a
    row before it writes the op's checkpoint, so a worker whose lease expired in between would
    otherwise land a row its successor never decided on. `None` appends unfenced, as a ctx outside
    a claim writes its checkpoints.

    `read` answers the payload on record under an id, or `None` when no row holds it."""

    def append(
        self, row: LedgerRow, *, writer: Writer | None = None, fence: LedgerFence | None = None
    ) -> Mapping[str, Any] | None: ...

    def read(self, event_id: Key) -> Mapping[str, Any] | None: ...


def _schema_of(op: DomainOp[Any]) -> type:
    match op:
        case AsksModel():
            return op.response_schema
        case CallTool(result_schema=schema):
            return schema
        case unreachable:
            assert_never(unreachable)  # pragma: no cover - `ty` proves this arm dead


@cache
def _adapter(schema: type) -> TypeAdapter:
    return TypeAdapter(schema)


def _dump(value: Any) -> Any:
    """Schema-agnostic: produce JSON-able data for the checkpoint store, each number and each
    object's members as the store reads them back, so the run that records a value and the run
    that replays it see one value. Only a `Cancelled` is stored in the shape reserved for a
    cancel."""
    if isinstance(value, Cancelled):
        return dump_cancelled(value)
    dumped = to_jsonable_python(value)
    if load_cancelled(dumped) is not None:
        raise ReservedShape(type(value).__name__)
    return as_stored(dumped)


def _load(schema: type, raw: Any) -> Any:
    """Schema-typed: validate a recorded value back into the op's type. A value the schema
    rejects is `RecordedValueRejected`, since every later load reads the same record."""
    if schema is object or raw is None:
        return raw
    try:
        return _adapter(schema).validate_python(raw, context={RECORDED: True})
    except ValidationError as rejected:
        raise RecordedValueRejected(f"a recorded value does not fit its schema: {rejected}") from (
            rejected
        )


def _load_answer(name: Key, schema: type, raw: Any) -> Any:
    """An event's payload as its await receives it, checked against `schema`: a decision delivers
    its answer, or the whole decision to a schema that asks for one, and an authority park answered
    by anything else ends the run."""
    return load_answer(name, schema, raw, _load)


def _load_step(schema: type, raw: Any) -> Any:
    """A step's recorded result: its schema's value, or the `Cancelled` an interpreter answered
    for a step it stopped. Only a step's result may be a cancel; an event payload, a grant and a
    spawn result are outside data and load against their schema alone."""
    if (cancelled := load_cancelled(raw)) is not None:
        return cancelled
    return _load(schema, raw)


def _encode_usage_envelope(
    result: Any, usage: Usage, by: Identity | None = None
) -> dict[str, Any]:
    """The v1 AskLLM checkpoint value: `{result, usage}` on the SAME row, and `by`, who answered,
    where the caller names it (`cost.Answerer`). A call whose caller names no one keeps the
    two-field value.

    A separate `usage:{op_key}` row is broken by a crash between the two commits: the
    result replays without its thunk, and the usage lived only in the now-gone provider
    response. So usage rides the same commit as the result."""
    value = {"result": _dump(result), "usage": _dump(usage)}
    return value if by is None else value | {"by": _dump(by)}


def _decode_usage_envelope(raw: Any) -> tuple[Any, Usage]:
    """Split a model call's checkpoint back into `(dumped_result, usage)`. The op class (not a
    content sniff) selects this path, so a workflow result that happens to be a
    `{result, usage}`-shaped dict is unambiguous: it rides nested under `result`. A checkpoint
    of any other shape was recorded under another format, and is `RecordedValueRejected`."""
    match raw:
        case {"result": result, "usage": usage}:
            return result, _load(Usage, usage)
        case _:
            raise RecordedValueRejected(
                f"a model call's step records {{result, usage}}; "
                f"this one is a bare {type(raw).__name__}"
            )


def metered_call(inner: DomainOp[Any], domain: object) -> bool:
    """Whether an op is metered: a model call (`AskLLM` or `Judge`) whose domain reports usage
    (`cost.MeteredDomain`). The placement predicate for the measured trip, which
    `DurableHandler._step` and the in-process `measured_drive` both ask; the envelope's
    placement is `enveloped`."""
    match inner:
        case AsksModel():
            return meters(domain)
        case CallTool():
            return False
        case unreachable:
            assert_never(unreachable)  # pragma: no cover - `ty` proves this arm dead


def enveloped(inner: DomainOp[Any]) -> bool:
    """Whether a step's checkpoint is `{result, usage}`: a model call. The domain that recorded
    it does not decide, so a replay over any domain reads the record as it was written."""
    match inner:
        case AsksModel():
            return True
        case CallTool():
            return False
        case unreachable:
            assert_never(unreachable)  # pragma: no cover - `ty` proves this arm dead


GOVERNED = compose_key(t"governed")
"""The checkpoint a run writes when it is admitted: its `RecordedGovernance`, or `None` for a run
no gate governs."""


_RECORDED = TypeAdapter(RecordedGovernance | None)
"""A run's record of its governance: `None` for a run admitted ungoverned."""


class Unrooted(CompositionRefused):
    """A run marked for a root scope whose params hold none: a store stamps every task it inserts
    (`cost.admitted`), so these params were written by something else."""

    def __str__(self) -> str:
        return "this run records a root scope, and its params hold no stamp from its store"


def _root_of(spawned: Mapping[str, Any], features: Config) -> Governance | None:
    """The root a run's store stamped at its insert. A run spawned before the root replays
    without one."""
    if not has(features, Feature.ROOT_SCOPE):
        return None
    if ROOT_PARAM not in spawned:
        raise Unrooted()
    match spawned[ROOT_PARAM]:
        case None:
            return None
        case stamped:
            return RootScope.model_validate(stamped).governance


def refuse_an_unrooted_task(spawned: Mapping[str, Any]) -> None:
    """Refuse a task whose params mark a root scope and hold no stamp from its store, as
    `Unrooted`."""
    _root_of(spawned, Feature.from_params(spawned))


def _pinned(governance: Governance | None) -> dict[str, Any] | None:
    """`governance` as a spawn pins it."""
    return None if governance is None else governance.model_dump(mode="json")


def _governance_of(
    spawned: Mapping[str, Any], built: Governance | Unpinned | None
) -> Governance | None:
    """The gate a new run is admitted under: the one its spawn pinned in the params the store
    holds, `None` included; for a run spawned unpinned, the one its body built, `built`, else the
    one its worker's registration declares, resolved only then.

    | the run                    | governed by                                                |
    |----------------------------|------------------------------------------------------------|
    | one that recorded its gate | its record (`governed`); a fork reads its base's           |
    | a new run                  | its spawn's pin (`permission.pinned_at_spawn`), else this  |
    | a gather or race branch    | its parent's record (`DurableHandler._child`)              |
    | a respawn's successor      | its predecessor's record, pinned as a spawn pins it        |
    """
    if GOVERNANCE_PARAM not in spawned:
        return registered_over(spawned) if built is UNPINNED else built
    match spawned[GOVERNANCE_PARAM]:
        case None:
            return None
        case pinned:
            return Governance.model_validate(pinned)


class Ungoverned(CompositionRefused):
    """A task whose kind requires policies its gate does not hold: each policy's name, beside
    the kind of ledger row it must gate."""

    def __init__(self, missing: Mapping[str, str]) -> None:
        super().__init__(sorted(missing.items()))
        self.missing = dict(missing)

    def __str__(self) -> str:
        wanted = sorted(f"{policy} over {row}" for policy, row in self.missing.items())
        return f"this task requires the policies {wanted}, which its gate lacks"


def _refuse_ungoverned(requires: Mapping[str, str], *governances: Governance | None) -> None:
    """Refuse a task whose gate holds no policy of a name it requires over the row kind it names:
    a policy of that name over another kind of row gates nothing the task requires."""
    held = frozenset().union(*(g.gates() for g in governances if g is not None))
    if missing := {policy: row for policy, row in requires.items() if (policy, row) not in held}:
        raise Ungoverned(missing)


def meters(domain: object) -> bool:
    """Whether a handler accrues spend: a domain that reports usage. A handler that does not keeps
    a `Usage` that stays zero."""
    return isinstance(domain, MeteredDomain)


class DurableHandler:
    def __init__(
        self,
        ctx: TaskContext,
        domain: DomainInterpreter,
        ledger: LedgerWriter | None = None,
        op_layers: Sequence[OpLayer[Any]] = (),
        in_gather: bool = False,
        budget: MeasuredBudget | None = None,
        stop: Stop = NO_RACE,
        sink: Sink | None = None,
        share: Share = WHOLE,
        governance: Governance | Unpinned | None = UNPINNED,
        gate_run: str | None = None,
        requires: Mapping[str, str] = MappingProxyType({}),
    ) -> None:
        # What the engine raises to end the walk at an op, which no layer sees.
        self._signals = (EngineSignal, *sdk_signals())
        # And the edge of the record, which ends a viewer's walk past every layer too.
        self._escapes = (*self._signals, ViewingLimit)
        # Errors a store call raised, which the record does not hold. Set first: reading the
        # run's format is a store call.
        self._unreplayed = _Unreplayed()
        self.ctx: Any = _StoreCalls(_adapt_ctx(ctx), self._store_failed)
        viewed = is_viewing_body()  # a viewer's handler writes no ledger row and no span
        # Where the handler's own spans go: what the run settled that its result does not carry.
        self._sink = None if viewed else sink
        # The ctx this handler was CONSTRUCTED at — `self.ctx` before any `scoped(...)` pushed a
        # frame onto it. `_run_scoped` swaps `self.ctx` and restores it; this never moves.
        #
        # It exists for exactly one caller: the measured trip's park (`_enforce_measured`), whose
        # grant name is `budget-grant:{run_id},{trip}` — a question about the RUN, not about a
        # place in it. Awaiting that through a scoped ctx qualified it to
        # `rec:0;budget-grant:r1,0`, which no emitter composes, so a run that tripped inside a
        # scope could not be granted more budget by anything that exists. So
        # the grant name is scope-free.
        #
        # **The discriminator, because this is NOT "authority names skip scopes":** an
        # `govern:{…};{op_key}` park names an OP OCCURRENCE, and the
        # frame is what keeps one emission from approving a sibling branch (pinned by the
        # conformance suite's `gather:0,0;govern:…`). Those stay frame-qualified. A name carrying
        # no op key addresses the run and takes no frames. Ask which one a new authority park is
        # before choosing a ctx for it.
        #
        # A fork child's rename and a gather coordinate are INSIDE the constructed ctx, so they
        # survive here — which is required: `RenamedAwaitCtx` gives a child its own event world,
        # and bypassing that would let a base's grant resolve a child's park.
        self._root_ctx = self.ctx
        self._domain = domain
        self.ledger = None if viewed else ledger
        # The layers a workflow's ops pass, as given; the run's gate is not among them
        # (`_dispatch`).
        self.op_layers: tuple[OpLayer[Any], ...] = tuple(op_layers)
        check_seam("op", self.op_layers)  # a domain layer here would see the live pass only
        # A run whose record this release cannot read is refused here, before any effect.
        try:
            read_format = self.ctx.recorded_format
        except AttributeError as missing:
            raise UnreadFormat(
                "this handler's context does not answer its run's recorded format"
            ) from missing
        read_format()
        spawned = self.ctx.recorded_params()
        # A run spawned before a feature replays without it, as it was written.
        self._features = Feature.from_params(spawned)
        # The gate its spawner pinned in the stored params, else the one it was built with; the
        # gate runs after every layer given (`op_layers`), and every child this task spawns is
        # pinned to it. A run that records its governance is governed by the record from its
        # walk's start (`_record_governance`).
        governed = _governance_of(spawned, governance)
        self._requires = requires
        self._gate_run = gate_run
        # The root its store stamped at its insert, conjoined with its own in one gate when its
        # walk starts (`_record_governance`). A child is pinned to its own alone: its store
        # stamps the child's root.
        self._root_scope = _root_of(spawned, self._features)
        self._governance = (
            None
            if governed is None and self._root_scope is None
            else RecordedGovernance(governance=governed, gate_run=self._gate_run_named())
        )
        self._run_gate: OpLayer[Any] | None = None
        self._shares = has(self._features, Feature.BUDGET_SHARES)
        refuse_an_unmetered_measured_budget(meters(domain), budget)
        # The handler-owned, replay-derived meter. Accrual sits ABOVE `ctx.step` (this
        # instance folds each v1 AskLLM's usage AFTER the checkpoint returns, so replay
        # re-derives it), and a gather branch's child handler keeps its OWN subtotal, folded
        # into the parent at the barrier in branch-index order: the shape in which each branch
        # decides alone (`Effective.Budget.drained_run_eq_alone`). This is the enforcement
        # bookkeeper; `MeteredInterpreter.meter` is telemetry only.
        # Seeded from the chain's accrual in the stored params when this task is generation
        # *n>0*, so `overall` binds ACROSS generations instead of re-arming inside each one. A
        # branch starts at zero: its subtotal folds into its parent's meter at the barrier.
        prior_spend = (0.0, 0.0, 0) if in_gather else _prior_accrual(spawned)
        self._spawn_budget = Budget.from_spawn_params(spawned)
        self._meter = Usage(cost=prior_spend[0])
        # The measured (dollar) ceiling. Enforced ABOVE `ctx.step` against the replay-derived
        # meter. At a sequential point it parks or refuses; a branch handler checks its own spend
        # against its `Share` and only refuses, since two branches parking in one round would
        # compute the same trip_n, so the same grant name. `_grants` accumulates granted
        # dollars, `_trips` counts the parks so far; both re-derive on replay (the meter does),
        # so the grant event name `budget-grant:{run_id},{trip}` is deterministic.
        self._budget = budget
        # This handler's part of the budget, its spend left out: the whole of it at a task's
        # root, an equal part of its parent's remainder in a gather or race branch.
        self._shared = share
        # Seeded from the chain's accrual when this task is generation *n>0* — so `overall`
        # binds ACROSS generations rather than re-arming inside each one. Absent (a fresh run,
        # or a non-chained task) means a zero start, which is what every pre-chain run had.
        self._grants: float = prior_spend[1]
        self._trips = int(prior_spend[2])
        # True for a child handler running a gather branch:
        # the branch's await/sleep arms PEEK instead of touching the engine's suspend
        # machinery (an unsatisfied engine await flips the run state as a SQL side effect
        # and forbids a second await per run), an unsatisfied park raises _GatherPark,
        # and `run` converts it to a BranchParked sentinel at the round barrier.
        self._in_gather = in_gather
        self._work: object = None
        # When this handler, as a race loser or inside one, must stop at its next admission.
        self._stop = stop
        # This thread of control's positional ordinals (`effective.keys.FramePosition`). The
        # workflow yields gathers in a deterministic order, so the g-index is stable across a fresh
        # run and every crash-resume, and it discriminates one gather's checkpoint keys from
        # another's.
        self._position = FramePosition()
        # The `scoped(...)` path currently installed on `self.ctx`, RELATIVE to this handler's
        # root. The ctx already applies it to every key it mints; this exists because a gather
        # branch park travels as a VALUE (`_GatherPark` -> `BranchParked`) rather than through
        # the ctx, and `_join` re-arms it by prepending only `gather:{g},{i};`. Without this the
        # scope frames between the branch root and the await would be silently dropped from the
        # re-armed name, and the run would park on a name no emitter can produce.
        self._scope_path = ""
        # What the walk op now running its layers has placed, so a re-forward is placed alike.
        # Race admission (`effective.handlers.admission`). Every one of these is read only when
        # `self._stop` says a race encloses this handler.
        #
        # | field              | holds                                                        |
        # |--------------------|--------------------------------------------------------------|
        # | `_cursor`          | this thread of control's walk position in its race tree      |
        # | `_free`            | whether the walk op being driven was admitted with no choice |
        # |                    | naming this thread a loser                                   |
        # | `_halted`          | this thread was stopped, so every later op stops too         |
        # | `_fresh`           | no earlier execution reached this walk: attempt 1, and no    |
        # |                    | enclosing race's choice was on the store; `None` until the   |
        # |                    | first race asks                                              |
        # | `_gated`           | a layer refused the walk op being driven on an earlier       |
        # |                    | attempt                                                      |
        # | `_domain_refusals` | the domain's refusals while driving that op                  |
        # | `_inputs`          | witnesses of what this thread's workflow was handed, in      |
        # |                    | order, each `None` when it has none                          |
        # | `_children`        | child handlers whose cursors unregister at their barrier     |
        self._cursor: Cursor | None = None
        self._free = True
        self._halted = False
        # The barriers enclosing this handler's walk that have abandoned their branches.
        self._abandoned = NOT_ABANDONED
        self._fresh: bool | None = None
        self._gated = False
        self._domain_refusals: list[BaseException] = []
        self._inputs: list[Any | None] = []
        self._children: list[DurableHandler] = []

    def _dispatch(self, op: WorkflowOp) -> Any:
        """An op the op layers forward, through the run's gate to `_handle`.

        The gate is the handler's own and runs here, after every op layer and once the op is
        placed, so it decides on the op the handler runs, under that op's own placement: an op a
        layer injects is asked under its own name, and one a layer forwards again under the name it
        was first asked under. What the gate yields (its request, its await, and its decision's
        row) goes to `_handle` directly, read by no layer."""
        if self._run_gate is None:
            return self._handle(op)
        with placement_scope(self._slot(op)):
            return drive_through((self._run_gate,), op, self._handle, escapes=self._escapes)

    def _record_governance(self) -> None:
        """Record the run's governance on its tape when it is admitted, `None` included, and govern
        it by the record: a replay reads its own back, and a fork its base's from the seed. A run
        spawned before the record is governed by its registration. Either way, a run whose kind
        requires a policy its gate lacks is refused here."""
        if has(self._features, Feature.RECORDED_GOVERNANCE):
            candidate = self._governance

            def admitted() -> Any:
                return _RECORDED.dump_python(candidate, mode="json")

            self._governance = _RECORDED.validate_python(self.ctx.step(GOVERNED, admitted))
        self._run_gate = self._gate_layer()
        _refuse_ungoverned(self._requires, self._root_scope, self._own())

    def _own(self) -> Governance | None:
        """The run's own governance, as its record or registration holds it."""
        return None if self._governance is None else self._governance.governance

    def _conjoined(self) -> Governance | None:
        """The run's own governance and its root's, as one."""
        return conjoined(self._root_scope, self._own())

    def _gate_layer(self) -> OpLayer[Any] | None:
        """The gate the run's ops pass: its own and its root's policies, writing its requests
        under its record's run."""
        match self._conjoined(), self._governance:
            case None, _:
                return None
            case Governance() as fused, None:
                return fused.layer(self._gate_run_named())
            case Governance() as fused, RecordedGovernance(gate_run=gate_run):
                return fused.layer(gate_run)

    def _gate_run_named(self) -> str:
        """The run a gate's requests are written under: the one given, else this task's."""
        return self._gate_run or str(self.ctx.task_id)

    @property
    def domain(self) -> DomainInterpreter:
        """The domain this handler runs its steps against, fixed when the handler is built, so
        whether it meters is fixed too."""
        return self._domain

    @property
    def meter(self) -> Usage:
        """The replay-derived spend accrued by this handler, read-only for op layers and
        grantors. Includes gather branches' subtotals once folded at their
        barrier; on replay it re-derives from the recorded v1 envelopes, so a grantor at a
        park reads recorded state, not a live side-channel."""
        return self._meter

    def run[T](self, program: Callable[[], Effect[T]]) -> Any:
        """Walk ``program`` once over this handler's ctx: one run per claim.

        The handler's counts (gather ordinals, placements, awaits) belong to the run, so a second
        run over the same ctx starts them again and places its ops as the first did. The engine's
        own per-claim count still keeps the checkpoints apart."""
        # Per-attempt layer scope: an op-layer that needs cross-op state gets it from HERE, so
        # its lifetime is one attempt by construction, never a closure that can outlive its
        # task and authorize from process memory.
        #
        # A gather branch is NOT a task boundary (it is one run's structure), so only the
        # outermost handler resets. A branch inheriting "a chain encloses you" is correct.
        #
        # **This is the one place the two halves come apart**, which is why the branch path does
        # not use `walk_run()`: a branch enters a fresh layer SCOPE (its own dict, no
        # cross-branch interference) but must NOT re-enter the RUN (`chain_held` would reset
        # chain state mid-run). Per-RUN versus per-FRAME, stated once by this branch.
        if self._in_gather:
            with branch_scope(), in_branch(self._work):
                try:
                    # `_drive`, not `_run`: a BRANCH value is not a task result. It flows back
                    # into the parent's live generator through `_join`, so it must stay a
                    # host-language object — the same rule `_run_scoped` follows, and for the
                    # same reason. Branch results are never checkpointed (the gather is pure
                    # structure; the join is reconstructed by replaying each branch), so nothing
                    # here is a serialization boundary and the `_dump` was pure loss:
                    # `gather([scoped(rec:0, body)])` handed the workflow a `dict` durably and
                    # the object in memory.
                    return self._drive(program)
                except _GatherPark as park:
                    # A branch park is a VALUE at the round barrier, not an exception
                    # through the barrier — the generator is abandoned; resume is
                    # whole-task replay (the branch re-runs, committed ops re-bind).
                    return BranchParked(event=park.event, until=park.until, name=park.name)
        match self.run_task(program):
            case Finished(value=value):
                return value
            case Continued(result=result):
                return result
            case unreachable:
                assert_never(unreachable)

    def run_task[T](self, program: Callable[[], Effect[T]]) -> Finished | Continued:
        """``run`` for a task body that must tell a finished walk from a generation boundary: a
        child answers its parent only when its walk finished. A body run to view a run ends here,
        with `Viewed`."""
        with walk_run(features=self._features):
            try:
                self._record_governance()
                ended = self._run(program)
            except Exception as raised:
                if is_viewing_body():
                    raise Viewed(error=raised) from raised
                _mark(raised, self._replays(raised))
                raise
        if is_viewing_body():
            raise Viewed(ended.value if isinstance(ended, Finished) else ended.result)
        return ended

    def _replays(self, raised: BaseException) -> bool:
        """Whether a retry of this frame raises `raised` again: it ran nothing fresh and read
        nothing the record does not hold, and no engine signal is in it."""
        signaled = any(isinstance(leaf, self._signals) for leaf in leaves(raised))
        return self._unreplayed.replays and not signaled

    def _store_failed(self, raised: Exception) -> None:
        """Count an error a store call raised as a value the record does not hold.

        | the error                                   | counted |
        |---------------------------------------------|---------|
        | an `Unretryable` one, which a retry raises  | no      |
        | `Stopping`, `RefusalDiverged`, an engine    | no      |
        | signal: the handler's own control flow      |         |
        | any other                                   | yes     |
        """
        ours = isinstance(raised, (Stopping, RefusalDiverged, Unretryable, *self._signals))
        if not ours:
            self._unreplayed.unrecorded(raised)

    def _respawn(self, op: Respawn) -> Never:
        """The generation boundary: spawn *n+1*, record it, and END this task.

        Three steps, in this order because each depends on the last surviving a crash. The spawn
        is CHECKPOINTED under a deterministic key, so a crash between spawning and completing
        replays to the same spawn rather than a second child (the window `spawn_fork` documents,
        closed the same way). The ledger row goes to the CANONICAL record because a granted
        generation is a governance decision: deriving it from checkpoint rotation would derive
        the canonical bookkeeper from the disposable one. Then the task completes.

        The ledger id carries the generation. Generation stays out of the ledger keys of the
        AUTHOR's domain events, where the same message triaged in generation 0 and again in 3
        should be ONE row (cross-generation idempotency is the feature); this row's subject is
        the boundary itself, so its subject is exactly `(run, generation)`.

        **The chain's result is not on the first task** (measured): that task completes with
        `next_generation`, and the chain's value lands in the last task's result row. A parent
        that spawned the chain hears it through the done event each generation passes on, which
        the last one answers; an operator follows the chain by its `workflow_run_id` in the
        ledger."""
        # `gen:` is `effective.improve`'s tag at another arity; one tag, one shape.
        # BEFORE the spawn — the whole point of the ordering. See the refusal's docstring for
        # the other half (a branch's `_ChainContinues` would make its barrier abandon the round).
        if self._in_gather:
            refuse_respawn_in_branch(getattr(self.ctx, "prefix", ""))
        # `fork ∘ respawn` is refused LOUD. Handler-side (the combinator's `ContextVar` catches
        # nesting) because being inside a fork child is CTX state, and durable-only for the same
        # reason the absolute-await rename guard is: a fork child exists only under `run_fork`,
        # which runs on this class. Read off `_root_ctx`, so it survives every
        # same-handler frame a `scoped`/`route`/`descend` pushes.
        if rename := getattr(self._root_ctx, "event_rename", ""):
            refuse_respawn_under_a_rename(rename, op.task)
        key = respawn_name(op.run_id, op.generation)
        # The workflow's own params, and of the substrate's only what the store holds for this
        # task: the parent it answers, and the gate its record pins.
        authored = {k: v for k, v in op.params.items() if k not in SUBSTRATE_PARAMS}
        answers = {k: v for k, v in self.ctx.recorded_params().items() if k == DONE_EVENT_PARAM}
        params = self._spawn_budget.stamp(
            marked(
                {
                    **authored,
                    **answers,
                    GOVERNANCE_PARAM: _pinned(self._own()),
                    GENERATION_PARAM: op.generation,
                    CARRY_PARAM: op.state,
                    # The substrate's own carry, added HERE rather than by the combinator: an
                    # author's carry is theirs to declare, the measured accrual is ours to keep.
                    ACCRUAL_PARAM: [self._meter.cost, self._grants, self._trips],
                }
            )
        )
        # The PARENT's queue: a chain working off a non-default queue continues there. Read
        # privately, as Absurd's SDK and the SQLite ctx both keep it as `_queue_name`.
        queue = getattr(self.ctx, "_queue_name", "default")

        def enqueue() -> Any:
            # Named inside the step, as a spawn is, so a replay served from the record never asks
            # the ctx for the task that spawned it.
            if (task := getattr(self.ctx, "task_id", None)) is None:
                raise Refused(
                    op, "a respawn is named by the task that spawns it, and this ctx has no task"
                )
            successor = SpawnArgs(
                task_name=op.task,
                params=params,
                queue=queue,
                idempotency_key=idempotency_key_for(
                    Writer(task=str(task), placement=key)
                ).stored(),
            )
            return _dump(self.domain.run(successor.call()))

        raw = self.ctx.step(key, self._unreplayed.counting(enqueue))
        # A checkpoint round-trips as JSON, so the value comes back a dict — validate it here
        # the way `_step` does for every other step, or `.task_id` is an AttributeError that
        # fails the task AFTER it has already enqueued its successor.
        spawned = _load(SpawnResult, raw)
        self._record_ledger(
            LedgerRow(
                event_id=respawned_name(op.run_id, op.generation),
                kind="respawned",
                generation=op.generation,
                # The other two fields a `respawned` row carries. The GRANT because a granted
                # generation is a governance decision the canonical record exists to hold; the
                # DIGEST because what crossed the boundary is the only thing that survives it,
                # and a row saying a generation happened without saying what it carried cannot
                # be audited.
                granted=op.granted,
                carry_digest=content_digest(op.state),
            ),
            None,  # a respawn is never placed, so its row's writer is unknown
        )
        raise _ChainContinues({"next_generation": op.generation, "task_id": str(spawned.task_id)})

    def _run[T](self, program: Callable[[], Effect[T]]) -> Finished | Continued:
        """Drive a workflow and return its result in DURABLE form — the TASK boundary.

        `_dump` happens **exactly once per task, here**. Everything below this is in-process: a
        structural op's body (`_run_scoped`) and a gather branch (above) both hand their value to a
        live generator, so both use `_drive`. The rule is worth stating as one sentence because it
        was got wrong twice in one day, once per composition."""
        try:
            return Finished(_dump(self._drive(program)))
        except _ChainContinues as boundary:
            # Control flow, not failure — the generation boundary unwinding to the task edge.
            # The generator is abandoned exactly as a branch park abandons one; the next
            # generation replays nothing, which is the entire point of the cut.
            return Continued(boundary.result)

    @walked()
    def _drive[T](self, program: Callable[[], Effect[T]]) -> Any:
        """Drive a workflow to its return value, unserialized. A race branch's generator is
        closed when the drive ends, so a stopped loser's `finally` blocks run."""
        gen = program()
        if not self._stop.racing:
            return self._walk(gen)
        with closed_after(gen):  # a cleanup that raises leaves the unwinding error in flight
            return self._walk(gen)

    def _walk(self, gen: Any) -> Any:
        """The drive loop over a started workflow generator."""
        send_value: Any = None
        throw: BaseException | None = None
        while True:
            try:
                op = gen.throw(throw) if throw is not None else gen.send(send_value)
            except StopIteration as done:
                return done.value
            throw = None
            if self._abandoned.now():
                raise Stopping
            if self._stop.racing:
                self._admit(op)
            try:
                if layer_routing(op) == "unlayered":
                    # A STRUCTURAL op orchestrates what is inside it; the op-layers apply *within*
                    # (a gather branch's child handler carries them, a scoped body is driven under
                    # the same stack), never around the structural op itself — it has no `op_key`
                    # and no result of its own to authorize.
                    #
                    # `layer_routing`, not `isinstance(op, UNLAYERED_OPS)`. Both keep the two
                    # handlers agreeing about which ops a layer sees, `Scoped` included, but a
                    # tuple test is a DENYLIST: everything not enumerated falls to the layered
                    # path silently, so a new arm of `WorkflowOp` would be routed through the
                    # stack without anyone deciding it should be. The function is total and asks
                    # the new arm a question instead.
                    send_value = self._handle(op)
                else:
                    # Every non-Gather op — including `AwaitEvent` — routes through the layer
                    # stack here (and re-fires per op on replay), unlike the recording core,
                    # which decides an AwaitEvent before its layers (no-call/cc). A NAMED
                    # divergence (`layers.LAYERED_OPS_DURABLE_ONLY`).
                    #
                    # A positional arm is NAMED HERE, once per op, before any layer runs — so an
                    # authority layer and `_handle` bind the same identity, and a layer that
                    # re-forwards its op (op-seam `retry`) does not advance the ordinal.
                    # `_place` is evaluated INSIDE `placing` — a positional arm has no key
                    # until the walk mints one, and `placed_key` reads it from there.
                    with placing(op, self._position), placement_scope(self._place(op)):
                        send_value = self._through_layers(op)
            except Exception as raised:
                # a refusal, bare or grouped out of a scoped body or a gather, re-derives at the
                # same point on replay
                throw = delivered(raised)

    def _admit(self, op: WorkflowOp) -> None:
        """The WALK CHECK inside a race branch, before any layer sees the op.

        | the op                                  | admitted when                               |
        |-----------------------------------------|---------------------------------------------|
        | an await or a sleep                     | never: a race branch may not park; one a    |
        |                                         | layer injects is refused where it lands     |
        | any other op                            | no stored choice names this thread a loser, |
        |                                         | or an earlier attempt admitted it before    |
        |                                         | its choice (its cursor is within horizon)   |

        A loser that is not admitted raises `Stopping`, and the generator is abandoned at the
        yield it never resumes from."""
        match op:
            case AwaitEvent() | SleepUntil():
                refuse_a_park_in_a_race_branch(op, getattr(self.ctx, "prefix", ""))
            case _ if self._halted:
                raise Stopping
            case _ if self._cursor is not None:
                try:
                    self._free = self._cursor.tick(leaf=isinstance(op, CHECKPOINTED_OPS))
                except Halt:
                    raise Stopping from None
            case _:
                return

    def _new_work(self) -> None:
        """A layer's resume yielded an op: new work, which a stopped loser or an abandoned branch
        starts none of."""
        if self._abandoned.now():
            self._halted = True
            raise Stopping
        if self._cursor is None:
            return
        try:
            self._cursor.tick(leaf=False)
        except Halt:
            self._halted = True
            raise Stopping from None

    def _through_layers(self, op: WorkflowOp) -> Any:
        """The walk op, once placed, driven through the op layers to `_handle`."""
        with forwards_held() as reforwards:
            if self._stop.racing:
                return self._race_leaf(op, reforwards.entering)
            return drive_through(
                self.op_layers,
                op,
                self._dispatch,
                escapes=self._escapes,
                forwarding=reforwards.entering,
            )

    def _race_leaf(self, op: WorkflowOp, forwarding: Callable[[int, WorkflowOp], None]) -> Any:
        """A walk op inside a race branch, once `_place` has counted it, driven through the layers.

        A gate's refusal is recorded at the walk name (`gated_record`); unless this walk is fresh
        that record is read before the layers run, and a refused op that the layers now forward
        or answer is `RefusalDiverged`. What the op hands the workflow joins this thread's inputs,
        which the race's endings carry as a digest."""
        here = self._step_name(op, self._slot(op))
        gate = gated_record(here)
        ctx = _race_capable(self.ctx)
        refused_before = not self._fresh and ctx.peek_step(gate)[0]
        free, outer = self._free, (self._gated, self._domain_refusals)
        self._gated, self._domain_refusals = refused_before, []
        try:
            value = drive_racing(
                self.op_layers,
                op,
                self._dispatch,
                new_work=self._new_work,
                stopped=(Stopping, RefusalDiverged, *self._signals),
                forwarding=forwarding,
            )
            if refused_before:
                raise RefusalDiverged(
                    f"{here!r} was refused by a layer on an earlier attempt and answered on this "
                    "one: a race branch's gates must decide the same way on every attempt"
                )
            self._inputs.append(observed(["value", value]))
            return value
        except Stopping, RefusalDiverged:
            raise
        except Exception as raised:
            self._inputs.append(observed_error(raised))
            if all_refusals(raised) and self._gate_refused(raised):
                if refused_before:
                    raise
                if not free:
                    raise RefusalDiverged(
                        f"{here!r} was refused by a layer while its loser replayed: a race "
                        "branch's gates must decide the same way on every attempt"
                    ) from raised
                ctx.settle(gate, {"reason": str(next(leaves(raised)))})
            raise
        finally:
            self._gated, self._domain_refusals = outer

    def _gate_refused(self, raised: BaseException) -> bool:
        """Whether a layer, not the domain, made any of `raised`'s refusals."""
        return any(
            all(leaf is not domain for domain in self._domain_refusals) for leaf in leaves(raised)
        )

    def _checkpoint(self, op: WorkflowOp, slot: Key, thunk: Callable[[], Any]) -> Any:
        """`ctx.step` at the op's placed name, and in a race branch the BASE CHECK on a miss.

        | on a miss, in a race branch                  | the guard                               |
        |----------------------------------------------|-----------------------------------------|
        | a walk that is not fresh, and the domain's   | raises it, and the domain is not called |
        | recorded refusal at the step's name          |                                         |
        | a stored choice names this thread a loser    | stops: no new effect after the choice   |
        | otherwise                                    | calls the domain, recording a refusal   |

        A fresh walk reads no refusal record, since no earlier execution reached it. A resume
        after a park runs on the same attempt as the execution that parked, so attempt 1 alone
        does not make a walk fresh: the race's choice on the store says an earlier one ran."""
        name = self._step_name(op, slot)
        try:
            return self._checkpointed(op, name, thunk)
        except ReservedShape as reserved:  # the refusal names the step, as `served` does
            raise ReservedShape(name.stored()) from reserved

    def _checkpointed(self, op: WorkflowOp, name: Key, thunk: Callable[[], Any]) -> Any:
        thunk = self._unreplayed.counting(thunk)
        if not self._stop.racing:
            return self.ctx.step(name, thunk)
        if self._gated:
            raise RefusalDiverged(
                f"{name!r} arrived from an op a layer refused on an earlier attempt: a race "
                "branch's gates must decide the same way on every attempt"
            )
        if self._halted:
            raise Stopping
        return _race_capable(self.ctx).step(name, self._guard(op, name, thunk))

    def _guard(self, op: WorkflowOp, name: Key, thunk: Callable[[], Any]) -> Callable[[], Any]:
        """The thunk `_checkpoint` hands the engine in a race branch, which runs only on a miss."""
        ctx = _race_capable(self.ctx)

        def guard() -> Any:
            recorded = False
            if not self._fresh:
                recorded, record = ctx.peek_step(refusal_record(name))
                if recorded and served_refusal(record):
                    refused = Refused(op, record["reason"])
                    self._domain_refusals.append(refused)
                    raise refused
            if self._stop.now():
                self._halted = True
                raise Stopping
            try:
                return thunk()
            except Refused as refused:
                self._domain_refusals.append(refused)
                served = type(refused) is Refused
                if not recorded:
                    entry = refusal_entry(refused.reason, "serve" if served else "call")
                    ctx.settle(refusal_record(name), entry)
                if not served:
                    raise
                normalized = Refused(op, refused.reason)
                self._domain_refusals.append(normalized)
                raise normalized from None

        return guard

    def _place(self, op: WorkflowOp) -> Key:
        """The op's full address: the ctx's frames, its placed key, and an occurrence.

        A step's occurrence is minted here, by the counter every walk places through
        (`FramePosition.place`). `_step_name` hands the engine this
        placement in the ctx's coordinates, and the engine checkpoints at exactly that name, so a
        span, a `Writer` and the checkpoint carry one address. The Absurd SDK still numbers an
        await's or a sleep's name itself; the walk keeps those unique by position and by
        `placing`. A layer that short-circuits an op
        has still had it placed, so the next ask of that name is the next occurrence; a layer
        that re-forwards an op forwards its placement, so a retried step lands where its first
        try would have.

        Deterministic under replay: the handler is rebuilt per attempt and the workflow
        re-executes its ops in yield order, so the n-th execution of a name is the n-th on every
        attempt. A gather branch counts in its own child handler under its gather's frame, whose
        ordinal the handler never hands out twice, so a gather inside a scope entered twice places
        its branches apart. A handler run is one claim's walk: a second run over one ctx restarts
        this counter, places its ops again, and is served the first run's checkpoints.

        Occurrence is byte-preserving at n <= 1 (`Key.occurrence`), so a placement that happens
        once reads exactly as the key it places.

        **It counts only where nothing else did**: `Key.occurrence` refuses a second suffix, and a
        `Scope.SETTLEMENT` await already carries the one `placing` gave it. That suffix counts
        asks of the name, which is the same coordinate under a different producer."""
        return place_through(
            self._position, placed_key(op).prefixed(getattr(self.ctx, "prefix", ""))
        )

    def _handle(self, op: WorkflowOp) -> Any:
        match op:
            case Step(op=inner):
                return self._step(op, inner)
            case AwaitEvent():
                return self._await(op)
            case AppendLedgerRow(row=row, claim=claim):
                slot = self._slot(op)
                writer = None if claim else self._writer(slot)
                return self._checkpoint(op, slot, lambda row=row: self._record_ledger(row, writer))
            case ReadLedgerRow(event_id=event_id):
                return self._checkpoint(op, self._slot(op), lambda: self._read_ledger(event_id))
            case StoreArtifact(value=value):
                # Content-addressed: the checkpoint (the durable store, absent a CAS)
                # persists the value under the injective key
                # `op_key(op)` = `artifact:{kind}/{subtype},{digest}`, so two distinct artifacts
                # never share a checkpoint (or, when gated, an approval event). Resolve
                # to the content id; the step runs the persist exactly once and replay
                # returns the recorded value. Digest computed once (artifacts can be
                # large) — the checkpoint key is `op_key(op)`, the id its tail.
                aid = artifact_id(op)
                self._checkpoint(op, self._slot(op), lambda v=value: _dump(v))
                return aid
            case SleepUntil(when=when):
                if self._stop.racing:  # a sleep a layer injected, which admission never saw
                    refuse_a_park_in_a_race_branch(op, getattr(self.ctx, "prefix", ""))
                # `current_op_name()` reads the name `_drive` already placed rather than minting
                # one: `_handle` is the BASE of the layer stack, so it runs once per layer yield
                # and a mint here would advance the ordinal per layer instead of per op.
                return (
                    self._branch_sleep(when, self._sleep_name(current_op_name()))
                    if self._in_gather
                    else self.ctx.sleep_until(when, name=self._sleep_name(current_op_name()))
                )
            case Scoped() | Gather() | Race():
                return self._structural(op)
            case Respawn():
                return self._respawn(op)
            case unreachable:
                assert_never(unreachable)  # pragma: no cover - `ty` proves this arm dead

    def _structural(self, op: Scoped[Any] | Gather | Race) -> Any:
        """A structural op: the ops inside it are placed and layered one by one, and it has no
        checkpoint of its own beyond a race's choice and endings."""
        if self._stop.racing and self._gated:
            raise RefusalDiverged(
                f"{op!r} arrived from an op a layer refused on an earlier attempt: a race "
                "branch's gates must decide the same way on every attempt"
            )
        match op:
            case Scoped(scope=scope, body=body):
                return self._run_scoped(scope, body)
            case Gather(branches=branches):
                return self._run_gather(branches)
            case Race():
                return self._run_race(op)
            case unreachable:
                assert_never(unreachable)  # pragma: no cover - `ty` proves this arm dead

    def _call_model(self, inner: DomainOp[Any]) -> tuple[Any, Usage]:
        """A model call's result and usage: the domain's own report, or no usage from a domain
        that reports none."""
        match getattr(self.domain, "run_metered", None):
            case None:
                return self.domain.run(inner), Usage()
            case run_metered:
                return run_metered(inner)

    def _called(self, inner: DomainOp[Any]) -> dict[str, Any]:
        """A model call's checkpoint value: its result, its usage, and who the code that produced
        the answer says answered it (`cost.tell`)."""
        with told() as heard:
            result, usage = self._call_model(inner)
        return _encode_usage_envelope(result, usage, heard.by)

    def _step(self, op: Step[Any], inner: DomainOp[Any]) -> Any:
        """Interpret a `Step` onto a durable checkpoint: a model call's is `{result, usage}`, a
        tool call's its bare result, and an op outside `AsksModel | CallTool` is a type error."""
        schema = _schema_of(inner)
        slot = self._slot(op)
        keyed_call(op, inner)  # a key nobody but the handler may write refuses before the step
        match inner:
            case AsksModel():
                # Pre-check the measured ceiling BEFORE forwarding, at a metered call only:
                # refuse or park the *next* AskLLM once spend crosses the limit, replay-derived
                # and above the checkpoint. `metered_call` is the placement predicate
                # `measured_drive` shares.
                if metered_call(inner, self.domain):
                    self._enforce_measured(op)
                # Envelope `{result, usage}` so usage becomes recorded state. The fold is
                # ABOVE `ctx.step` — on replay the thunk is skipped and the recorded
                # envelope returned, so the usage re-derives here and the meter re-trips at
                # the same op. The workflow still sees the bare result, so
                # its byte-identity holds.
                raw = self._checkpoint(op, slot, lambda inner=inner: self._called(inner))
                result_raw, usage = _decode_usage_envelope(raw)
                self._meter = self._meter + usage
                return _load_step(schema, result_raw)
            case CallTool(name=name) if name == SPAWN_TOOL:
                # The decision runs inside the thunk, and a refusal is its recorded value, so a
                # spawn replayed from a checkpoint or a fork's seed is served as recorded and never
                # decided again.
                writer = self._writer(slot)

                def spawn() -> Any:
                    try:
                        request, done_event = self._spawn_request(op, inner, writer)
                    except Refused as refused:
                        return {"refused": True, "reason": refused.reason}
                    enqueued = _dump(self.domain.run(request))
                    return {**enqueued, "done_event": done_event.stored()}

                # The checkpoint holds the done event as text, which `_load` parses back to a key.
                match self._checkpoint(op, slot, spawn):
                    case {"done_event": str()} as recorded:
                        return _load(schema, recorded)
                    case {"refused": True, "reason": str(reason)}:
                        raise Refused(op, reason)
                    case recorded:
                        raise LookupError(
                            f"this spawn's checkpoint carries no done event ({recorded!r}): it "
                            "was recorded before the handler named done events, so its join "
                            "cannot be re-bound. Drain runs parked on a child-done or fork-done "
                            "join."
                        )
            case CallTool():
                # The key is minted on a miss, so a step served from the store asks nothing of
                # the ctx, which may have no task.
                writer = self._writer(slot)
                raw = self._checkpoint(
                    op,
                    slot,
                    lambda inner=inner: _dump(self.domain.run(keyed(op, inner, writer))),
                )
                return _load_step(schema, raw)
            case unreachable:
                assert_never(unreachable)

    def _spawn_request(
        self, op: Step[Any], spawn: CallTool[Any], writer: Writer | None
    ) -> tuple[CallTool[Spawned], Key]:
        """The spawn this task may make (refused before enqueue), and the event its child
        answers on.

        Refused when its depth is spent, its args are malformed, or it names itself. Otherwise the
        child gets no more depth than one level below this task, the newest format, and none of
        the substrate's other params but the done event, and the spawn and its done event are both
        named by `writer`.
        Every spawn a workflow yields passes here, from authoring sugar or a model's tool request
        alike."""
        if self._spawn_budget.depth_exhausted():
            raise Refused(
                op, f"spawn depth exhausted: {BUDGET_DEPTH_PARAM}={self._spawn_budget.depth}"
            )
        try:
            args = SpawnArgs.model_validate(spawn.args)
        except ValidationError as malformed:
            raise Refused(
                op, f"malformed spawn args: {malformed.errors(include_url=False)}"
            ) from malformed
        match args.idempotency_key, writer:
            case str() as supplied, _:
                raise Refused(
                    op, f"a spawn is named by the handler, not by its args: {supplied!r}"
                )
            case None, None:
                # The drive loop places every step, so a spawn without a writer lacks its task.
                raise Refused(
                    op, "a spawn is named by its task and placement, and this ctx has no task"
                )
            case None, Writer() as placed:
                name, done_event = idempotency_key_for(placed), spawn_done_name(placed)
        authored = {k: v for k, v in args.params.items() if k not in SUBSTRATE_PARAMS}
        stamped = marked({**authored, DONE_EVENT_PARAM: done_event.stored(), **self._pin()})
        request = args.model_copy(
            update={
                "params": self._spawn_budget.descend_one().stamp(stamped),
                "idempotency_key": name.stored(),
            }
        )
        return request.call(), done_event

    def _pin(self) -> dict[str, Any]:
        """The spawn param that governs a task this run starts by its record's own governance:
        none for a run that has none, since the child's store stamps its root."""
        match self._governance:
            case RecordedGovernance(governance=Governance() as own):
                return {GOVERNANCE_PARAM: own.model_dump(mode="json")}
            case _:
                return {}

    def _enforce_measured(self, op: Step[Any]) -> None:
        """The measured-spend trip, checked before a v1 model call: a
        driver of `budget.enforce_measured`. `Cleared` advances the accrual, `Exceeded` raises
        `BudgetRefused` at `op`, and `Parked` parks on the named grant, which binds by name on
        resume, then re-drives with the grant folded. In a gather or race branch the call is
        refused once the branch's spend reaches its share of the ceiling, and nothing parks."""
        b = self._budget
        if b is None:
            return
        if self._in_gather:
            if b.overall is not None and (
                exceeded := self.share().exceeded(b.overall + self._grants)
            ):
                raise BudgetRefused(op, exceeded)
            return
        # `self._grants`/`self._trips` stay FIXED across the parking loop; the local `grants`
        # dict grows and the transition RE-FOLDS from entry each park — which is exactly what
        # makes a resume/replay idempotent (the local dict is rebuilt purely from `await_event`
        # replay, never a smuggled bookkeeper). Accrual is written back ONLY on `Cleared`
        # (below). A park/refuse terminal therefore leaves `_grants`/`_trips` at their entry
        # values — harmless because the handler is DISCARDED at both: a park unwinds via
        # suspend and rebuilds fresh on replay (no-call/cc). A refusal the workflow catches leaves
        # them too, so the next metered ask re-folds the same delivered grants and refuses again.
        grants: dict[Key, Grant] = {}  # grants awaited within this trip, folded by the transition
        while True:
            match enforce_measured(self._meter.cost, b, self._grants, self._trips, grants):
                case Cleared(granted=granted, trips=trips):
                    self._grants, self._trips = granted, trips
                    return
                case Exceeded() as exceeded:
                    raise BudgetRefused(op, exceeded)
                case Parked(name=name):
                    # `_root_ctx`, not `self.ctx`: a measured grant is a RUN-level question, so
                    # its park takes no scope frames — see `_root_ctx` for the discriminator and
                    # why a `govern:` park is the opposite case.
                    grants[name] = _load_answer(name, Grant, self._await_absolute(name))
                case unreachable:
                    assert_never(unreachable)  # pragma: no cover - `ty` proves this arm dead

    def _branch_await(self, name: Key, schema: type) -> Any:
        """A gather branch's await PEEKS: it must not touch the engine's
        suspend machinery mid-round (an unsatisfied engine await flips the run
        state as a SQL side effect and forbids a second await per run).
        Satisfied → the payload binds here; unsatisfied → park as a value; the
        single post-barrier re-arm is the run's only real await."""
        if not _supports_peek(self.ctx):
            raise NotImplementedError(
                "await_event inside a gather branch needs a ctx with the peek_event "
                "capability (SqliteTaskContext / ConcurrentAbsurdCtx); this ctx has "
                "none, so the await-in-gather wall stays up here"
            )
        inner: Any = self.ctx
        found, payload = inner.peek_event(name)
        if found:
            return _load_answer(name, schema, payload)
        # Carry the scope frames: `_join` re-adds only the branch coordinate.
        raise _GatherPark(event=name.prefixed(self._scope_path))

    def _await_absolute(self, name: Key) -> Any:
        """Resolve an ABSOLUTE name at the ctx this handler was CONSTRUCTED at.

        The one reroute, with both callers going through it — `_enforce_measured`'s
        `budget-grant` park and `_await`'s declared-absolute arm. One target behind one function
        is the cheapest guarantee the two cannot diverge.

        `_root_ctx` retains what the handler was BORN with (a gather coordinate, a fork rename)
        and drops only what `_run_scoped` pushed afterwards. A fork child's rename therefore
        survives this reroute — which is *required* (bypassing it would let a base's answer
        resolve a child's park) and is exactly why the rename cannot be rerouted around the way a
        scope can. `_await`'s declared-absolute arm refuses that case before reaching here
        (`ops.refuse_absolute_await_under_a_rename`); a `budget-grant` still passes through,
        because its emitter READS the parked name rather than composing one."""
        return self._root_ctx.await_event(name)

    def _await(self, op: AwaitEvent[Any]) -> Any:
        """Interpret an `AwaitEvent`: a real engine await at a sequential point, a
        non-suspending PEEK inside a gather branch (an unsatisfied engine await flips the run
        state and forbids a second await per run, so a branch must not touch the suspend
        machinery mid-round).

        An ABSOLUTE await resolves through `_await_absolute`, the same function `_enforce_measured`
        reroutes a `budget-grant` through. A
        scope completes RELATIVE names; an absolute one is already whole, and its emitter is a
        different task that has never seen this scope. Inside a gather branch there is nothing to
        reroute to (the coordinate is a concurrency slot, and the barrier re-arms the park with
        it re-added), so that case refuses instead."""
        if self._stop.racing:  # an await a layer injected, which admission never saw
            refuse_a_park_in_a_race_branch(op, getattr(self.ctx, "prefix", ""))
        # The WALK's name for this await — occurrence-qualified where the namespace declared
        # SETTLEMENT (`placing`), `op.name` verbatim otherwise. Read once here so every arm
        # below — the absolute reroute, the branch peek, and the sequential engine await —
        # binds the same name a human is told to emit against.
        name, schema = placed_await_name(op), op.schema
        if awaits_an_absolute_name(op):
            if self._in_gather:
                refuse_absolute_await_in_branch(op, getattr(self.ctx, "prefix", ""))
            # The second frame that cannot be rerouted around, and the one the branch check
            # cannot see: a fork child's event world. Read off `_root_ctx` because that is
            # the ctx `_await_absolute` will actually await at; checking a frame the reroute
            # then discards would refuse the wrong programs.
            #
            # Two deferrals, each to a more specific answer:
            #
            # * `transplanted` is the substrate's own word for "the caller HAS delivered this
            #   under the child's names", so the emitter IS rename-aware and the name is
            #   producible: this shape completes end to end.
            # * a `Seeding`-phase await belongs to `SeedingCtx`, which refuses it as
            #   `ForkedPrefixAwait`, a typed fork refusal that is RELAYED to the parent and says
            #   *which* await and to use `transplanted`. No phase at all (a bare rename, no fork
            #   prefix machinery) means nothing better is coming, so refuse.
            rename = getattr(self._root_ctx, "event_rename", "")
            transplanted = getattr(self._root_ctx, "transplanted", frozenset())
            if (
                rename
                and name not in transplanted
                and not isinstance(getattr(self._root_ctx, "phase", None), Seeding)
            ):
                refuse_absolute_await_under_a_rename(op, rename)
            if op.deadline is not None:
                # The reroute is a NAMING decision — who completes the name — and the clock is a
                # different axis, so an absolute wait keeps its deadline and waits at the root.
                return self._await_bounded(op, name, op.deadline, self._root_ctx)
            return _load_answer(name, schema, self._await_absolute(name))
        if op.deadline is not None:
            if self._in_gather:
                return self._branch_await_until(op, name, op.deadline)
            return self._await_bounded(op, name, op.deadline, self.ctx)
        if self._in_gather:
            return self._branch_await(name, schema)
        return _load_answer(name, schema, self.ctx.await_event(name))

    def _await_bounded(
        self, op: AwaitEvent[Any], name: Key, deadline: datetime, at: Any
    ) -> WaitOutcome[Any]:
        """A wait the clock can end, answered once at `at` and validated on arrival.

        **The SETTLE SLOT is the op's placement, not its address.** Two waits on one name are one
        address and two questions — the shape a receive loop has — so a slot keyed by the name
        alone hands the second ask the first ask's answer. `current_placement` is the walk's
        occurrence-qualified name for the op in flight, which is the coordinate every interpreter
        already agrees on, and it is the only place that knows WHICH ask is asking.

        `await_until` is an optional ctx capability, so a ctx without one is told what it lacks
        here rather than meeting an `AttributeError` several frames down. The deadline crosses as
        epoch seconds, which is what both engines compare against their own clock."""
        _require_await_until(at, name, deadline)
        inner: Any = at
        outcome: WaitOutcome[Any] = inner.await_until(name, deadline.timestamp(), self._slot(op))
        match outcome:
            case Arrived(payload=payload):
                return Arrived(_load_answer(name, op.schema, payload))
            case Expired():
                return Expired()
            case unreachable:
                assert_never(unreachable)

    def _branch_await_until(
        self, op: AwaitEvent[Any], name: Key, deadline: datetime
    ) -> WaitOutcome[Any]:
        """A gather branch's bounded wait, decided as the reference decides it, without
        suspending mid-round.

        | the wait                                      | the branch                          |
        |-----------------------------------------------|-------------------------------------|
        | is settled                                    | answers what it settled             |
        | its own deadline woke this claim              | parks: the barrier's to spend       |
        | is open, its event is stored                  | settles `Arrived`                   |
        | is open, no event, the deadline has passed    | settles `Expired`                   |
        | is open, no event, the deadline is ahead      | parks on both                       |

        The second row is the one a branch must not decide. The reference raises its timeout from
        the run's wake before it reads the events table, so a wait its timer woke answers
        `Expired` even when its event has landed since, and only the engine's own `await_until`
        spends that wake; the barrier makes that call under this record's name (`_rearm`). In
        every other row the reference's answer is fixed by what is stored now: either engine,
        past the deadline with no event, parks and answers `Expired` on the next claim, which the
        branch answers at once (`formal/quint/branch_bounded_wait.qnt`, `branchDecides`)."""
        _require_await_until(self.ctx, name, deadline)
        _refuse_a_deadline_in_a_forked_tail(self.ctx, name, deadline)
        decided = _unframed(self._slot(op), self.ctx)
        inner: Any = self.ctx
        settled, stored = inner.peek_step(decided)
        if not settled and _supports_peek(self.ctx):
            deadline_woke = getattr(self.ctx, "deadline_woke", None)
            woke = deadline_woke() if callable(deadline_woke) else None
            if woke != name.prefixed(getattr(self.ctx, "prefix", "")).stored():
                found, payload = inner.peek_event(name)
                if found:
                    settled, stored = True, inner.settle(decided, ["arrived", payload])
                elif inner.clock() >= deadline.timestamp():
                    settled, stored = True, inner.settle(decided, ["expired"])
        if not settled:
            raise _GatherPark(
                event=name.prefixed(self._scope_path),
                until=deadline,
                name=decided.prefixed(self._scope_path),
            )
        match settled_wait(stored):
            case Arrived(payload=payload):
                return Arrived(_load_answer(name, op.schema, payload))
            case Expired():
                return Expired()
            case unreachable:
                assert_never(unreachable)

    def _step_name(self, op: WorkflowOp, slot: Key) -> Key:
        """The name `ctx.step` checkpoints `op` at: its key in the ctx's coordinates, at the
        occurrence of its slot."""
        return op_key(op).occurrence(slot.structure().occurrence or 1)

    def _slot(self, op: WorkflowOp) -> Key:
        """The op's placement in this handler's frames: the walk's, or one counted here.

        | the op                                     | its slot                                  |
        |--------------------------------------------|-------------------------------------------|
        | the walk op, forwarded once or again       | `current_placement`, minted by `_place`   |
        | an op a layer yields: `permission`'s and   | `_place(op)`, counted as the walk counts  |
        | `govern`'s awaits, `govern`'s announce     | its own                                   |

        The ambient placement is this op's when it is an occurrence of this op's unnumbered key.
        Under any other op's placement, an injected wait would settle into the wrapped op's
        checkpoint and serve the wait's record back as that op's result. An op a layer yields
        under the key of the op it wraps takes that op's slot, and is served its checkpoint. An
        op injected under a re-forward with the key its first forward asked takes the slot that
        forward counted (`_Reforwards`); one whose layer numbers its key per invocation places a
        new key."""
        mine = placed_key(op).prefixed(getattr(self.ctx, "prefix", ""))
        ambient = current_placement()
        if ambient is not None and ambient.is_occurrence_of(mine):
            return ambient
        return self._place(op)

    def _sleep_name(self, name: Key | None) -> Key:
        """The walk's name for a sleep, required.

        The ONE place the walk's `Key | None` becomes the seam's `Key`. `current_op_name()` and
        a parked branch's carried name are both optional in the type because not every op has a
        position, but a sleep always does — so every path to `ctx.sleep_until` narrows here, and
        `None` means the sleep was driven by something other than a handler's walk."""
        if name is None:
            raise ValueError(
                "a sleep reached the engine with no name: a sleep is identified by its "
                "position in its thread of control, which only a handler's drive loop assigns. "
                "Drive the sleep through a handler rather than calling the ctx directly."
            )
        return name

    def _branch_sleep(self, when: datetime, name: Key) -> None:
        """The sleep analog of the await peek: the wake time against the engine's clock, since a
        sleep's only durable payload is its wake time and there is nothing to re-bind. Undue, it
        parks as a value, re-armed at the barrier under `name`."""
        if self.ctx.clock() >= when.timestamp():
            return None
        raise _GatherPark(until=when, name=name)

    def _branch_handler(self, g: int, i: int, n: int, abandon: threading.Event) -> DurableHandler:
        """A child handler for branch *i* of gather *g*'s *n*, over a ``gather:{g},{i};`` ctx."""
        return self._child(gather_prefix(g, i), self._stop, n, abandon)

    def share(self) -> Share:
        """This handler's share of the measured budget, with what it has spent."""
        return replace(self._shared, spent=self._meter.cost)

    def _child(self, prefix: str, stop: Stop, n: int, abandon: threading.Event) -> DurableHandler:
        """A child handler for one of `n` gather or race branches, over `prefix`. It carries its
        OWN per-branch meter subtotal, folded into this parent at the barrier in index order, an
        equal part of what this handler has left of its share, and the grants so far, and stops
        as `stop` says, or once its barrier or one enclosing it sets its `abandon` flag. It runs
        under this handler's record, its features and its gate, and reads neither again."""
        child = DurableHandler(
            _PrefixedCtx(self.ctx, prefix),
            self.domain,
            ledger=self.ledger,
            op_layers=self.op_layers,
            in_gather=True,
            stop=stop,
            sink=self._sink,
            budget=self._budget if self._shares else None,
            share=self.share().split(n),
            governance=None,
        )
        child._work = abandon  # one to each gather or race, and shared by its branches
        child._grants, child._trips = self._grants, self._trips
        child._governance, child._run_gate = self._governance, self._run_gate
        child._features, child._shares = self._features, self._shares
        child._fresh = self._fresh
        child._unreplayed = _Unreplayed(self._unreplayed)
        child._abandoned = self._abandoned.within(abandon)
        if self._cursor is not None:
            tree = self._stop.tree_lock()
            with tree:
                child._cursor = self._cursor.inherit(getattr(child.ctx, "prefix", ""))
                for bound in child._cursor.bounds:
                    bound.race.register(child._cursor)
            child._stop = Stop((child._cursor.stopped,), tree)
            self._children.append(child)
        return child

    def _unregister(self, children: list[DurableHandler]) -> None:
        """At a barrier: children whose threads have ended leave their races' live sets, their
        counts accrue to this thread's, and their inputs join this thread's.

        The counts accrue under the race tree's lock, as the children leave. A choice published
        between the two would read this thread's count without its children's ops while naming no
        child, so a retry would bound the children by what remains of that short count."""
        mine = [child for child in children if child._cursor is not None]
        if not mine or self._cursor is None:
            return
        with self._stop.tree_lock():
            ended = 0
            for child in mine:
                assert child._cursor is not None
                with child._cursor.lock:
                    ended += child._cursor.count
                    bounds = child._cursor.bounds
                for bound in bounds:
                    bound.race.unregister(child._cursor)
                handed = digest(child._inputs)
                self._inputs.append(None if handed is None else ["child", handed])
            self._cursor.accrue(ended)
        self._children = [child for child in self._children if child not in mine]

    def _run_scoped(self, scope: Key, body: Callable[[], Any]) -> Any:
        """Durable `scoped(...)`: run `body` over a ctx that namespaces its checkpoints and
        events under `{scope};`: `_PrefixedCtx`, the same wrapper a gather branch rides.

        **The same handler, not a child.** A gather needs children because its branches run
        concurrently and each must carry its own meter subtotal to be folded confluently at the
        barrier. A scope is sequential (one body, no barrier, nothing to fold), so the meter,
        the budget and the layer stack simply continue, which is what a caller means by "run
        this part of my workflow under a namespace".

        Two pieces of state are saved and restored: the **ctx**, which is the scope itself, and
        the scope path. The **ordinals** are not: they belong to the handler, so a gather inside
        the scope takes the handler's next `gather:{g}` and a scope entered twice cannot name its
        gather the same both times. All three interpreters count this way, or a recorded key
        stops matching the replayed one.

        Nothing special is needed for a park: an await inside the body raises `SuspendTask`
        through this frame, the task replays from the top, and re-execution re-enters the scope
        and re-applies the prefix. That is the no-`call/cc` rule paying for itself: the scope
        is re-derived, never captured.
        """
        saved_ctx, saved_path = self.ctx, self._scope_path
        self.ctx = _PrefixedCtx(saved_ctx, scope_prefix(scope))
        self._scope_path = frame_path(saved_path, scope)
        try:
            # `_drive`, NOT `_run`: a scoped body's value flows back into a live generator in
            # this process, so it must stay a host-language object. `_run` serializes, because
            # it is the TASK-result boundary — and a `Deeper(...)` returned through it came back
            # as a dict, matching no arm of the drill's decision table and spinning the
            # trampoline forever. Caught only because a scoped body returned a dataclass; the
            # first conformance workflow returned ints, where the dump is invisible.
            return self._drive(body)
        finally:
            self.ctx, self._scope_path = saved_ctx, saved_path

    def _run_gather(self, branches: tuple[Callable[[], Any], ...]) -> list[Any]:
        """Durable gather: each branch runs through a child handler whose ctx namespaces its
        durable keys ``gather:{g},{i};`` (``{g}`` the gather's position in this workflow,
        ``{i}`` the branch), so checkpoints never collide with a sibling
        branch *or* with another same-shaped gather, and on replay each branch re-binds its
        own committed checkpoints by name (order-independent, per-branch crash-resume: a
        crash mid-gather keeps committed branch-steps and re-runs only the rest). Results
        join in branch index order.

        If the ctx advertises ``concurrent_safe`` (the SQLite engine's, or Absurd's
        ``ConcurrentAbsurdCtx``, whose write lock serializes commits while tool work runs
        lock-free), the branches run under structured concurrency — **tools
        overlap, writes serialize** (sequential consistency → a partial order on the
        ledger). Otherwise they run sequentially; the structural keying carries the
        durability either way.
        """
        g, abandon = self._position.next_gather(), threading.Event()
        n = len(branches)
        children = [self._branch_handler(g, i, n, abandon) for i in range(n)]
        try:
            if getattr(self.ctx, "concurrent_safe", False):
                slots = asyncio.run(self._gather_concurrent(children, branches, abandon))
            else:
                # Sequential round: parks and errors are values here too, so later branches
                # still run to their end before the barrier.
                slots = [branch_slot(children[i].run, thunk) for i, thunk in enumerate(branches)]
        except IncompleteJoin:
            raise  # a branch still runs, so nothing of it passes to this thread
        except BaseException:
            self._unregister(children)
            raise
        self._unregister(children)
        parked = any(isinstance(slot, BranchParked) for slot in slots)
        if (raised := barrier_errors(slots, parked=parked)) is not None:
            if self._shares and not parked:
                # The round completed, so what its branches spent before they raised is spent:
                # a workflow that catches the refusals goes on from it.
                for child in children:
                    self._meter = self._meter + child._meter
            raise raised
        if any(isinstance(slot, BranchStopped) for slot in slots):
            # A race loser holding this gather stopped inside it. The round completed, so its
            # siblings' spend is folded before the loser stops.
            for child in children:
                self._meter = self._meter + child._meter
            raise Stopping
        joined = self._join(g, slots)
        # The confluent barrier fold: each branch accrued into its OWN subtotal
        # (single-threaded within the branch), now summed into the parent in branch-INDEX
        # order, a pure function of the per-branch results, so the meter is
        # schedule-independent. Only a fully-completed round reaches here (`_join`
        # parks/raises on any parked branch), so a parked branch's partial subtotal is never
        # folded; it re-runs whole on resume and re-derives from the record.
        for child in children:
            self._meter = self._meter + child._meter
        return joined

    def _join(self, g: int, slots: list[Any]) -> list[Any]:
        """The round barrier's decision side: all-complete → the joined
        results; any park → the whole task parks on the LOWEST parked branch's
        wake condition, deterministically.

        A NESTED gather re-raises with the path-composed relative event name —
        only the top level re-arms. The top-level re-arm walks parked branches
        in ascending index and issues the run's ONE real engine await (or
        sleep): the first still-unsatisfied condition raises the engine's own
        park signal and the task parks; a condition already satisfied (the
        payload arrived mid-round or during an earlier branch's park) resolves
        and is frozen for replay, and the walk moves on. All satisfied → the
        wake race: the branches' values are recoverable only by replay (a
        parked branch must never re-run in-process; the occurrence counters
        would shift its committed checkpoint names), so ``repark`` re-queues
        the task with no attempt burned, falling back to ``GatherWakeRace``
        (the engine's retry) when the ctx lacks the capability or the repark
        returns without parking. Repark fires ONLY here, at the full-race
        fall-through: every parked branch has resolved, so each re-binds at
        its peek on every later replay and can never race on the SAME wake
        condition again. A branch's NEXT await can race the same gather again
        (a race is per await, not per branch), which is why the
        deterministic step name (`wake_race_on_event` / `wake_race_at_time`) carries
        the condition: each race is at most once per name, and the occurrence
        counters stay clean."""
        parked = [(i, s) for i, s in enumerate(slots) if isinstance(s, BranchParked)]
        if not parked:
            return slots
        if self._in_gather:
            i, bp = parked[0]
            frame = self._scope_path + gather_prefix(g, i)
            if bp.event is not None and bp.until is not None:  # a bounded wait: all three
                assert bp.name is not None
                raise _GatherPark(
                    event=bp.event.prefixed(frame),
                    until=bp.until,
                    name=bp.name.prefixed(frame),
                )
            if bp.event is not None:
                # `_scope_path` for the same reason `_branch_await` carries it: a park travels
                # outward as a VALUE, and each frame it crosses must re-add its own prefix or the
                # name arrives SHORT — and a short name is not a wrong wake, it is no wake at all,
                # because no emitter following the contract composes it. This arm is the
                # NESTED-gather sibling of that one, so it needs the frame path for the same
                # reason and is the arm most easily forgotten, having two frames to re-add.
                # One `prefixed` over both fragments: `_scope_path` is a frame path and
                # `gather:{g},{i};` is the gather grammar's segment, and neither is an identity
                # — building the PREFIX with an f-string is the render-backend position, while
                # applying it to `bp.event` is the composition, so that half takes the named
                # exit. Same bytes as the concatenation this replaced.
                raise _GatherPark(event=bp.event.prefixed(self._scope_path + gather_prefix(g, i)))
            raise _GatherPark(
                until=bp.until,
                name=None
                if bp.name is None
                else bp.name.prefixed(self._scope_path + gather_prefix(g, i)),
            )
        self._rearm(g, parked)
        # The wake race. _join re-arms only at top level, so self.ctx is the raw
        # (unprefixed) ctx here; repark is optional (getattr, peek_event's pattern).
        # The name puts `wake-race` in the SECOND segment — unforgeable: a top-level
        # author step may not start with `gather:` (op_key) and a branch step always
        # interposes an integer there (the prefix chain) — and carries the lowest
        # raced branch's wake CONDITION, so a later race of the same gather (a
        # branch's NEXT await) mints a fresh name instead of finding this one stale.
        repark = getattr(self.ctx, "repark", None)
        if callable(repark):
            i, bp = parked[0]
            # COMPOSED, not f-stringed. This was
            # `repark(f"{self._scope_path}gather:{g};wake-race:{i},{cond}")` — an identity built
            # by hand, which cost two things. It was invisible to `--key-registry` (a scan of
            # `compose_key` call sites), so the gate that would have caught a mis-translated
            # expectation could not see the key it was about; and the sleep arm spliced an
            # `isoformat()`, composing a name the grammar refuses. Both close here.
            if bp.event is not None and bp.until is not None:
                # By its record, not its event: two bounded waits on one event in one branch
                # race apart, where one name would find the first race's checkpoint stale.
                assert bp.name is not None
                name = wake_race_on_event(g, i, bp.name)
            elif bp.event is not None:
                name = wake_race_on_event(g, i, bp.event)
            else:
                assert bp.until is not None
                name = wake_race_at_time(g, i, bp.until)
            # `_scope_path` for the same reason every other name on this path carries it: two
            # same-ordinal gathers in DIFFERENT scopes would otherwise mint one race name, and the
            # second would find the first's step stale. Degrades to the documented
            # `GatherWakeRace` fallback rather than corrupting anything, which is why this was a
            # nit rather than a blocker, but it is the last name on the park
            # path that was still frame-blind.
            repark(name.prefixed(self._scope_path).stored())  # raises the park signal…
        self._unreplayed.unrecorded()  # the re-arm found events the round's peeks did not
        raise GatherWakeRace(  # …and returns only on the stale-checkpoint edge: still raise
            f"gather:{g}: every parked branch's wake condition was already satisfied "
            "at the re-arm; re-queueing so replay resolves the branches from the "
            "durable record (see GatherWakeRace)"
        )

    def _rearm(self, g: int, parked: list[tuple[int, BranchParked]]) -> None:
        """The top-level barrier's one real wait: each parked branch's condition in turn, until one
        is unsatisfied and the engine parks the task. It returns when every one is satisfied."""
        # The wait whose deadline woke this claim is re-armed FIRST. The run holds one wake, and
        # parking on any other wait first would overwrite it: that wait's timer would then be
        # lost, and a late event would answer it `Arrived` where the reference answers `Expired`.
        # An optional capability, read through the wrappers (`getattr`, `repark`'s pattern below).
        deadline_woke = getattr(self.ctx, "deadline_woke", None)
        woke = deadline_woke() if callable(deadline_woke) else None

        def armed_first(entry: tuple[int, BranchParked]) -> bool:
            i, bp = entry
            if woke is None or bp.event is None or bp.until is None:
                return False
            event = bp.event.prefixed(_PrefixedCtx(self.ctx, gather_prefix(g, i)).prefix)
            return event.stored() == woke  # spellings: a wake need not parse as a `Key`

        for i, bp in sorted(parked, key=lambda entry: not armed_first(entry)):
            branch_ctx = _PrefixedCtx(self.ctx, gather_prefix(g, i))
            if bp.event is not None and bp.until is not None:
                # A bounded wait: the engine's own call decides it, into the record the branch
                # reads (`_branch_await_until`). `await_until` frames the address and leaves the
                # record's name as given, so it gets the branch's name in full.
                assert bp.name is not None
                decided = bp.name.prefixed(branch_ctx.prefix)
                branch_ctx.await_until(bp.event, bp.until.timestamp(), decided)  # open → parks
            elif bp.event is not None:
                branch_ctx.await_event(bp.event)  # unsatisfied → the engine parks the task
            else:
                assert bp.until is not None
                branch_ctx.sleep_until(bp.until, name=self._sleep_name(bp.name))  # undue → parks

    async def _gather_concurrent(
        self,
        children: list[DurableHandler],
        branches: tuple[Callable[[], Any], ...],
        abandon: threading.Event,
    ) -> list[Any]:
        # Each branch drives in its own thread (its own child handler → its own meter subtotal),
        # so the lock-free tool work overlaps; the shared ctx's write-lock serializes the
        # commits. A branch's exception is its slot, so every branch finishes and the barrier
        # reports each branch's error. Joined in index order, never completion order.
        async with BranchThreads(len(children), abandon) as threads:
            return await every_branch(
                threads,
                (
                    partial(branch_slot, child.run, thunk)
                    for child, thunk in zip(children, branches, strict=True)
                ),
            )

    def _run_race(self, op: Race) -> Answer[Any]:
        """Durable race. The choice is read from the store first, with its horizon;
        absent, the batches decide and `RaceState.publish` saves it, and every loser's cursor is
        bounded by what the store returned. Branches run concurrently on a `concurrent_safe` ctx
        and in index order otherwise. At the barrier every branch's meter folds in index order, a
        stopped loser's included, and the endings are settled with a digest of each value ending's
        inputs: an incarnation whose branch was handed different inputs fails with `EndingLost`."""
        ctx = _race_capable(self.ctx)
        r = self._position.next_race()
        if self._fresh is None:
            self._fresh = _attempt_of(ctx).elided() == 1
        found, stored = ctx.peek_step(race_choice(r))
        state = RaceState(
            Choice.from_stored(stored) if found else None,
            dict(stored.get("horizon", {})) if found else {},
        )
        tree, abandon = self._stop.tree_lock(), threading.Event()
        n = len(op.branches)
        children = [self._racer(state, tree, r, i, n, abandon) for i in range(n)]
        for child in children:
            child._fresh = self._fresh and not found

        def choose(proposal: Choice) -> None:
            state.publish(proposal, lambda value: ctx.settle(race_choice(r), value))

        racing = Racing(
            want=op.want,
            branches=len(op.branches),
            run=lambda i: branch_slot(children[i].run, op.branches[i]),
            choose=choose,
            decided=lambda: state.box.current() is not None,
            enclosed=self._stop.now,
            tree=tree,
            deadline=deadline_of(op),
            abandon=abandon,
        )
        slots = self._race_round(racing, children, tree)
        if (diverged := _diverged(slots)) is not None:
            raise diverged
        if (choice := state.box.current()) is None:
            # An enclosing race's choice that stopped this race stops it whatever its branches
            # raised, as it stops every loser.
            if not self._stop.now() and (raised := race_errors(slots)) is not None:
                if op.deadline is not None:
                    self._unreplayed.unrecorded()  # a retry past the deadline answers `TimedOut`
                raise raised
            raise Stopping
        _mark_replayed_losers(children, slots)
        if (transient := transient_errors(slots, choice)) is not None:
            raise transient
        values = {i: slot for i, slot in enumerate(slots) if settled(slot) == "won"}
        saved = self._settle_endings(ctx, r, choice, slots, children)
        self._inputs.append(observed(["race", choice.stored(), saved]))
        return answer(choice, endings_from_stored(saved, values))

    def _report_raised(self, race: int, slots: list[Any]) -> None:
        """A loser that raised ends `Raised`, its error's text in the race's answer, and fails no
        task; a warning span carries the error to whoever reads telemetry."""
        if self._sink is None:
            return
        for branch, slot in enumerate(slots):
            match slot:
                case BranchRaised(error=error) if not all_refusals(error):
                    raised = type(error).__name__
                    event(
                        t"race {race} branch {branch} raised {raised}",
                        sink=self._sink,
                        level="warning",
                    )
                case _:
                    pass

    def _settle_endings(
        self, ctx: Any, r: int, choice: Choice, slots: list[Any], children: list[DurableHandler]
    ) -> list[dict[str, Any]]:
        """Race `r`'s endings as the store holds them, each value ending with a digest of its
        branch's inputs. A branch that ended with a value on an earlier attempt must reproduce
        it here from the same inputs, and every winner of the saved choice must end with a value
        here, or the race fails with `EndingLost`."""
        inputs = [digest(child._inputs) for child in children]
        replayed, saved = ctx.peek_step(race_endings(r))
        if lost := [i for i in choice.winners if settled(slots[i]) != "won"]:
            raise WinnerLost(lost[0])
        if not replayed:
            endings = [ending_of(i, slot, choice) for i, slot in enumerate(slots)]
            saved = ctx.settle(race_endings(r), stored_endings(endings, inputs))
            self._report_raised(r, slots)
        for i, raw in enumerate(saved):
            witness = raw.get("inputs_sha256")
            if raw["ending"] in ("won", "unchosen") and (
                settled(slots[i]) != "won"
                or witness != inputs[i]
                or (replayed and witness is None)
            ):
                raise EndingLost(
                    f"branch {i} ended with a value on an earlier attempt, and this attempt "
                    "handed it different inputs, or none it can verify"
                )
        return saved

    def _race_round(
        self, racing: Racing, children: list[DurableHandler], tree: threading.Lock
    ) -> list[Any]:
        """A race's branches run to its barrier, concurrently on a `concurrent_safe` ctx and in
        index order otherwise, then leave their races' live sets, and every branch's meter folds
        into this one in index order, a stopped loser's included. A run spawned with
        `cost.Feature.BUDGET_SHARES` folds a round that raised as well, a failed save of the
        choice among them, so a layer that goes on from the error keeps the spend the branches
        recorded, as it does a gather's raised round. A race whose barrier gave up on a branch
        still running unregisters and folds none: nothing of that branch passes to this
        thread."""
        try:
            slots = (
                asyncio.run(racing.concurrently())
                if getattr(self.ctx, "concurrent_safe", False)
                else racing.in_order()
            )
        except IncompleteJoin:
            raise
        except BaseException:
            self._leave_race(children, tree, fold=self._shares)
            raise
        self._leave_race(children, tree, fold=True)
        return slots

    def _leave_race(
        self, children: list[DurableHandler], tree: threading.Lock, *, fold: bool
    ) -> None:
        """A race's branches leave their races' live sets at its barrier, and with `fold` their
        spend folds into this meter. Inside a race branch their counts also accrue to this
        thread's cursor, as a gather's do."""
        if self._cursor is not None:
            self._unregister(children)
        else:
            with tree:
                for child in children:
                    assert child._cursor is not None
                    for bound in child._cursor.bounds:
                        bound.race.unregister(child._cursor)
        if fold:
            for spent in children:
                self._meter = self._meter + spent._meter

    def _racer(
        self,
        state: RaceState,
        tree: threading.Lock,
        r: int,
        i: int,
        n: int,
        abandon: threading.Event,
    ) -> DurableHandler:
        """Branch `i` of race `r`'s `n`, its handler's cursor registered in `state`."""
        child = self._child(race_prefix(r, i), NO_RACE, n, abandon)
        frame = getattr(child.ctx, "prefix", "")
        with tree:
            if child._cursor is None:
                child._cursor = Cursor(frame)
            state.register(child._cursor, i)
        child._stop = Stop((child._cursor.stopped,), tree)
        return child

    def _record_ledger(self, row: LedgerRow, writer: Writer | None) -> Any:
        # Append to the dedicated append-only ledger (idempotent by event_id);
        # ctx.step makes it skip on replay. Without a ledger writer the row is
        # just checkpointed.
        #
        # `ledger=None` is THE DURABLE NO-COMMIT MODE, not merely a test affordance — a
        # counterfactual runs this way, and it is why no `no_commit` op-layer exists. A layer
        # that answered this op without forwarding would skip the `ctx.step` entirely, collapsing
        # the checkpoint sequence and breaking the parity a fork's diff depends on; the same
        # applies to
        # `StoreArtifact`, whose checkpoint IS the artifact store pre-CAS. Here the checkpoint is
        # written and only the canonical append is suppressed — the guarantee a fork needs,
        # without the damage. The other half of counterfactual safety (stopping a world-mutating
        # TOOL) is `effective.sandbox.DryRun`; this seam does not cover it.
        if self.ledger is None:
            return _dump(row)
        fence = getattr(self.ctx, "ledger_fence", None)
        held = self.ledger.append(row, writer=writer, fence=fence)
        return _dump(row) if held is None else as_stored(dict(held))

    def _read_ledger(self, event_id: Key) -> dict[str, Any] | None:
        """The payload on record under `event_id`, refused without a ledger writer: the rows a
        run without one would read are on a ledger it does not hold."""
        if self.ledger is None:
            raise UnreadLedger(f"no ledger is held to read {event_id.display()!r}")
        held = self.ledger.read(event_id)
        return None if held is None else as_stored(dict(held))

    def _writer(self, placement: Key) -> Writer | None:
        """WHO is writing: the task, and the op's slot inside it (`_slot`), which for an op a
        layer yields is its own and not the wrapped op's.

        `None` when the task is missing: `task_id` is not on the `TaskContext`
        protocol — it is reachable by `getattr` on both engines (a `UUID` on SQLite, a `str` on
        the SDK) the same way `prefix` is, but a test double need not carry it. `None` reads as
        *unknown*, which the store's check allows; a guess would read as *known* and refuse a
        legitimate re-append.

        Attempt is deliberately absent even though the engines track it. Per TASK is the
        predicate precisely so a retry, which re-executes the same placement, stays permitted;
        including attempt would refuse the crash window this exists to allow."""
        task = getattr(self.ctx, "task_id", None)
        return None if task is None else Writer(task=str(task), placement=placement)
