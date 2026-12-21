"""The applicative combinator `gather` on the recording/replay core.

`gather` is an effect (`yield from gather([b0, b1, ...])`), not a host-language
helper. RecordingHandler runs the branches under structured concurrency
(`BranchThreads`), joins them in **branch order** (never completion order), and
records each branch's LEAF ops keyed by their `gather:{g},{i};` path (the gather itself
is pure structure, with no entry of its own). ReplayHandler
re-runs the branch generators sequentially, feeding each leaf its recorded result and
reconstructing the aggregated join: the same re-execution model the durable handler uses.
These tests pin those semantics.
"""

import threading
import time
from collections.abc import Callable, Mapping
from datetime import date
from functools import partial
from typing import Any, assert_type

import pytest
from test_race_shapes import until

from effective import Effect
from effective.api import append_ledger, await_event, call_tool, gather
from effective.cost import NEWEST_FORMAT, RecordedFormat, admitted
from effective.handlers.durable import DurableHandler
from effective.handlers.recording import RecordingHandler, Suspended
from effective.handlers.replay import ReplayHandler
from effective.keys import Key
from effective.ops import LedgerRow, leaves

RESPONSES = {"tool:b0": 100, "tool:b1": 200, "tool:b2": 300}


class _SeqCtx:
    """A non-durable, non-concurrent ctx: a step runs its thunk inline. No `concurrent_safe`
    attribute, so the durable handler runs gather branches SEQUENTIALLY (L5's sequential mode)."""

    def recorded_format(self) -> RecordedFormat:
        return NEWEST_FORMAT

    def recorded_params(self) -> Mapping[str, Any]:
        return admitted({}, root=None)

    def step(self, name: Key, thunk: Callable[[], Any]) -> Any:
        return thunk()

    def await_event(self, name: Key) -> Any:
        raise NotImplementedError

    def sleep_until(self, when: Any, *, name: Key | None = None) -> None:
        raise NotImplementedError

    def clock(self) -> float:
        return time.time()


class _RaiseDomain:
    def run(self, op: Any) -> Any:
        if getattr(op, "name", None) == "boom":
            raise ValueError("branch boom")
        return "ok"


def _branch(
    name: str,
    counter: list[str],
    done: list[str] | None = None,
    *,
    waits: threading.Event | None = None,
    sets: threading.Event | None = None,
):
    """A thunk-returning factory: one tool op, its body run in a thread of its own.

    `counter` records that the body started and `done` that it finished. The body finishes once
    `waits` is set, and sets `sets` as it does."""

    def thunk():
        counter.append(name)
        if waits is not None:
            until(waits)
        if done is not None:
            done.append(name)
        if sets is not None:
            sets.set()
        v = yield from call_tool(name, {}, int)
        return (name, v)

    return thunk


def test_gather_joins_results_in_branch_order_not_completion_order():
    """The join is by branch index, and the branches ran concurrently: b0 finishes only once b1
    has, which a serialized gather cannot do, since b1 would not start until b0 ended."""
    counter: list[str] = []
    done: list[str] = []
    b1_done = threading.Event()

    def parent():
        return (
            yield from gather(
                [
                    _branch("b0", counter, done, waits=b1_done),
                    _branch("b1", counter, done, sets=b1_done),
                ]
            )
        )

    result = RecordingHandler(responses=RESPONSES).run(parent)

    assert result == [("b0", 100), ("b1", 200)]  # branch order, despite b1 finishing first
    assert sorted(counter) == ["b0", "b1"]
    assert done == ["b1", "b0"], f"branches did not overlap (serialized?): {done}"


def test_gather_records_leaves_by_path_and_replays_by_reexecution():
    counter: list[str] = []

    def parent():
        out = yield from gather([_branch("b0", counter), _branch("b1", counter)])
        return {"branches": out}

    handler = RecordingHandler(responses=RESPONSES)
    recorded = handler.run(parent)
    assert recorded == {"branches": [("b0", 100), ("b1", 200)]}
    # Both branch bodies ran once during recording, on threads of their own, in either order.
    assert sorted(counter) == ["b0", "b1"]
    # 1b: the gather is pure structure — the trace holds the branch LEAVES, each keyed by
    # its full path `gather:{g},{i};leaf`, the same string the durable checkpoint uses. No
    # gather-node entry.
    assert [e.key.stored() for e in handler.trace] == [
        "gather:0,0;step;tool:b0",
        "gather:0,1;step;tool:b1",
    ]

    # Replay RE-RUNS the branch generators (sequentially, no concurrency), feeding each leaf
    # its recorded result and reconstructing the aggregated join — the durable re-execution
    # model, uniform with how replay already re-runs the top-level workflow.
    replayed = ReplayHandler(handler.trace).run(parent)
    assert replayed == recorded
    # The branches re-ran on replay, in order, each leaf fed from the trace.
    assert counter[2:] == ["b0", "b1"]


def test_branches_given_one_by_one_answer_in_a_tuple_each_with_its_own_type():
    """`ty` reads the `assert_type` calls: each answer keeps its branch's type, where a list of
    branches answers one type for them all."""

    def parent() -> Effect[tuple[int, str]]:
        count, name = yield from gather(
            partial(call_tool, "count", {}, int), partial(call_tool, "name", {}, str)
        )
        assert_type(count, int)
        assert_type(name, str)
        both = yield from gather([partial(call_tool, "count", {}, int) for _ in range(2)])
        assert_type(both, list[int])
        assert both == [3, 3]
        return (yield from gather(lambda: call_tool("count", {}, int), lambda: _named()))

    def _named() -> Effect[str]:
        return (yield from call_tool("name", {}, str))

    handler = RecordingHandler(responses={"tool:count": 3, "tool:name": "cab"})
    assert handler.run(parent) == (3, "cab")


def _answers[T](schema: type[T]) -> Callable[[], Effect[T]]:
    return lambda: call_tool(schema.__name__, {}, schema)


def test_every_branch_given_one_by_one_answers_in_its_place():
    """Up to five places are typed apart; past that, the answers share one type."""
    day = date(2026, 3, 4)

    def parent() -> Effect[None]:
        a, b, c, d = _answers(int), _answers(str), _answers(bytes), _answers(date)
        one = yield from gather(a)
        assert_type(one, tuple[int])
        three = yield from gather(a, b, c)
        assert_type(three, tuple[int, str, bytes])
        four = yield from gather(a, b, c, d)
        assert_type(four, tuple[int, str, bytes, date])
        five = yield from gather(a, b, c, d, _answers(bool))
        assert_type(five, tuple[int, str, bytes, date, bool])
        six = yield from gather(a, a, a, a, a, a)
        assert_type(six, tuple[int, ...])
        no_branches: list[Callable[[], Effect[int]]] = []
        none = yield from gather(*no_branches)
        assert (one, three, four) == ((1,), (1, "b", b"c"), (1, "b", b"c", day))
        assert (five, six, none) == ((1, "b", b"c", day, True), (1,) * 6, ())

    responses = {
        "tool:int": 1,
        "tool:str": "b",
        "tool:bytes": b"c",
        "tool:date": day,
        "tool:bool": True,
    }
    RecordingHandler(responses=responses).run(parent)


def test_a_run_recorded_from_a_list_of_branches_replays_with_them_given_one_by_one():
    """A deployed workflow can change forms with runs in progress: the branches' places, and so
    their keys, are the same."""
    branches = [_branch("b0", []), _branch("b1", [])]
    handler = RecordingHandler(responses=RESPONSES)
    assert handler.run(lambda: gather(branches)) == [("b0", 100), ("b1", 200)]
    replayed = ReplayHandler(handler.trace).run(lambda: gather(*branches))
    assert replayed == (("b0", 100), ("b1", 200))


@pytest.mark.parametrize("list_first", [True, False], ids=["the list first", "the list second"])
def test_a_list_of_branches_beside_another_branch_is_refused_before_any_runs(list_first):
    ran: list[str] = []
    branch: Any = _branch("b0", ran)
    given: Any = ([branch], branch) if list_first else (branch, [branch])

    with pytest.raises(TypeError, match="a list of branches, or the branches one by one"):
        RecordingHandler(responses=RESPONSES).run(lambda: gather(*given))
    assert ran == []


def test_gather_ledger_merges_in_branch_order():
    from effective.api import append_ledger

    def _led_branch(name: str, eid: str):
        def thunk():
            yield from append_ledger(LedgerRow(event_id=Key.parse(eid), kind=name))
            return name

        return thunk

    def parent():
        return (yield from gather([_led_branch("a", "e-a"), _led_branch("b", "e-b")]))

    handler = RecordingHandler()
    result = handler.run(parent)
    assert result == ["a", "b"]
    # the canonical record is ordered by branch index, independent of completion timing:
    assert [row.event_id.stored() for row in handler.ledger] == ["e-a", "e-b"]


def test_gather_branch_failure_cancels_siblings_as_exception_group():
    def boom():
        def thunk():
            raise ValueError("branch boom")
            yield  # make `thunk` a generator function

        return thunk

    counter: list[str] = []

    def parent():
        return (yield from gather([_branch("b0", counter), boom()]))

    # The structured-concurrency scope surfaces a branch failure as an ExceptionGroup
    # (and cancels siblings); the ValueError is aggregated inside it.
    with pytest.raises(BaseExceptionGroup) as exc_info:
        RecordingHandler(responses=RESPONSES).run(parent)
    matched, _ = exc_info.value.split(ValueError)
    assert matched is not None


def _await_branch(name: str):
    def thunk():
        payload = yield from await_event(name, dict)
        return payload

    return thunk


def test_gather_branch_await_parks_with_the_qualified_name():
    """V1 (recorder): a branch's un-canned await parks the gather as a
    ``Suspended`` whose ``awaiting`` is the branch-QUALIFIED name; resuming
    delivers into the live branch generator and joins in branch order. Legal
    in-process only — the recorder holds live generators (no crash-durability
    claim); the durable path replays instead."""
    counter: list[str] = []

    def parent():
        return (yield from gather([_branch("b0", counter), _await_branch("ev")]))

    parked = RecordingHandler(responses=RESPONSES).run(parent)
    assert isinstance(parked, Suspended)
    assert parked.awaiting.stored() == "gather:0,1;ev"
    assert counter == ["b0"]  # the sibling's body ran in the round
    result = parked.resume({"ok": True})
    assert result == [("b0", 100), {"ok": True}]


def test_gather_two_parked_branches_resume_serialized_lowest_first():
    """V1 serialized wakes, in-memory: with branches 0 and 2 parked, ``awaiting``
    names branch 0's event; its resume re-parks on branch 2's; the second
    resume completes the join."""

    def parent():
        return (yield from gather([_await_branch("ev0"), _branch("b1", []), _await_branch("ev2")]))

    parked = RecordingHandler(responses=RESPONSES).run(parent)
    assert isinstance(parked, Suspended)
    assert parked.awaiting.stored() == "gather:0,0;ev0"
    parked = parked.resume({"n": 0})
    assert isinstance(parked, Suspended)
    assert parked.awaiting.stored() == "gather:0,2;ev2"
    assert parked.resume({"n": 2}) == [{"n": 0}, ("b1", 200), {"n": 2}]


def test_L2_resume_name_guard_rejects_a_mismatched_event(recording_handler_await):
    # L2: the recorder binds by POSITION (it wakes THIS slot regardless of name), so delivering
    # the wrong event's payload would silently swap it — the engines bind by name. The optional
    # `name=` guard makes that swap a loud error instead. Correct name (and no name) still work.
    parked = recording_handler_await
    assert parked.awaiting.stored() == "gather:0,1;ev"
    with pytest.raises(ValueError, match="not 'gather:0,1;other'"):
        parked.resume({"ok": True}, name=Key.parse("gather:0,1;other"))
    # the guard did not consume the park; the correctly-named resume still completes
    assert parked.resume({"ok": True}, name=Key.parse("gather:0,1;ev")) == [
        ("b0", 100),
        {"ok": True},
    ]


def test_L2_serialized_gather_resume_name_guard_names_the_lowest_branch():
    # L2 for GatherSuspended: with branches 0 and 2 parked, `awaiting` is branch 0's event; the
    # guard rejects delivering under branch 2's name (which would positionally wake branch 0 and
    # bind ev2's payload to ev0 — P1's silent swap).
    def parent():
        return (yield from gather([_await_branch("ev0"), _branch("b1", []), _await_branch("ev2")]))

    parked = RecordingHandler(responses=RESPONSES).run(parent)
    assert parked.awaiting.stored() == "gather:0,0;ev0"
    with pytest.raises(ValueError, match="not 'gather:0,2;ev2'"):
        parked.resume({"who": "ev2"}, name=Key.parse("gather:0,2;ev2"))  # would swap onto branch 0
    parked = parked.resume(
        {"who": "ev0"}, name=Key.parse("gather:0,0;ev0")
    )  # correct, lowest-first
    assert parked.awaiting.stored() == "gather:0,2;ev2"
    assert parked.resume({"who": "ev2"}, name=Key.parse("gather:0,2;ev2")) == [
        {"who": "ev0"},
        ("b1", 200),
        {"who": "ev2"},
    ]


def _boom_branch():
    def thunk():
        yield from call_tool("boom", {}, str)  # _RaiseDomain raises on this tool

    return thunk


def _ok_branch():
    def thunk():
        return (yield from call_tool("fine", {}, str))

    return thunk


def test_L5_concurrent_gather_branch_failure_is_an_exceptiongroup_uncatchable():
    # L5, concurrent mode (RecordingHandler's `BranchThreads`): a branch failure surfaces as an
    # ExceptionGroup AND is NOT catchable by a try/except around `yield from gather(...)` — it
    # propagates from the handler loop, never delivered into the workflow via gen.throw.
    def raising():
        def thunk():
            raise ValueError("branch boom")
            yield  # unreachable — makes thunk() a generator

        return thunk

    def parent():
        try:
            yield from gather([raising(), _branch("b1", [])])
        except ValueError:
            return "CAUGHT"  # must NOT happen — the workflow cannot catch a branch failure
        return "NO-RAISE"

    with pytest.raises(BaseExceptionGroup) as ei:
        RecordingHandler(responses=RESPONSES).run(parent)
    assert any(isinstance(e, ValueError) for e in ei.value.exceptions)  # the branch's raise


def test_L5_sequential_gather_branch_failure_is_uncatchable():
    # Sequential mode (durable handler over a ctx without `concurrent_safe`): a branch's crash
    # propagates from the handler, and the workflow's try/except does not catch it.
    def parent():
        try:
            yield from gather([_boom_branch(), _ok_branch()])
        except ValueError:
            return "CAUGHT"  # must NOT happen
        return "NO-RAISE"

    with pytest.raises((ValueError, ExceptionGroup)) as raised:
        DurableHandler(_SeqCtx(), _RaiseDomain()).run(parent)
    assert [str(leaf) for leaf in leaves(raised.value)] == ["branch boom"]


@pytest.fixture
def recording_handler_await():
    def parent():
        return (yield from gather([_branch("b0", []), _await_branch("ev")]))

    parked = RecordingHandler(responses=RESPONSES).run(parent)
    assert isinstance(parked, Suspended)
    return parked


def test_gather_branch_await_with_a_canned_response_never_parks():
    """Children inherit ``responses`` with bare-name lookup, so a canned branch
    await binds inline: no park, no wall."""

    def parent():
        return (yield from gather([_await_branch("ev")]))

    result = RecordingHandler(responses={"ev": {"canned": True}}).run(parent)
    assert result == [{"canned": True}]


def test_resumed_gather_trace_orders_by_branch_and_replays():
    """The deferred merge keeps the canonical record in branch-index order with
    the delivered event under its PREFIXED key — so ``ReplayHandler`` re-runs a
    resumed-gather trace unchanged (re-execution, zero re-parking)."""
    counter: list[str] = []

    def parent():
        out = yield from gather([_branch("b0", counter), _await_branch("ev")])
        return {"out": out}

    handler = RecordingHandler(responses=RESPONSES)
    parked = handler.run(parent)
    assert isinstance(parked, Suspended)
    recorded = parked.resume({"ok": True})
    assert recorded == {"out": [("b0", 100), {"ok": True}]}
    assert [e.key.stored() for e in handler.trace] == [
        "gather:0,0;step;tool:b0",
        "gather:0,1;event;ev",  # the delivered event, prefixed like every branch leaf
    ]
    counter.clear()
    assert ReplayHandler(handler.trace).run(parent) == recorded
    assert counter == ["b0"]  # replay re-ran the branch body, fed from the trace


def test_nested_gather_park_composes_and_resumes():
    """A park inside a nested gather qualifies with the FULL path and resumes
    through both levels."""

    def outer_gathering():
        def thunk():
            inner = yield from gather([_await_branch("ev")])
            return inner[0]

        return thunk

    def parent():
        return (yield from gather([outer_gathering(), _branch("b1", [])]))

    parked = RecordingHandler(responses=RESPONSES).run(parent)
    assert isinstance(parked, Suspended)
    assert parked.awaiting.stored() == "gather:0,0;gather:0,0;ev"
    assert parked.resume({"deep": True}) == [{"deep": True}, ("b1", 200)]


def test_gather_suspended_resume_after_completion_is_loud():
    """Resume-once: a second resume on a completed gather must raise, not
    silently double-merge the children."""

    def parent():
        return (yield from gather([_await_branch("ev")]))

    parked = RecordingHandler().run(parent)
    assert isinstance(parked, Suspended)
    assert parked.resume({"ok": 1}) == [{"ok": 1}]
    with pytest.raises(RuntimeError, match="resumes exactly once"):
        parked.resume({"ok": 2})


def test_parked_gather_defers_the_ledger_merge_until_completion():
    """A parked round must not half-merge: the sibling's ledger append reaches
    the parent only at completion, still in branch-index order."""

    def led_branch(eid: str):
        def thunk():
            yield from append_ledger(LedgerRow(event_id=Key.parse(eid), kind="k"))
            return eid

        return thunk

    def parent():
        return (yield from gather([_await_branch("ev"), led_branch("e-b1")]))

    handler = RecordingHandler()
    parked = handler.run(parent)
    assert isinstance(parked, Suspended)
    assert handler.ledger == []  # nothing merged while parked
    assert parked.resume({"ok": 1}) == [{"ok": 1}, "e-b1"]
    assert [row.event_id.stored() for row in handler.ledger] == ["e-b1"]


def test_two_same_arity_gathers_get_distinct_positional_keys():
    """Two distinct gathers with the SAME branch count do not collide. `op_key(Gather)` is
    undefined: a gather's identity is its POSITION (the g-th gather), which only a handler
    walking the execution tree knows, not a content function of the op. Both handlers key
    gathered leaves by `gather:{g},{i};`, so the two gathers occupy disjoint `gather:0:` /
    `gather:1:` namespaces: the keys are injective and the monitor/count-by-key stream does not
    conflate them. Even the same tool in both gathers gets distinct keys: identity is the path,
    not the content."""
    counter: list[str] = []

    def parent():
        a = yield from gather([_branch("b0", counter), _branch("b1", counter)])
        b = yield from gather([_branch("b0", counter), _branch("b2", counter)])
        return (a, b)

    handler = RecordingHandler(responses=RESPONSES)
    recorded = handler.run(parent)
    keys = [e.key.stored() for e in handler.trace]
    assert keys == [
        "gather:0,0;step;tool:b0",
        "gather:0,1;step;tool:b1",
        "gather:1,0;step;tool:b0",  # same tool as gather:0:0 — distinct by path, not content
        "gather:1,1;step;tool:b2",
    ]
    assert len(set(keys)) == len(keys)  # injective across the two same-arity gathers
    # and it round-trips: replay re-executes to the same path keys
    assert ReplayHandler(handler.trace).run(parent) == recorded
