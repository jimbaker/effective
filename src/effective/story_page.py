"""One run's story as a page: the steps its workflow declares, in order, each with its reason and
what came of it (`effective.story`).

| the view   | shows                                                                              |
|------------|------------------------------------------------------------------------------------|
| Story      | every step                                                                         |
| Happy path | the steps without an issue that repair nothing, and which it leaves out            |
| Issues     | each step that was refused, raised, failed, or undone, or that the run stopped in  |
|            | or made a call again in: one problem's tries together, and what resolved it. Those |
|            | unresolved or escalated come first, and the others are folded under them           |

The steps are an ordered list. Those inside a step are folded under their names
(`effective.storyread.folded`), with how many were refused or went wrong, unless the step around
them did, or one of them waits. A step done many times in a row is folded into one, if each time
went well (`effective.storyread.repeated`). How far to trust what came of a step is said in a word,
beside an icon and a border: dashed for a claim, solid for what was established, and double for a
refusal. Where the run was taken up again, a call made again, and an answer from the cache are said
under the step they happened in. The address holds the run and the view. A person who may open the
run's graph is led from a step to what it recorded.
"""

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from functools import cached_property
from string.templatelib import Template
from typing import Any, assert_never, cast
from urllib.parse import urlencode, urlunsplit
from uuid import UUID

from effective.graph.selection import MOST_NAMED, STEP_BY_STEP, Gesture
from effective.markdown import plain
from effective.navigation import Heading
from effective.operating_pages import GRAPHED, Shell, at, broken, cell, page
from effective.page_parts import read_again
from effective.run_page import Asked
from effective.screens import Screen, Seen, observe
from effective.story_text import (
    ANSWERS,
    FROM_SPANS,
    NO_ISSUES,
    NO_STEPS,
    OUTCOMES_UNTOLD,
    WORDS,
    answer,
    by_need,
    came_of,
    escalated,
    happened,
    issue_at,
    left_out,
    listed,
    status,
    step_named,
    stood,
    unmeasured,
)
from effective.storyread import (
    Next,
    StoryIssue,
    StoryRecord,
    StoryStepRecord,
    StoryView,
    folded,
    issues_inside,
    repeated,
)

TOLD = "run story"
"""The verb whose answer the page shows."""

VIEWS: Mapping[StoryView, str] = {
    "story": "Story",
    "happy-path": "Happy path",
    "issues": "Issues",
}
"""What a person reads for each view."""


MOST_NAMES = 3
"""The most names a fold says of the steps inside it."""


@dataclass(frozen=True)
class StoryAsked:
    """What a page's address asks for: a run, and a view of its story."""

    task: str
    view: StoryView = "story"

    def to(self, view: StoryView, step: str = "") -> str:
        """The address of the same story in `view`, at the step numbered `step`."""
        named = [("task", self.task)] + ([] if view == "story" else [("view", view)])
        return urlunsplit(("", "", "", urlencode(named), _id(step) if step else ""))


def story_asked(given: Mapping[str, Sequence[str]]) -> StoryAsked | None:
    """What a request's options `given` ask of a story's page, or `None` when they name no one run
    or something this page does not take."""
    if not given.keys() <= {"task", "view"} or "task" not in given:
        return None
    task, *more = given["task"]
    view, *others = given.get("view") or ["story"]
    if more or others or view not in VIEWS:
        return None
    try:
        UUID(task)
    except ValueError:
        return None
    return StoryAsked(task, cast(StoryView, view))


@dataclass(frozen=True)
class StoryShown:
    """What a story's page shows: its `steps` in the view `asked`, and the `words` of every step by
    its number, which place a step the view shows without those around it."""

    asked: StoryAsked
    about: StoryRecord
    steps: Sequence[StoryStepRecord]
    words: Mapping[str, str]


def story_screen(asked: StoryAsked) -> Screen[StoryShown | Seen]:
    """The story `asked` names, or what `run story` answered when it refused."""
    yield from observe("run show", task=asked.task)  # what heads the page
    # The whole story holds the issues, and the words of the steps around those they showed in.
    view = "story" if asked.view == "issues" else asked.view
    seen = yield from observe(TOLD, task=asked.task, view=view)
    if seen.refused is not None or not seen.records:
        return seen
    about, whole = read_story(seen.records)
    steps = whole
    if asked.view == "issues":
        if not about.outcomes:  # the issues' own refusal
            return (yield from observe(TOLD, task=asked.task, view="issues"))
        tries = {number for issue in about.issues for number in issue.tries}
        steps = tuple(step for step in whole if step.number in tries)
        about = about.model_copy(update={"from_spans": False})
    return StoryShown(asked, about, steps, {step.number: step.step for step in whole})


def read_story(
    records: Sequence[Mapping[str, Any]],
) -> tuple[StoryRecord, tuple[StoryStepRecord, ...]]:
    """The records of `run story`, as a page is served them."""
    about, *steps = records
    return (
        StoryRecord.model_validate(about),
        tuple(StoryStepRecord.model_validate(step) for step in steps),
    )


def story_page(shown: StoryShown, shell: Shell, heading: Heading) -> str:
    """`shown` as a page under its `heading`."""
    about, asked = shown.about, shown.asked
    drawn = _graph_of(shell, asked.task)
    refresh = read_again(asked.to(asked.view)) if about.ends in ("waiting", "unfinished") else ""
    if asked.view == "issues":
        steps = _issues(shown, drawn)
    else:
        steps = story_steps(about, shown.steps, words=shown.words, graph=drawn)
    unread = _unmeasured(about)
    body = t"""{refresh}<div class="run story-page">{_standing(about)}{_views(shown)}{_said(shown)}
    {unread}{steps}</div>"""
    return page(heading.title, body, shell, scripted=True, heading=heading)


def _standing(about: StoryRecord) -> Template:
    """Where the run is, in the words its other pages use, and why it is there."""
    task = t'<span class="token">{str(about.task_id)}</span>'
    if about.ends in ("changed", "unread"):
        why = plain(t"The story cannot be told: {about.why}")
        return t"""<p class="facts"><span>{about.workflow}</span><span>{task}</span></p>
        <p class="note refused">{broken(why)}</p>"""
    state = "running" if about.ends == "unfinished" else about.ends
    on = t" on {broken(about.why)}" if about.ends == "waiting" and about.why else ""
    failed = (
        t'<div class="note refused">{cell(about.why)}</div>'
        if about.ends == "failed" and about.why
        else ""
    )
    return t"""<p class="facts" data-standing={plain(t"The run is {state}")}>
    <span><b class={state}>{state}</b>{on}</span><span>{about.workflow}</span>
    <span>{task}</span></p>{failed}"""


def _views(shown: StoryShown) -> Template | str:
    """The views of the story, for a person told what came of its steps."""
    if not shown.about.outcomes or shown.about.ends in ("changed", "unread"):
        return ""
    links = [
        t"""<a id={plain(t"view-{view}")} href={shown.asked.to(view)}
        aria-current={"page" if view == shown.asked.view else None}>{name}</a> """
        for view, name in VIEWS.items()
    ]
    return t"""<nav class="views" aria-label="Which steps are told" data-in-place
    hx-push-url="true" hx-sync="closest main:replace">{links}</nav>"""


def _said(shown: StoryShown) -> Template | str:
    """What a person needs to know of the steps under it: which are left out, or that there are
    none, and why."""
    about, view = shown.about, shown.asked.view
    if about.from_spans:
        return t"<p>{FROM_SPANS}</p>"
    if about.ends in ("changed", "unread"):
        return ""
    if not about.outcomes:
        return t"<p>{OUTCOMES_UNTOLD}</p>"
    match view:
        case "issues" if not about.issues:
            return t'<p class="empty">{NO_ISSUES}</p>'
        case "happy-path" if about.left_out:
            issues = shown.asked.to("issues")
            return t"<p>{left_out(about)} <a href={issues}>Issues</a></p>"
        case "story" if not shown.steps:
            return t'<p class="empty">{NO_STEPS}</p>'
        case "story" | "happy-path" | "issues":
            return ""
        case unreachable:
            assert_never(unreachable)


def _unmeasured(about: StoryRecord) -> Template | str:
    """What the story may lack, when some of the run's telemetry could not be read."""
    if about.unmeasured is None:
        return ""
    return t'<p class="note">{unmeasured(about)}</p>'


def _issues(shown: StoryShown, graph: Callable[[Sequence[str]], str | None]) -> Template:
    """The run's issues: those that need a look, then the others, folded under them."""
    found = shown.about.issues
    look, others = by_need(found)

    def drawn(issue: StoryIssue) -> Template:
        tries = [step for step in shown.steps if step.number in issue.tries]
        named = plain(t"issue-{_id(issue.tries[0])}")
        about = shown.about.model_copy(update={"issues": ()})  # said above its steps
        return t"""<section class="issue" aria-labelledby={named}>
        <h2 id={named}>{status(issue)}: {issue.step}</h2>{_resolution(issue, shown.asked)}
        {story_steps(about, tries, words=shown.words, graph=graph, level=3)}</section>"""

    if not look or not others:
        return t"{[drawn(one) for one in found]}"
    how = Counter(status(one).lower() for one in others)
    folded_away = ", ".join(plain(t"{n} {status}") for status, n in how.items())
    return t"""{[drawn(one) for one in look]}<details class="inside">
    <summary>{folded_away}</summary>{[drawn(one) for one in others]}</details>"""


def _resolution(issue: StoryIssue, asked: StoryAsked) -> Template:
    """What resolved an issue, or what the run did without that, and why it was escalated."""
    return t"<p>{escalated(issue)}{answer(issue, lambda then: _step_link(asked, then))}</p>"


def _step_link(asked: StoryAsked, step: Next) -> Template:
    named = plain(t"step {step.number}, {step.step}")
    return t"<a href={asked.to('story', step.number)}>{named}</a>"


def _graph_of(shell: Shell, task: str) -> Callable[[Sequence[str]], str | None]:
    """The address of the run's graph with some recorded steps chosen, where a person may open it
    and an address can name them."""
    may = any(verb.name == GRAPHED for verb in shell.granted)

    def to(keys: Sequence[str]) -> str | None:
        if not may or not 0 < len(keys) <= MOST_NAMED:
            return None
        picks = tuple(Gesture("add", STEP_BY_STEP, key) for key in keys)
        return plain(t"{at(shell.root, 'run', 'graph')}{Asked(task, picks=picks).to()}")

    return to


# ── the steps, for any page ─────────────────────────────────────────────────


def story_steps(
    about: StoryRecord,
    steps: Sequence[StoryStepRecord],
    *,
    words: Mapping[str, str] | None = None,
    graph: Callable[[Sequence[str]], str | None] = lambda _keys: None,
    level: int = 2,
) -> Template | str:
    """A story's `steps` as an ordered list, each under a heading of `level` or, inside another, of
    the next. `words` names the steps around one shown without them, and `graph` gives the address
    of some recorded steps."""
    if not steps:
        return ""
    drawing = _Drawing(about, steps, words or {}, graph)
    return drawing.listed(drawing.beneath.get(None, ()), level)


@dataclass(frozen=True)
class _Drawing:
    about: StoryRecord
    steps: Sequence[StoryStepRecord]
    words: Mapping[str, str]
    graph: Callable[[Sequence[str]], str | None]

    @cached_property
    def beneath(self) -> Mapping[str | None, Sequence[StoryStepRecord]]:
        """The steps shown under each step, by its number, and under `None` those at the top."""
        found: dict[str | None, list[StoryStepRecord]] = {}
        for step in self.steps:
            found.setdefault(self.parent(step), []).append(step)
        return found

    @cached_property
    def within(self) -> Mapping[str, Sequence[StoryStepRecord]]:
        """Every step inside each step, by its number."""
        found: dict[str, list[StoryStepRecord]] = {}
        for step in self.steps:
            for up in step.numbers_around:
                found.setdefault(up, []).append(step)
        return found

    @cached_property
    def numbers(self) -> frozenset[str]:
        return frozenset(step.number for step in self.steps)

    @cached_property
    def folds(self) -> frozenset[str]:
        return folded(self.steps)

    def listed(self, steps: Sequence[StoryStepRecord], level: int) -> Template:
        items = [
            self.item(times[0], level) if len(times) == 1 else self.times(times, level)
            for times in repeated(steps, self.within)
        ]
        return t'<ol class="story" role="list">{items}</ol>'

    def times(self, steps: Sequence[StoryStepRecord], level: int) -> Template:
        """One step done several times in a row, its times folded under its name."""
        first, last = steps[0], steps[-1]
        named = plain(t"from-{_id(first.number)}")
        items = [self.item(step, level) for step in steps]
        return t"""<li id={named}><details class="inside">
        <summary>Steps {first.number} to {last.number}: {first.step}</summary>
        <ol class="story" role="list">{items}</ol></details></li>"""

    def item(self, step: StoryStepRecord, level: int) -> Template:
        inside = self.beneath.get(step.number, ())
        reason = t'<p class="reason">{step.reason}</p>' if step.reason else ""
        return t"""<li id={_id(step.number)} data-step={step.number}>
        {_titled(level, t"<span>{step.number}</span> {step.step}")}{self.placed(step)}{reason}
        {_happened(step)}{self.came(step)}{_decided(step)}{_holds(step)}{self.issue(step)}{self.recorded(step)}
        {self.inside(step, inside, level + 1) if inside else ""}</li>"""

    def inside(
        self, step: StoryStepRecord, held: Sequence[StoryStepRecord], level: int
    ) -> Template:
        """The steps inside `step`, under their names, with how many were refused or went wrong:
        folded, unless one of them needs a look."""
        shown, within = step.number not in self.folds, self.within[step.number]
        went = Counter(_mark(one).lower() for one in issues_inside(step, within))
        if stopped := sum(one.stopped for one in within):
            went["taken up again after a stop"] = stopped
        names, ill = _named(held), "".join(plain(t"; {n} {how}") for how, n in went.items())
        return t"""<details class="inside" open={shown}><summary>Inside: {names}{ill}</summary>
        {self.listed(held, level)}</details>"""

    def parent(self, step: StoryStepRecord) -> str | None:
        """The nearest step around `step` that is shown."""
        return next((up for up in step.numbers_around if up in self.numbers), None)

    def placed(self, step: StoryStepRecord) -> Template | str:
        """Where a step is, when the step around it is not shown."""
        around = step.around
        if not around or around == self.parent(step) or around not in self.words:
            return ""
        return t'<p class="reason">In step {around}, {self.words[around]}</p>'

    def came(self, step: StoryStepRecord) -> Template | str:
        """What came of a step: the word for how far to trust it, and the sentence."""
        found = came_of(self.about, step, self.within.get(step.number, ()))
        if found is None:
            return ""
        if found.standing is None:
            return t"<p>{broken(found.said)}</p>"
        return _came(found.standing, found.said)

    def issue(self, step: StoryStepRecord) -> Template | str:
        """How the issue whose last try is `step` stands, unless what is said of the step tells."""
        if (issue := issue_at(self.about, step)) is None:
            return ""
        return t"<p>{status(issue)}. {answer(issue, step_named)}</p>"

    def recorded(self, step: StoryStepRecord) -> Template | str:
        """What the run recorded in a step, by key, folded away."""
        if not step.keys:
            return ""
        keys = [t"<li>{broken(key)}</li>" for key in step.keys]
        said = plain(t"Show step {step.number} in the graph")
        link = "" if (to := self.graph(step.keys)) is None else t"<p><a href={to}>{said}</a></p>"
        of = t'<span class="unseen"> of step {step.number}</span>'
        return t"""<details><summary>Recorded steps{of}</summary><ul>{keys}</ul>{link}</details>"""


def _named(steps: Sequence[StoryStepRecord]) -> str:
    """The steps by name, each with how many times it was done, or the first few and how many
    others."""
    done = Counter(step.step for step in steps)
    names = [name if n == 1 else plain(t"{name} ({n} times)") for name, n in done.items()]
    if len(names) > MOST_NAMES:
        names = [*names[: MOST_NAMES - 1], plain(t"{len(names) - MOST_NAMES + 1} others")]
    return listed(names)


def _id(number: str) -> str:
    return plain(t"step-{number.replace('.', '-')}")


def _titled(level: int, said: Template) -> Template:
    match level:
        case 2:
            return t"<h2>{said}</h2>"
        case 3:
            return t"<h3>{said}</h3>"
        case 4:
            return t"<h4>{said}</h4>"
        case _:
            return t"<h5>{said}</h5>"


_CLOCK = "M8 4.5V8l2.5 1.5M8 14.5a6.5 6.5 0 1 1 0-13 6.5 6.5 0 0 1 0 13"
_CROSS = "m4 4 8 8M12 4l-8 8"
_PERSON = "M8 7.5a2.75 2.75 0 1 0 0-5.5 2.75 2.75 0 0 0 0 5.5M2.5 14a5.5 5.5 0 0 1 11 0"
_ICONS: Mapping[str, str] = {
    "claimed": "M2.5 3h11v7.5h-6L4.5 13v-2.5h-2z",
    "checked": "m3 8.5 3.5 3.5L13 4.5",
    "decided": _PERSON,
    "confirmed": "m1 8.5 3.5 3.5L11 4.5M8 11l1 1 6-7.5",
    "refused": _CROSS,
    "raised": "M8 2v8M8 13v.5",
    "failed": _CROSS,
    "waiting": _CLOCK,
    "open": _CLOCK,
}
"""The icon beside each of `effective.story_text.WORDS`."""


_AGAIN = "M13 8a5 5 0 1 1-1.6-3.7M13 2v3h-3"
_KEPT = "M2.5 4.5h11v9h-11zM2.5 4.5l1.5-2h8l1.5 2M6.5 8h3"
_HAPPENED = {"again": _AGAIN, "kept": _KEPT}


def _happened(step: StoryStepRecord) -> list[Template]:
    """What happened to a step, apart from what came of it: where the run was taken up again, the
    calls made again, and the answers from the cache."""
    return [
        t"""<p class="happened"><svg viewBox="0 0 16 16" aria-hidden="true"><path
        d={_HAPPENED[how]} /></svg>{words}</p>"""
        for how, words in happened(step)
    ]


def _mark(step: StoryStepRecord) -> str:
    return WORDS[stood(step)]


def _came(standing: str, said: str) -> Template:
    return t"""<p class={["came", standing]}><b><svg viewBox="0 0 16 16" aria-hidden="true"><path
    d={_ICONS[standing]} /></svg>{WORDS[standing]}</b> {broken(said)}</p>"""


def _decided(step: StoryStepRecord) -> list[Template]:
    return [
        t"""<p class="decided">{ANSWERS.get(one.answer, one.answer)} by {one.by or "no one named"}
        (<span class="token">{one.policy}</span>)</p>"""
        for one in step.decided
    ]


def _holds(step: StoryStepRecord) -> Template | str:
    """What each party's records say once the step has ended."""
    if not step.holds:
        return ""
    rows = [t"<div><dt>{party}</dt> <dd>{held}</dd></div>" for party, held in step.holds.items()]
    return t"<dl>{rows}</dl>"


__all__ = [
    "TOLD",
    "VIEWS",
    "StoryAsked",
    "StoryShown",
    "read_story",
    "story_asked",
    "story_page",
    "story_screen",
    "story_steps",
]
