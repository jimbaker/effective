"""`race` and `quorum` on the durable handler, over both engines.

Each pin is one of the durable predictions made before the build, named by its id.
A pin runs on each engine over two ctx shapes:

| shape        | the ctx                                                         |
|--------------|-----------------------------------------------------------------|
| `concurrent` | the engine's claimed ctx, which holds a lock                    |
| `sequential` | the same ctx, declining concurrency                             |

A sequential race runs its branches in index order, so every row there has one answer. A
concurrent row holds a loser inside a domain call until the choice is in the store, which is how
it puts that loser's next admission after the flag without a timer.
"""

import threading
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from _clock import HeldClock
from _conformance import private
from _witness import WatchedLock

from effective.api import append_ledger, ask_llm, call_tool, gather, quorum, race, scoped
from effective.checkpoints import keys, read_sqlite_conn
from effective.choice import (
    Answer,
    Chosen,
    EndingLost,
    Raised,
    Refusal,
    Stopped,
    TimedOut,
    Unchosen,
    Won,
)
from effective.cost import FORMAT_PARAM, NEWEST_FORMAT, MeteredInterpreter, RecordedFormat, Usage
from effective.domain import CallTool, DomainOp
from effective.engines import sqlite as sqlite_engine
from effective.engines.sqlite import SqliteApp, SqliteLedger, SqliteTaskContext
from effective.govern import Refused
from effective.handlers.base import Racing, Stop
from effective.handlers.durable import DurableHandler
from effective.handlers.recording import RecordingHandler
from effective.handlers.replay import ReplayHandler
from effective.keys import (
    Key,
    Segment,
    compose_key,
    gather_prefix,
    race_choice,
    race_endings,
    race_prefix,
    scope_prefix,
)
from effective.ops import (
    AwaitEvent,
    CompositionRefused,
    LedgerRow,
    Race,
    Step,
    Unretryable,
    leaves,
    unretryable,
)
from effective.viewing import ViewingCtx

SHAPES = ["concurrent", "sequential"]


class _Sequential:
    """A claimed ctx that declines concurrency, so a race runs in branch-index order."""

    concurrent_safe = False

    def __init__(self, ctx: Any) -> None:
        self._ctx = ctx

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._ctx, attr)


class _Tools:
    """A domain answering each tool with its own name, counting calls, and running `before`
    for a tool when one is registered: a hold, or a raise."""

    def __init__(self, before: dict[str, Callable[[], object]] | None = None) -> None:
        self.calls: list[str] = []
        self._before = before or {}

    def run(self, op: DomainOp[Any]) -> Any:
        assert isinstance(op, CallTool)
        self.calls.append(op.name)
        if (hold := self._before.get(op.name)) is not None:
            hold()
        return op.name


class _Settled:
    """Wraps a ctx and sets `settled` each time a checkpoint is settled through it."""

    def recorded_format(self) -> RecordedFormat:
        return self._ctx.recorded_format()

    def recorded_params(self) -> Mapping[str, Any]:
        return self._ctx.recorded_params()

    def __init__(self, ctx: Any, settled: threading.Event) -> None:
        self._ctx, self._settled = ctx, settled

    def settle(self, name: Key, value: Any) -> Any:
        stored = self._ctx.settle(name, value)
        self._settled.set()
        return stored

    def step(self, name: Key, thunk: Callable[[], Any], /) -> Any:
        return self._ctx.step(name, thunk)

    def await_event(self, name: Key, /) -> Any:
        return self._ctx.await_event(name)

    def sleep_until(self, when: Any, /, *, name: Key) -> None:
        return self._ctx.sleep_until(when, name=name)

    def clock(self) -> float:
        return self._ctx.clock()

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._ctx, attr)


def _calls(*names: str):
    def branch():
        for name in names:
            last = yield from call_tool(name, {}, str)
        return last

    return branch


def _refuses(reason: str):
    """A branch that refuses before its first op, so no flag can stop it first."""

    def branch():
        gate = Step(name="gate", op=CallTool(name="gate", args={}, result_schema=str))
        raise Refused(gate, reason)
        yield  # a generator, which never reaches its first yield

    return branch


def _described(answer: Answer[Any]) -> list[Any]:
    """An answer as plain data: its kind, then each ending as `(kind, index, detail)`."""
    match answer:
        case Chosen():
            kind = "chosen"
        case TimedOut():
            kind = "timeout"
        case _:
            kind = "impossible"
    endings: list[Any] = []
    for ending in answer.endings:
        match ending:
            case Won(index=i, value=v):
                endings.append(["won", i, v])
            case Unchosen(index=i, value=v):
                endings.append(["unchosen", i, v])
            case Refusal(index=i, reason=r):
                endings.append(["refusal", i, r])
            case Stopped(index=i):
                endings.append(["stopped", i, None])
            case Raised(index=i):
                endings.append(["raised", i, None])
    return [kind, endings]


def _run(
    backend: Any,
    shape: str,
    program: Callable[[], Any],
    domain: Any,
    *,
    attempts: int = 1,
    wrap: Callable[[Any], Any] = lambda ctx: ctx,
    after: Callable[[Any, int], None] = lambda ctx, attempt: None,
) -> Any:
    """Run `program` under a durable handler as one task, and return its result. `after` runs
    once the handler returns, with the ctx and the attempt, and may raise to fail the attempt."""
    name = private("race")
    seen = {"attempt": 0}

    def body(params: Any, ctx: Any) -> Any:
        seen["attempt"] += 1
        ctx = wrap(_Sequential(ctx) if shape == "sequential" else ctx)
        result = DurableHandler(ctx, domain).run(program)
        after(ctx, seen["attempt"])
        return result

    backend.register_body(name, body)
    snapshot = backend.run_until_result(backend.spawn(name, str(uuid4()), max_attempts=attempts))
    assert snapshot is not None
    assert snapshot.state == "completed", snapshot
    return snapshot.result


@pytest.mark.parametrize("shape", SHAPES)
def test_D1_D2_a_race_answers_by_index_and_refusals_lose(backend, shape):
    """A refusal loses; the successes that complete the quorum win in branch-index order; every
    branch refusing makes the race impossible."""

    def program():
        chosen = yield from quorum(2, [_refuses("no"), _calls("b"), _calls("c")])
        hopeless = yield from race([_refuses("x"), _refuses("y")])
        return [_described(chosen), _described(hopeless)]

    assert _run(backend, shape, program, _Tools()) == [
        ["chosen", [["refusal", 0, "no"], ["won", 1, "b"], ["won", 2, "c"]]],
        ["impossible", [["refusal", 0, "x"], ["refusal", 1, "y"]]],
    ]


def test_D1_a_sequential_loser_admits_nothing(backend):
    """In branch-index order the winner's choice is saved before the loser starts, so the loser
    stops at its first admission and its tool is never called."""
    tools = _Tools()

    def program():
        return _described((yield from race([_calls("a"), _calls("b0", "b1")])))

    assert _run(backend, "sequential", program, tools) == [
        "chosen",
        [["won", 0, "a"], ["stopped", 1, None]],
    ]
    assert tools.calls == ["a"]


@pytest.mark.parametrize("shape", SHAPES)
def test_D3_a_retry_after_the_choice_serves_it(backend, shape):
    """The second attempt is served the choice and every op the first attempt recorded."""
    tools = _Tools()

    def program():
        return _described((yield from race([_calls("a"), _refuses("no")])))

    def crash_once(ctx: Any, attempt: int) -> None:
        if attempt == 1:
            raise RuntimeError("the worker dies after the race")

    assert _run(backend, shape, program, tools, attempts=2, after=crash_once) == [
        "chosen",
        [["won", 0, "a"], ["refusal", 1, "no"]],
    ]
    assert tools.calls == ["a"]


def test_D4_a_crash_between_the_save_and_the_flag_serves_the_saved_choice(backend):
    """Sequential: the first attempt settles the choice and dies before any loser hears it. The
    retry reads the choice from the store, serves the winner, and stops the loser at its first
    op, which no attempt ever calls."""
    tools = _Tools()
    died = {"yet": False}

    class _DiesAfterSettle(_Settled):
        def settle(self, name: Key, value: Any) -> Any:
            stored = self._ctx.settle(name, value)
            if not died["yet"]:
                died["yet"] = True
                raise RuntimeError("the worker dies after the choice is saved")
            return stored

    def program():
        return _described((yield from race([_calls("a"), _calls("b")])))

    result = _run(
        backend,
        "sequential",
        program,
        tools,
        attempts=2,
        wrap=lambda ctx: _DiesAfterSettle(ctx, threading.Event()),
    )
    assert result == ["chosen", [["won", 0, "a"], ["stopped", 1, None]]]
    assert tools.calls == ["a"]


@pytest.mark.parametrize("backend_shape", ["concurrent"])
def test_D6_D7_a_loser_admits_nothing_after_the_flag(backend, backend_shape):
    """The winner's call holds until the loser's first call has started, and that call holds
    until the choice is settled, so the loser's second op is admitted, or not, after the flag: it
    must not be. The race returns only once the loser's held op has committed."""
    started, settled = threading.Event(), threading.Event()

    def first_loser_call() -> None:
        started.set()
        settled.wait(10)

    tools = _Tools({"a": lambda: started.wait(10), "b0": first_loser_call})

    def program():
        return _described((yield from race([_calls("a"), _calls("b0", "b1")])))

    def committed(ctx: Any, attempt: int) -> None:
        found, _ = ctx.peek_step(Key.parse(race_prefix(0, 1) + "step;tool:b0"))
        assert found, "the race returned before the loser's admitted op committed"

    result = _run(
        backend,
        "concurrent",
        program,
        tools,
        wrap=lambda ctx: _Settled(ctx, settled),
        after=committed,
    )
    assert result == ["chosen", [["won", 0, "a"], ["stopped", 1, None]]]
    assert sorted(tools.calls) == ["a", "b0"]


def test_D9_a_race_inside_a_flagged_loser_settles_nothing(backend):
    """The outer winner's call holds until the inner race has started, and each
    inner branch's first call holds until a choice is settled, which only the outer race can do,
    so the flag reaches an inner race that is running and has chosen nothing."""
    inner_started, settled = threading.Event(), threading.Event()

    def first_inner_call() -> None:
        inner_started.set()
        settled.wait(10)

    tools = _Tools(
        {
            "won": lambda: inner_started.wait(10),
            "p0": first_inner_call,
            "q0": first_inner_call,
        }
    )

    def inner():
        return (yield from race([_calls("p0", "p1"), _calls("q0", "q1")]))

    def program():
        return _described((yield from race([_calls("won"), inner])))

    def no_inner_choice(ctx: Any, attempt: int) -> None:
        found, _ = ctx.peek_step(Key.parse(race_prefix(0, 1) + race_choice(0).stored()))
        assert not found, "an inner race settled a choice after its enclosing loser was flagged"

    result = _run(
        backend,
        "concurrent",
        program,
        tools,
        wrap=lambda ctx: _Settled(ctx, settled),
        after=no_inner_choice,
    )
    assert result == ["chosen", [["won", 0, "won"], ["stopped", 1, None]]]
    assert "p1" not in tools.calls
    assert "q1" not in tools.calls


@pytest.mark.parametrize("shape", SHAPES)
def test_D10_races_in_two_gather_branches_settle_apart(backend, shape):
    """Each gather branch counts its races from 0, so the first race in each branch settles
    `race:0;choice` under its own branch frame; a settle that dropped the frame would hand the
    second branch the first branch's choice. Races under two scopes continue one count."""
    a, b = compose_key(t"arm:{Segment('a')}"), compose_key(t"arm:{Segment('b')}")

    def program():
        in_branches = yield from gather(
            [
                lambda: race([_calls("a0"), _refuses("a1")]),
                lambda: race([_refuses("b0"), _calls("b1")]),
            ]
        )
        first = yield from scoped(a, lambda: race([_calls("c0"), _refuses("c1")]))
        second = yield from scoped(b, lambda: race([_refuses("d0"), _calls("d1")]))
        return [*map(_described, in_branches), _described(first), _described(second)]

    def apart(ctx: Any, attempt: int) -> None:
        stored = [
            ctx.peek_step(Key.parse(frame + race_choice(r).stored()))
            for frame, r in (
                (gather_prefix(0, 0), 0),
                (gather_prefix(0, 1), 0),
                (scope_prefix(a), 0),
                (scope_prefix(b), 1),
            )
        ]
        assert [found for found, _ in stored] == [True] * 4
        assert [choice["winners"] for _, choice in stored] == [[0], [1], [0], [1]]

    assert _run(backend, shape, program, _Tools(), after=apart) == [
        ["chosen", [["won", 0, "a0"], ["refusal", 1, "a1"]]],
        ["chosen", [["refusal", 0, "b0"], ["won", 1, "b1"]]],
        ["chosen", [["won", 0, "c0"], ["refusal", 1, "c1"]]],
        ["chosen", [["refusal", 0, "d0"], ["won", 1, "d1"]]],
    ]


def test_D11_a_race_that_fails_before_choosing_saves_nothing(backend):
    """Sequential: a programming error before any choice fails the race and saves no choice, so
    the retry reads completions afresh and chooses from them."""
    fails = {"left": 1}

    def boom() -> None:
        if fails["left"]:
            fails["left"] -= 1
            raise ValueError("a programming error before any choice")

    tools = _Tools({"b": boom})

    def program():
        return _described((yield from race([_refuses("no"), _calls("b")])))

    seen: list[bool] = []

    def before(ctx: Any) -> Any:
        seen.append(ctx.peek_step(race_choice(0))[0])
        return ctx

    result = _run(backend, "sequential", program, tools, attempts=2, wrap=before)
    assert result == ["chosen", [["refusal", 0, "no"], ["won", 1, "b"]]]
    assert seen == [False, False], "a choice was saved by the attempt that failed"


class _Broken(Unretryable):
    """A programming error: a retry would raise it again, so it is a loser's `Raised` ending."""


def test_D12_endings_are_served_from_the_store(backend):
    """A loser's held op raises a programming error after the choice, so the first attempt ends
    it `Raised`; the winner's call waits until that op has started, so it is admitted before the
    flag. The retry finds that op unrecorded and stops the loser there, but the endings it answers
    with are the ones the first attempt stored."""
    started, settled = threading.Event(), threading.Event()

    def raise_after_the_choice() -> None:
        started.set()
        settled.wait(10)
        raise _Broken("the loser's op fails after the choice")

    tools = _Tools({"a": lambda: started.wait(10), "b0": raise_after_the_choice})

    def program():
        return _described((yield from race([_calls("a"), _calls("b0")])))

    def crash_once(ctx: Any, attempt: int) -> None:
        found, _ = ctx.peek_step(race_endings(0))
        assert found
        if attempt == 1:
            raise RuntimeError("the worker dies after the race")

    result = _run(
        backend,
        "concurrent",
        program,
        tools,
        attempts=2,
        wrap=lambda ctx: _Settled(ctx, settled),
        after=crash_once,
    )
    assert result == ["chosen", [["won", 0, "a"], ["raised", 1, None]]]


def test_D12_a_losers_code_raising_on_its_recorded_value_after_the_choice_is_its_ending(backend):
    """The loser's op is recorded and then its own code raises on the value, after the winner was
    chosen. A retry replays the op and raises again, so by the second attempt the loser ends
    `Raised` and the race returns its winner."""
    started, settled = threading.Event(), threading.Event()

    def held() -> str:
        started.set()
        settled.wait(10)
        return "recorded"

    def loser():
        value = yield from call_tool("b0", {}, str)
        raise KeyError("the loser's code raised on " + value)

    tools = _Tools({"a": lambda: started.wait(10), "b0": held})

    def program():
        return _described((yield from race([_calls("a"), loser])))

    result = _run(
        backend, "concurrent", program, tools, attempts=2, wrap=lambda ctx: _Settled(ctx, settled)
    )
    assert result == ["chosen", [["won", 0, "a"], ["raised", 1, None]]]


def test_D8_a_losers_spend_and_ledger_row_reach_the_record(sqlite_app):
    """On SQLite. The loser appends a row and makes one metered call before the
    flag; the winner's call holds until that call is running, and the loser's call holds until
    the choice is settled. The root meter folds both calls' spend, and the loser's row names it."""
    app = sqlite_app()
    started, settled = threading.Event(), threading.Event()
    spend = {"w": 0.001, "l0": 0.01, "l1": 0.1}

    def llm(op: Any) -> tuple[str, Usage]:
        match op.messages:
            case "w":
                started.wait(10)
            case "l0":
                started.set()
                settled.wait(10)
        return op.messages, Usage(cost=spend[op.messages])

    def loser():
        yield from append_ledger(LedgerRow(event_id=Key.parse("led:loser"), kind="k"))
        yield from ask_llm("l0", "l0", str)
        return (yield from ask_llm("l1", "l1", str))

    def program():
        return _described((yield from race([lambda: ask_llm("w", "w", str), loser])))

    handler = DurableHandler(
        _Settled(app.context(app.spawn("run", {})), settled),
        MeteredInterpreter(llm=llm, tools=lambda op: None),
        ledger=SqliteLedger(app.conn, "r1", app.write_lock),
    )
    assert handler.run(program) == ["chosen", [["won", 0, "w"], ["stopped", 1, None]]]
    assert handler.meter.cost == pytest.approx(spend["w"] + spend["l0"])
    placements = app.conn.execute("SELECT writer_placement FROM ledger").fetchall()
    assert [p for (p,) in placements] == [race_prefix(0, 1) + "ledger;led:loser"]


def _metered_race(
    app: SqliteApp, task: UUID, settled: threading.Event, llm: Callable[[Any], Any]
) -> Any:
    """D8's race over a fresh ctx of `task`, so a second call is the task's next attempt."""

    def loser():
        yield from ask_llm("l0", "l0", str)
        return (yield from ask_llm("l1", "l1", str))

    def program():
        return _described((yield from race([lambda: ask_llm("w", "w", str), loser])))

    handler = DurableHandler(
        _Settled(app.context(task), settled),
        MeteredInterpreter(llm=llm, tools=lambda op: None),
    )
    return handler.run(program), handler.meter.cost


def test_D3_a_retry_serves_the_ops_a_loser_recorded(sqlite_app):
    """The loser's first call commits before the flag. On the next attempt the choice is read
    back and that call is served from its checkpoint, so its spend reaches the meter again and
    nothing is called twice; the loser still stops at its second call."""
    app = sqlite_app()
    started, settled = threading.Event(), threading.Event()
    spend = {"w": 0.001, "l0": 0.01}

    def llm(op: Any) -> tuple[str, Usage]:
        match op.messages:
            case "w":
                started.wait(10)
            case "l0":
                started.set()
                settled.wait(10)
        return op.messages, Usage(cost=spend[op.messages])

    def never(op: Any) -> Any:
        raise AssertionError(f"a retry called {op.messages!r}, which the record serves or stops")

    task = app.spawn("run", {})
    first = _metered_race(app, task, settled, llm)
    assert _metered_race(app, task, threading.Event(), never) == first
    assert first == (
        ["chosen", [["won", 0, "w"], ["stopped", 1, None]]],
        pytest.approx(spend["w"] + spend["l0"]),
    )


def test_D4_a_loser_stops_only_for_a_choice_the_store_holds(sqlite_app):
    """The save of the choice fails before it writes, while the loser is held until the race has
    decided: the race raises the save's error and the store holds no choice. That the failed save
    installs no choice in the loser's cursor is `test_race_publish_seal`'s."""
    app = sqlite_app()
    started, deciding = threading.Event(), threading.Event()

    def first_loser_call() -> None:
        started.set()
        deciding.wait(10)

    tools = _Tools({"a": lambda: started.wait(10), "b0": first_loser_call})

    class _SaveFails(_Settled):
        def settle(self, name: Key, value: Any) -> Any:
            deciding.set()
            raise RuntimeError("the store refused the choice")

    def program():
        return (yield from race([_calls("a"), _calls("b0", "b1")]))

    ctx = _SaveFails(app.context(app.spawn("run", {})), threading.Event())
    with pytest.raises(RuntimeError, match="refused the choice"):
        DurableHandler(ctx, tools).run(program)
    assert {"a", "b0"} <= set(tools.calls)
    assert ctx.peek_step(race_choice(0)) == (False, None)


def _parks_before_a(op: Any) -> Any:
    """A layer that parks before tool `a`, as a gate asking a human does."""
    if isinstance(op, Step) and getattr(op.op, "name", "") == "a":
        yield AwaitEvent(name=Key.parse("ev:approve"), schema=str)
    return (yield op)


@pytest.mark.parametrize("concurrent", [False, True], ids=["sequential", "concurrent"])
def test_a_park_a_layer_injects_in_a_race_branch_is_refused(concurrent, sqlite_app):
    """An await a layer yields reaches the handler past admission. It is refused by its kind,
    where it would otherwise park the branch and let a gated op that never ran win the race."""
    app = sqlite_app()
    tools = _Tools()
    ctx = SqliteTaskContext(
        app.conn, app.spawn("run", {}), app.write_lock if concurrent else None, clock=app.clock
    )

    def program():
        return (yield from race([_calls("a")]))

    with pytest.raises(ExceptionGroup) as raised:
        DurableHandler(ctx, tools, op_layers=[_parks_before_a]).run(program)
    assert [type(leaf) for leaf in leaves(raised.value)] == [CompositionRefused]
    assert "a" not in tools.calls


@pytest.mark.parametrize("concurrent", [False, True], ids=["sequential", "concurrent"])
def test_a_branch_refused_an_injected_park_loses_to_its_sibling(concurrent, sqlite_app):
    """The refusal comes before the choice, so it is a loss while the sibling can still win, and
    the gated op never runs."""
    app = sqlite_app()
    tools = _Tools()
    ctx = SqliteTaskContext(
        app.conn, app.spawn("run", {}), app.write_lock if concurrent else None, clock=app.clock
    )

    def program():
        return _described((yield from race([_calls("a"), _calls("b")])))

    result = DurableHandler(ctx, tools, op_layers=[_parks_before_a]).run(program)
    assert result == ["chosen", [["raised", 0, None], ["won", 1, "b"]]]
    assert "a" not in tools.calls


def test_a_losers_value_survives_a_retry_that_stops_it(sqlite_app):
    """The loser's op, admitted before the flag, is refused after the choice; the loser catches
    the refusal and returns a value. The refusal is recorded beside the op, so the next attempt
    re-raises it there and the loser replays to the same value."""
    app = sqlite_app()
    task = app.spawn("run", {})

    def attempt() -> Any:
        started, settled = threading.Event(), threading.Event()

        def refuse_after_the_choice() -> None:
            started.set()
            settled.wait(10)
            gate = Step(name="b0", op=CallTool(name="b0", args={}, result_schema=str))
            raise Refused(gate, "no")

        tools = _Tools({"a": lambda: started.wait(10), "b0": refuse_after_the_choice})

        def loser():
            try:
                return (yield from call_tool("b0", {}, str))
            except Refused:
                return "fallback"

        def program():
            return _described((yield from race([_calls("a"), loser])))

        ctx = _Settled(app.context(task), settled)
        return DurableHandler(ctx, tools).run(program)

    first = attempt()
    assert first == ["chosen", [["won", 0, "a"], ["unchosen", 1, "fallback"]]]
    assert attempt() == first


def test_a_viewer_reads_a_race_without_writing_it(sqlite_app):
    """A viewer over a finished run's tape serves the race's choice, its winner and its endings,
    and answers as the run did."""
    app = sqlite_app()
    task = app.spawn("run", {})

    def program():
        return _described((yield from race([_calls("a"), _refuses("no")])))

    ran = DurableHandler(app.context(task), _Tools()).run(program)
    tape = {Key.parse(name) for name in keys(read_sqlite_conn(app.conn, task))}
    viewer = ViewingCtx(app.context(task), tape)
    assert DurableHandler(viewer, _Tools()).run(program) == ran


class _Opaque:
    """A branch value with no JSON form."""

    def __init__(self, label: str) -> None:
        self.label = label


def test_a_race_answers_with_values_that_have_no_json_form(sqlite_app):
    """A branch value is handed to the workflow, never stored, so a value with no JSON form wins
    on both handlers and replays to the same object type."""

    def program():
        answer = yield from race([lambda: _labelled("a"), _refuses("no")])
        return [
            type(ending.value).__name__ for ending in answer.endings if isinstance(ending, Won)
        ]

    def _labelled(name: str):
        return _Opaque((yield from call_tool(name, {}, str)))

    app = sqlite_app()

    task = app.spawn("run", {})
    for _ in range(2):
        ctx = app.context(task)
        assert DurableHandler(ctx, _Tools()).run(program) == ["_Opaque"]
    recorder = RecordingHandler(responses={"tool:a": "a"})
    assert recorder.run(program) == ["_Opaque"]
    assert ReplayHandler(recorder.trace).run(program) == ["_Opaque"]


def _refusing_b0(source: str, refused: threading.Event) -> tuple[_Tools, list[Any]]:
    """Tools and layers under which tool `b0` is refused by `source`, setting `refused` first,
    while tool `a` waits until it has been."""
    gate = Step(name="b0", op=CallTool(name="b0", args={}, result_schema=str))

    def refuse() -> None:
        refused.set()
        raise Refused(gate, f"the {source} says no")

    def refusing_layer(op: Any) -> Any:
        if isinstance(op, Step) and getattr(op.op, "name", "") == "b0":
            refuse()
        return (yield op)

    before: dict[str, Callable[[], object]] = {"a": lambda: refused.wait(10)}
    if source == "domain":
        before["b0"] = refuse
    return _Tools(before), [refusing_layer] if source == "gate" else []


@pytest.mark.parametrize("source", ["domain", "gate"])
def test_a_refusal_survives_a_crash_before_the_endings(sqlite_app, source):
    """A branch's op is refused before the choice, and the worker dies
    after the choice is saved and before the endings are. The retry reads the recorded refusal,
    so the branch ends a `Refusal` with its reason, whether the domain or a gate refused."""

    class _DiesAtTheEndings(_Settled):
        def settle(self, name: Key, value: Any) -> Any:
            if "endings" in name.stored():
                raise RuntimeError("the worker dies before the endings are saved")
            return self._ctx.settle(name, value)

    def program():
        return _described((yield from race([_calls("a"), _calls("b0")])))

    def attempt(app: Any, task: Any, wrap: Callable[[Any], Any]) -> Any:
        tools, layers = _refusing_b0(source, threading.Event())
        ctx = wrap(app.context(task))
        return DurableHandler(ctx, tools, op_layers=layers).run(program)

    app = sqlite_app()

    task = app.spawn("run", {})
    with pytest.raises(RuntimeError, match="before the endings"):
        attempt(app, task, lambda ctx: _DiesAtTheEndings(ctx, threading.Event()))
    assert attempt(app, task, lambda ctx: ctx) == [
        "chosen",
        [["won", 0, "a"], ["refusal", 1, f"the {source} says no"]],
    ]


class _Vetoed(Refused):
    """A gate's refusal of its own type, which a workflow may catch by name."""


def test_a_gates_refusal_keeps_its_type_across_a_retry(sqlite_app):
    """A gate refuses the loser's op with a `Refused` subclass before the choice, and the loser
    catches that subclass by name. The worker dies before the endings are saved. On the retry the
    gate runs again and re-derives its own refusal, type and all, so the loser takes the same path
    and the domain is never called for the refused op."""
    calls: list[str] = []

    def vetoing(op: Any) -> Any:
        if isinstance(op, Step) and getattr(op.op, "name", "") == "b0":
            raise _Vetoed(op, "vetoed")
        return (yield op)

    def loser():
        try:
            return (yield from call_tool("b0", {}, str))
        except _Vetoed:
            return "caught the veto"

    def program():
        return _described((yield from quorum(2, [_calls("a"), loser])))

    class _DiesAtTheEndings(_Settled):
        def settle(self, name: Key, value: Any) -> Any:
            if "endings" in name.stored():
                raise RuntimeError("the worker dies before the endings are saved")
            return self._ctx.settle(name, value)

    app = sqlite_app()

    task = app.spawn("run", {})

    def attempt(wrap: Callable[[Any], Any]) -> Any:
        tools = _Tools()
        ctx = wrap(app.context(task))
        try:
            return DurableHandler(ctx, tools, op_layers=[vetoing]).run(program)
        finally:
            calls.extend(tools.calls)

    with pytest.raises(RuntimeError, match="before the endings"):
        attempt(lambda ctx: _DiesAtTheEndings(ctx, threading.Event()))
    assert attempt(lambda ctx: ctx) == [
        "chosen",
        [["won", 0, "a"], ["won", 1, "caught the veto"]],
    ]
    assert calls == ["a"], "a tool the first attempt recorded, or the vetoed one, was called again"


def test_a_served_refusal_keeps_the_count_of_its_name(sqlite_app):
    """A branch calls `b`, is refused, and calls `b` again. On the retry the refusal is served
    from the record, and the engine still counts that first `b`, so the second is read from its
    own checkpoint and the domain is not called again."""
    app = sqlite_app()
    task = app.spawn("run", {})
    calls: list[str] = []

    asked: list[str] = []

    def refused_first() -> None:
        asked.append("b")
        if len(asked) == 1:
            gate = Step(name="b", op=CallTool(name="b", args={}, result_schema=str))
            raise Refused(gate, "not yet")

    def retrying():
        try:
            return (yield from call_tool("b", {}, str))
        except Refused:
            return (yield from call_tool("b", {}, str))

    def program():
        return _described((yield from race([retrying])))

    def attempt() -> Any:
        tools = _Tools({"b": refused_first})
        try:
            ctx = app.context(task)
            return DurableHandler(ctx, tools).run(program)
        finally:
            calls.extend(tools.calls)

    first = attempt()
    assert attempt() == first == ["chosen", [["won", 0, "b"]]]
    assert calls == ["b", "b"]


def test_a_gate_that_decides_differently_on_a_retry_fails_before_the_call(sqlite_app):
    """A gate refuses the loser's op on the first attempt and forwards it on the next. The
    record says the op was refused, so the retry fails, `Unretryable`, without the domain call a
    flagged loser would otherwise make after the choice."""
    app = sqlite_app()
    task = app.spawn("run", {})
    decisions = iter([True, False])
    calls: list[str] = []

    def flipping(op: Any) -> Any:
        if isinstance(op, Step) and getattr(op.op, "name", "") == "b0" and next(decisions):
            raise Refused(op, "no")
        return (yield op)

    def loser():
        try:
            return (yield from call_tool("b0", {}, str))
        except Refused:
            return (yield from call_tool("c", {}, str))

    def program():
        return _described((yield from quorum(2, [_calls("a"), loser])))

    def attempt() -> Any:
        tools = _Tools()
        try:
            ctx = app.context(task)
            return DurableHandler(ctx, tools, op_layers=[flipping]).run(program)
        finally:
            calls.extend(tools.calls)

    assert attempt() == ["chosen", [["won", 0, "a"], ["won", 1, "c"]]]
    with pytest.raises((Unretryable, ExceptionGroup)) as raised:
        attempt()
    assert unretryable(raised.value) is not None, raised.value
    assert "b0" not in calls


def test_an_op_a_layer_yields_runs_in_a_race_branch(sqlite_app):
    """A layer may yield an op of its own before forwarding; the walk never placed it, so it is
    run as it is outside a race, with no refusal record to read or write."""

    def announces(op: Any) -> Any:
        if isinstance(op, Step) and getattr(op.op, "name", "") == "a":
            yield Step(name="note", op=CallTool(name="note", args={}, result_schema=str))
        return (yield op)

    def program():
        return _described((yield from race([_calls("a")])))

    app = sqlite_app()
    ctx = SqliteTaskContext(app.conn, app.spawn("run", {}), None, clock=app.clock)
    tools = _Tools()
    assert DurableHandler(ctx, tools, op_layers=[announces]).run(program) == [
        "chosen",
        [["won", 0, "a"]],
    ]
    assert tools.calls == ["note", "a"]


def test_a_transient_error_after_the_choice_retries_the_attempt(sqlite_app):
    """A loser's held op fails after the choice with an error a
    retry could clear, so the attempt fails at the barrier and saves no endings; the retry stops
    the loser at that op, which it never recorded."""
    app = sqlite_app()
    task = app.spawn("run", {})
    started, settled = threading.Event(), threading.Event()

    def fails_after_the_choice() -> None:
        started.set()
        settled.wait(10)
        raise TimeoutError("the provider did not answer")

    def attempt(tools: _Tools, wrap: Callable[[Any], Any]) -> Any:
        def program():
            return _described((yield from race([_calls("a"), _calls("b0")])))

        ctx = wrap(app.context(task))
        return DurableHandler(ctx, tools).run(program)

    held = _Tools({"a": lambda: started.wait(10), "b0": fails_after_the_choice})
    with pytest.raises(ExceptionGroup) as raised:
        attempt(held, lambda ctx: _Settled(ctx, settled))
    assert [type(leaf) for leaf in leaves(raised.value)] == [TimeoutError]
    ctx = app.context(task)
    assert ctx.peek_step(race_endings(0)) == (False, None)
    retry = _Tools()
    assert attempt(retry, lambda ctx: ctx) == ["chosen", [["won", 0, "a"], ["stopped", 1, None]]]
    assert retry.calls == []


def test_an_inner_races_save_in_flight_lands_before_the_outer_flag(sqlite_app, monkeypatch):
    """The inner race has decided and its save is slow; the outer race decides meanwhile. The race
    tree's lock holds the outer race's save until the inner save is done, so an inner choice, when
    one is saved, is saved before the outer one. The inner save finishes once the outer one has
    blocked on the tree's lock or, with no lock to block it, saved."""
    inner_saving, outer_reached = threading.Event(), threading.Event()
    order: list[str] = []
    inner_choice = race_prefix(0, 1) + race_choice(0).stored()
    monkeypatch.setattr(
        Stop,
        "tree_lock",
        lambda stop: (
            WatchedLock(threading.Lock(), outer_reached) if stop.tree is None else stop.tree
        ),
    )

    class _SlowInnerSave(_Settled):
        def settle(self, name: Key, value: Any) -> Any:
            if name.stored() == inner_choice:
                inner_saving.set()
                assert outer_reached.wait(10), "the outer save never reached the lock"
            stored = self._ctx.settle(name, value)
            order.append("inner" if name.stored() == inner_choice else name.stored())
            if name == race_choice(0):
                outer_reached.set()
            return stored

    def inner():
        return (yield from race([_calls("p0"), _calls("q0")]))

    def program():
        return _described((yield from race([_calls("won"), inner])))

    tools = _Tools({"won": lambda: inner_saving.wait(10)})
    app = sqlite_app()
    ctx = _SlowInnerSave(app.context(app.spawn("run", {})), threading.Event())
    DurableHandler(ctx, tools).run(program)
    choices = [name for name in order if name in ("inner", race_choice(0).stored())]
    assert choices[0] == "inner" or "inner" not in choices, choices


def test_a_viewer_reads_a_race_whose_branch_caught_a_domain_refusal(sqlite_app):
    """A branch's first call is refused by the domain and its second answered, under one name.
    A viewer over the tape passes the recorded refusal to the engine, which counts it, so the
    second call reads its own checkpoint and the view answers as the run did."""
    app = sqlite_app()
    task = app.spawn("run", {})
    asked: list[str] = []

    def refused_first() -> None:
        asked.append("r")
        if len(asked) == 1:
            gate = Step(name="r", op=CallTool(name="r", args={}, result_schema=str))
            raise Refused(gate, "not yet")

    def retrying():
        try:
            return (yield from call_tool("r", {}, str))
        except Refused:
            return (yield from call_tool("r", {}, str))

    def program():
        return _described((yield from race([retrying])))

    ctx = app.context(task)
    ran = DurableHandler(ctx, _Tools({"r": refused_first})).run(program)
    tape = {Key.parse(name) for name in keys(read_sqlite_conn(app.conn, task))}
    viewer = ViewingCtx(app.context(task), tape)
    assert DurableHandler(viewer, _Tools()).run(program) == ran


def test_a_gate_that_flips_after_a_crash_before_the_endings_fails_the_task(sqlite_app):
    """The worker dies before the endings are saved, and the gate then forwards what it refused.
    With no endings to rebuild, the divergence is the loser's error, and it fails the task at the
    barrier rather than becoming the loser's ending."""
    app = sqlite_app()
    task = app.spawn("run", {})
    decisions = iter([True, False])
    calls: list[str] = []

    def flipping(op: Any) -> Any:
        if isinstance(op, Step) and getattr(op.op, "name", "") == "b0" and next(decisions):
            raise Refused(op, "no")
        return (yield op)

    def loser():
        try:
            return (yield from call_tool("b0", {}, str))
        except Refused:
            return (yield from call_tool("c", {}, str))

    def program():
        return _described((yield from quorum(2, [_calls("a"), loser])))

    class _DiesAtTheEndings(_Settled):
        def settle(self, name: Key, value: Any) -> Any:
            if "endings" in name.stored():
                raise RuntimeError("the worker dies before the endings are saved")
            return self._ctx.settle(name, value)

    def attempt(wrap: Callable[[Any], Any]) -> Any:
        tools = _Tools()
        try:
            ctx = wrap(app.context(task))
            return DurableHandler(ctx, tools, op_layers=[flipping]).run(program)
        finally:
            calls.extend(tools.calls)

    with pytest.raises(RuntimeError, match="before the endings"):
        attempt(lambda ctx: _DiesAtTheEndings(ctx, threading.Event()))
    with pytest.raises(ExceptionGroup) as raised:
        attempt(lambda ctx: ctx)
    assert [type(leaf).__name__ for leaf in leaves(raised.value)] == ["RefusalDiverged"]
    assert "b0" not in calls


def _pure():
    """A body that returns without yielding an op."""
    return 7
    yield  # a generator, which never reaches its first yield


@pytest.mark.parametrize(
    "structure",
    ["scoped", "gather", "race"],
)
def test_a_flagged_loser_stops_at_a_structure(backend, structure):
    """The recorder's pin of the same name, run sequentially so the loser is flagged before its
    first op."""

    def loser():
        match structure:
            case "scoped":
                return (yield from scoped(Key.parse("s"), _pure))
            case "gather":
                return (yield from gather([_pure]))[0]
            case _:
                return (yield from race([_pure]))  # an inner race in a loser saves no choice

    def program():
        return _described((yield from race([_calls("a"), loser])))

    assert _run(backend, "sequential", program, _Tools()) == [
        "chosen",
        [["won", 0, "a"], ["stopped", 1, None]],
    ]


class _Veto(Refused):
    """A domain's own refusal type, which a record cannot rebuild."""


@pytest.mark.parametrize("shape", SHAPES)
def test_a_domain_refusal_subclass_calls_the_domain_again_on_a_retry(backend, shape):
    """A domain that refuses with its own subclass of `Refused` is called again on the next
    attempt, as it is outside a race; nothing records it as a gate's refusal."""

    class _Vetoing(_Tools):
        def run(self, op: DomainOp[Any]) -> Any:
            super().run(op)
            raise _Veto(Step(name="a", op=op), "no")

    def caught():
        try:
            return (yield from call_tool("a", {}, str))
        except _Veto:
            return "caught"

    def program():
        return _described((yield from race([caught])))

    def crash(ctx: Any, attempt: int) -> None:
        if attempt == 1:
            raise RuntimeError("the worker dies after the race")

    tools = _Vetoing()
    assert _run(backend, shape, program, tools, attempts=2, after=crash) == [
        "chosen",
        [["won", 0, "caught"]],
    ]
    assert tools.calls == ["a", "a"]


DEADLINE = datetime(2026, 9, 20, 12, 0, tzinfo=UTC)
"""The instant the deadline rows race against. A race reads one clock, `base.race_time`, so a
row holds that clock rather than waiting for a real one."""


@pytest.mark.parametrize("shape", SHAPES)
def test_D26_a_deadline_already_behind_the_race_stops_it_before_a_branch_runs(
    backend, shape, monkeypatch
):
    """A race reads its deadline before it launches a branch, so one whose deadline is already
    gone stops every branch at its first admission and calls no tool. This is the restart case:
    a crash before the choice can leave the retry starting with the deadline long behind it."""
    HeldClock(DEADLINE + timedelta(seconds=1)).on_races(monkeypatch)
    tools = _Tools()

    def program():
        return _described((yield from race([_calls("a"), _calls("b")], deadline=DEADLINE)))

    assert _run(backend, shape, program, tools) == [
        "timeout",
        [["stopped", 0, None], ["stopped", 1, None]],
    ]
    assert tools.calls == []


def test_D27_a_sequential_race_records_a_late_success_as_unchosen(backend, monkeypatch):
    """A branch already running when the deadline arrives finishes, which is the promise a
    sequential ctx can keep. Branch 0 moves the clock past the deadline on its way out, so its
    success is on record and late: unchosen rather than stopped, and branch 1 never starts."""
    clock = HeldClock(DEADLINE - timedelta(hours=1)).on_races(monkeypatch)

    def past_the_deadline() -> object:
        clock.advance_to(DEADLINE + timedelta(seconds=1))
        return None

    tools = _Tools({"a": past_the_deadline})

    def program():
        return _described((yield from race([_calls("a"), _calls("b")], deadline=DEADLINE)))

    assert _run(backend, "sequential", program, tools) == [
        "timeout",
        [["unchosen", 0, "a"], ["stopped", 1, None]],
    ]
    assert tools.calls == ["a"]


@pytest.mark.parametrize("shape", SHAPES)
def test_D28_a_retry_is_served_the_timeout_with_the_deadline_ahead_of_it(
    backend, shape, monkeypatch
):
    """The code-side tooth for `deadlineNotExtended`: the first attempt times out and dies, and
    the retry runs on a worker whose clock reads an hour BEFORE the deadline. The stored choice
    stands, so a handler that re-decided would reopen a race the first attempt had closed."""
    HeldClock(DEADLINE + timedelta(seconds=1)).on_races(monkeypatch)

    def program():
        return _described((yield from race([_calls("a"), _calls("b")], deadline=DEADLINE)))

    def crash_once(ctx: Any, attempt: int) -> None:
        if attempt == 1:
            HeldClock(DEADLINE - timedelta(hours=1)).on_races(monkeypatch)
            raise RuntimeError("the worker dies after the race")

    kind, endings = _run(backend, shape, program, _Tools(), attempts=2, after=crash_once)
    assert kind == "timeout"
    assert [ending for ending in endings if ending[0] == "won"] == []


@pytest.mark.parametrize("shape", SHAPES)
def test_D29_a_crash_before_the_choice_meets_its_deadline_already_gone(
    backend, shape, monkeypatch
):
    """The state a restart is really in. The first attempt starts with the deadline an hour ahead
    and dies before saving a choice, so nothing durable says how the race went; the retry starts
    with it an hour behind. The deadline is the workflow's own instant either way, so the retry
    times out at once and calls no tool, where D28 could have been served a stored choice.

    On the concurrent shape `a` moves the clock only once the race has stamped `b`'s ending, which
    puts that ending before the deadline in every run. So `b` raises:

    | `b`     | `b`'s ending, as stamped | the race decides          | attempt 1 stores |
    |---------|--------------------------|---------------------------|------------------|
    | answers | before the deadline      | `b`, in time              | the choice       |
    | raises  | before the deadline      | nothing; a raise fails it | nothing          |
    """
    clock = HeldClock(DEADLINE - timedelta(hours=1)).on_races(monkeypatch)
    calls_by_attempt: dict[int, list[str]] = {}
    b_threads: list[threading.Thread] = []
    b_stamped = threading.Event()
    stamp = Racing.stamp

    def stamped(racing: Racing) -> float:
        at = stamp(racing)
        if threading.current_thread() in b_threads:
            b_stamped.set()
        return at

    monkeypatch.setattr(Racing, "stamp", stamped)

    def die() -> object:
        if shape == "concurrent" and not b_stamped.wait(10):
            pytest.fail("the race never stamped b's ending")  # a BaseException crosses the branch
        clock.advance_to(DEADLINE + timedelta(hours=1))
        raise ZeroDivisionError("a programming error before any choice")

    def fail() -> object:
        b_threads.append(threading.current_thread())
        raise ZeroDivisionError("a second programming error before any choice")

    tools = _Tools({"a": die, "b": fail})

    def program():
        return _described((yield from race([_calls("a"), _calls("b")], deadline=DEADLINE)))

    def fresh(ctx: Any) -> Any:
        tools.calls.clear()  # `after` does not run on the attempt that raises, so clear here
        return ctx

    def record(ctx: Any, attempt: int) -> None:
        calls_by_attempt[attempt] = list(tools.calls)

    result = _run(backend, shape, program, tools, attempts=2, wrap=fresh, after=record)
    assert result == ["timeout", [["stopped", 0, None], ["stopped", 1, None]]]
    assert calls_by_attempt[2] == [], "the retry called a tool under a deadline already gone"


def _raises_code():
    """A branch whose code raises before its first op, so a retry raises it again."""

    def branch():
        raise ValueError("a programming error in the branch")
        yield  # a generator, which never reaches its first yield

    return branch


def _raises_after_its_op(name: str):
    """A branch whose code raises once its op is on record, so a retry serves the op and raises."""

    def branch():
        yield from call_tool(name, {}, str)
        raise ValueError("a programming error after the op")

    return branch


def _ended(backend: Any, shape: str, program: Callable[[], Any], attempts: int) -> Any:
    """Run `program` as one task to its end, and return the task's state."""
    name = private("race")

    def body(params: Any, ctx: Any) -> Any:
        held: Any = _Sequential(ctx) if shape == "sequential" else ctx
        return DurableHandler(held, _Tools()).run(program)

    backend.register_body(name, body)
    snapshot = backend.run_until_result(backend.spawn(name, str(uuid4()), max_attempts=attempts))
    assert snapshot is not None
    return snapshot.state


NO_WINNERS_HOLDING_AN_ERROR = {
    "a refusal read before the errors": lambda: quorum(
        3, [_refuses("no"), _raises_code(), _raises_code()]
    ),
    "a refusal read after the errors": lambda: quorum(
        3, [_raises_code(), _raises_code(), _refuses("no")]
    ),
    "a deadline already gone": lambda: race(
        [_raises_code()], deadline=datetime(2000, 1, 1, tzinfo=UTC)
    ),
    "a refusal read before a raise after an op": lambda: quorum(
        3, [_refuses("no"), _calls("a"), _raises_after_its_op("x")]
    ),
    "a refusal read after a raise after an op": lambda: quorum(
        3, [_raises_after_its_op("x"), _calls("a"), _refuses("no")]
    ),
}


@pytest.mark.parametrize("shape", SHAPES)
@pytest.mark.parametrize("race_of", list(NO_WINNERS_HOLDING_AN_ERROR))
def test_a_race_of_no_winners_holding_an_error_fails_its_task_in_every_order(
    backend, shape, race_of
):
    """A race answers a choice of no winners only from an attempt in which no branch raised, so
    whether the task answers cannot turn on which branch was read first."""

    def program():
        return _described((yield from NO_WINNERS_HOLDING_AN_ERROR[race_of]()))

    assert _ended(backend, shape, program, attempts=3) == "failed"


def _until(event: threading.Event) -> None:
    assert event.wait(10), "a hold was never released"


class _ReleasedByChoice:
    """Wraps a ctx and sets `settled` when the race's choice lands, and for nothing else.

    `_Settled` fires on every settle, so a loser is released by whatever the
    winner checkpointed first. Keying on the choice names the event the assertion is about."""

    def __init__(self, ctx: Any, settled: threading.Event, choice: Key) -> None:
        self._ctx, self._settled, self._choice = ctx, settled, choice

    def settle(self, name: Key, value: Any) -> Any:
        stored = self._ctx.settle(name, value)
        if name == self._choice:
            self._settled.set()
        return stored

    def __getattr__(self, name: str) -> Any:
        return getattr(self._ctx, name)


ENCLOSED_HOLDING_AN_ERROR = {
    "hopeless": lambda: quorum(3, [_refuses("no"), _raises_code(), _calls("slow")]),
    "still winnable": lambda: quorum(2, [_raises_code(), _calls("slow"), _calls("slow2")]),
}


@pytest.mark.parametrize("inner", list(ENCLOSED_HOLDING_AN_ERROR))
def test_an_inner_race_its_outer_choice_ends_stops_whatever_its_branches_raised(backend, inner):
    """The inner race is held open past the outer choice, which names it a loser: the winner
    waits until the inner race is inside its first call, and that call waits for the choice. It
    stops, as every loser does, so the outer race answers on its first attempt, the loser
    `Stopped`."""
    released, inside = threading.Event(), threading.Event()

    def held() -> None:
        inside.set()
        _until(released)

    tools = _Tools({"slow": held, "slow2": held, "w": lambda: _until(inside)})
    attempts: list[int] = []

    def program():
        return _described((yield from race([ENCLOSED_HOLDING_AN_ERROR[inner], _calls("w")])))

    def record(ctx: Any, attempt: int) -> None:
        attempts.append(attempt)

    result = _run(
        backend,
        "concurrent",
        program,
        tools,
        attempts=2,
        wrap=lambda ctx: _ReleasedByChoice(ctx, released, race_choice(0)),
        after=record,
    )
    assert (result, attempts) == (["chosen", [["stopped", 0, None], ["won", 1, "w"]]], [1])
    assert {"slow", "slow2"} & set(tools.calls), "the inner race never reached its first call"


def _races_for_outer(op: Any) -> Any:
    """A layer that answers the step `outer` with a race of its own, and goes on from the race's
    error with a value."""
    if isinstance(op, Step) and op.name == "outer":
        try:
            return (yield Race(want=1, branches=(lambda: ask_llm("w", "w", str),)))
        except RuntimeError:
            return "recovered"
    return (yield op)


def _fail_settling(monkeypatch: pytest.MonkeyPatch, ctx: Any, key: Key, why: str) -> None:
    """Make `ctx`'s write of `key` fail, as a store error or a death there would."""
    settle = ctx.settle

    def failing(name: Key, value: Any) -> Any:
        if name == key:
            raise RuntimeError(why)
        return settle(name, value)

    monkeypatch.setattr(ctx, "settle", failing)


@pytest.mark.parametrize("concurrent", [False, True], ids=["sequential", "concurrent"])
@pytest.mark.parametrize(
    ("shares", "spent"), [(True, 0.25), (False, 0.0)], ids=["shares", "before shares"]
)
def test_a_races_spend_reaches_the_meter_when_its_choice_fails_to_save(
    concurrent, shares, spent, sqlite_app, monkeypatch
):
    """The branch's model call is recorded before the choice's save fails, and a layer goes on
    from the race's error. A run with branch shares keeps the call's spend, as it keeps a gather's
    raised round's; a run recorded before them replays as it was written, without it."""
    if not shares:
        monkeypatch.setattr(
            sqlite_engine,
            "admitted",
            lambda params, root: {**params, FORMAT_PARAM: NEWEST_FORMAT.value},
        )
    app = sqlite_app()
    ctx = SqliteTaskContext(
        app.conn, app.spawn("run", {}), app.write_lock if concurrent else None, clock=app.clock
    )
    _fail_settling(monkeypatch, ctx, race_choice(0), "the store failed at the choice")

    def program():
        return (yield from call_tool("outer", {}, str))

    handler = DurableHandler(
        ctx,
        MeteredInterpreter(llm=lambda op: ("ans", Usage(cost=0.25)), tools=lambda op: None),
        op_layers=[_races_for_outer],
    )
    assert handler.run(program) == "recovered"
    assert handler.meter.cost == spent


class _FailsThenUnretryable:
    """A tool that raises an error a layer answers, then on its next call one no layer does."""

    def __init__(self) -> None:
        self.calls = 0

    def run(self, op: DomainOp[Any]) -> Any:
        self.calls += 1
        if self.calls == 1:
            raise ValueError("temporary")
        raise Unretryable("permanent")


def _falls_back(op: Any) -> Any:
    try:
        return (yield op)
    except ValueError:
        return "fallback"


def test_a_saved_winner_that_no_longer_wins_fails_the_race(sqlite_app, monkeypatch):
    """The winner's value came from a layer's fallback, which the record does not hold. The choice
    is saved and the attempt dies before the endings are; on the next attempt the winner raises.
    The race fails with `EndingLost`, where it would otherwise answer with no winner."""
    app = sqlite_app()
    ctx = SqliteTaskContext(app.conn, app.spawn("run", {}), None, clock=app.clock)
    tools = _FailsThenUnretryable()

    def program():
        return (yield from race([lambda: call_tool("x", {}, str)]))

    with monkeypatch.context() as dying:
        _fail_settling(dying, ctx, race_endings(0), "death before the endings")
        with pytest.raises(RuntimeError, match="death before the endings"):
            DurableHandler(ctx, tools, op_layers=[_falls_back]).run(program)
    with pytest.raises(EndingLost):
        DurableHandler(ctx, tools, op_layers=[_falls_back]).run(program)
