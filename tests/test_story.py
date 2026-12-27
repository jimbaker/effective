"""What a workflow's functions say of themselves: the step, its reason, and its outcome, told from
the record, kept off the tape, and on each span."""

import inspect
from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from _office import office_store, work

from effective import engines, runread, story, storyread
from effective.api import ask_llm, await_event, call_tool, compose_key, gather, scoped
from effective.budget import MeasuredBudget
from effective.combinators import Converged, fixpoint
from effective.contexts import LocalCtx
from effective.cost import MeteredInterpreter, Usage
from effective.fork import OpIndex, fork_at, measured_drive
from effective.handlers.durable import DurableHandler
from effective.handlers.recording import RecordingHandler, Suspended
from effective.layers import op_layer
from effective.telemetry import Span, genai_attributes, measured_only, traced

pytestmark = pytest.mark.unit


class SaidOnce:
    """A value that can be written once, as one that reads itself out can."""

    def __init__(self) -> None:
        self.words = iter(["ok"])

    def __format__(self, spec: str) -> str:
        return next(self.words)


def test_what_came_of_a_step_is_written_once():
    said = story.Outcome(t"{SaidOnce()}")
    assert [said.text, said.text] == ["ok", "ok"]


@story.step("Work out the credit", reason="The contract says how much, whatever was claimed")
def entitled(claimed: int) -> int:
    return min(claimed, 12)


def reviewed(result: str, claimed: int, asks: int) -> story.Outcome:
    if result == "":
        return story.Outcome(t"No usable review of {claimed}", standing="refused")
    return story.Outcome(t"Recommended {result}", standing="checked")


@story.step("Ask for a review", outcome=reviewed)
def review(claimed: int, asks: int) -> Any:
    yield from call_tool("rules", {}, str)
    return "" if asks == 0 else (yield from call_tool("critic", {}, str))


@story.step("Review the credit", reason="A model can accept what the customer claims")
def reviews(claimed: int) -> Any:
    def again(last: tuple[int, str]) -> Any:
        asks, _ = last
        return asks + 1, (yield from review(claimed, asks))

    match (
        yield from fixpoint((0, ""), again, budget=3, converged=lambda _was, now: now[1] != "")
    ):
        case Converged(value=(_, answer)):
            return answer
        case unsettled:
            raise AssertionError(unsettled)


def settles(run_id: str) -> Any:
    answer = yield from reviews(30)
    credit = entitled(30)
    yield from call_tool("post", {"credit": credit}, str)
    return [answer, credit]


@story.step("Look in one place")
def looks(name: str) -> Any:
    return (yield from call_tool(name, {}, str))


@story.step("Look everywhere")
def everywhere(run_id: str) -> Any:
    def branch(name: str) -> Callable[[], Any]:
        return lambda: scoped(compose_key(t"at:{0}"), lambda: looks(name))

    found = yield from gather([branch("left"), branch("right")])
    yield from call_tool("after", {}, str)
    return found


@story.step("Hope for the best")
def hopes(run_id: str) -> Any:
    yield from call_tool("first", {}, str)
    raise ValueError("no hope")


def recovers(run_id: str) -> Any:
    try:
        yield from hopes(run_id)
    except ValueError:
        return (yield from call_tool("instead", {}, str))


def answer(op: Any) -> str:
    return op.name.upper()


def registering(program: Callable[[str], Any], tools: Any = answer) -> Any:
    def register(engine: Any) -> None:
        @engine.register_task("told", default_max_attempts=1)
        def body(params: dict[str, Any], ctx: Any) -> Any:
            with engines.ledger(engine, params["run_id"]) as ledger:
                domain = MeteredInterpreter(llm=lambda op: ("", Usage()), tools=tools)
                handler = DurableHandler(ctx, domain, ledger=ledger)
                return handler.run(lambda: program(params["run_id"]))

    return register


def told_by(tmp_path: Path, program: Callable[[str], Any], tools: Any = answer) -> Any:
    """`program` run once on SQLite, and read back."""
    register = registering(program, tools)
    with office_store("sqlite", tmp_path) as (engine, url, queue):
        register(engine)
        task: UUID = engine.spawn("told", {"run_id": "r-1"})
        work(engine)
        with runread.opened(url, queue=queue) as reads:
            return storyread.reading(reads, register, task)


def steps_of(parts: Any) -> list[story.StoryStep]:
    return [part for part in parts if isinstance(part, story.StoryStep)]


def outline(parts: Any) -> list[Any]:
    """The story as nested lists: a recorded step by its key, a told one by its words, how it
    ended, and what is inside it."""
    lines: list[Any] = []
    for part in parts:
        match part:
            case story.StoryStep():
                ended = part.outcome.text if part.outcome is not None else part.ended
                lines.append((part.does, ended, outline(part.parts)))
            case key:
                lines.append(key.display())
    return lines


@pytest.mark.parametrize(
    ("program", "expected"),
    [
        (
            settles,
            [
                (
                    "Review the credit",
                    "done",
                    [
                        ("Ask for a review", "No usable review of 30", ["d:0;step;tool:rules"]),
                        (
                            "Ask for a review",
                            "Recommended CRITIC",
                            ["d:1;step;tool:rules", "d:1;step;tool:critic"],
                        ),
                    ],
                ),
                ("Work out the credit", "done", []),
                "step;tool:post",
            ],
        ),
        (
            everywhere,
            [
                (
                    "Look everywhere",
                    "done",
                    [
                        ("Look in one place", "done", ["gather:0,0;at:0;step;tool:left"]),
                        ("Look in one place", "done", ["gather:0,1;at:0;step;tool:right"]),
                        "step;tool:after",
                    ],
                )
            ],
        ),
        (
            recovers,
            [("Hope for the best", "raised", ["step;tool:first"]), "step;tool:instead"],
        ),
    ],
    ids=["a loop, and plain code", "branches", "a failure recovered from"],
)
def test_a_story_holds_each_step_where_it_ran_with_the_records_it_made(
    tmp_path, program, expected
):
    reading = told_by(tmp_path, program)
    assert isinstance(reading.ends, storyread.Returned)
    assert [line for line in outline(reading.parts) if line != "governed"] == expected


def test_a_step_the_record_ends_in_is_left_open_and_the_steps_around_it(tmp_path):
    def failing(op: Any) -> str:
        if op.name == "critic":
            raise RuntimeError("the reviewer is down")
        return answer(op)

    reading = told_by(tmp_path, settles, failing)
    assert isinstance(reading.ends, storyread.RecordEnds)
    (_governed, around) = reading.parts
    assert (around.ended, around.parts[-1].ended) == ("open", "open")


def test_an_outcome_that_cannot_be_told_leaves_the_rest_of_the_story(tmp_path):
    def broken(result: str) -> story.Outcome:
        raise KeyError("no such field")

    @story.step("Say it badly", outcome=broken)
    def badly() -> Any:
        return (yield from call_tool("first", {}, str))

    def program(run_id: str) -> Any:
        yield from badly()
        return (yield from call_tool("second", {}, str))

    reading = told_by(tmp_path, program)
    assert isinstance(reading.ends, storyread.Returned)
    badly_said = reading.parts[1]
    assert (badly_said.outcome, badly_said.ended) == (None, "done")
    assert "no such field" in str(badly_said.error)


def test_an_outcome_that_cannot_be_written_leaves_the_rest_of_the_story(tmp_path):
    @story.step("Say it badly", outcome=lambda _said: story.Outcome(t"{'text':.2f}"))
    def says() -> Any:
        return (yield from call_tool("left", {}, str))

    def program(run_id: str) -> Any:
        yield from says()
        return (yield from looks("right"))

    badly_said, after = steps_of(told_by(tmp_path, program).parts)
    assert (badly_said.outcome, badly_said.ended, after.ended) == (None, "done", "done")
    assert "format code" in str(badly_said.error)


def test_a_step_a_layer_closes_early_is_left_and_stays_open():
    """What runs next is in the steps around it, and in no pass of a loop it was in."""
    with story.collecting() as parts:
        looping = story.in_pass(story.Loop("retry", 2), lambda: looks("right"))
        for closed in (looks("left"), looping):
            next(closed)
            closed.close()
            assert (story.under(), story.turn()) == ((), None)
    assert [step.ended for step in steps_of(parts)] == ["open", "open"]


def test_a_recorded_workflow_resumed_is_in_the_step_it_waited_in():
    seen: list[list[str]] = []

    @op_layer
    def sees(op: Any) -> Any:
        seen.append([step.does for step in story.under()])
        return (yield op)

    @story.step("Decide")
    def decides() -> Any:
        yield from await_event("go", str)
        return (yield from call_tool("then", {}, str))

    parked = RecordingHandler(responses={"then": "done"}, op_layers=(sees,)).run(decides)
    assert isinstance(parked, Suspended)
    seen.clear()
    assert story.under() == ()
    assert parked.resume("now") == "done"
    assert (seen, story.under()) == ([["Decide"]], ())


def test_a_reader_inside_a_step_collects_a_story_of_its_own():
    read: list[Any] = []

    @story.step("Read another run")
    def reads_another() -> None:
        with story.collecting() as inner:
            RecordingHandler(responses={"left": "found"}).run(lambda: looks("left"))
        read.extend(inner)

    with story.collecting() as parts:
        reads_another()
    (around,) = steps_of(parts)
    assert (around.parts, [step.does for step in steps_of(read)]) == ([], ["Look in one place"])


def test_a_workflow_stepped_by_hand_is_in_no_step():
    """Only a walk is inside steps, so what a caller steps and drops marks nothing after it."""
    dropped = looks("left")
    next(dropped)
    assert story.under() == ()


@pytest.mark.parametrize("fork", ["at an op", "measured"])
def test_a_forks_calls_are_in_their_steps_and_nothing_after_it_is(fork):
    """A fork that parks leaves its steps unfinished."""
    seen: list[list[str]] = []

    @story.step("Decide")
    def decides() -> Any:
        yield from looks("left")
        yield from looks("right")
        return (yield from await_event("go", str))

    def tool(op: Any) -> tuple[str, Usage]:
        seen.append([step.does for step in story.under()])
        return "found", Usage()

    domain = MeteredInterpreter(llm=lambda op: ("", Usage()), tools=tool)
    if fork == "measured":
        budget = MeasuredBudget(overall=1.0, run_id="r", on_exhaust="park")
        assert measured_drive(decides, budget, domain, {}).tripped_at is not None
        assert seen == [["Decide", "Look in one place"]] * 2
    else:
        base = RecordingHandler(responses={"left": "found", "right": "found"})
        assert isinstance(base.run(decides), Suspended)
        tail = fork_at(decides, base.trace, OpIndex(0), "changed", domain)
        assert tail.parked_at is not None
        assert seen == [["Decide", "Look in one place"]]
    assert story.under() == ()


def test_declaring_a_step_leaves_the_tape_as_it_was(tmp_path):
    """The same workflow, told and untold, makes the same records."""

    def told(run_id: str) -> Any:
        return (yield from review(30, 1))

    def untold(run_id: str) -> Any:
        return (yield from inspect.unwrap(review)(30, 1))

    tapes = []
    for name, program in {"told": told, "untold": untold}.items():
        (tmp_path / name).mkdir()
        tapes.append([key.stored() for key in told_by(tmp_path / name, program).read])
    assert tapes[0] == tapes[1]


@story.step("Hand back an effect", outcome=lambda found, name: story.Outcome(t"{name}: {found}"))
def hands_back(name: str) -> Any:
    return looks(name)


def test_a_function_that_returns_an_effect_is_a_step_when_the_effect_is_run(tmp_path):
    def program(run_id: str) -> Any:
        later = hands_back("late")
        yield from call_tool("early", {}, str)
        return (yield from later)

    reading = told_by(tmp_path, program)
    assert [line for line in outline(reading.parts) if line != "governed"] == [
        "step;tool:early",
        (
            "Hand back an effect",
            "late: LATE",
            [("Look in one place", "done", ["step;tool:late"])],
        ),
    ]


def test_an_outcome_is_given_the_inputs_in_the_functions_own_order(tmp_path):
    """However the caller spelled them, and whichever it left to their defaults."""
    given: list[Any] = []

    def says(result: str, *inputs: Any, **named: Any) -> story.Outcome:
        given.append((inputs, named))
        return story.Outcome(t"said")

    @story.step("Say it", outcome=says)
    def spoken(first: str, second: int = 2, *, last: str = "z") -> Any:
        return (yield from call_tool(first, {}, str))

    def program(run_id: str) -> Any:
        yield from spoken(second=3, first="a")
        return (yield from spoken("b"))

    told_by(tmp_path, program)
    assert given == [(("a", 3), {"last": "z"}), (("b", 2), {"last": "z"})]


def test_a_step_that_yields_ops_is_still_a_generator_function():
    """A noun's verb refuses one by that test."""
    assert inspect.isgeneratorfunction(looks)
    assert not inspect.isgeneratorfunction(entitled)


def test_a_span_says_the_kind_of_loop_it_ran_in_and_which_pass():
    """`measured_only` keeps them, and a call after the loop, or in one of no kind, has none."""
    spans: list[Span] = []

    def again(was: int) -> Any:
        yield from call_tool("pass", {"was": was}, str)
        return min(was + 1, 1)

    def program() -> Any:
        yield from scoped(
            compose_key(t"kind:{0}"), partial(fixpoint, 0, again, budget=4, kind="reconcile")
        )
        yield from call_tool("after", {}, str)
        yield from scoped(compose_key(t"kind:{1}"), partial(fixpoint, 1, again, budget=4))

    domain = MeteredInterpreter(
        llm=lambda op: ("", Usage()),
        tools=lambda op: "",
        domain_layers=[traced(measured_only(spans.append))],
    )
    DurableHandler(LocalCtx(), domain).run(program)
    said = [genai_attributes(span) for span in spans]
    fields = ("effective.loop.kind", "effective.loop.pass", "effective.loop.budget")
    assert [tuple(one.get(name) for name in fields) for one in said] == [
        ("reconcile", 1, 4),
        ("reconcile", 2, 4),
        (None, None, None),
        (None, None, None),
    ]


def test_each_span_says_the_steps_it_ran_under_and_holds_no_outcome():
    """`measured_only` keeps the steps, which the program wrote, and drops what the data said."""
    spans: list[Span] = []

    asked: list[Any] = []

    def says(result: str) -> story.Outcome:
        asked.append(result)
        return story.Outcome(t"{result}")

    @story.step("Decide", reason="Someone must", outcome=says)
    def decides() -> Any:
        yield from looks("left")
        return (yield from ask_llm("which", "?", str))

    def program() -> Any:
        yield from decides()
        return (yield from call_tool("after", {}, str))

    domain = MeteredInterpreter(
        llm=lambda op: ("SECRET", Usage()),
        tools=answer,
        domain_layers=[traced(measured_only(spans.append))],
    )
    DurableHandler(LocalCtx(), domain).run(program)
    said = [genai_attributes(span) for span in spans]
    assert [one.get("effective.story") for one in said] == [
        ["Decide", "Look in one place"],
        ["Decide"],
        None,
    ]
    assert [one.get("effective.story.reasons") for one in said] == [
        ["Someone must", ""],
        ["Someone must"],
        None,
    ]
    assert "SECRET" not in str(said)
    assert asked == [], "a working run asks for no outcome"
