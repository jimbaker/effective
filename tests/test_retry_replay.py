"""`formal/quint/retry.qnt`'s runs over two steps, replayed on both engines.

The model's workflow calls two tools and, after the second, raises on the value it was handed for
the first when that value is bad; it may catch a refusal, and an op layer may answer an error at
either call with a fallback. The engine's retry runs at once, as on SQLite and on Absurd's
default strategy. Each read the model takes is scripted on the code: the tool returns a value,
returns a value whose twin the tape gives back (a dict, its keys in another order), raises, or
refuses, or the store fails before the call or after it, losing the write. The whole run is taken
at once, and the tape and what the run shows are compared with the model's at every step
(`tests/_replay.py`'s `replay_scheduled`)."""

import sqlite3
from collections.abc import Callable, Sequence
from functools import partial
from typing import Any

import _itf as itf
import _replay
import pytest
from _conformance import Fault
from _steps import called_step

from effective.api import call_tool
from effective.checkpoints import is_engine_internal
from effective.govern import Refused
from effective.handlers.durable import GOVERNED
from effective.keys import Key
from effective.layers import op_layer

OPS = (0, 1)
BADS = ("bad", "refused", "fallback")
RAISED = {
    "bug": "ValueError",
    "fresh": "TimeoutError",
    "store": "OperationalError",
    "refusal": "Refused",
}
"""The error each of the model's raises is, as the engine reports a failure's kind."""


def tool(k: int) -> str:
    return f"op{k}"


TWIN = ("a", "zz")
"""A twin's keys as the run that records it is handed them, which is both engines' stored order:
no value they keep comes back changed. `_Store` gives it back with its keys the other way, as the
model lets a store do."""


def twin(value: str) -> dict[str, Any]:
    return dict(zip(TWIN, (0, value), strict=True))


def seen(value: Any, recorded: Callable[[], Any]) -> str:
    """A value user code was handed, in the model's terms: a twin in the tool's key order is the
    value it carries, and the value the tape `recorded`, in the other order, is the twin it gives
    back."""
    match value:
        case {"a": 0, "zz": str(carried)} if tuple(value) == TWIN:
            return carried
        case dict() if tuple(value) == TWIN[::-1] and value == recorded():
            return "canon"
        case str():
            return value
        case _:
            raise AssertionError(f"a value no model step hands: {value!r}")


class Scripted:
    """The tools, each call answering as the read the model takes next scripts it."""

    def __init__(self) -> None:
        self.next: dict[str, Callable[[Any], Any]] = {}

    def run(self, op: Any) -> Any:
        answer = self.next.pop(op.name, None)
        assert answer is not None, f"{op.name} ran where the model reads the tape"
        return answer(op)


def answer(outcome: str, value: str, stored: str) -> Callable[[Any], Any] | None:
    """The tool's answer to a read with this outcome, or `None` where the tool is not called."""
    match outcome:
        case "written" | "writeLost":
            return lambda _op: twin(value) if stored == "canon" else value
        case "thunkRaised":

            def times_out(_op: Any) -> Any:
                raise TimeoutError("the tool timed out")

            return times_out
        case "refused":

            def refuses(op: Any) -> Any:
                raise Refused(op, "no")

            return refuses
        case _:
            return None


class RetryRun:
    """The adapter for `retry.qnt`: its workflow on an engine, its reads scripted from the run.

    - `readTape`: the workflow reaches op k's call, and the next read is scripted there: the
      tool's answer, and for `storeRaised` and `writeLost` the store failing before the call or
      after it. A hit scripts nothing, so a tool called on a hit fails the replay.
    - `finish`: the workflow has made both calls.

    A step's effects are complete when the code reaches the next step: the next call, the
    finish, the next attempt's start, or the task's end. That is where the run shows the step:
    the attempt it runs as, the task's state and the kind of error it failed of once it has
    ended, and the value user code was last handed for each op."""

    def __init__(self, backend: Any, clock: Any) -> None:
        self.backend = backend
        self.attempt = 0
        self.handed: dict[int, str] = dict.fromkeys(OPS, "")
        self.tools = Scripted()
        self.store: dict[str, str] = {}
        self.keys = {k: called_step(tool(k)) for k in OPS}
        self.taken: Sequence[_replay.Step] = ()
        self.cursor = 0
        self.pending = False
        self.observed: list[tuple[Any, ...]] = []
        self.taped: list[dict[str, Any]] = [{}]
        self.task: Any = None

    def run(self, taken: Sequence[_replay.Step]) -> list[tuple[Any, ...]]:
        self.taken = taken
        prog = taken[0].state["prog"]
        assert prog["ops"] == ["step", "step"], "a run of two steps"
        assert not prog["delayed"], "a retry that runs at once"
        run = self

        def wf(_run_id: str):
            for k in OPS:
                run.reach("readTape", k)
                try:
                    got = yield from call_tool(tool(k), {}, object)
                except Refused:
                    if not prog["catches"]:
                        raise
                    got = "refused"
                run.handed[k] = seen(got, partial(run.recorded, k))
            run.reach("finish")
            if prog["bug"] and run.handed[0] in BADS:
                raise ValueError("user code raised on the value it was handed")
            return "done"

        @op_layer
        def fallback(op: Any):
            try:
                return (yield op)
            except Refused:
                raise
            except Exception:
                return "fallback"

        token = "t" + __import__("uuid").uuid4().hex[:8]
        task_name = f"retry-model-{token}"
        layers = (fallback,) if prog["layered"] else ()
        self.backend.register(task_name, wf, self.tools, Fault(), layers, self.attempted)
        self.task = self.backend.spawn(task_name, f"run-{token}")
        self.snapshot = self.backend.run_until_result(self.task)
        self.show()
        return self.observed

    def attempted(self, ctx: Any) -> Any:
        """Each attempt's ctx: the store, failing where the run scripts it."""
        self.attempt += 1
        self.show()
        return _Store(ctx, self)

    def reach(self, action: str, k: int | None = None) -> None:
        self.show()
        step = self.taken[self.cursor]
        self.cursor += 1
        assert step.action[0] == action, f"the code reached {action} at {step.action!r}"
        if action == "readTape":
            assert k is not None
            _, outcome, value, stored = step.action
            if (tools := answer(outcome, value, stored)) is not None:
                self.tools.next[tool(k)] = tools
            if outcome in ("storeRaised", "writeLost"):
                self.store[self.keys[k]] = outcome
        self.pending = True

    def show(self) -> None:
        """What the run shows of the step it last took, once that step's effects are complete."""
        if not self.pending:
            return
        self.pending = False
        ended = self.task is not None and getattr(self, "snapshot", None) is not None
        state, kind = (
            (self.snapshot.state.value, self.backend.failure_kind(self.snapshot))
            if ended
            else ("running", None)
        )
        self.observed.append((self.attempt, state, kind, dict(self.handed)))
        self.taped.append(self.tape())

    def tape(self) -> dict[str, Any]:
        if self.task is None:
            return {}
        states = self.backend.checkpoint_states(self.task)
        return {k.stored(): v for k, v in states.items() if not is_engine_internal(k.stored())}

    def recorded(self, k: int) -> Any:
        """The value the tape holds for op `k`."""
        return self.tape().get(self.keys[k])

    def tapes(self) -> list[dict[str, Any]]:
        return self.taped

    def segment(self, step: _replay.Step) -> dict[str, Any]:
        """A write lands the value the tool returned; every
        other read writes nothing. The first step also lands the run's admission record
        (`GOVERNED`), which the model leaves out."""
        admitted = {GOVERNED.stored(): None} if step.index == 1 else {}
        match step.action:
            case ("readTape", "written", value, stored):
                k = step.state["cur"]["pc"] - 1
                return admitted | {self.keys[k]: twin(value) if stored == "canon" else value}
            case _:
                return admitted

    def expect(self, state: _replay.State) -> tuple[Any, ...]:
        match state["status"]:
            case "running":
                shown: tuple[Any, Any] = ("running", None)
            case "done":
                shown = ("completed", None)
            case _:
                shown = ("failed", RAISED[state["lastRaise"]])
        return (state["attempt"], *shown, dict(state["handed"]))


class _Store:
    """The engine's ctx, its step failing where the run scripts a store error: before the call,
    or after it, losing the write. A recorded dict comes back with its keys the other way."""

    def __init__(self, ctx: Any, run: RetryRun) -> None:
        self._ctx = ctx
        self._run = run

    def step(self, name: Key, thunk: Callable[[], Any], /) -> Any:
        match self._run.store.pop(name.stored(), None):
            case "storeRaised":
                raise sqlite3.OperationalError("the store failed before the call")
            case "writeLost":
                thunk()
                raise sqlite3.OperationalError("the store lost the write")
            case _:
                ran: list[bool] = []

                def noted() -> Any:
                    ran.append(True)
                    return thunk()

                match self._ctx.step(name, noted):
                    case dict() as recorded if not ran:
                        return dict(reversed(recorded.items()))
                    case value:
                        return value

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._ctx, attr)


@pytest.mark.parametrize(
    "trace",
    itf.replays(
        "tests/test_retry_replay.py::"
        "test_each_run_of_the_retry_model_retries_as_the_model_on_both_engines"
    ),
    ids=lambda trace: trace.name,
)
def test_each_run_of_the_retry_model_retries_as_the_model_on_both_engines(trace, held_backend):
    """A run of `retry.qnt` over two steps (`just formal-traces` writes them from the model's
    witnesses), replayed on an engine: at every step the tape gains what the model's read wrote,
    user code holds the values the model hands it, and the task runs as the model's attempt; once
    the model's run ends, the task has ended as the model's, failing of the error the model
    raised."""
    _replay.replay_scheduled(itf.states(trace.file), RetryRun(*held_backend))
