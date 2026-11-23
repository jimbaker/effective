"""The Absurd engine: its driver, and the durable ctx `DurableHandler` drives on Postgres.

`AbsurdEngine` is the driver. `SdkCtx` adapts the Absurd SDK's `TaskContext` to the handler's ctx
protocol, and `ConcurrentAbsurdCtx` lets gather branches run concurrently over one task
connection. This is the
one module that reaches past the SDK's public surface. The public surface cannot read or write a
checkpoint without advancing the SDK's per-name step counter, so the sites below use the private
read and write, the claimed task row, and the queue's tables, at the version pinned in
`infra/absurd/PIN.txt`. Each private name the module reads is pinned against the installed SDK, so
an upgrade that moves one fails by name.
"""

import json
import math
import os
import threading
import weakref
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from types import MappingProxyType
from typing import TYPE_CHECKING, Any
from uuid import UUID

from pydantic_core import to_jsonable_python

from effective.cost import RecordedFormat, admitted
from effective.engines import REPARK_MARGIN, Failure, TaskFn, TaskSnapshot, TaskState, drain
from effective.handlers.base import Attempt
from effective.keys import Key
from effective.ops import DONE_EVENT_PARAM, RunFence, WaitOutcome, emitted_name, settled_wait
from effective.parked import ParkedTask, read_absurd_parked
from effective.permission import Governance, RootScope, refuse_an_unregistered_ruler
from effective.ruling import wire_payload
from effective.spawning import cancelled_payload

if TYPE_CHECKING:
    import psycopg


def queue_table(kind: str, queue: str) -> str:
    """Absurd's table for one kind of row in one queue, for ``{…:i}`` to quote as an identifier.

    | kind | holds              |
    |------|--------------------|
    | `c`  | checkpoints        |
    | `e`  | events             |
    | `r`  | runs               |
    | `t`  | tasks              |
    | `w`  | waits              |

    The vendored schema spells every one of them `{kind}_{queue}` (`infra/absurd/PIN.txt`), so
    the convention is written once here rather than at each site that reaches past the SDK.
    """
    return f"{kind}_{queue}"


def sdk_peek_step(sdk: Any, name: Key) -> tuple[bool, Any]:
    """Read a checkpoint through the SDK's cache and store, without its occurrence counter."""
    return _sdk_lookup(sdk, name.stored())


def _sdk_lookup(sdk: Any, checkpoint_name: str) -> tuple[bool, Any]:
    """The SDK's own checkpoint read, which `begin_step` makes after counting the name."""
    from absurd_sdk import _CHECKPOINT_NOT_FOUND

    raw = sdk._lookup_checkpoint(checkpoint_name)
    return (False, None) if raw is _CHECKPOINT_NOT_FOUND else (True, raw)


def sdk_settle(sdk: Any, name: Key, value: Any) -> Any:
    """Write `value` under `name` unless the store holds one, then return what the store holds.

    The write is `set_task_checkpoint_state`, fenced by the run's attempt: a run another worker's
    claim has failed raises there. The read-back goes to the store, never the SDK's cache, which
    `_persist_checkpoint` fills with the value it was handed."""
    found, stored = sdk_peek_step(sdk, name)
    if found:
        return stored
    sdk._persist_checkpoint(name.stored(), value)
    queue, task_id, checkpoint = sdk._queue_name, sdk._task["task_id"], name.stored()
    row = (
        sdk._conn.cursor()
        .execute(
            t"SELECT state FROM absurd.get_task_checkpoint_state({queue}, {task_id}, {checkpoint})"
        )
        .fetchone()
    )
    if row is None:
        raise LookupError(f"checkpoint {name.stored()!r} was written and then not found")
    return row[0]


LONGEST_SDK_TIMEOUT = 2**31 - 1
"""Seconds, the most psycopg binds as the `integer` that `absurd.await_event` takes.
`sdk_pin_the_park` writes the deadline itself over the park, so a longer wait still ends where the
workflow named it."""


def sdk_clock() -> float:
    """The SDK's clock in epoch seconds: the one its sleeps and remainders are measured by."""
    import absurd_sdk

    return absurd_sdk._get_current_time().timestamp()


def sdk_await_until(sdk: Any, name: Key, deadline: float, decided: Key) -> WaitOutcome[Any]:
    """Wait on the event and the clock together through the SDK, and answer once.

    ====================================  =====================================================
    the wait                              answer
    ====================================  =====================================================
    is settled                            what it settled, whatever has since
    is open, the SDK returns a payload    ``Arrived``, settled now
    is open, the SDK times out            ``Expired``, settled now
    is open, neither yet                  ``SuspendTask``, and the claim that follows decides
    ====================================  =====================================================

    The SDK takes a RELATIVE timeout and checkpoints an arrival; an expiry it records nowhere, so
    the expiry is settled here, under the same name the embedded engine settles, and a replay
    reads row one rather than waiting again.

    **The expiry also SPENDS the run's wake.** The SDK
    clears ``wake_event`` on the task dict it holds and raises before the statement that would
    clear the column, so the column goes on naming an event this run has already been woken for.
    A later ask of the same name then reaches ``absurd.await_event``'s resumed-due-to-timeout arm,
    which is keyed on the RUN's wake and answers `(false, null)`, and a workflow
    is told an arrival happened that nobody emitted. Settling first and clearing second is the
    order that survives a crash between them: the outcome is durable before the fact it rests on
    is discarded.

    The SDK's timeout is whole seconds relative to the claim, so the park it registers names an
    instant up to a second later than the workflow asked for. ``sdk_pin_the_park`` writes the
    deadline over it, **inside the transaction that registers the park**, because between the two
    the wait is live on an instant the workflow never named: an emit inside that interval takes
    the wait, writes the SDK's arrival checkpoint and deletes the row, and no later claim asks
    again. The interval is bounded by a worker's progress, not by a commit, so a pause or a death
    inside it is enough.

    Row two before row three is the reference's order and a park is where this one sits, so the
    SuspendTask is raised AFTER the commit rather than through it, which would roll the park back.
    """
    import absurd_sdk

    found, stored = sdk_peek_step(sdk, decided)
    if found:
        return settled_wait(stored)
    remaining = min(math.ceil(max(0.0, deadline - sdk_clock())), LONGEST_SDK_TIMEOUT)
    payload, parked = None, False
    try:
        # ONE transaction: the park and the deadline it ends at commit together or not at all.
        with sdk._conn.transaction():
            try:
                payload = sdk.await_event(name.stored(), timeout=remaining)
            except absurd_sdk.SuspendTask:
                sdk_pin_the_park(sdk, name, deadline)
                parked = True
    except absurd_sdk.TimeoutError:
        expired = settled_wait(sdk_settle(sdk, decided, ["expired"]))
        sdk_spend_wake(sdk, name)
        return expired
    if parked:
        raise absurd_sdk.SuspendTask
    return settled_wait(sdk_settle(sdk, decided, ["arrived", payload]))


def sdk_pin_the_park(sdk: Any, name: Key, deadline: float) -> None:
    """Write the workflow's deadline over the one ``absurd.await_event`` just registered.

    The SDK takes whole seconds, relative, so the park it registers ends at
    ``claim + ceil(deadline - claim)``. Two readers take that instant for the deadline and each
    turns a rounding into an answer.

    | the reader           | what it does with the instant                             |
    |----------------------|-----------------------------------------------------------|
    | ``absurd.emit_event``| deletes the waits it has passed, and WAKES the rest        |
    | ``absurd.claim_task``| claims the run when ``available_at`` arrives              |

    So an event landing inside the rounding answers a wait the embedded engine has expired, and
    a wait nothing answers sleeps on past the deadline it named. Both columns carry the same
    instant and both are written here.

    Written as an absolute ``timestamptz`` from the epoch seconds the workflow named, so the
    comparison the engine makes is between two readings of ITS clock; what is left of the old
    window is the gap between that clock and the caller's.

    **The caller runs this inside the park's own transaction**, and both reasons are the same
    interval read two ways. A wait live on the rounded instant takes an emit the deadline has
    passed, and nothing asks again, since `absurd.emit_event` writes the SDK's arrival checkpoint
    as it deletes the row. And `run_id` names a RUN, which outlives the claim that parked it: a
    later claim on the same run can settle that wait and park a second one on the same event, and
    this write would reach that one instead. Atomicity answers both, so the columns are addressed
    by the run alone.
    """
    run_id, event = sdk._task["run_id"], name.stored()
    w_tbl = queue_table("w", sdk._queue_name)
    r_tbl = queue_table("r", sdk._queue_name)
    cursor = sdk._conn.cursor()
    cursor.execute(
        t"UPDATE absurd.{w_tbl:i} SET timeout_at = to_timestamp({deadline}) "
        t"WHERE run_id = {run_id} AND event_name = {event}"
    )
    cursor.execute(
        t"UPDATE absurd.{r_tbl:i} SET available_at = to_timestamp({deadline}) "
        t"WHERE run_id = {run_id} AND wake_event = {event}"
    )


def sdk_spend_wake(sdk: Any, name: Key) -> None:
    """Clear the run's wake where it still names ``name``, which the SDK does only in memory.

    ``absurd.await_event`` reads ``r_{queue}.wake_event`` to decide whether this run resumed on
    its timeout, and that column belongs to the RUN while the question belongs to one ask. Left
    naming a spent event it answers every later ask of the name, with the null payload that arm
    returns.

    The name in the WHERE clause is defensive and no test needs it: the SDK raises its timeout
    only where ``wake_event`` already equals this name, and a run parks at most once per claim,
    so the column cannot be naming anything else by the time this runs. It costs one predicate to
    keep that reasoning out of the write."""
    run_id, event = sdk._task["run_id"], name.stored()
    r_tbl = queue_table("r", sdk._queue_name)
    sdk._conn.cursor().execute(
        t"UPDATE absurd.{r_tbl:i} SET wake_event = NULL "
        t"WHERE run_id = {run_id} AND wake_event = {event}"
    )
    sdk._task["wake_event"] = None


def sdk_deadline_woke(sdk: Any) -> str | None:
    """The stored name of the event whose wait's deadline woke this claim, or `None`.

    The SDK's own timeout test: the run's `wake_event` names the event and no payload came with
    the wake. An emit clears `wake_event` (`absurd.emit_event`), so an event's wake answers
    `None`, and a spent wake (`sdk_spend_wake`) does too. The text as stored, unparsed: the wake
    may be a task's own SDK wait under a name that is no `Key`, and a caller compares spellings."""
    task = sdk._task
    woke = task.get("wake_event")
    return woke if woke and task.get("event_payload") is None else None


def sdk_repark(sdk: Any, name: str) -> None:
    """Park so the task re-queues a margin ahead, burning no attempt (the optional `repark`
    capability in `TaskContext`'s docstring). Public SDK surface only: `sleep_until` checkpoints
    the wake time under `name`, schedules the run, and raises `SuspendTask`, the sleeping park.

    The margin is required: a wake time already passed makes the SDK return WITHOUT parking, and
    the caller falls through to `GatherWakeRace`. So does a `name` whose checkpoint already holds
    a passed wake time, which is why `name` must be deterministic, unforgeable by author step
    names, and touched at most once (`_join`'s condition-qualified names)."""
    sdk.sleep_until(name, sdk_clock() + REPARK_MARGIN)


class ClaimSteps:
    """The SDK's step handles for one claim, one per checkpoint name.

    `begin_step` counts the names it is handed and checkpoints a repeat as `name#2`, so each name
    is begun once per claim and its handle reused: a step forwarded again lands at the name it was
    given. A handle is kept as completed because `complete_step` leaves `done` unset and
    completing it again would overwrite the checkpoint.

    A done handle's value is kept as JSON text, written before the value is persisted, and each
    hit decodes it, as a read from the store would. So a value with no JSON form fails before
    anything is written, and a caller that changes a value it was handed changes nothing a later
    forward is served.

    One per SDK ctx, which is one per claim, so every adapter over a claim shares it. It holds no
    reference to the SDK ctx, which keys it weakly, so the entry ends with the claim."""

    def __init__(self) -> None:
        self._handles: dict[str, Any] = {}
        self._values: dict[str, str] = {}

    @classmethod
    def of(cls, sdk: Any) -> ClaimSteps:
        with _CLAIM_STEPS_LOCK:
            if (steps := _CLAIM_STEPS.get(sdk)) is None:
                steps = _CLAIM_STEPS[sdk] = cls()
            return steps

    def begin(self, sdk: Any, name: Key) -> Any:
        stored = name.stored()
        if (handle := self._handles.get(stored)) is None:
            handle = sdk.begin_step(stored)
            if handle.checkpoint_name != stored:
                raise RuntimeError(
                    f"the SDK checkpoints {stored!r} as {handle.checkpoint_name!r}: a step of "
                    "this name began in this claim outside this ctx"
                )
            self._handles[stored] = handle
            if handle.done:
                self._values[stored] = json.dumps(handle.state)
        return handle

    def complete(self, sdk: Any, handle: Any, value: Any) -> Any:
        text = json.dumps(value)
        # The SDK caches what it persists, so it gets its own copy and the caller keeps theirs.
        sdk.complete_step(handle, json.loads(text))
        self._values[handle.checkpoint_name] = text
        self._handles[handle.checkpoint_name] = replace(handle, done=True, state=None)
        return value

    def served(self, handle: Any) -> Any:
        """A done handle's value, decoded afresh."""
        return json.loads(self._values[handle.checkpoint_name])


_CLAIM_STEPS: weakref.WeakKeyDictionary[Any, ClaimSteps] = weakref.WeakKeyDictionary()
_CLAIM_STEPS_LOCK = threading.Lock()


class SdkCtx:
    """The adapter over the Absurd SDK's own ctx: the one place a `Key` becomes a `str` on the
    durable path.

    `TaskContext` is a structural Protocol, and the SDK's ctx satisfies it by duck-typing. But the
    SDK is a FOREIGN implementation that takes `str` and does string work on it: it composes
    `f"{name}#{count}"` for a repeated step name and `$awaitEvent:{name}` for an await, so a `Key`
    handed through renders its repr into a durable name. A psycopg dumper fixes the *binding* and
    cannot fix that, because the corruption happens in Python before any parameter is bound.

    So the boundary is named. This is the per-engine adapter pattern the bridges and
    `spawning.deliver` already use: our protocol says what OUR ctxs promise, and one small class
    translates at the edge of somebody else's library. `DurableHandler` wraps a raw SDK ctx
    automatically, so callers keep passing `ctx` straight through.

    **ARITY is part of the boundary too.** The SDK's `sleep_until(step_name, wake_at)` takes TWO
    arguments, while our `TaskContext` protocol, written to the SQLite shape, takes one; a
    one-argument forward makes every top-level durable sleep on Absurd raise `TypeError`, retry
    to death, and fail the task. A durable sleep *inside a gather* routes to `_branch_sleep`,
    which compares its wake time to the ctx's clock and sleeps nothing, so only a top-level sleep
    reaches this method.
    `ConcurrentAbsurdCtx.sleep_until` makes the same call.
    """

    speaks_sdk_text = True
    """Declares that THIS class converts `Key` -> `str` for the vendored SDK.

    Read by `_adapt_ctx`, which stops descending here: a second converter beneath one of these
    receives a `str` and fails on `.stored()`. Declared at the definition site, so a new adapter
    announces itself and the walk stays a decision table over a property of the class."""

    def __init__(self, ctx: Any) -> None:
        self._ctx = ctx
        self._steps = ClaimSteps.of(ctx)
        self._spawned: Mapping[str, Any] | None = None

    @property
    def ledger_fence(self) -> RunFence:
        """The claimed run, which a ledger append from this ctx is fenced by."""
        return sdk_ledger_fence(self._ctx)

    def step(self, name: Key, thunk: Callable[[], Any], /) -> Any:
        handle = self._steps.begin(self._ctx, name)
        if handle.done:
            return self._steps.served(handle)
        return self._steps.complete(self._ctx, handle, thunk())

    def await_event(self, name: Key, /) -> Any:
        # `.stored()` at the SDK boundary, as `step` does: below this line is the vendored SDK,
        # which speaks text.
        return self._ctx.await_event(name.stored())

    def await_until(self, name: Key, deadline: float, decided: Key, /) -> WaitOutcome[Any]:
        return sdk_await_until(self._ctx, name, deadline, decided)

    def sleep_until(self, when: datetime, /, *, name: Key) -> None:
        # Two args: the SDK wants an explicit step name (its wake-time checkpoint) first, and
        # `.stored()` at that boundary, as `step` and `await_event` do. Below this line is the
        # vendored SDK, which f-strings what it is given; a `Key` handed through would render its
        # repr into a durable name.
        return self._ctx.sleep_until(name.stored(), when)

    def clock(self) -> float:
        return sdk_clock()

    def peek_step(self, name: Key, /) -> tuple[bool, Any]:
        return sdk_peek_step(self._ctx, name)

    def settle(self, name: Key, value: Any, /) -> Any:
        return sdk_settle(self._ctx, name, value)

    def deadline_woke(self) -> str | None:
        return sdk_deadline_woke(self._ctx)

    def repark(self, name: str, /) -> None:
        sdk_repark(self._ctx, name)

    @property
    def attempt(self) -> Attempt:
        return sdk_attempt(self._ctx)

    def recorded_format(self) -> RecordedFormat:
        """Read from the stored params, as `SqliteTaskContext.recorded_format` is."""
        return RecordedFormat.from_params(self.recorded_params())

    def recorded_params(self) -> Mapping[str, Any]:
        """Read once, as `SqliteTaskContext.recorded_params` is."""
        if self._spawned is None:
            self._spawned = sdk_params(self._ctx)
        return self._spawned

    def emit_event(self, name: str | Key, payload: Any, /) -> None:
        wire = emitted_name(name).stored()
        return self._ctx.emit_event(wire, wire_payload(wire, payload))

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._ctx, attr)


@dataclass(frozen=True, slots=True)
class SdkClaim:
    """The run an SDK ctx claimed, and the connection and queue it claimed it on."""

    task_id: str
    run_id: str
    attempt: Attempt
    params: Mapping[str, Any]
    conn: psycopg.Connection[Any]
    queue: str


DAY = 86400.0


def retry_delay(strategy: Any, attempt: int) -> float:
    """The seconds a retry after attempt `attempt` waits under `strategy`, as
    `absurd.retry_delay_seconds` computes them.

    | strategy      | waits                                                          |
    |---------------|----------------------------------------------------------------|
    | `fixed`       | its base, 60 when absent or null                               |
    | `exponential` | base * factor ** (attempt - 1), capped at `max_seconds`; the  |
    |               | base 30, the factor 2 and the cap a day when absent or null    |
    | anything else | none                                                           |

    A strategy whose numbers the SQL cannot read ends the task with no retry, so it waits none."""

    def number(field: str, absent: float) -> float:
        value = strategy.get(field)
        return absent if value is None else float(value)

    match strategy:
        case {"kind": "fixed"}:
            try:
                return number("base_seconds", 60)
            except ValueError:
                return 0.0
        case {"kind": "exponential"}:
            try:
                base, factor = number("base_seconds", 30), number("factor", 2)
                cap = number("max_seconds", DAY)
            except ValueError:
                return 0.0
            if base == 0:
                return 0.0
            try:
                return min(base * factor ** max(attempt - 1, 0), cap)
            except OverflowError:
                return 0.0 if factor < 1 else cap
        case _:
            return 0.0


def retry_waits(strategy: Any, attempt: int = 1) -> bool:
    """Whether a retry after attempt `attempt` waits before it runs under `strategy`."""
    return retry_delay(strategy, attempt) > 0


def sdk_ledger_fence(ctx: Any) -> RunFence:
    """The run an SDK ctx claimed, as the fence a ledger append from it runs under."""
    return RunFence(queue=ctx._queue_name, run_id=UUID(str(ctx._task["run_id"])))


def sdk_claim(ctx: Any) -> SdkClaim:
    """Read the claim the SDK keeps on its private `_task`, `_conn` and `_queue_name`, which no
    public surface carries."""
    claimed = ctx._task
    return SdkClaim(
        task_id=claimed["task_id"],
        run_id=claimed["run_id"],
        attempt=Attempt(
            number=claimed["attempt"],
            limit=claimed["max_attempts"],
            delayed=retry_waits(claimed["retry_strategy"], claimed["attempt"]),
        ),
        params=claimed["params"],
        conn=ctx._conn,
        queue=ctx._queue_name,
    )


def read_absurd_params(conn: Any, task_id: Any, queue: str) -> dict[str, Any]:
    """The params `task_id` was spawned with, as the queue's tasks table holds them."""
    tasks = queue_table("t", queue)
    row = (
        conn.cursor()
        .execute(t"SELECT params FROM absurd.{tasks:i} WHERE task_id = {task_id}")
        .fetchone()
    )
    if row is None:
        raise LookupError(f"no task {task_id} in queue {queue} to read params from")
    return row[0]


def claimable_runs(
    conn: Any, queue: str, *, task_name: str | None = None, at: datetime | None = None
) -> int:
    """The runs on `queue` a worker could claim at `at`, the server's `now()` when absent, and
    of `task_name` alone when it is given.

    The predicate is the candidate query of the engine's claim, `state in ('pending',
    'sleeping') and available_at <= now` (`absurd.sql`). A run whose durable sleep has come due is
    `sleeping` with a past `available_at` and counts; a future retry and an event park, whose
    `available_at` is `infinity`, do not. The claim first sweeps runs whose lease expired, so a
    dead worker's run counts once a claim has retried it."""
    runs, tasks = queue_table("r", queue), queue_table("t", queue)
    row = conn.execute(
        t"SELECT count(*) FROM absurd.{runs:i} r JOIN absurd.{tasks:i} t USING (task_id) "
        t"WHERE r.state IN ('pending', 'sleeping') "
        t"AND r.available_at <= coalesce({at}::timestamptz, now()) "
        t"AND ({task_name}::text IS NULL OR t.task_name = {task_name})"
    ).fetchone()
    return row[0]


def sdk_params(sdk: Any) -> Mapping[str, Any]:
    """The params an SDK ctx's task was spawned with, read from the store: the claim's own params
    are the dict handed to the task body, which the body can change."""
    claim = sdk_claim(sdk)
    return MappingProxyType(read_absurd_params(claim.conn, claim.task_id, claim.queue))


def sdk_signals() -> tuple[type[Exception], ...]:
    """The SDK's exceptions that end a walk: a park, a cancel, and a run already failed."""
    try:
        import absurd_sdk
    except ImportError:  # pragma: no cover - the SDK is a declared dependency
        return ()

    return (absurd_sdk.SuspendTask, absurd_sdk.CancelledTask, absurd_sdk.FailedTask)


def sdk_attempt(ctx: Any) -> Attempt:
    """The attempt an SDK ctx claimed its run as."""
    return sdk_claim(ctx).attempt


def _adapt_ctx(ctx: Any) -> Any:
    """Wrap a raw Absurd SDK ctx in `SdkCtx`, **at whatever depth it sits**.

    An `isinstance` against the SDK's class rather than a duck-check: the question is "is this
    somebody else's ctx?", and the SDK type asks it directly. Imported lazily, matching the
    module's existing SDK touch, so a SQLite-only process never pays for it.

    **It scans the whole wrapper stack.** A caller may build a wrapper stack over a raw SDK ctx
    and pass the STACK: the outermost object is one of ours, and the raw SDK ctx underneath would
    receive our `Key` step names, which the vendored SDK f-strings into
    `Key(_parsed=ParsedKey(terms=(...)), _scope=None)#2`, a REPR committed to a durable name. A
    SQLite ctx needs no adapter, so a SQLite run stays green whether or not the stack is adapted.

    So this is a **decision table over the ctx chain**: four arms, exhausted by a wildcard, so
    "what happens to a node I did not think of" has a written answer instead of a fall-through.

    **The table is bounded by what it scans.** It descends by the `_ctx` attribute, read from the
    INSTANCE dict so a wrapper's `__getattr__` delegation cannot make it look one level too deep,
    and via `getattr(node, "__dict__", {})` rather than `vars()`, because `vars()` RAISES on an
    object without a `__dict__` and a guard on the wildcard arm that can raise is not a total
    table. Every wrapper here uses that attribute name; one that named its inner ctx something
    else would be invisible, so the backstop is a measurement over the STORE
    (`tests/test_durable_name_conformance.py`), which no attribute name bounds."""
    try:
        from absurd_sdk import TaskContext as SdkTaskContext
    except ImportError:  # pragma: no cover - the SDK is a declared dependency
        return ctx

    def adapt(node: Any) -> Any:
        """The decision table, one arm per kind of node, total by its wildcard.

        Four cases exhaust what a ctx can be at any depth, and reading them in order IS the
        argument: stop at anything that already speaks SDK text, adapt the foreign ctx, descend
        through one of ours, and leave anything else alone.

        **The first arm reads a declared property**, `speaks_sdk_text`, which `SdkCtx` and
        `ConcurrentAbsurdCtx` set at their own definitions. Descending past an adapter that
        converts to text itself converts twice and fails with `'str' object has no attribute
        'stored'`. A declaration is bounded by what announces itself, and a new adapter that
        forgets to declare fails loudly on its first duplicate step."""
        match node:
            case _ if getattr(node, "speaks_sdk_text", False):
                return node  # already an SDK adapter: a second one beneath it would convert twice
            case SdkTaskContext():
                return SdkCtx(node)  # the foreign ctx: THIS is the boundary
            case _ if (inner := getattr(node, "__dict__", {}).get("_ctx")) is not None:
                node._ctx = adapt(inner)  # one of ours: rebuild the link beneath it
                return node
            case _:
                return node  # nothing foreign beneath (a SQLite ctx, or a leaf of our own)

    return adapt(ctx)


class ConcurrentAbsurdCtx:
    """Wraps an Absurd ctx so ``gather`` branches run concurrently: **parallel tools,
    serialized writes**.

    Uses the SDK's *public* ``begin_step``/``complete_step`` split: the checkpoint read and
    the checkpoint write are taken under ``write_lock``, but the step's ``thunk`` (the
    tool/domain work) runs **lock-free**, so branch tools overlap while their commits
    serialize on the one task connection. No extra connections. Every private read goes
    through the module's ``sdk_*`` helpers or ``peek_event``, under the write lock wherever
    it touches the connection. The single
    coarse lock is the same simplifying bet as CPython's GIL: it is held only around the
    cheap write and released during the I/O (the LLM/tool call) that dominates the latency,
    so it is near-free for the I/O-bound workloads gather fans out. (For *write*-bound fan-out
    it would serialize, like the GIL on CPU-bound threads; that case wants a connection per
    branch.) ``concurrent_safe`` tells the handler it may fan branches out.
    """

    speaks_sdk_text = True
    """This class converts `Key` -> `str` for the SDK itself (see its `.stored()` calls below), so
    `_adapt_ctx` must NOT insert an `SdkCtx` beneath it: the double conversion fails with
    `'str' object has no attribute 'stored'`."""

    def __init__(self, ctx: Any, write_lock: threading.Lock | None = None) -> None:
        self._ctx = ctx
        self.write_lock = write_lock or threading.Lock()
        self.concurrent_safe = True
        self._steps = ClaimSteps.of(ctx)
        self._spawned: Mapping[str, Any] | None = None

    @property
    def ledger_fence(self) -> RunFence:
        """The claimed run, which a ledger append from this ctx is fenced by."""
        return sdk_ledger_fence(self._ctx)

    def step(self, name: Key, thunk: Callable[[], Any], /) -> Any:
        with self.write_lock:
            handle = self._steps.begin(self._ctx, name)
        if handle.done:
            return self._steps.served(handle)
        rv = thunk()  # lock-free: tool work overlaps across branches
        with self.write_lock:
            return self._steps.complete(self._ctx, handle, rv)

    def await_event(self, name: Key, /) -> Any:
        with self.write_lock:
            return self._ctx.await_event(name.stored())

    def await_until(self, name: Key, deadline: float, decided: Key, /) -> WaitOutcome[Any]:
        with self.write_lock:
            return sdk_await_until(self._ctx, name, deadline, decided)

    def peek_event(self, name: Key, /) -> tuple[bool, Any]:
        """Whether `name` has arrived, without suspending: the gather branch's probe.

        The public `await_event` cannot serve: it counts the name, and an unsatisfied await
        marks the run sleeping and allows one await per run. So this reads the await's
        checkpoint, then the queue's events table, and freezes a delivered payload into the
        checkpoint the SDK's own `await_event` would commit, so replay binds it even if the
        event is emitted again.
        """
        # The SDK's await checkpoint name, in its `$`-prefixed grammar: `SdkCtx.await_event`
        # hands the SDK `name.stored()`, so the name it commits is built from that text.
        step_name = f"$awaitEvent:{name.stored()}"
        with self.write_lock:
            found, raw = _sdk_lookup(self._ctx, step_name)
            if found:
                return True, raw
            # Delivered but never awaited: read the queue's events table (emit_event
            # upserts a non-NULL payload; NULL is the "not emitted" sentinel row).
            e_tbl = queue_table("e", self._ctx._queue_name)
            cursor = self._ctx._conn.cursor()
            cursor.execute(
                t"SELECT payload FROM absurd.{e_tbl:i} "
                t"WHERE event_name = {name.stored()} AND payload IS NOT NULL"
            )
            row = cursor.fetchone()
            if row is None:
                return False, None
            payload = row[0]
            self._ctx._persist_checkpoint(step_name, payload)  # freeze for replay
            return True, payload

    def sleep_until(self, when: datetime, /, *, name: Key) -> None:
        # The SDK's sleep_until takes an explicit step name first (its wake-time checkpoint);
        # `.stored()` at that boundary, as in `SdkCtx.sleep_until`.
        with self.write_lock:
            return self._ctx.sleep_until(name.stored(), when)

    def clock(self) -> float:
        return sdk_clock()

    def peek_step(self, name: Key, /) -> tuple[bool, Any]:
        with self.write_lock:
            return sdk_peek_step(self._ctx, name)

    def settle(self, name: Key, value: Any, /) -> Any:
        with self.write_lock:
            return sdk_settle(self._ctx, name, value)

    def deadline_woke(self) -> str | None:
        return sdk_deadline_woke(self._ctx)

    @property
    def attempt(self) -> Attempt:
        return sdk_attempt(self._ctx)

    def recorded_format(self) -> RecordedFormat:
        """Read from the stored params, as `SqliteTaskContext.recorded_format` is."""
        return RecordedFormat.from_params(self.recorded_params())

    def recorded_params(self) -> Mapping[str, Any]:
        """Read once, as `SqliteTaskContext.recorded_params` is."""
        with self.write_lock:
            if self._spawned is None:
                self._spawned = sdk_params(self._ctx)
            return self._spawned

    def emit_event(self, name: str | Key, payload: Any, /) -> None:
        """Emit an event from inside a running task, under the write lock like every other
        write on this connection (a child answering its parent while its own gather branches
        commit must not race them).

        No destination argument, on either engine: events are queue-global, keyed by name alone,
        so the name IS the address. Both engines' signatures are `(name, payload)`, so a green
        SQLite test cannot assert an isolation the deployed engine lacks, and
        `effective.spawning.deliver` is a single call rather than a branch."""
        wire = emitted_name(name).stored()
        with self.write_lock:
            self._ctx.emit_event(wire, wire_payload(wire, payload))

    def repark(self, name: str, /) -> None:
        with self.write_lock:
            sdk_repark(self._ctx, name)

    def __getattr__(self, attr: str) -> Any:
        # Read-only attribute delegation (e.g. concurrent_safe, task_id). Writes go through the
        # locked methods above, and nothing on the gather path reaches the ctx by another route,
        # so this delegation never bypasses the write lock.
        return getattr(self._ctx, attr)


_ADMISSIONS: dict[tuple[int, str], tuple[psycopg.Connection[Any], threading.Lock]] = {}
"""Each process's admission connection by database. Keyed by the process too: a forked child
inherits its parent's entries, whose connection and lock are the parent's, and opens its own;
the parent's are left alone, since closing one from the child would end the parent's session."""

_ADMISSIONS_GUARD = threading.Lock()


def _reguard() -> None:
    global _ADMISSIONS_GUARD
    _ADMISSIONS_GUARD = threading.Lock()


# A child forked while another thread held the guard would wait on it forever.
os.register_at_fork(after_in_child=_reguard)


def _admission(dsn: str) -> tuple[psycopg.Connection[Any], threading.Lock]:
    """The connection this process admits tasks and sets roots on for `dsn`, and the lock that
    takes turns on it: one per process and database however many engines the process holds,
    and apart from the SDK's, whose transactions a worker holds while its task runs. A
    connection that closed is opened again.

    Its transactions are READ COMMITTED whatever the database defaults to, so the root an
    admission reads after its lock is granted is the one committed when it was: a snapshot taken
    before the wait, as REPEATABLE READ takes, would read the revision the lock waited out."""
    import psycopg

    key = (os.getpid(), dsn)
    with _ADMISSIONS_GUARD:
        match _ADMISSIONS.get(key):
            case (conn, lock) if not conn.closed:
                return conn, lock
            case _:
                conn = psycopg.connect(dsn, autocommit=True)
                conn.isolation_level = psycopg.IsolationLevel.READ_COMMITTED
                _ADMISSIONS[key] = (conn, threading.Lock())
                return _ADMISSIONS[key]


def _root_on(conn: psycopg.Connection[Any], queue: str) -> RootScope | None:
    """The root in force on `queue`, read on `conn`, `None` when the queue holds none."""
    newest = conn.execute(
        t"SELECT revision, governance FROM root_scope WHERE queue = {queue} "
        t"ORDER BY revision DESC LIMIT 1"
    ).fetchone()
    if newest is None:
        return None
    revision, stored = newest
    return RootScope(revision=revision, governance=Governance.model_validate(stored))


CLAIM_TIMEOUT_SECONDS = 120
"""How long a claim holds a task before another worker may take it, the SDK's default."""


class AbsurdEngine:
    """The Absurd driver: an engine on Postgres that this process can also drive batch by batch.

    Built on `absurd_worker`, so a task failed for good is reported and delivered to its parent as
    on SQLite. Ids are `UUID`s and snapshots are `TaskSnapshot`s, as SQLite's are. The SDK loads
    in the constructor, so a process importing this module, as the handler does, loads none."""

    def __init__(self, dsn: str, *, queue: str = "default", default_max_attempts: int = 5) -> None:
        from effective.absurd_worker import absurd_worker

        self.app = absurd_worker(dsn, queue_name=queue, default_max_attempts=default_max_attempts)
        self.dsn = dsn
        self.queue = queue
        self._reader: psycopg.Connection[Any] | None = None
        self._closed = False

    def _reads(self) -> psycopg.Connection[Any]:
        """The connection the driver reads the queue's tables on, opened on first use."""
        import psycopg

        if self._closed:
            raise RuntimeError("the engine is closed")
        if self._reader is None:
            self._reader = psycopg.connect(self.dsn, autocommit=True)
        return self._reader

    def register_task(
        self, name: str, *, default_max_attempts: int | None = None
    ) -> Callable[[TaskFn], TaskFn]:
        """Register the body of the task `name`. Its result reaches the SDK as plain JSON, through
        the substrate's one serde policy, inside the attempt."""
        register = self.app.register_task(name, default_max_attempts=default_max_attempts)

        def deco(fn: TaskFn) -> TaskFn:
            register(lambda params, ctx: to_jsonable_python(fn(params, ctx)))
            return fn

        return deco

    def spawn(
        self,
        name: str,
        params: dict[str, Any],
        max_attempts: int | None = None,
        *,
        idempotency_key: str | None = None,
        queue: str | None = None,
        retry_strategy: Any = None,
    ) -> UUID:
        """Enqueue a task on `queue`, this engine's by default, which another process may be the
        one to run, stamped with the root that queue holds in force.

        The read and the insert are one transaction on the process's admission connection
        (`_admission`), under a shared lock on the queue's root that `set_root` takes exclusively:
        a task is stamped with the root in force when it is inserted, and a worker's transaction
        on the SDK's connection holds neither. The insert is the SDK's own `absurd.spawn_task`,
        with the options its `spawn` prepares; the SDK's `before_spawn` hook, which this engine
        does not set, is not run."""
        if max_attempts is not None and max_attempts < 1:
            raise ValueError(f"a task runs at least once; max_attempts was {max_attempts}")
        from psycopg.types.json import Jsonb

        actual_queue, options = self.app._prepare_spawn(
            name,
            max_attempts=max_attempts,
            retry_strategy=retry_strategy,
            queue=queue or self.queue,
            idempotency_key=idempotency_key,
        )
        conn, lock = _admission(self.dsn)
        with lock, conn.transaction():
            # Shared with every admission, exclusive to a revision (`set_root`).
            conn.execute(
                t"SELECT pg_advisory_xact_lock_shared("
                t"hashtextextended('effective.root_scope:' || {actual_queue}, 0))"
            )
            stamped = to_jsonable_python(admitted(params, root=_root_on(conn, actual_queue)))
            ((task_id,),) = conn.execute(
                t"SELECT task_id FROM absurd.spawn_task("
                t"{actual_queue}, {name}, {Jsonb(stamped)}, {Jsonb(options)})"
            ).fetchall()
        return UUID(str(task_id))

    def set_root(self, governance: Governance, *, by: str) -> RootScope:
        """Put `governance` in force over every run this queue admits from now on, as the next
        revision of its root, set by `by`. A run already inserted keeps the root it carries."""
        from psycopg.types.json import Jsonb

        stored = Jsonb(governance.model_dump(mode="json"))
        conn, lock = _admission(self.dsn)
        with lock, conn.transaction():
            conn.execute(
                t"SELECT pg_advisory_xact_lock("
                t"hashtextextended('effective.root_scope:' || {self.queue}, 0))"
            )
            ((revision,),) = conn.execute(
                t"INSERT INTO root_scope (queue, revision, governance, set_by) "
                t"SELECT {self.queue}, coalesce(max(revision), 0) + 1, {stored}, {by} "
                t"FROM root_scope WHERE queue = {self.queue} RETURNING revision"
            ).fetchall()
        return RootScope(revision=revision, governance=governance)

    def root(self) -> RootScope | None:
        """The root in force over the runs this queue admits, `None` when it holds none."""
        conn, lock = _admission(self.dsn)
        with lock:
            return _root_on(conn, self.queue)

    def emit_event(self, name: str | Key, payload: Any) -> None:
        """Deliver an event from outside a run. A ruling by someone the root in force does not
        register is `Unregistered`; a revision appended between the read and the emit applies
        from the next ruling."""
        wire = emitted_name(name).stored()
        stored = to_jsonable_python(wire_payload(wire, payload))
        refuse_an_unregistered_ruler(self.root(), payload)
        self.app.emit_event(wire, stored)

    def cancel(self, task_id: UUID) -> None:
        """Cancel a task that has not finished, and deliver `Cancelled` to the parent that spawned
        it. A running attempt's next write raises the SDK's cancel; an event the attempt emitted
        first stands."""
        tasks = queue_table("t", self.queue)
        reads = self._reads()
        if (
            reads.execute(t"SELECT 1 FROM absurd.{tasks:i} WHERE task_id = {task_id}").fetchone()
            is None
        ):
            raise LookupError(f"no task {task_id}")
        self.app.cancel_task(str(task_id))
        row = reads.execute(
            t"SELECT params FROM absurd.{tasks:i} "
            t"WHERE task_id = {task_id} AND state = 'cancelled'"
        ).fetchone()
        if row is not None and DONE_EVENT_PARAM in row[0]:
            done = row[0][DONE_EVENT_PARAM]
            self.app.emit_event(done, wire_payload(done, cancelled_payload()))

    def fetch_task_result(self, task_id: UUID) -> TaskSnapshot | None:
        """The task's snapshot. Absurd calls a task parked on an event `sleeping`, as it does one
        sleeping until a time; its latest run's wake event tells them apart, as on SQLite."""
        match self.app.fetch_task_result(str(task_id)):
            case None:
                return None
            case snapshot:
                state = TaskState(snapshot.state)
                if state is TaskState.SLEEPING and self._awaits_an_event(task_id):
                    state = TaskState.WAITING
                return TaskSnapshot(state, snapshot.result, sdk_failure(snapshot.failure))

    def _awaits_an_event(self, task_id: UUID) -> bool:
        runs, tasks = queue_table("r", self.queue), queue_table("t", self.queue)
        return (
            self._reads()
            .execute(
                t"SELECT 1 FROM absurd.{runs:i} r "
                t"JOIN absurd.{tasks:i} t ON t.last_attempt_run = r.run_id "
                t"WHERE t.task_id = {task_id} AND r.state = 'sleeping' "
                t"AND r.wake_event IS NOT NULL"
            )
            .fetchone()
            is not None
        )

    def parked(self) -> tuple[ParkedTask, ...]:
        return read_absurd_parked(self._reads(), queue=self.queue)

    def work_batch(self) -> bool:
        """Claim and run one task. Returns False when nothing is claimable."""
        claimed = self.app.claim_tasks(batch_size=1, claim_timeout=CLAIM_TIMEOUT_SECONDS)
        for task in claimed:
            self.app._execute_task(task, CLAIM_TIMEOUT_SECONDS)
        return bool(claimed)

    def run_until_result(self, task_id: UUID, max_batches: int = 64) -> TaskSnapshot | None:
        return drain(self.fetch_task_result, self.work_batch, task_id, max_batches)

    def close(self) -> None:
        self._closed = True
        if self._reader is not None:
            self._reader.close()
        self.app.close()


def sdk_failure(record: Any) -> Failure | None:
    """The SDK's failure record as a `Failure`: its error's name, and the traceback the SDK
    rendered, which names the type and the notes beside it, else its message. A name the engine
    wrote itself, as `$ClaimTimeout` for a lease that ran out, names no type."""
    match record:
        case None:
            return None
        case {"name": str(kind), "message": str(text)} if kind.startswith("$"):
            return Failure(None, text)
        case {"name": str(kind), "traceback": str(rendered)}:
            return Failure(kind, rendered)
        case {"name": str(kind), "message": str(text)}:
            return Failure(kind, text)
        case {"message": str(text)}:
            return Failure(None, text)
        case _:
            return Failure(None, json.dumps(record))
