"""`formal/quint/gather.qnt`'s runs, replayed on both engines.

The model's workflow is a step, a gather of two branches, and a step; each branch steps, waits
for its event, refuses when the event denies, and steps again. Each model step is taken on the
code, and after it the tape and what the engine shows off the tape are compared with the model's
state (`tests/_replay.py`)."""

from datetime import timedelta
from typing import Any, Literal

import _itf as itf
import _replay
import pytest
from _conformance import Fault
from _steps import called_step
from pydantic import BaseModel

from effective.api import await_event, call_tool, gather
from effective.checkpoints import is_engine_internal
from effective.domain import CallTool, DomainOp
from effective.engines import REPARK_MARGIN
from effective.govern import Refused
from effective.handlers.durable import GOVERNED
from effective.keys import Key, Segment, compose_key, gather_prefix
from effective.layers import TransientError
from effective.ops import AwaitEvent

BRANCHES = (0, 1)
TOOLS = {1: "first", 2: "zero", 3: "one", 4: "zerothen", 5: "onethen", 9: "last"}
"""The tool each of the model's steps calls, by the model's step number."""


def before(b: int) -> int:
    return 2 + b


def after(b: int) -> int:
    return 4 + b


class Verdict(BaseModel):
    verdict: Literal["approve", "deny"]


class Effects:
    """The domain: each tool call counted, and one aimed call failing once with an error other
    than a refusal, which a retry clears."""

    def __init__(self) -> None:
        self.calls: dict[str, int] = {tool: 0 for tool in TOOLS.values()}
        self.failing: str | None = None

    def run(self, op: DomainOp) -> Any:
        assert isinstance(op, CallTool)
        if op.name == self.failing:
            self.failing = None
            raise TransientError(f"{op.name} failed once")
        self.calls[op.name] += 1
        return self.calls[op.name]


class EmitAtPeek:
    """A ctx whose peek of one armed event emits it and reports it missing: the event lands after
    the branch's peek and before the barrier re-arms (the model's `claim(late, _)`)."""

    def __init__(self, ctx: Any, late: dict[str, Any]) -> None:
        self._ctx, self._late = ctx, late

    def peek_event(self, name: Key) -> tuple[bool, Any]:
        armed = self._late.get("event")
        if armed is not None and name.stored() == armed.stored():
            del self._late["event"]
            self._late.pop("emit")()
            return False, None
        return self._ctx.peek_event(name)

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._ctx, attr)


class WithoutRepark:
    """A ctx without the engine's `repark`, which the barrier reads through `getattr`: the wake
    race falls to `GatherWakeRace` and the engine's retry. The model's `onRace = "retry"`."""

    def __init__(self, ctx: Any) -> None:
        self._ctx = ctx

    def __getattr__(self, attr: str) -> Any:
        if attr == "repark":
            raise AttributeError(attr)
        return getattr(self._ctx, attr)


class GatherRun:
    """The adapter for `gather.qnt`: its workflow on an engine, stepped as the model steps.

    - `approve(b)`, `deny(b)`: branch b's event is emitted with that verdict. An event is the
      engine's, not the run's, so the tape gains nothing.
    - `claim(late, fault)`: one claim of the task. With `late`, branch `late`'s event is emitted
      as its peek misses it; with `fault`, branch `fault`'s first step with no checkpoint fails
      once. After a repark the claim first waits out the engine's repark margin, a delay the
      model leaves out. It appends each step the claim runs, and the first claim also its
      admission record (`GOVERNED`), which the model leaves out.

    Off the tape: the event the task is parked on, as the engine's reader of parked tasks reports
    it; the engine's attempt count; how many times each step's effect ran; and the task's result
    once it has completed."""

    def __init__(self, backend: Any, clock: Any, wrap: Any = None) -> None:
        self.backend, self.clock = backend, clock
        token = "t" + __import__("uuid").uuid4().hex[:8]
        keys = (compose_key(t"left:{Segment(token)}"), compose_key(t"right:{Segment(token)}"))
        self.events = [
            k.prefixed(gather_prefix(0, b)) for k, b in zip(keys, BRANCHES, strict=True)
        ]
        self.effects = Effects()
        self.late: dict[str, Any] = {}
        late = self.late

        def branch(b: int):
            def thunk():
                yield from call_tool(TOOLS[before(b)], {}, int)
                answer = yield from await_event(keys[b], Verdict)
                if answer.verdict == "deny":
                    raise Refused(AwaitEvent(name=keys[b], schema=Verdict), str(b))
                yield from call_tool(TOOLS[after(b)], {}, int)
                return b

            return thunk

        def wf(_run_id: str):
            yield from call_tool(TOOLS[1], {}, int)
            try:
                joined = yield from gather([branch(b) for b in BRANCHES])
            except ExceptionGroup as group:
                return {"refused": sorted(int(str(error)) for error in group.exceptions)}
            yield from call_tool(TOOLS[9], {}, int)
            return {"done": joined}

        def wrapped(ctx: Any) -> Any:
            ctx = EmitAtPeek(ctx, late)
            return ctx if wrap is None else wrap(ctx)

        name = f"gather-model-{token}"
        backend.register(name, wf, self.effects, Fault(), (), wrapped)
        self.task = backend.spawn(name, f"run-{token}")
        self.snap: Any = None
        self.admitted = False
        self.recorded: set[int] = set()
        self.keys = {1: called_step(TOOLS[1]), 9: called_step(TOOLS[9])} | {
            s: called_step(TOOLS[s], gather_prefix(0, b))
            for b in BRANCHES
            for s in (before(b), after(b))
        }
        """Each model step's checkpoint name."""

    def step(self, step: _replay.Step) -> None:
        action, b, fault = step.action
        match action:
            case "approve" | "deny":
                self.backend.emit_event(self.task, self.events[b], {"verdict": action})
            case "claim":
                if b >= 0:
                    self.late["event"] = self.events[b]
                    self.late["emit"] = lambda: self.backend.emit_event(
                        self.task, self.events[b], {"verdict": "approve"}
                    )
                if fault >= 0:
                    unrecorded = (
                        before(fault)
                        if self.keys[before(fault)] not in self.tape()
                        else after(fault)
                    )
                    self.effects.failing = TOOLS[unrecorded]
                if self.snap is not None and self.snap.state == "sleeping":
                    self.clock.advance(timedelta(seconds=REPARK_MARGIN))
                self.backend.engine.work_batch()
                self.snap = self.backend.engine.fetch_task_result(self.task)
                assert not self.late, "the late event's peek was never reached"
                assert self.effects.failing is None, "the aimed step was never reached"

    def tape(self) -> dict[str, Any]:
        """The run's checkpoints by name, less the engine's own rows."""
        states = self.backend.checkpoint_states(self.task)
        return {k.stored(): v for k, v in states.items() if not is_engine_internal(k.stored())}

    def segment(self, step: _replay.Step) -> dict[str, Any]:
        """Each step the claim records, holding its effect's value, which counts its runs; the
        first claim also records its admission."""
        if step.action[0] != "claim":
            return {}
        record, runs = step.state["record"], step.state["runs"]
        segment: dict[str, Any] = {self.keys[s]: runs[s] for s in record - self.recorded}
        if not self.admitted:
            segment[GOVERNED.stored()] = None
            self.admitted = True
        self.recorded |= record
        return segment

    def observe(self) -> tuple[Any, ...]:
        parked = [p.wake_event for p in self.backend.parked(self.task)]
        done = self.snap is not None and self.snap.state == "completed"
        return (
            parked[0] if parked else None,
            self.backend.task_attempts(self.task),
            dict(self.effects.calls),
            self.snap.result if done else None,
        )

    def expect(self, state: _replay.State) -> tuple[Any, ...]:
        match state["phase"]:
            case "done":
                result: Any = {"done": list(BRANCHES)}
            case "refused":
                result = {"refused": sorted(state["refusedBy"])}
            case _:
                result = None
        return (
            self.events[state["waitingOn"]].stored() if state["phase"] == "parked" else None,
            state["attempts"],
            {TOOLS[s]: n for s, n in state["runs"].items()},
            result,
        )


@pytest.mark.parametrize(
    "trace",
    itf.replays(
        "tests/test_gather_replay.py::"
        "test_each_run_of_the_gather_model_runs_as_the_model_on_both_engines"
    ),
    ids=lambda trace: trace.name,
)
def test_each_run_of_the_gather_model_runs_as_the_model_on_both_engines(trace, held_backend):
    """A run of `gather.qnt` that ends done or refused (`just formal-traces` writes them from the
    model's witnesses), replayed on an engine step by step: at each step the tape gains the steps
    the model's claim records, each holding one run of its effect, and the task is parked on the
    model's event, has spent the model's attempts, and has run each effect as often as the model;
    once the model's run ends, the task has completed with the model's result."""
    run = itf.states(trace.file)
    assert run[-1]["phase"] in ("done", "refused"), "the trace must end"
    _replay.replay_taped(run, GatherRun(*held_backend))


@pytest.mark.parametrize(
    "trace",
    itf.replays(
        "tests/test_gather_replay.py::"
        "test_the_checkers_counterexample_replays_on_a_ctx_without_repark"
    ),
    ids=lambda trace: trace.name,
)
def test_the_checkers_counterexample_replays_on_a_ctx_without_repark(trace, held_backend):
    """With `repark` hidden from the handler, each engine follows the checker's run of
    `onRace = "retry"` at every step: the wake race spends an attempt, breaking
    `raceSpendsNoAttempt` as the model does."""
    run = itf.states(trace.file)
    assert run[-1]["attempts"] > 1 + run[-1]["faults"], "the trace is a counterexample"
    _replay.replay_taped(run, GatherRun(*held_backend, wrap=WithoutRepark))
