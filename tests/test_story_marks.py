"""What happened to a story's steps, apart from what came of them: where the run was taken up again
and how much it read back, which calls were made again, and which answers came from the cache."""

import json
from collections.abc import Callable, Iterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from _office import office_store, work

from effective import engines, storyread
from effective.api import await_event, call_tool, compose_key, sleep_until
from effective.config.telemetry import OtlpJsonlConfig, Telemetry, claim_traced, spans_of
from effective.cost import MeteredInterpreter, Usage
from effective.handlers.durable import DurableHandler
from effective.layers import compose_domain, domain_layer, mark_reused
from effective.story import step
from effective.storyread import Resumed, StoryRecord, StoryStepRecord
from effective.telemetry import SpanSource, SpansUnread

pytestmark = pytest.mark.unit


@step("Read", reason="It must be known")
def reads(name: str) -> Any:
    return (yield from call_tool(name, {}, str))


@step("Wait for word")
def waits() -> Any:
    return (yield from await_event(compose_key(t"word:{0}"), str))


@step("Rest")
def rests(seconds: float) -> Any:
    yield from sleep_until(datetime.now(UTC) + timedelta(seconds=seconds))


@step("Look twice")
def looks_twice() -> Any:
    yield from reads("second")
    yield from reads("third")


def three() -> Any:
    yield from reads("first")
    yield from looks_twice()


def asking() -> Any:
    yield from reads("first")
    yield from waits()
    yield from reads("second")


def resting() -> Any:
    yield from reads("first")
    yield from rests(0.2)
    yield from reads("second")


def rested() -> Any:
    yield from reads("first")
    yield from rests(-60)
    yield from reads("second")


def renamed() -> Any:
    yield from reads("another")


@pytest.fixture(params=["sqlite", "postgres"])
def store(request, tmp_path: Path) -> Iterator[Any]:
    with office_store(request.param, tmp_path) as opened:
        yield opened


class Traced:
    """A program run on a store and traced, whose tool `failing` raises the first time, and whose
    answers named in `kept` come from a cache."""

    def __init__(
        self, store: Any, at: Path, failing: str = "", kept: tuple[str, ...] = ()
    ) -> None:
        self.engine, self.url, self.queue = store
        self.telemetry = Telemetry(
            sink=OtlpJsonlConfig(kind="otlp-jsonl", at=str(at / "spans.jsonl"), content=False),
            archive=None,
        )
        self.failing, self.kept = failing, kept
        self.task = UUID(int=0)

    def tool(self, op: Any) -> str:
        if op.name == self.failing:
            self.failing = ""
            raise RuntimeError("the service is down")
        return op.name

    def register(self, program: Callable[[], Any]) -> Callable[[Any], None]:
        @domain_layer
        def cached(op: Any) -> Any:
            if getattr(op, "name", "") in self.kept:
                mark_reused(op, Usage())
            return (yield op)

        def register(engine: Any) -> None:
            @engine.register_task("told", default_max_attempts=3)
            def body(params: dict[str, Any], ctx: Any) -> Any:
                task = str(ctx.task_id)
                spans = spans_of(self.telemetry)
                with claim_traced(spans, task) as traces, engines.ledger(engine, task) as ledger:
                    asked = MeteredInterpreter(llm=_no_model, tools=self.tool)
                    domain = compose_domain([*traces, cached], asked)
                    return DurableHandler(ctx, domain, ledger=ledger).run(program)

        return register

    def run(self, program: Callable[[], Any], word: str = "") -> Traced:
        self.register(program)(self.engine)
        self.task = self.engine.spawn("told", {})
        work(self.engine)
        while program is resting and not self._ended():
            work(self.engine)
        if word:
            self.engine.emit_event(compose_key(t"word:{0}"), word)
            work(self.engine)
        return self

    def _ended(self) -> bool:
        found = self.engine.fetch_task_result(self.task)
        return found is not None and found.state.terminal

    def told(
        self,
        program: Callable[[], Any],
        view: storyread.StoryView = "story",
        spans: SpanSource | None = None,
    ) -> tuple[StoryRecord, dict[str, StoryStepRecord]]:
        found = storyread.told(
            self.url,
            self.register(program),
            self.task,
            queue=self.queue,
            view=view,
            spans=spans or self.telemetry.source(),
        )
        assert found is not None
        about, *steps = found
        assert isinstance(about, StoryRecord)
        return about, {one.number: one for one in steps if isinstance(one, StoryStepRecord)}


def _no_model(op: Any) -> Any:
    raise AssertionError(f"no model is asked here: {op!r}")


def _marks(steps: dict[str, StoryStepRecord]) -> dict[str, Any]:
    """What happened to each step, for those something happened to."""
    said = {n: (one.resumed, one.called_again, one.from_cache) for n, one in steps.items()}
    return {number: marks for number, marks in said.items() if marks != ((), 0, 0)}


def _after(what: Any, read_back: int) -> tuple[Resumed, ...]:
    return (Resumed(after=what, read_back=read_back),)


@pytest.mark.parametrize(
    ("program", "failing", "kept", "word", "marks"),
    [
        (three, "", (), "", {}),
        (three, "first", (), "", {"1": (_after("a stop", 0), 1, 0)}),
        (three, "third", (), "", {"2.2": (_after("a stop", 2), 1, 0)}),
        (three, "", ("second",), "", {"2.1": ((), 0, 1)}),
        (asking, "", (), "go on", {"3": (_after("a wait", 1), 0, 0)}),
        (resting, "", (), "", {"2": (_after("a wait", 1), 0, 0)}),
        (rested, "", (), "", {}),
        (
            asking,
            "second",
            (),
            "go on",
            {"3": ((*_after("a wait", 1), *_after("a stop", 1)), 1, 0)},
        ),
    ],
    ids=[
        "nothing",
        "at once",
        "inside",
        "cached",
        "a word",
        "a rest",
        "no rest",
        "a wait, then a stop",
    ],
)
def test_what_happened_to_a_step_is_told_on_the_step(
    store, tmp_path, program, failing, kept, word, marks
):
    run = Traced(store, tmp_path, failing, kept).run(program, word)
    about, steps = run.told(program)
    assert (about.ends, _marks(steps)) == ("completed", marks)


def test_a_stop_is_an_issue_and_not_on_the_happy_path(store, tmp_path):
    run = Traced(store, tmp_path, "third", ("second",)).run(three)
    about, shown = run.told(three, "issues")
    assert list(shown) == ["2.2"]
    assert [one.resolved for one in about.issues] == ["taken up again"]
    _, happy = run.told(three, "happy-path")
    assert list(happy) == ["1", "2", "2.1", "2.2"]
    assert _marks(happy) == {"2.1": ((), 0, 1)}


def test_a_stop_is_told_from_the_store_alone_and_what_the_spans_could_not_say_is_said(
    store, tmp_path
):
    run = Traced(store, tmp_path, "third").run(three)

    def unread(_task: str) -> str:
        raise SpansUnread("the archive: OSError")

    about, steps = run.told(three, spans=SpanSource("the archive", unread))
    assert _marks(steps) == {"2.2": (_after("a stop", 2), 0, 0)}
    assert about.unmeasured == "the archive: OSError"
    assert run.told(three)[0].unmeasured is None


def test_a_changed_workflow_s_steps_are_told_from_the_run_s_spans(store, tmp_path):
    run = Traced(store, tmp_path).run(three)
    about, steps = run.told(renamed)
    assert (about.ends, about.from_spans) == ("changed", True)
    assert [(n, one.step, one.reason, one.ended) for n, one in steps.items()] == [
        ("1", "Read", "It must be known", "untold"),
        ("2", "Look twice", "", "untold"),
        ("2.1", "Read", "It must be known", "untold"),
    ]
    assert steps["2.1"].keys == ("step;tool:second", "step;tool:third")
    assert run.told(renamed, "issues")[1] == {}


def test_a_span_names_its_claim_and_which_call_of_its_step_it_is(store, tmp_path):
    run = Traced(store, tmp_path, "second").run(three)
    rows = [json.loads(line) for line in run.telemetry.source().read(str(run.task)).splitlines()]
    named = [
        {one["key"]: one["value"] for one in span["attributes"]}
        for row in rows
        for resource in row["resourceSpans"]
        for scope in resource["scopeSpans"]
        for span in scope["spans"]
    ]
    claims = [one["effective.execution"]["stringValue"] for one in named]
    assert len(claims) == 4
    assert claims[0] == claims[1] != claims[2] == claims[3]
    assert {one["effective.attempt"]["intValue"] for one in named} == {"0"}


def test_a_call_no_attempt_answered_is_told_with_the_step_it_was_made_in(
    store, tmp_path, monkeypatch
):
    """It is on no recorded step, so only the spans say how many times it was made."""
    run = Traced(store, tmp_path)

    def down(op: Any) -> str:
        if op.name == "second":
            raise RuntimeError("the service is down")
        return op.name

    monkeypatch.setattr(run, "tool", down)
    run.run(three)
    about, steps = run.told(three)
    assert (about.ends, steps["2.1"].ended, steps["2.1"].called_again) == ("failed", "failed", 2)
    (issue,) = about.issues
    assert (issue.tries, issue.resolved, issue.escalated) == (("2.1",), None, True)


@step("Read them all")
def reads_all() -> Any:
    for name in ("first", "second"):
        yield from call_tool(name, {}, str)


def test_one_call_failing_time_after_time_escalates_and_several_failing_once_do_not(
    store, tmp_path, monkeypatch
):
    monkeypatch.setattr(storyread, "ESCALATE", 2)
    run = Traced(store, tmp_path)
    failing = {"first", "second"}

    def each_once(op: Any) -> str:
        if op.name in failing:
            failing.remove(op.name)
            raise RuntimeError("the service is down")
        return op.name

    monkeypatch.setattr(run, "tool", each_once)
    about, steps = run.run(reads_all).told(reads_all)
    assert (about.ends, steps["1"].called_again) == ("completed", 2)
    assert [one.escalated for one in about.issues] == [False]
