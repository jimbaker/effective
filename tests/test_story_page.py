"""A run's story as a page (`effective.story_page`): what each reader is told, in words that stand
without color, and where its links lead."""

import re
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import pytest
from _layout import column
from _office import office_store, work
from fastapi.testclient import TestClient
from tdom import html
from test_story_marks import Traced, renamed, three
from test_story_views import failing, registering

from effective import story, storyread
from effective.api import await_event, call_tool
from effective.combinators import fixpoint
from effective.operating_api import Page, SignedIn, System, Visit, api
from effective.story_page import story_steps
from effective.storyread import Decision, Resumed, StoryRecord, StoryStepRecord
from effective.telemetry import SpanSource, SpansUnread

pytestmark = pytest.mark.unit

GRANTS = {
    "approver": ["run story", "approval approve"],
    "overseer": ["run story", "run history", "run graph", "run show"],
    "tracer": ["run story", "run graph"],
    "outsider": ["run show"],
}


@story.step(
    "Ask the clerk",
    reason="The clerk opened the file",
    outcome=lambda said: story.Outcome(t"The clerk says {said}", "claimed", {"the file": "open"}),
)
def _asks() -> Any:
    return (yield from call_tool("clerk", {}, str))


@story.step(
    "Check the file",
    reason="A clerk can misremember",
    outcome=lambda said, tries: story.Outcome(
        t"Try {tries} read {said}", "refused" if tries == 1 else "confirmed"
    ),
)
def _checks(tries: int) -> Any:
    return (yield from call_tool("file", {"tries": tries}, str))


@story.step("Settle what is owed", reason="Both must agree first")
def _settles() -> Any:
    yield from _checks(1)
    yield from _checks(2)


def _told() -> Any:
    yield from _asks()
    yield from _settles()
    yield from _waits()


@story.step("Wait for the word", reason="Only a person may say so")
def _waits() -> Any:
    yield from await_event("go", str)


def _silent() -> Any:
    yield from call_tool("clerk", {}, str)


class Told:
    """A page of the story, as one of the `GRANTS` reads it."""

    def __init__(self, client: TestClient, address: str) -> None:
        got = client.get(address)
        self.status, self.markup = got.status_code, got.text
        main = got.text.partition("<main")[2]
        self.said = " ".join(re.sub(r"<[^>]+>", " ", main).replace("&amp;", "&").split())

    def address(self, words: str) -> str:
        """Where the link that says `words` leads."""
        for attributes, said in re.findall(r"<a ([^>]*)>(.*?)</a>", self.markup, re.DOTALL):
            if " ".join(re.sub(r"<[^>]+>", " ", said).split()) == words:
                (href,) = re.findall(r'href="([^"]*)"', attributes)
                return href.replace("&amp;", "&")
        raise AssertionError(words)


@pytest.fixture
def opened(tmp_path: Path):
    """Opens the page of a run of a program, as the holder of a role."""
    with office_store("sqlite", tmp_path) as (engine, url, queue):
        tasks: dict[Any, str] = {}

        def open_page(role: str, view: str | None = None, *, program=_told, address=None) -> Told:
            register = registering(program)
            if program not in tasks:
                register(engine)
                tasks[program] = str(engine.spawn("told", {}))
                work(engine)
            app = api(
                url,
                queue=queue,
                layout=column,
                authenticate=lambda _request: SignedIn("ann", frozenset([role])),
                grants=GRANTS,
                register=register,
                system=System(),
            )
            shown = "" if view is None else f"&view={view}"
            at = address or f"/view/run/story?task={tasks[program]}{shown}"
            return Told(TestClient(app), at)

        yield open_page


def test_a_story_says_each_step_its_reason_and_what_came_of_it_in_words(opened):
    page = opened("approver")
    assert page.status == 200
    for words in (
        "1 Ask the clerk The clerk opened the file Claimed The clerk says",
        "the file open",
        "2.1 Check the file A clerk can misremember Refused Try 1 read",
        "2.2 Check the file A clerk can misremember Confirmed Try 2 read",
        "3 Wait for the word Only a person may say so Waiting",
    ):
        assert words in page.said


def test_the_happy_path_says_what_it_leaves_out_and_the_issues_say_what_resolved_each(opened):
    happy = opened("approver", "happy-path")
    assert "Try 2 read" in happy.said
    assert "Try 1 read" not in happy.said
    assert "Left out: step 2.1" in happy.said

    issues = opened("approver", "issues")
    assert "Resolved: Check the file" in issues.said
    assert "Try 1 read" in issues.said
    assert "In step 2, Settle what is owed" in issues.said
    assert "Ask the clerk" not in issues.said
    after = urlsplit(issues.address("step 2.2, Check the file"))
    assert (parse_qs(after.query).get("view"), after.fragment) == (None, "step-2-2")
    assert 'id="step-2-2"' in opened("approver").markup


def test_who_may_not_read_outcomes_is_told_the_steps_and_why_they_are_all_there_is(opened):
    page = opened("tracer")
    assert "1 Ask the clerk The clerk opened the file" in page.said
    assert "The clerk says" not in page.said
    assert "who may approve a request or read a run's history" in page.said.replace("&#39;", "'")
    assert "Happy path" not in page.said
    refused = opened("tracer", "issues")
    assert refused.status == 409
    assert "Try 1 read" not in refused.said
    assert opened("outsider").status == 403


def test_a_step_leads_to_what_it_recorded_in_the_graph_for_who_may_open_it(opened):
    page = opened("overseer")
    graph = opened("overseer", address=page.address("Show step 1 in the graph"))
    assert graph.status == 200
    assert 'data-step="step;tool:clerk"' in graph.markup
    assert "in the graph" not in opened("approver").said


@story.step("Agree on the figures")
def _never_settles() -> Any:
    def again(was: int) -> Any:
        yield from call_tool("file", {"was": was}, str)
        return was + 1

    return (yield from fixpoint(0, again, budget=2, kind="reconcile"))


def test_a_loop_that_ran_out_heads_the_issues_and_what_was_resolved_is_folded_under_it(opened):
    def program() -> Any:
        yield from _settles()
        yield from _never_settles()

    issues = opened("approver", "issues", program=program)
    first = issues.said.index("Unresolved, escalated: Agree on the figures")
    assert "It ran out of passes after 2, before it settled. Nothing came after it." in issues.said
    folded = issues.said.index("1 resolved Resolved: Check the file")
    assert first < folded


@pytest.mark.parametrize(
    ("program", "view", "said"),
    [
        (_silent, None, "The run reached no declared step"),
        (_asks, "issues", "Nothing was refused, raised, failed, or undone"),
    ],
    ids=["no steps", "no issues"],
)
def test_a_page_with_nothing_to_tell_says_so(opened, program, view, said):
    assert said in opened("approver", view, program=program).said


def test_a_failure_is_said_in_one_line_and_its_traceback_is_folded_away(opened):
    page = opened("approver", program=failing)
    assert "Traceback" in page.markup
    unfolded = re.sub(r"<pre>.*?</pre>", "", page.markup, flags=re.DOTALL)
    assert "Traceback" not in unfolded
    (failed,) = re.findall(r'<p class="came failed">(.*?)</p>', unfolded, re.DOTALL)
    assert re.search(r"Error: \w+", failed), "what the run failed of"


@story.step("Check it once more")
def _agrees() -> Any:
    yield from _checks(2)
    yield from _checks(3)


@story.step("Go over the file")
def _goes_over() -> Any:
    for tries in range(2, 6):
        yield from _checks(tries)


@story.step(
    "Go by the file",
    outcome=lambda _result: story.Outcome(t"The file cannot be used", standing="refused"),
)
def _gives_up() -> Any:
    yield from _checks(1)


@story.step("Choose a file", outcome=lambda _result: story.Outcome(t"The newest, as it is due"))
def _chooses() -> Any:
    return (yield from ())


def test_an_outcome_with_no_standing_is_said_without_a_word_for_it(opened):
    page = opened("approver", program=_chooses)
    assert "Choose a file The newest, as it is due" in page.said
    assert 'class="came' not in page.markup


def _did() -> int:
    return 1


@story.step("Do many things")
def _many_sorts() -> Any:
    for does in ("Open it", "Read it", "Mark it", "Shut it"):
        story.step(does)(_did)()
    return (yield from ())


@pytest.mark.parametrize(
    ("program", "opens", "names"),
    [
        (_agrees, False, "Inside: Check the file (2 times)"),
        (_goes_over, False, "Inside: Check the file (4 times)"),
        (_many_sorts, False, "Inside: Open it, Read it, and 2 others"),
        (_settles, False, "Inside: Check the file (2 times); 1 refused"),
        (_gives_up, True, "Inside: Check the file; 1 refused"),
        (lambda: (yield from _inside()), True, "Inside: Wait for the word"),
    ],
    ids=[
        "all went well",
        "many times",
        "many sorts",
        "refused, then right",
        "refused for good",
        "one waits",
    ],
)
def test_the_steps_inside_a_step_are_folded_under_their_names_unless_one_needs_a_look(
    opened, program, opens, names
):
    page = opened("approver", program=program)
    (shut, said) = re.findall(
        r'<details class="inside"([^>]*)><summary>(.*?)</summary>', page.markup
    )[0]
    assert ("open" in shut, " ".join(re.sub(r"<[^>]+>", " ", said).split())) == (opens, names)


@story.step("Check them all")
def _one_is_refused() -> Any:
    for tries in (2, 1, 2, 3):
        yield from _checks(tries)


@pytest.mark.parametrize(
    ("program", "folds"),
    [
        (_goes_over, ["Steps 1.1 to 1.4: Check the file"]),
        (_one_is_refused, []),
        (_agrees, []),
    ],
    ids=["all went well", "one was refused", "too few"],
)
def test_a_step_done_many_times_in_a_row_is_folded_into_one(opened, program, folds):
    page = opened("approver", program=program)
    assert re.findall(r"<summary>\s*(Steps [^<]*)</summary>", page.markup) == folds


def _within() -> Any:
    return (yield from _inside())


@story.step("Finish the work")
def _inside() -> Any:
    return (yield from _waits())


def test_a_wait_is_said_by_the_step_that_waits_and_not_by_those_around_it(opened):
    page = opened("approver", program=_within)
    assert "1 Finish the work" in page.said
    assert page.markup.count('class="came waiting"') == 1
    assert "1.1 Wait for the word Only a person may say so Waiting" in page.said


@pytest.mark.parametrize(
    ("answer", "standing"), [("reject", "refused"), ("approve", "raised")], ids=str
)
def test_a_person_s_no_is_a_refusal_and_not_a_failure(answer, standing):
    task = UUID(int=1)
    about = StoryRecord(task_id=task, workflow="told", ends="completed")
    decided = (Decision(by="ann", answer=answer, policy="spend"),)
    step = StoryStepRecord(
        task_id=task,
        number="1",
        step="Ask",
        reason="",
        ended="raised",
        error="not done",
        decided=decided,
    )
    drawn = str(html(t"<div>{story_steps(about, [step])}</div>"))
    assert re.findall(r'class="came (\w+)"', drawn) == [standing]


@pytest.mark.parametrize(
    ("happened", "said"),
    [
        (
            {"resumed": (Resumed(after="a stop", read_back=3),), "called_again": 1},
            "The run stopped here and was taken up again: 3 recorded steps read back, not done "
            "again One call was made again Checked",
        ),
        (
            {"resumed": (Resumed(after="a stop", read_back=0),)},
            "was taken up again: nothing was recorded yet Checked",
        ),
        (
            {"resumed": (Resumed(after="a wait", read_back=1),), "from_cache": 2},
            "The run was taken up again after this wait: 1 recorded step read back, not done "
            "again 2 answers came from the cache Checked",
        ),
    ],
    ids=["a stop", "a stop at once", "a wait and the cache"],
)
def test_what_happened_to_a_step_is_said_in_words_before_what_came_of_it(happened, said):
    task = UUID(int=1)
    about = StoryRecord(task_id=task, workflow="told", ends="completed")
    step = StoryStepRecord(
        task_id=task,
        number="1",
        step="Ask",
        reason="",
        ended="done",
        standing="checked",
        outcome="It holds",
        **happened,
    )
    drawn = str(html(t"<div>{story_steps(about, [step])}</div>"))
    assert said in " ".join(re.sub(r"<[^>]+>", " ", drawn).split())


@pytest.mark.parametrize("readable", [True, False], ids=["spans", "no spans"])
def test_a_changed_workflow_s_page_tells_the_steps_its_telemetry_names(tmp_path, readable):
    def unread(_task: str) -> str:
        raise SpansUnread("sink: OSError")

    with office_store("sqlite", tmp_path) as store:
        run = Traced(store, tmp_path).run(three)
        app = api(
            run.url,
            queue=run.queue,
            layout=column,
            authenticate=lambda _request: SignedIn("ann", frozenset(["approver"])),
            grants=GRANTS,
            register=run.register(renamed),
            spans=run.telemetry.source() if readable else SpanSource("the sink", unread),
            system=System(),
        )
        page = Told(TestClient(app), f"/view/run/story?task={run.task}")
    assert "The story cannot be told: the workflow has changed since this run" in page.said
    assert ("telemetry names, each told once" in page.said) is readable
    assert ("2.1 Read It must be known" in page.said) is readable
    assert ("telemetry could not be read (sink: OSError)" in page.said) is not readable
    assert "Not finished" not in page.said


def test_a_story_is_read_again_while_its_run_goes_on(opened):
    assert "<div data-refresh" in opened("approver").markup
    assert "<div data-refresh" not in opened("approver", program=_asks).markup


def test_a_system_s_own_page_tells_what_the_story_page_does_of_a_step(tmp_path):
    with office_store("sqlite", tmp_path) as store:
        run = Traced(store, tmp_path, kept=("second",)).run(three)

        def shows(visit: Visit) -> Any:
            return visit.story(run.register(three), run.task) or t"no story"

        app = api(
            run.url,
            queue=run.queue,
            layout=column,
            authenticate=lambda _request: SignedIn("ann", frozenset(["approver"])),
            grants=GRANTS,
            register=run.register(three),
            spans=run.telemetry.source(),
            system=System(pages=(Page("/", "Ours", shows, ("run story",)),)),
        )
        client = TestClient(app)
        for address in ("/", f"/view/run/story?task={run.task}"):
            assert "came from the cache" in Told(client, address).said


def test_the_page_of_issues_reads_the_run_back_once(opened, monkeypatch):
    reads: list[Any] = []
    reading = storyread.reading

    def counted(*given: Any) -> Any:
        reads.append(given)
        return reading(*given)

    monkeypatch.setattr(storyread, "reading", counted)
    page = opened("approver", "issues")
    assert "In step 2, Settle what is owed" in page.said
    assert len(reads) == 1


def test_a_step_two_loops_ran_out_in_is_one_issue_that_says_both(opened):
    @story.step("Go over it")
    def goes_over() -> Any:
        def again(was: int) -> Any:
            yield from call_tool("clerk", {"was": was}, str)
            return was + 1

        yield from fixpoint(0, again, budget=1, kind="retry")
        yield from fixpoint(0, again, budget=2, kind="watch")

    page = opened("approver", "issues", program=goes_over)
    assert page.said.count("Unresolved, escalated: Go over it") == 1
    assert "after 1, before it settled. It ran out of passes after 2, before" in page.said
