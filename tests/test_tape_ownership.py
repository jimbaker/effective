"""The tape owns what it records, and each run owns what it is handed.

A workflow may mutate a value an op returned, as ordinary Python, without recording the mutation.
The record and every replay must then see the value the op returned, so the record keeps a copy
and each run is handed its own.
"""

import errno
from collections import OrderedDict, defaultdict
from collections.abc import Callable
from threading import Lock
from typing import Any

import pytest
from pydantic import BaseModel, PrivateAttr

from effective.api import call_tool, race
from effective.budget import MeasuredBudget
from effective.choice import Chosen, Won
from effective.contexts import RecordingCtx, ReplayCtx, ResumeCtx
from effective.cost import Usage
from effective.domain import CallTool
from effective.fork import OpIndex, fork_at, measured_drive
from effective.govern import BudgetRefused, Exceeded, Refused
from effective.handlers.base import copied_error
from effective.handlers.durable import DurableHandler, SeedingCtx
from effective.handlers.recording import RecordingHandler
from effective.handlers.replay import ReplayHandler
from effective.keys import Key
from effective.ops import Step


def _appends():
    values = yield from call_tool("fetch", {}, list[int])
    values.append(7)
    return len(values)


def test_a_replay_returns_what_the_recording_returned_after_the_workflow_mutates_a_result():
    recording = RecordingHandler({"tool:fetch": []})
    recorded = recording.run(_appends)
    replay = ReplayHandler(recording.trace)
    assert (recorded, replay.run(_appends), replay.run(_appends)) == (1, 1, 1)
    assert recording.trace[0].result == []


def test_the_tape_keeps_the_arguments_an_op_was_sent_with():
    def sends():
        args: dict[str, Any] = {"q": 1}
        yield from call_tool("fetch", args, list[int])
        args["q"] = 2
        return None

    recording = RecordingHandler({"tool:fetch": []})
    recording.run(sends)
    match recording.trace[0].op:
        case Step(op=CallTool(args=args)):
            assert args == {"q": 1}
        case unexpected:
            raise AssertionError(unexpected)


NAME = Key.parse("fetch")


def _mutating(ctx: Any) -> int:
    values = ctx.step(NAME, lambda: [])
    values.append(7)
    return len(values)


@pytest.mark.parametrize(
    "again",
    [lambda log: ReplayCtx(log), lambda log: ResumeCtx(log)],
    ids=["replay", "resume"],
)
def test_a_logged_step_hands_each_run_the_value_it_logged(again: Callable[[Any], Any]):
    recording = RecordingCtx()
    assert _mutating(recording) == 1
    ctx = again(recording.log)
    assert (_mutating(ctx), _mutating(ctx)) == (1, 1)
    assert recording.log[NAME] == []


def test_a_refusal_the_workflow_annotates_is_thrown_afresh_on_replay():
    """The policy's refusal carries a note of its own, and the workflow adds one."""

    def refuse(op):
        refused = Refused(op, "denied")
        refused.add_note("by the policy")
        raise refused
        yield op

    def program():
        try:
            yield from call_tool("read", {}, int)
        except Refused as caught:
            caught.add_note("handled")
            return len(caught.__notes__)
        return 0

    recording = RecordingHandler({}, op_layers=[refuse])
    recorded = recording.run(program)
    replay = ReplayHandler(recording.trace)
    assert (recorded, replay.run(program), replay.run(program)) == (2, 2, 2)


class Locked(BaseModel):
    """A result whose private attribute holds a lock, which no copy can take."""

    value: int
    _lock: Any = PrivateAttr(default_factory=Lock)


def test_a_model_result_with_a_private_lock_records_and_replays():
    def program():
        result = yield from call_tool("read", {}, Locked)
        return result.value

    recording = RecordingHandler({"tool:read": Locked(value=1)})
    assert recording.run(program) == 1
    assert ReplayHandler(recording.trace).run(program) == 1


class Worker:
    """A race branch bound to an object holding a lock."""

    def __init__(self) -> None:
        self.lock = Lock()

    def branch(self):
        return (yield from call_tool("leaf", {}, int))


def test_a_race_of_a_lock_holders_bound_method_records_and_replays():
    def program():
        match (yield from race([Worker().branch])):
            case Chosen(winners=(Won(value=value),)):
                return value
            case unexpected:
                raise AssertionError(unexpected)

    recording = RecordingHandler({"race:0,0;tool:leaf": 1})
    assert recording.run(program) == 1
    assert ReplayHandler(recording.trace).run(program) == 1


def _reads_then_decides():
    values = yield from call_tool("read", {}, list)
    values.append(1)
    yield from call_tool("decision", {}, int)
    return len(values)


class _Unasked:
    """A domain the fork's prefix never reaches: every op before the fork point is replayed."""

    def run_metered(self, op):
        raise AssertionError(f"the fork's prefix called the domain with {op!r}")


def test_a_fork_leaves_the_tape_it_replays_as_recorded():
    recording = RecordingHandler({"tool:read": [], "tool:decision": 0})
    assert recording.run(_reads_then_decides) == 1
    assert fork_at(_reads_then_decides, recording.trace, OpIndex(1), 2, _Unasked()).result == 1
    assert recording.trace[0].result == []


def test_a_measured_replay_returns_what_the_measured_run_returned():
    class Tools:
        def run_metered(self, op):
            return [], Usage()

    def program():
        values = yield from call_tool("read", {}, list)
        values.append(1)
        return len(values)

    budget = MeasuredBudget(overall=1, run_id="r")
    recorded = measured_drive(program, budget, Tools(), {})
    replayed = [
        measured_drive(program, budget, Tools(), {}, recorded=recorded.trace).result
        for _ in range(2)
    ]
    assert (recorded.result, *replayed) == (1, 1, 1)


def test_a_seeded_run_leaves_its_seed_as_given():
    class Tools:
        def run(self, op):
            raise AssertionError(f"the seeded prefix called the domain with {op!r}")

    def program():
        values = yield from call_tool("read", {}, Any)
        values.append(1)
        return len(values)

    read = Key.parse("step;tool:read")
    seed: dict[Key, Any] = {read: []}
    ctx = SeedingCtx(RecordingCtx(), seed, fork_point=Key.parse("review:decision"))
    assert DurableHandler(ctx, Tools()).run(program) == 1
    assert seed[read] == []


def test_a_result_keeps_the_references_its_parts_share():
    shared: list[int] = []

    def program():
        result = yield from call_tool("read", {}, dict)
        result["left"].append(1)
        return len(result["right"])

    recording = RecordingHandler({"tool:read": {"left": shared, "right": shared}})
    assert recording.run(program) == 1
    assert ReplayHandler(recording.trace).run(program) == 1


class _Initialized(BaseModel):
    """A model whose `model_post_init` appends to a field, so running it twice shows."""

    items: list[int]

    def model_post_init(self, context: Any, /) -> None:
        self.items.append(10)


def test_a_model_result_is_copied_without_running_its_construction_again():
    def program():
        result = yield from call_tool("read", {}, _Initialized)
        return list(result.items)

    recording = RecordingHandler({"tool:read": _Initialized(items=[1])})
    assert recording.run(program) == [1, 10]
    assert ReplayHandler(recording.trace).run(program) == [1, 10]


@pytest.mark.parametrize(
    "value", [OrderedDict(a=1), defaultdict(list, a=[1])], ids=["ordered", "default"]
)
def test_a_dict_result_keeps_its_type(value: dict[str, Any]):
    def program():
        result = yield from call_tool("read", {}, dict)
        return type(result)

    recording = RecordingHandler({"tool:read": value})
    recorded = recording.run(program)
    assert (recorded, ReplayHandler(recording.trace).run(program)) == (type(value), type(value))


def test_a_budget_refusal_keeps_its_message_on_replay():
    recorded = BudgetRefused(
        Step("read", CallTool(name="read", result_schema=int)), Exceeded(2, 1)
    )
    replayed = copied_error(recorded)
    assert (type(replayed), replayed.args, str(replayed)) == (
        BudgetRefused,
        recorded.args,
        str(recorded),
    )
    assert replayed is not recorded


def test_an_error_a_layer_hands_the_workflow_leaves_the_tape_as_recorded():
    def capture_error(op):
        try:
            yield Step("missing", CallTool(name="missing", result_schema=int))
        except Exception as error:
            return error

    def program():
        error = yield from call_tool("read", {}, Any)
        error.add_note("workflow handled")
        return len(error.__notes__)

    recording = RecordingHandler({}, op_layers=[capture_error])
    assert recording.run(program) == 1
    (injected,) = [entry for entry in recording.trace if entry.injected]
    assert getattr(injected.error, "__notes__", []) == []


class _RequiredNew(Exception):
    """An error whose `__new__` and `__init__` take arguments its `args` do not hold."""

    def __new__(cls, code: int, message: str):
        return super().__new__(cls, message)

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code


class _Slotted(Exception):
    __slots__ = ("payload",)

    def __init__(self, message: str, payload: list[int]) -> None:
        super().__init__(message)
        self.payload = payload


class _Listed(Exception):
    """An error whose constructor is its own and whose `args` hold a list."""

    def __init__(self, items: list[str]) -> None:
        super().__init__(items)


class _NamedOSError(OSError):
    """An `OSError` whose class adds nothing, so its constructor is the builtin's."""


@pytest.mark.parametrize(
    "error",
    [
        _RequiredNew(7, "failed"),
        OSError(errno.ENOENT, "missing", "input.txt"),
        _NamedOSError(errno.ENOENT, "missing", "input.txt"),
        _Slotted("failed", [1]),
        SyntaxError("syntax", ("input.py", 2, 3, "bad")),
        ValueError(["original"]),
        _Listed(["original"]),
    ],
    ids=[
        "required new",
        "os error",
        "os subclass",
        "slots",
        "syntax",
        "mutable builtin args",
        "mutable args",
    ],
)
def test_a_copied_error_keeps_its_type_message_and_payload_apart_from_the_original(
    error: BaseException,
):
    copied = copied_error(error)
    assert (type(copied), copied.args, str(copied)) == (type(error), error.args, str(error))
    for name in ("code", "errno", "filename", "payload", "lineno", "offset", "text"):
        if hasattr(error, name):
            assert getattr(copied, name) == getattr(error, name)
    copied.add_note("new")
    assert "new" not in getattr(error, "__notes__", ())
    if isinstance(copied.args[0], list):
        copied.args[0].append("changed")
        assert error.args == (["original"],)
