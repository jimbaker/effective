"""A gather's or race's barrier when the loop collecting its branches raises: it abandons them,
so each stops at its next op admission, and waits a bounded time for the ones still running.

| the barrier                               | pinned by                                       |
|-------------------------------------------|-------------------------------------------------|
| raises its error once its branches end    | a failed publication waits for a running branch |
| stops every branch under it, nested ones  | an abandoned branch admits no further op        |
| stops the ops a layer adds, too           | an abandoned branch's layer adds no op          |
| gives up on a branch that never ends      | a branch past the wait makes `IncompleteJoin`   |
| passes `IncompleteJoin` up at once        | an incomplete join leaves a gather unwrapped,   |
|                                           | nested barriers wait once                       |
| keeps one a branch ended with, at once    | an ended branch's incomplete join goes on,      |
|                                           | ... ends the wait, ... outlasts a cancellation  |
| keeps one past a workflow's cleanup       | a cleanup that raises keeps the incomplete join,|
|                                           | an error whose repr raises keeps ...            |
| makes one of a cut-short wait             | a cancelled wait with a branch running ...      |
| ends the worker process                   | the worker exits though its traceback fails     |
| waits less than a claim's lease           | the wait is shorter than a lease                |

Each failure is a publication of the race's choice that raises. The branches run on SQLite, whose
ctx is `concurrent_safe`, so they run in `BranchThreads`. Several schedules are from the review
that found the defects they pin.
"""

import asyncio
import threading
from collections.abc import Iterator, Mapping
from typing import Any

import pytest
from test_race_durable import _Tools
from test_race_shapes import HOLD, until

from effective import engines
from effective.api import call_tool, gather, race
from effective.engines import CLAIM_TIMEOUT_SECONDS, INCOMPLETE_JOIN_EXIT
from effective.handlers import base
from effective.handlers.admission import ChoiceBox, RaceState
from effective.handlers.base import ABANDONED_JOIN_SECONDS, BranchThreads, IncompleteJoin
from effective.handlers.durable import DurableHandler
from effective.handlers.recording import RecordingHandler
from effective.keys import Key, race_choice
from effective.layers import closed_after
from effective.ops import Step


class _PublishFailed(Exception):
    """Publishing the race's choice failed."""


def _failing_publish(raised: threading.Event) -> Any:
    def publish(self: RaceState, *args: Any) -> Any:
        raised.set()
        raise _PublishFailed

    return publish


def _calls(*names: str) -> Any:
    def body() -> Any:
        for name in names:
            yield from call_tool(name, {}, str)
        return names[-1]

    return body


def _released(release: threading.Event) -> None:
    """Release the held branches and wait for their threads, which would otherwise write to the
    store while the fixture closes it."""
    release.set()
    for thread in threading.enumerate():
        if thread.name.startswith("effective-branch"):
            thread.join(HOLD)


def test_a_race_whose_choice_fails_to_publish_raises_after_its_running_branch_ends(
    sqlite_app, monkeypatch
):
    app = sqlite_app()
    started, raised, caught = threading.Event(), threading.Event(), threading.Event()
    seen: list[bool] = []

    def running_on() -> None:
        started.set()
        until(raised)
        caught.wait(0.5)  # a barrier that does not wait lets the caller catch the error meanwhile

    monkeypatch.setattr(RaceState, "publish", _failing_publish(raised))
    tools = _Tools({"won": lambda: until(started), "slow": running_on})

    def slow() -> Any:
        value = yield from call_tool("slow", {}, str)
        seen.append(caught.is_set())
        return value

    def program() -> Any:
        return (yield from race([_calls("won"), slow]))

    with pytest.raises(_PublishFailed):
        DurableHandler(app.context(app.spawn("run", {})), tools).run(program)
    caught.set()
    assert seen == [False]


def _abandons(monkeypatch) -> list[threading.Event]:
    """The abandon flag of each `BranchThreads` built from now on, in the order built."""
    flags: list[threading.Event] = []
    build = BranchThreads.__init__

    def noted(self: BranchThreads, branches: int, abandon: threading.Event) -> None:
        flags.append(abandon)
        build(self, branches, abandon)

    monkeypatch.setattr(BranchThreads, "__init__", noted)
    return flags


@pytest.mark.parametrize("nested", [False, True], ids=["branch", "gather-in-branch"])
def test_an_abandoned_branch_admits_no_further_op(sqlite_app, monkeypatch, nested):
    app = sqlite_app()
    started, raised = threading.Event(), threading.Event()
    flags = _abandons(monkeypatch)

    def until_abandoned() -> None:
        started.set()
        until(raised)
        flags[0].wait(HOLD)  # the race's own flag: a barrier that never abandons runs "after"

    monkeypatch.setattr(RaceState, "publish", _failing_publish(raised))
    tools = _Tools({"won": lambda: until(started), "held": until_abandoned})
    loser = _calls("held", "after")
    if nested:

        def loser() -> Any:
            return (yield from gather([_calls("held", "after"), _calls("early")]))

    def program() -> Any:
        return (yield from race([_calls("won"), loser]))

    with pytest.raises(_PublishFailed):
        DurableHandler(app.context(app.spawn("run", {})), tools).run(program)
    assert "held" in tools.calls
    assert "after" not in tools.calls


def test_a_branch_past_the_wait_makes_incomplete_join(sqlite_app, monkeypatch):
    app = sqlite_app()
    started, raised, release = threading.Event(), threading.Event(), threading.Event()
    unregistered: list[str] = []
    unregister = RaceState.unregister

    def noted_unregister(self: RaceState, cursor: Any) -> None:
        unregistered.append(cursor.frame)
        unregister(self, cursor)

    def never_ends() -> None:
        started.set()
        until(release)

    monkeypatch.setattr(base, "ABANDONED_JOIN_SECONDS", 0.2)
    monkeypatch.setattr(RaceState, "publish", _failing_publish(raised))
    monkeypatch.setattr(RaceState, "unregister", noted_unregister)
    tools = _Tools({"won": lambda: until(started), "stuck": never_ends})

    def program() -> Any:
        return (yield from race([_calls("won"), _calls("stuck")]))

    try:
        with pytest.raises(IncompleteJoin) as incomplete:
            DurableHandler(app.context(app.spawn("run", {})), tools).run(program)
    finally:
        _released(release)
    assert (incomplete.value.running, incomplete.value.started) == (1, 2)
    assert isinstance(incomplete.value.__cause__, _PublishFailed)
    assert unregistered == []


def test_an_incomplete_join_leaves_a_gather_unwrapped(sqlite_app, monkeypatch):
    app = sqlite_app()
    started, raised, release = threading.Event(), threading.Event(), threading.Event()

    def never_ends() -> None:
        started.set()
        until(release)

    monkeypatch.setattr(base, "ABANDONED_JOIN_SECONDS", 0.2)
    monkeypatch.setattr(RaceState, "publish", _failing_publish(raised))

    def inner() -> Any:
        return (yield from race([_calls("won"), _calls("stuck")]))

    def program() -> Any:
        return (yield from gather([inner, _calls("beside")]))

    def until_released() -> None:
        until(release)

    tools = _Tools({"won": lambda: until(started), "stuck": never_ends, "beside": until_released})
    try:
        with pytest.raises(IncompleteJoin) as incomplete:
            DurableHandler(app.context(app.spawn("run", {})), tools).run(program)
    finally:
        _released(release)
    assert isinstance(incomplete.value.__cause__, _PublishFailed), "the inner race's, as raised"


class _Choices:
    """A ctx whose store refuses the choice of the race nested in the outer race's first branch,
    noting it in `inner_refused`, and calls `outer` before saving the outer race's choice."""

    def __init__(self, ctx: Any, outer: Any = None) -> None:
        self._ctx, self._outer, self.inner_refused = ctx, outer, threading.Event()

    def settle(self, name: Key, value: Any) -> Any:
        stored = name.stored()
        if stored == race_choice(0).stored():
            if self._outer is not None:
                self._outer()
        elif stored.endswith(race_choice(0).stored()):
            self.inner_refused.set()
            raise _PublishFailed
        return self._ctx.settle(name, value)

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._ctx, attr)


def test_an_ended_branchs_incomplete_join_goes_on(sqlite_app, monkeypatch):
    """The inner race gives up on `stuck` and its branch of the outer race ends with that; the
    outer race's own save then fails. Every branch of the outer race has ended, and the
    incomplete join below must still reach the caller."""
    app = sqlite_app()
    started, release, inner_ended = threading.Event(), threading.Event(), threading.Event()
    monkeypatch.setattr(base, "ABANDONED_JOIN_SECONDS", 0.05)

    def inner() -> Any:
        try:
            return (yield from race([_calls("inner-winner"), _calls("stuck")]))
        finally:
            inner_ended.set()

    def outer_save() -> None:
        until(inner_ended)
        raise RuntimeError("the store refused the outer choice")

    def program() -> Any:
        return (yield from race([inner, _calls("outer-winner")]))

    ctx: Any = _Choices(app.context(app.spawn("run", {})), outer_save)
    tools = _Tools(
        {
            "stuck": lambda: (started.set(), until(release)),
            "inner-winner": lambda: until(started),
            "outer-winner": lambda: until(ctx.inner_refused),
        }
    )
    try:
        with pytest.raises(IncompleteJoin):
            DurableHandler(ctx, tools).run(program)
    finally:
        _released(release)


def test_a_cleanup_that_raises_keeps_the_incomplete_join(sqlite_app, monkeypatch):
    """A workflow's `finally` raises while the inner race's `IncompleteJoin` unwinds through it.
    Taken for the branch's error, it would let the outer race's winner complete the task."""
    app = sqlite_app()
    started, release, inner_closed = threading.Event(), threading.Event(), threading.Event()
    monkeypatch.setattr(base, "ABANDONED_JOIN_SECONDS", 0.05)

    def inner() -> Any:
        try:
            return (yield from race([_calls("inner-winner"), _calls("stuck")]))
        finally:
            inner_closed.set()
            raise RuntimeError("the workflow's cleanup failed")

    def program() -> Any:
        return (yield from race([inner, _calls("outer-winner")]))

    tools = _Tools(
        {
            "stuck": lambda: (started.set(), until(release)),
            "inner-winner": lambda: until(started),
            "outer-winner": lambda: until(inner_closed),
        }
    )
    choices: Any = _Choices(app.context(app.spawn("run", {})))
    try:
        with pytest.raises(IncompleteJoin):
            DurableHandler(choices, tools).run(program)
    finally:
        _released(release)


def test_nested_barriers_wait_once(monkeypatch):
    """Five barriers, each with a branch that never ends: the innermost gives up after one wait,
    and each barrier above passes its `IncompleteJoin` up without a wait of its own."""
    monkeypatch.setattr(base, "ABANDONED_JOIN_SECONDS", 0.05)
    release = threading.Event()
    entered = [threading.Event() for _ in range(5)]

    def stuck(level: int) -> None:
        entered[level].set()
        until(release)

    async def barrier(level: int) -> Any:
        async with BranchThreads(2, threading.Event()) as threads:
            if level == 4:
                threads.start(lambda: stuck(level))
                for event in entered:
                    until(event)
                raise ValueError("the innermost barrier's loop failed")
            deeper = lambda: asyncio.run(barrier(level + 1))  # noqa: E731
            return await base.every_branch(threads, [deeper, lambda: stuck(level)])

    try:
        with pytest.raises(IncompleteJoin) as incomplete:
            asyncio.run(barrier(0))
    finally:
        _released(release)
    assert isinstance(incomplete.value.__cause__, ValueError), "the innermost barrier's own"


def test_a_cancelled_wait_with_a_branch_running_makes_incomplete_join(monkeypatch):
    monkeypatch.setattr(base, "ABANDONED_JOIN_SECONDS", HOLD)
    release, started = threading.Event(), threading.Event()

    async def barrier() -> None:
        async with BranchThreads(1, threading.Event()) as threads:
            threads.start(lambda: (started.set(), until(release)))
            until(started)
            task = asyncio.current_task()
            assert task is not None
            asyncio.get_running_loop().call_soon(task.cancel)  # lands during the wait
            raise _PublishFailed

    try:
        with pytest.raises(IncompleteJoin) as incomplete:
            asyncio.run(barrier())
    finally:
        _released(release)
    assert isinstance(incomplete.value.__cause__, asyncio.CancelledError)


def test_a_race_whose_wait_is_cancelled_unregisters_no_branch(sqlite_app, monkeypatch):
    app = sqlite_app()
    started, release = threading.Event(), threading.Event()
    unregistered: list[str] = []
    unregister = RaceState.unregister

    def noted_unregister(self: RaceState, cursor: Any) -> None:
        unregistered.append(cursor.frame)
        unregister(self, cursor)

    def cancelled_publish(self: RaceState, *args: Any) -> Any:
        task = asyncio.current_task()
        assert task is not None
        asyncio.get_running_loop().call_soon(task.cancel)
        raise _PublishFailed

    monkeypatch.setattr(base, "ABANDONED_JOIN_SECONDS", HOLD)
    monkeypatch.setattr(RaceState, "publish", cancelled_publish)
    monkeypatch.setattr(RaceState, "unregister", noted_unregister)
    tools = _Tools(
        {"won": lambda: until(started), "stuck": lambda: (started.set(), until(release))}
    )

    def program() -> Any:
        return (yield from race([_calls("won"), _calls("stuck")]))

    try:
        with pytest.raises(IncompleteJoin):
            DurableHandler(app.context(app.spawn("run", {})), tools).run(program)
    finally:
        _released(release)
    assert unregistered == []


def test_an_abandoned_branchs_layer_adds_no_op(sqlite_app, monkeypatch):
    app = sqlite_app()
    started, raised = threading.Event(), threading.Event()
    flags = _abandons(monkeypatch)

    def adds_a_call(op: Any) -> Any:
        answer = yield op
        if isinstance(op, Step) and getattr(op.op, "name", None) == "held":
            yield from call_tool("added", {}, str)
        return answer

    def until_abandoned() -> None:
        started.set()
        until(raised)
        flags[0].wait(HOLD)

    monkeypatch.setattr(RaceState, "publish", _failing_publish(raised))
    tools = _Tools({"won": lambda: until(started), "held": until_abandoned})

    def program() -> Any:
        return (yield from race([_calls("won"), _calls("held")]))

    handler = DurableHandler(app.context(app.spawn("run", {})), tools, op_layers=[adds_a_call])
    with pytest.raises(_PublishFailed):
        handler.run(program)
    assert "held" in tools.calls
    assert "added" not in tools.calls


def test_the_wait_is_shorter_than_a_lease():
    assert ABANDONED_JOIN_SECONDS < CLAIM_TIMEOUT_SECONDS


def _raising(error: BaseException) -> Any:
    def work() -> None:
        raise error

    return work


def test_an_ended_branchs_incomplete_join_ends_the_wait(monkeypatch):
    """A branch has ended with an `IncompleteJoin` and its sibling never ends: the barrier raises
    the branch's at once, without waiting on the sibling."""
    release, entered = threading.Event(), threading.Event()
    below = IncompleteJoin(1, 1)
    waited: list[Any] = []
    wait = asyncio.wait

    async def noted_wait(futures: Any, **kwargs: Any) -> Any:
        waited.append(kwargs)
        return await wait(futures, **kwargs)

    async def barrier() -> None:
        async with BranchThreads(2, threading.Event()) as threads:
            await wait([threads.start(_raising(below))])
            threads.start(lambda: (entered.set(), until(release)))
            until(entered)
            raise _PublishFailed

    monkeypatch.setattr(asyncio, "wait", noted_wait)
    try:
        with pytest.raises(IncompleteJoin) as incomplete:
            asyncio.run(barrier())
    finally:
        _released(release)
    assert incomplete.value is below
    assert waited == []


def test_an_ended_branchs_incomplete_join_outlasts_a_cancellation(monkeypatch):
    """The outer barrier's wait is cancelled as its only branch ends with an inner barrier's
    `IncompleteJoin`: the cancellation must not hide it."""
    monkeypatch.setattr(base, "ABANDONED_JOIN_SECONDS", 0.05)
    release, entered, inner_waits = threading.Event(), threading.Event(), threading.Event()
    wait = asyncio.wait

    async def noted_wait(futures: Any, **kwargs: Any) -> Any:
        if threading.current_thread() is not threading.main_thread():
            inner_waits.set()
        return await wait(futures, **kwargs)

    async def inner() -> None:
        async with BranchThreads(1, threading.Event()) as threads:
            threads.start(lambda: (entered.set(), until(release)))
            until(entered)
            raise _PublishFailed

    async def outer() -> None:
        async with BranchThreads(1, threading.Event()) as threads:
            task = asyncio.current_task()
            assert task is not None
            child = threads.start(lambda: asyncio.run(inner()))
            child.add_done_callback(lambda _: task.cancel())
            until(inner_waits)
            monkeypatch.setattr(base, "ABANDONED_JOIN_SECONDS", HOLD)  # outlasts the inner wait
            raise RuntimeError("the outer barrier's loop failed")

    monkeypatch.setattr(asyncio, "wait", noted_wait)

    try:
        with pytest.raises(IncompleteJoin) as incomplete:
            asyncio.run(outer())
    finally:
        _released(release)
    assert isinstance(incomplete.value.__cause__, _PublishFailed), "the inner barrier's"


class _BadRepr:
    def __init__(self, raises: type[BaseException]) -> None:
        self.raises = raises

    def __repr__(self) -> str:
        raise self.raises


@pytest.mark.parametrize("raises", [ValueError, KeyboardInterrupt, asyncio.CancelledError])
@pytest.mark.parametrize("where", ["barrier", "workflow-cleanup"])
def test_an_error_whose_repr_raises_keeps_the_incomplete_join(where, raises):
    below = IncompleteJoin(1, 1)

    async def barrier() -> None:
        async with BranchThreads(1, threading.Event()) as threads:
            await asyncio.wait([threads.start(_raising(below))])
            raise RuntimeError(_BadRepr(raises))

    def workflow() -> Any:
        try:
            yield None
        finally:
            raise RuntimeError(_BadRepr(raises))

    def unwind() -> None:
        if where == "barrier":
            asyncio.run(barrier())
            return
        gen = workflow()
        next(gen)
        with closed_after(gen):
            raise below

    with pytest.raises(IncompleteJoin):
        unwind()


def test_the_worker_exits_though_its_traceback_fails(monkeypatch):
    exited: list[int] = []

    def broken_stderr(*args: Any) -> None:
        raise BrokenPipeError("stderr is closed")

    monkeypatch.setattr(engines.traceback, "print_exception", broken_stderr)
    monkeypatch.setattr(engines.os, "_exit", exited.append)
    with pytest.raises(BrokenPipeError):
        engines.exit_on_incomplete_join(_raising(IncompleteJoin(1, 2)))
    assert exited == [INCOMPLETE_JOIN_EXIT]


def test_an_abandoned_recording_branchs_layer_adds_no_op(monkeypatch):
    entered = threading.Event()
    flags = _abandons(monkeypatch)
    calls: list[str] = []

    class _Answers(Mapping[str, str]):
        def __getitem__(self, key: str) -> str:
            tool = key.rsplit("tool:", 1)[-1]  # past the branch's frame
            calls.append(tool)
            if tool == "held":
                entered.set()
                flags[0].wait(HOLD)
            if tool == "won":
                until(entered)
            return tool

        def __iter__(self) -> Iterator[str]:
            return iter(())

        def __len__(self) -> int:
            return 0

    def adds_a_call(op: Any) -> Any:
        answer = yield op
        if isinstance(op, Step) and getattr(op.op, "name", None) == "held":
            yield from call_tool("added", {}, str)
        return answer

    def refused(self: ChoiceBox, choice: Any) -> None:
        raise _PublishFailed

    def program() -> Any:
        return (yield from race([_calls("won"), _calls("held")]))

    monkeypatch.setattr(ChoiceBox, "put", refused)
    handler = RecordingHandler(responses=_Answers(), op_layers=[adds_a_call])
    with pytest.raises(_PublishFailed):
        handler.run(program)
    assert "held" in calls
    assert "added" not in calls
