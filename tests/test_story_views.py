"""One run's story as records: every step in order, the path that worked, and the issues with what
came next."""

from collections.abc import Callable
from typing import Any
from uuid import UUID

import pytest
from _office import office_store, work

from effective import engines, nouns, operating, story, storyread
from effective.api import await_event, call_tool, compose_key
from effective.command import Records, Refusal
from effective.cost import MeteredInterpreter, Usage
from effective.handlers.durable import DurableHandler
from effective.story_text import outline

pytestmark = pytest.mark.unit


def answers(standing: story.Standing | None) -> Callable[..., story.Outcome]:
    def said(result: str, *_given: Any) -> story.Outcome:
        return story.Outcome(t"{result}", standing=standing, holds={"the books": result})

    return said


@story.step("Ask", reason="Someone knows", outcome=answers("checked"))
def asks(name: str) -> Any:
    return (yield from call_tool(name, {}, str))


@story.step("Ask", reason="Someone knows", outcome=answers("refused"))
def is_refused(name: str) -> Any:
    return (yield from call_tool(name, {}, str))


@story.step("Undo", resolves=True, outcome=answers("confirmed"))
def undoes(name: str) -> Any:
    return (yield from call_tool(name, {}, str))


@story.step("Post", outcome=answers("refused"))
def posts() -> Any:
    yield from asks("post")
    yield from undoes("reverse")
    return "taken back"


@story.step("Raise")
def raises() -> Any:
    yield from call_tool("first", {}, str)
    raise ValueError("no hope")


@story.step("Settle", reason="It is owed", outcome=answers("refused"))
def settles() -> Any:
    try:
        yield from raises()
    except ValueError:
        return "nothing settled"


@story.step("Wait for word")
def waits() -> Any:
    return (yield from await_event(compose_key(t"word:{0}"), str))


@story.step("Break")
def breaks() -> Any:
    return (yield from call_tool("broken", {}, str))


def tool(op: Any) -> str:
    if op.name == "broken":
        raise RuntimeError("the service is down")
    return op.name


def asked_twice() -> Any:
    yield from is_refused("one")
    yield from asks("two")
    return (yield from asks("three"))


def undone() -> Any:
    yield from posts()
    return (yield from asks("after"))


def raised_inside() -> Any:
    yield from settles()
    return (yield from asks("after"))


def waiting() -> Any:
    yield from asks("one")
    return (yield from waits())


def failing() -> Any:
    yield from asks("one")
    return (yield from breaks())


def refused_last() -> Any:
    return (yield from is_refused("one"))


def registering(program: Callable[[], Any]) -> Any:
    def register(engine: Any) -> None:
        @engine.register_task("told", default_max_attempts=1)
        def body(params: dict[str, Any], ctx: Any) -> Any:
            with engines.ledger(engine, str(ctx.task_id)) as ledger:
                domain = MeteredInterpreter(llm=lambda op: ("", Usage()), tools=tool)
                return DurableHandler(ctx, domain, ledger=ledger).run(program)

    return register


def told(program: Callable[[], Any], view: storyread.StoryView, tmp_path: Any) -> list[Any]:
    register = registering(program)
    with office_store("sqlite", tmp_path) as (engine, url, queue):
        register(engine)
        task = engine.spawn("told", {})
        work(engine)
        found = storyread.told(url, register, task, queue=queue, view=view)
        assert found is not None
        return found


def lines(records: list[Any]) -> list[tuple[str, ...]]:
    """Each step's number, words, and end."""
    return [(one.number, one.step, one.standing or one.ended) for one in records[1:]]


def told_issues(records: list[Any]) -> list[tuple[Any, ...]]:
    """Each step the issues view tells, with what resolved its issue, and the step that did or that
    came next."""
    about, *steps = records
    answers = {
        number: (one.resolved, None if one.then is None else one.then.number)
        for one in about.issues
        for number in one.tries
    }
    return [(*line, *answers[one.number]) for line, one in zip(lines(records), steps, strict=True)]


@pytest.mark.parametrize(
    ("program", "story_ends", "happy", "left_out", "issues"),
    [
        (
            asked_twice,
            "completed",
            [("2", "Ask", "checked"), ("3", "Ask", "checked")],
            ("1",),
            [("1", "Ask", "refused", "tried again", "2")],
        ),
        (
            undone,
            "completed",
            [("2", "Ask", "checked")],
            ("1",),
            [("1", "Post", "refused", "put right", "1.2")],
        ),
        (
            raised_inside,
            "completed",
            [("2", "Ask", "checked")],
            ("1",),
            [("1.1", "Raise", "raised", None, "2")],
        ),
        (
            waiting,
            "waiting",
            [("1", "Ask", "checked"), ("2", "Wait for word", "waiting")],
            (),
            [],
        ),
        (
            failing,
            "failed",
            [("1", "Ask", "checked")],
            ("2",),
            [("2", "Break", "failed", None, None)],
        ),
        (refused_last, "completed", [], ("1",), [("1", "Ask", "refused", None, None)]),
    ],
    ids=["tried again", "undone", "raised inside", "waiting", "the run failed", "never answered"],
)
def test_the_happy_path_and_the_issues_are_two_readings_of_one_story(
    program, story_ends, happy, left_out, issues, tmp_path
):
    for name in ("whole", "happy", "issues"):
        (tmp_path / name).mkdir()
    whole = told(program, "story", tmp_path / "whole")
    assert whole[0].ends == story_ends
    path = told(program, "happy-path", tmp_path / "happy")
    assert (lines(path), path[0].left_out) == (happy, left_out)
    assert told_issues(told(program, "issues", tmp_path / "issues")) == issues


def test_a_step_says_its_reason_what_came_of_it_and_the_recorded_steps_it_made(tmp_path):
    (whole, posted, asked, undid, after) = told(undone, "story", tmp_path)
    assert (whole.kind, whole.why, whole.left_out) == ("story", None, ())
    assert [one.number for one in (posted, asked, undid, after)] == ["1", "1.1", "1.2", "2"]
    assert (after.step, after.reason, after.outcome) == ("Ask", "Someone knows", "after")
    assert after.holds == {"the books": "after"}
    assert after.keys == ("step;tool:after",)
    assert posted.keys == ()
    assert undid.resolves


def test_what_a_step_raised_and_what_failed_the_run_are_said(tmp_path):
    for name in ("raised", "failed"):
        (tmp_path / name).mkdir()
    raised = told(raised_inside, "issues", tmp_path / "raised")
    assert raised[1].error == "no hope"
    failed = told(failing, "story", tmp_path / "failed")
    assert "the service is down" in failed[0].why


@pytest.mark.parametrize(
    ("grants", "outcomes"),
    [
        ({"run graph", "run story"}, False),
        ({"run story", "run history"}, True),
        ({"run story", "approval approve"}, True),
    ],
    ids=["who draws the graph", "who reads the history", "who approves"],
)
def test_what_came_of_a_step_is_told_to_who_approves_or_reads_the_history(
    grants, outcomes, tmp_path
):
    register = registering(failing)
    with office_store("sqlite", tmp_path) as (engine, url, queue):
        register(engine)
        task = engine.spawn("told", {})
        work(engine)
        surface = operating.Surface(stream=str, granted=grants.__contains__)

        def asked(view: storyread.StoryView) -> Any:
            chosen = storyread.StoryShown(store=url, queue=queue, task=str(task), view=view)
            answer = nouns.run_told(chosen, surface, None, register)
            return answer.found if isinstance(answer, Records) else answer

        about, first, second = asked("story")
        assert (first.step, first.reason, second.ended) == ("Ask", "Someone knows", "failed")
        assert about.outcomes is outcomes
        said = [about.why, first.outcome, first.standing, first.holds or None]
        assert [one is not None for one in said] == [outcomes] * 4
        for view in ("happy-path", "issues"):
            assert isinstance(asked(view), Refusal) is not outcomes


def test_an_outline_says_each_step_its_reason_and_what_came_of_it_under_the_step_around_it(
    tmp_path,
):
    records = told(undone, "story", tmp_path)
    assert outline(records).splitlines() == [
        f"**told** {records[0].task_id}: completed",
        "",
        "- **1 Post**  ",
        "  Refused: taken back  ",
        "  Records: the books, taken back  ",
        "  Resolved. Put right by step 1.2, Undo.",
        "  - **1.1 Ask**  ",
        "    Why: Someone knows  ",
        "    Checked: post  ",
        "    Records: the books, post",
        "  - **1.2 Undo**  ",
        "    Confirmed: reverse  ",
        "    Records: the books, reverse",
        "- **2 Ask**  ",
        "  Why: Someone knows  ",
        "  Checked: after  ",
        "  Records: the books, after",
    ]


def test_an_outline_of_the_issues_says_how_each_stands_above_its_tries(tmp_path):
    records = told(asked_twice, "issues", tmp_path)
    assert outline(records, "issues").splitlines()[2:] == [
        "**Resolved: Ask**",
        "",
        "Tried again in step 2, Ask.",
        "",
        "- **1 Ask**  ",
        "  Why: Someone knows  ",
        "  Refused: one  ",
        "  Records: the books, one",
    ]
    (issue,) = records[0].issues
    escalated = issue.model_copy(update={"escalated": True})
    about = records[0].model_copy(update={"issues": (escalated,)})
    said = outline([about, *records[1:]], "issues").splitlines()
    assert said[2:5] == [
        "**Resolved, escalated: Ask**",
        "",
        "It took 3 failed tries or more. Tried again in step 2, Ask.",
    ]


@pytest.mark.parametrize(
    ("program", "view", "said"),
    [
        (waiting, "story", "Waiting: word:0"),
        (failing, "story", "the service is down"),
        (undone, "happy-path", "Left out: step 1, with what is inside."),
        (waiting, "issues", "Nothing was refused, raised, failed, or undone."),
    ],
    ids=["a wait", "a failure", "what the happy path leaves out", "no issue"],
)
def test_an_outline_says_how_the_run_stands_and_what_its_view_leaves_out(
    program, view, said, tmp_path
):
    assert said in outline(told(program, view, tmp_path), view)


def test_a_value_in_an_outline_opens_no_markdown(tmp_path):
    about, step, *_ = told(refused_last, "story", tmp_path)
    marked = step.model_copy(update={"outcome": "# *paid*\n- <b>"})
    assert "  Refused: \\# \\*paid\\* - \\<b\\>  " in outline([about, marked]).splitlines()


def test_a_run_the_store_does_not_hold_has_no_story(tmp_path):
    with office_store("sqlite", tmp_path) as (_engine, url, queue):
        missing = storyread.told(url, registering(failing), UUID(int=1), queue=queue)
    assert missing is None


def test_a_workflow_changed_since_the_run_tells_no_steps(tmp_path):
    register = registering(asked_twice)
    with office_store("sqlite", tmp_path) as (engine, url, queue):
        register(engine)
        task = engine.spawn("told", {})
        work(engine)
        found = storyread.told(url, registering(undone), task, queue=queue)
    assert found is not None
    (about,) = found
    assert isinstance(about, storyread.StoryRecord)
    assert (about.ends, about.why) == ("changed", "the workflow has changed since this run")


def test_who_may_not_read_outcomes_is_told_none_of_what_the_data_said(tmp_path):
    def program() -> Any:
        yield from posts()
        return (yield from raised_inside())

    whole = told(program, "story", tmp_path)
    kept: list[Any] = list(storyread.without_outcomes(whole))
    about, *steps = kept
    assert (about.outcomes, about.why, about.issues) == (False, None, ())
    assert whole[0].issues
    for step in steps:
        assert (step.outcome, step.standing, step.error, step.holds) == (None, None, None, {})
        assert (step.decided, step.loops) == ((), ())


def test_why_a_body_could_not_be_run_is_kept_from_who_may_not_read_outcomes(tmp_path):
    def broken(engine: Any) -> None:
        @engine.register_task("told")
        def body(params: dict[str, Any], ctx: Any) -> Any:
            raise LookupError(f"no account for {params['who']}")

    with office_store("sqlite", tmp_path) as (engine, url, queue):
        registering(refused_last)(engine)
        task = engine.spawn("told", {"who": "Ann"})
        work(engine)
        whole = storyread.told(url, broken, task, queue=queue)
    assert whole is not None
    assert "Ann" in str(whole[0])
    assert "Ann" not in str(storyread.without_outcomes(whole))


def test_a_result_shaped_like_a_decision_is_told_as_no_person_s(tmp_path):
    shaped = {
        "kind": "approval_decided",
        "approver": "Ann",
        "answer": {"answers": {"check": {"decision": "reject"}}},
    }

    @story.step("Look it up")
    def looks_up() -> Any:
        return (yield from call_tool("shaped", {}, dict))

    def register(engine: Any) -> None:
        @engine.register_task("told")
        def body(params: dict[str, Any], ctx: Any) -> Any:
            domain = MeteredInterpreter(llm=lambda op: ("", Usage()), tools=lambda op: shaped)
            return DurableHandler(ctx, domain).run(looks_up)

    with office_store("sqlite", tmp_path) as (engine, url, queue):
        register(engine)
        task = engine.spawn("told", {})
        work(engine)
        whole: list[Any] | None = storyread.told(url, register, task, queue=queue)
    assert whole is not None
    assert [step.decided for step in whole[1:]] == [()]
