"""A run's issues: one problem's tries together, what resolved it, and when it is escalated."""

from collections.abc import Callable
from functools import partial
from typing import Any

import pytest
from _office import office_store, work
from test_story_views import registering

from effective import story, storyread
from effective.api import await_event, call_tool, compose_key, gather
from effective.combinators import fixpoint
from effective.storyread import ESCALATE, StoryIssue, StoryRecord

pytestmark = pytest.mark.unit


@story.step("Ask", outcome=lambda _said, _what, standing: story.Outcome(t"answered", standing))
def ask(what: str, standing: story.Standing) -> Any:
    return (yield from call_tool(what, {}, str))


def asked(*standings: story.Standing) -> Callable[[], Any]:
    def program() -> Any:
        for n, standing in enumerate(standings):
            yield from ask(f"ask-{n}", standing)

    return program


@story.step("Look")
def looks() -> None:
    raise ValueError("no such thing")


def beside() -> Any:
    """Asks at once, of different things, the first refused."""
    yield from gather([lambda: ask("one", "refused"), lambda: ask("other", "checked")])


def beside_unrecorded() -> Any:
    """The same, where neither recorded a thing before it raised."""

    def look() -> Any:
        try:
            looks()
        except ValueError:
            return
        yield from call_tool("found", {}, str)

    yield from gather([look, look])


def issues(program: Callable[[], Any], tmp_path: Any) -> tuple[StoryIssue, ...]:
    register = registering(program)
    with office_store("sqlite", tmp_path) as (engine, url, queue):
        register(engine)
        task = engine.spawn("told", {})
        work(engine)
        found = storyread.told(url, register, task, queue=queue, view="issues")
    assert found is not None
    about, *_ = found
    assert isinstance(about, StoryRecord)
    return about.issues


def test_the_tries_of_one_step_are_one_issue_that_the_try_that_worked_resolves(tmp_path):
    (one,) = issues(asked("refused", "refused", "checked"), tmp_path)
    assert (one.step, one.tries, one.resolved, one.escalated) == (
        "Ask",
        ("1", "2"),
        "tried again",
        False,
    )
    assert one.then is not None
    assert one.then.number == "3"


@pytest.mark.parametrize(
    ("last", "resolved"), [((), None), (("checked",), "tried again")], ids=["never", "at last"]
)
def test_an_issue_that_takes_too_many_tries_is_escalated_even_once_it_is_resolved(
    last, resolved, tmp_path
):
    refused: list[story.Standing] = ["refused"] * ESCALATE
    (one,) = issues(asked(*refused, *last), tmp_path)
    assert (one.resolved, one.escalated) == (resolved, True)


@story.step("Look into it", outcome=lambda _said, *_asked: story.Outcome(t"done", "checked"))
def looks_into(*asks: tuple[str, story.Standing]) -> Any:
    for what, standing in asks:
        yield from ask(what, standing)


def again_later() -> Any:
    yield from looks_into(("one", "refused"))
    yield from looks_into(("other", "checked"))
    yield from looks_into(("one", "refused"))


def test_a_step_done_again_elsewhere_with_the_same_inputs_is_another_try_of_it(tmp_path):
    (one,) = issues(again_later, tmp_path)
    assert (one.tries, one.resolved) == (("1.1", "3.1"), None)


@story.step("Read it", outcome=lambda _said: story.Outcome(t"nothing to use", "refused"))
def reads() -> Any:
    yield from ask("one", "refused")


@story.step("Look around")
def looks_around() -> Any:
    yield from reads()


@pytest.mark.parametrize(
    ("program", "around"),
    [(partial(looks_into, ("one", "refused")), "Look into it"), (looks_around, "Look around")],
    ids=["the step around it", "one further out"],
)
def test_an_issue_a_step_around_it_ended_well_without_says_so(program, around, tmp_path):
    (one,) = issues(program, tmp_path)
    assert one.resolved is None
    assert one.without == storyread.Next(number="1", step=around)


@story.step("Settle")
def settles(kind: story.LoopKind, passes: int) -> Any:
    """A loop that would take three passes to settle, given a budget of `passes`."""

    @story.step("Pass", outcome=lambda now, _was: story.Outcome(t"{now}"))
    def again(was: int) -> Any:
        yield from call_tool("pass", {"was": was}, str)
        return min(was + 1, 2)

    return (yield from fixpoint(0, again, budget=passes, kind=kind))


@pytest.mark.parametrize("kind", ["retry", "reconcile", "watch"])
def test_a_loop_that_runs_out_before_it_settles_is_an_escalated_issue(kind, tmp_path):
    (one,) = issues(partial(settles, kind, 2), tmp_path)
    assert (one.step, one.tries, one.resolved, one.escalated) == ("Settle", ("1",), None, True)
    assert one.ran_out == (storyread.LoopRecord(kind=kind, budget=2, passes=2, ended="levels"),)


def test_a_loop_that_settles_has_no_issue(tmp_path):
    assert issues(partial(settles, "reconcile", 3), tmp_path) == ()


def loops(kind: story.LoopKind) -> Any:
    """A loop in no step, each pass refused, that runs out."""

    @story.step("Pass", outcome=lambda _now, _was: story.Outcome(t"no", "refused"))
    def again(was: int) -> Any:
        yield from call_tool("pass", {"was": was}, str)
        return was + 1

    yield from fixpoint(0, again, budget=ESCALATE, kind=kind)


def test_a_retry_that_runs_out_is_one_issue_with_its_tries(tmp_path):
    (one,) = issues(partial(loops, "retry"), tmp_path)
    assert (one.tries, one.escalated) == (("1", "2", "3"), True)
    assert one.ran_out


@story.step("Ask", outcome=lambda _said, _what, standing: story.Outcome(t"answered", standing))
def asks_or_waits(what: str, standing: story.Standing) -> Any:
    if what == "wait":
        return (yield from await_event(compose_key(t"word:{0}"), str))
    return (yield from call_tool(what, {}, str))


@story.step("Undo", resolves=True, outcome=lambda _s, how: story.Outcome(t"undone", how))
def undo(how: story.Standing | None) -> Any:
    yield from call_tool("undo", {}, str)
    if how is None:
        raise LookupError("nothing to undo")


@story.step("Undo", resolves=True)
def undo_waits() -> Any:
    yield from await_event(compose_key(t"word:{0}"), str)


def after_a_refusal(*then: Callable[[], Any]) -> Callable[[], Any]:
    def program() -> Any:
        yield from asks_or_waits("one", "refused")
        for does in then:
            try:
                yield from does()
            except LookupError:
                continue

    return program


@pytest.mark.parametrize(
    ("then", "resolved", "number"),
    [
        ((partial(undo, "confirmed"),), "put right", "2"),
        ((partial(undo, None),), None, "2"),
        ((partial(undo, "refused"),), None, "2"),
        ((undo_waits,), None, "2"),
        ((partial(undo, None), partial(undo, "confirmed")), "put right", "3"),
        ((partial(asks_or_waits, "two", "checked"),), "tried again", "2"),
        ((partial(asks_or_waits, "wait", "checked"),), None, "2"),
    ],
    ids=[
        "undone",
        "undo raised",
        "undo refused",
        "undo waits",
        "undone at last",
        "done again",
        "waits again",
    ],
)
def test_only_a_step_that_went_as_it_should_resolves_an_issue(then, resolved, number, tmp_path):
    (one, *_) = issues(after_a_refusal(*then), tmp_path)
    assert (one.tries[0], one.resolved, one.then and one.then.number) == ("1", resolved, number)


def test_a_repair_that_waits_has_put_nothing_right(tmp_path):
    (one,) = issues(after_a_refusal(undo_waits), tmp_path)
    assert (one.tries, one.resolved, one.then and one.then.number) == (("1",), None, "2")


def test_a_failure_the_step_around_it_failed_of_is_told_once(tmp_path):
    @story.step("Take stock")
    def around() -> Any:
        try:
            looks()
        except ValueError as failed:
            yield from ask("note", "checked")
            raise failed

    (one,) = issues(around, tmp_path)
    assert (one.step, one.tries, one.resolved) == ("Look", ("1.1",), None)


def test_no_step_of_another_branch_puts_an_issue_right(tmp_path):
    def program() -> Any:
        yield from gather([lambda: ask("one", "refused"), lambda: undo("confirmed")])

    one, *_ = issues(program, tmp_path)
    assert (one.step, one.resolved) == ("Ask", None)


@story.step("Research")
def researches(how: str) -> Any:
    yield from ask("one", "refused")
    try:
        looks()
    except ValueError as raised:
        match how:
            case "its own":
                pass
            case "wrapped":
                raise RuntimeError("no page") from raised
            case "grouped":
                raise ExceptionGroup("no page", [raised]) from None
    raise RuntimeError("no way to work it out")


@pytest.mark.parametrize(
    ("how", "told"),
    [
        ("its own", ["Research", "Ask", "Look"]),
        ("wrapped", ["Ask", "Look"]),
        ("grouped", ["Ask", "Look"]),
    ],
)
def test_a_step_that_raised_for_a_reason_of_its_own_is_told_beside_those_inside(
    how, told, tmp_path
):
    def program() -> Any:
        try:
            yield from researches(how)
        except RuntimeError, ExceptionGroup:
            return "nothing"

    assert [one.step for one in issues(program, tmp_path)] == told


def test_a_step_done_again_with_its_inputs_spelled_another_way_is_another_try(tmp_path):
    @story.step("Work it out")
    def works_out(value: int = 1) -> int:
        raise ValueError(f"no such {value}")

    @story.step("Go about it")
    def goes_about(call: Callable[[], int]) -> Any:
        yield from call_tool("start", {}, str)
        try:
            call()
        except ValueError:
            return

    def program() -> Any:
        for call in (partial(works_out, 1), partial(works_out, value=1), works_out):
            yield from goes_about(call)

    (one,) = issues(program, tmp_path)
    assert one.tries == ("1.1", "2.1", "3.1")


def test_each_loop_that_runs_out_in_a_step_is_told_in_its_issue(tmp_path):
    @story.step("Check")
    def checks() -> Any:
        def again(was: int) -> Any:
            yield from call_tool("pass", {"was": was}, str)
            return was + 1

        yield from fixpoint(0, again, budget=1, kind="retry")
        yield from fixpoint(0, again, budget=1, kind="watch")

    (one,) = issues(checks, tmp_path)
    assert [loop.kind for loop in one.ran_out] == ["retry", "watch"]


@pytest.mark.parametrize(
    ("within", "escalated"), [(True, True), (False, False)], ids=["one pass", "each pass"]
)
def test_tries_in_one_pass_of_a_watch_escalate_and_its_own_passes_do_not(
    within, escalated, tmp_path
):
    def watch(was: int) -> Any:
        if within and was == 0:
            for _ in range(ESCALATE):
                yield from ask("one", "refused")
        elif not within and was < ESCALATE:
            yield from ask("one", "refused")
        else:
            yield from call_tool("look", {}, str)
        return min(was + 1, 1 if within else ESCALATE)

    (one,) = issues(partial(fixpoint, 0, watch, budget=9, kind="watch"), tmp_path)
    assert (len(one.tries), one.escalated) == (ESCALATE, escalated)
