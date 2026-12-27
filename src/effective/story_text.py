"""What a run's story says of its steps and its issues, in the words its page and a terminal
share."""

from collections.abc import Callable, Iterator, Mapping, Sequence
from string.templatelib import Template
from typing import Literal, NamedTuple, assert_never

from effective.markdown import Markdown, markdown, plain
from effective.storyread import (
    ESCALATE,
    LoopRecord,
    Next,
    Resumed,
    StoryIssue,
    StoryRecord,
    StoryStepRecord,
    StoryView,
)

WORDS: Mapping[str, str] = {
    "claimed": "Claimed",
    "checked": "Checked",
    "decided": "Decided",
    "confirmed": "Confirmed",
    "refused": "Refused",
    "raised": "Went wrong",
    "failed": "Failed",
    "waiting": "Waiting",
    "open": "Not finished",
}
"""The word for how far to trust what came of a step, or for how it stands."""

ANSWERS: Mapping[str, str] = {"approve": "Approved", "reject": "Rejected"}
"""The word for what a person decided."""

FROM_SPANS = (
    "These are the steps the run's telemetry names, each told once, with what they recorded and "
    "nothing of what came of them."
)
OUTCOMES_UNTOLD = (
    "What came of each step is told to a person who may approve a request or read a run's history."
)
NO_ISSUES = "Nothing was refused, raised, failed, or undone."
NO_STEPS = "The run reached no declared step, so there is no story to tell."


def left_out(about: StoryRecord) -> str:
    """Which steps the happy path leaves out."""
    steps = "step" if len(about.left_out) == 1 else "steps"
    return plain(t"Left out: {steps} {listed(about.left_out)}, with what is inside.")


def unmeasured(about: StoryRecord) -> str:
    """What the story may lack, when some of the run's telemetry could not be read."""
    return plain(
        t"Some of the run's telemetry could not be read ({about.unmeasured}), so a call made "
        t"again, an answer from the cache, or where the run was taken up after a wait may be "
        t"missing."
    )


def listed(numbers: Sequence[str]) -> str:
    *first, last = numbers
    if not first:
        return last
    return plain(t"{', '.join(first)}{',' if len(first) > 1 else ''} and {last}")


class Came(NamedTuple):
    """What came of a step, or how it stands: a key of `WORDS` unless the step gives none, and the
    sentence."""

    standing: str | None
    said: str


def came_of(
    about: StoryRecord, step: StoryStepRecord, inside: Sequence[StoryStepRecord]
) -> Came | None:
    """What came of `step`, or `None` where nothing is told of it or a step `inside` it says so."""
    if not about.outcomes:
        return Came(step.ended, "") if step.ended not in ("done", "untold") else None
    if any(_same(one, step) for one in inside):
        return None
    match step.ended:
        case "raised":
            return Came(stood(step), step.error or "")
        case "waiting":
            return Came("waiting", about.why or "")
        case "failed":
            return Came("failed", last_line(about.why or ""))
        case "open":
            return Came("open", "")
        case "done" if step.error is not None:
            return Came("raised", plain(t"What came of it cannot be told: {step.error}"))
        case "done":
            return None if step.outcome is None else Came(step.standing, step.outcome)
        case "untold":
            return None  # what is above the steps says it of them all
        case unreachable:
            assert_never(unreachable)


def _same(one: StoryStepRecord, step: StoryStepRecord) -> bool:
    """Whether `step` ended as `one` did because `one` did."""
    return step.ended in ("raised", "waiting", "failed") and (one.ended, one.error) == (
        step.ended,
        step.error,
    )


def stood(step: StoryStepRecord) -> str:
    """How a step with an issue stands, as `WORDS` names it: a person's no is a refusal."""
    if step.standing == "refused" or any(one.answer == "reject" for one in step.decided):
        return "refused"
    return step.ended


def last_line(failure: str) -> str:
    """What a failure says: the last line of its traceback."""
    return next((line for line in reversed(failure.splitlines()) if line.strip()), "")


def happened(step: StoryStepRecord) -> list[tuple[Literal["again", "kept"], str]]:
    """What happened to a step, apart from what came of it: where the run was taken up again and
    the calls made again (`again`), and the answers from the cache (`kept`)."""
    said: list[tuple[Literal["again", "kept"], str]] = [
        ("again", _taken_up(one)) for one in step.resumed
    ]
    if again := step.called_again:
        calls = "One call was" if again == 1 else plain(t"{again} calls were")
        said.append(("again", plain(t"{calls} made again")))
    if kept := step.from_cache:
        answers = "One answer" if kept == 1 else plain(t"{kept} answers")
        said.append(("kept", plain(t"{answers} came from the cache")))
    return said


def _taken_up(resumed: Resumed) -> str:
    """Where a run was taken up again, and how much of its record it read back."""
    n = resumed.read_back
    steps = "recorded step" if n == 1 else "recorded steps"
    read = plain(t"{n} {steps} read back, not done again") if n else "nothing was recorded yet"
    match resumed.after:
        case "a stop":
            return plain(t"The run stopped here and was taken up again: {read}")
        case "a wait":
            return plain(t"The run was taken up again after this wait: {read}")
        case unreachable:
            assert_never(unreachable)


# ── a story for a terminal ───────────────────────────────────────────────


def outline(
    records: Sequence[StoryRecord | StoryStepRecord], view: StoryView = "story"
) -> Markdown:
    """The records of `run story` in `view` for a person: where the run is, then each step under
    the step around it, with its reason and what came of it."""
    (about,) = (one for one in records if isinstance(one, StoryRecord))
    steps = [one for one in records if isinstance(one, StoryStepRecord)]
    above = [_heading(about), *(t"{note}" for note in _notes(about, steps, view))]
    if view == "issues":
        look, others = by_need(about.issues)
        beneath = [_issue_outlined(about, one, steps) for one in (*look, *others)]
    else:
        beneath = [_steps_outlined(about, steps)]
    return markdown(_apart([*above, *beneath], t"\n\n"))


def _apart(parts: Sequence[Template], between: Template) -> Template:
    return t"{[t'{between if at else t""}{part}' for at, part in enumerate(parts)]}"


def _heading(about: StoryRecord) -> Template:
    run = t"**{about.workflow}** {about.task_id}"
    match about.ends:
        case "changed" | "unread":
            return t"{run}: the story cannot be told: {about.why}"
        case "waiting" if about.why:
            return t"{run}: waiting on {about.why}"
        case "failed" if about.why:
            return t"{run}: failed: {last_line(about.why)}"
        case "unfinished":
            return t"{run}: running"
        case _:
            return t"{run}: {about.ends}"


def _notes(about: StoryRecord, steps: Sequence[StoryStepRecord], view: StoryView) -> Iterator[str]:
    """What a person needs to know of the steps below it."""
    if about.from_spans:
        yield FROM_SPANS
    elif about.ends not in ("changed", "unread"):
        if not about.outcomes:
            yield OUTCOMES_UNTOLD
        if view == "issues" and not about.issues:
            yield NO_ISSUES
        if view == "happy-path" and about.left_out:
            yield left_out(about)
        if view == "story" and not steps:
            yield NO_STEPS
    if about.unmeasured is not None:
        yield unmeasured(about)


def _issue_outlined(
    about: StoryRecord, issue: StoryIssue, steps: Sequence[StoryStepRecord]
) -> Template:
    tries = [step for step in steps if step.number in issue.tries]
    alone = about.model_copy(update={"issues": ()})  # said above its steps
    return t"""**{status(issue)}: {issue.step}**

{escalated(issue)}{t" " if issue.escalated else t""}{answer(issue, step_named)}

{_steps_outlined(alone, tries)}"""


def _steps_outlined(about: StoryRecord, steps: Sequence[StoryStepRecord]) -> Template:
    shown = {step.number for step in steps}

    def item(step: StoryStepRecord) -> Template:
        margin = t"{[t'  ' for up in step.numbers_around if up in shown]}"
        inside = [one for one in steps if step.holds_step(one)]
        under = [t"  \n{margin}  {line}" for line in _lines(about, step, inside)]
        return t"{margin}- **{step.number} {step.step}**{under}"

    return _apart([item(step) for step in steps], t"\n")


def _lines(
    about: StoryRecord, step: StoryStepRecord, inside: Sequence[StoryStepRecord]
) -> Iterator[Template]:
    """What is said of a step under its name. Each line opens with words of the program, so no
    value begins a line, where it could open a list."""
    if step.reason:
        yield t"Why: {step.reason}"
    for _, words in happened(step):
        yield t"{words}"
    match came_of(about, step, inside):
        case Came(standing=None, said=said):
            yield t"Outcome: {said}"
        case Came(standing=str() as standing, said=""):
            yield t"{WORDS[standing]}"
        case Came(standing=str() as standing, said=said):
            yield t"{WORDS[standing]}: {said}"
        case None:
            pass
    for one in step.decided:
        word = ANSWERS.get(one.answer, one.answer)
        yield t"{word} by {one.by or 'no one named'} ({one.policy})"
    if step.holds:
        first, *others = step.holds.items()
        yield t"Records: {first[0]}, {first[1]}{[t'; {who}, {held}' for who, held in others]}"
    if (issue := issue_at(about, step)) is not None:
        yield t"{status(issue)}. {answer(issue, step_named)}"


# ── issues ──────────────────────────────────────────────────────────────────


def issue_at(about: StoryRecord, step: StoryStepRecord) -> StoryIssue | None:
    """The issue whose last try is `step`, unless what is said of the step already tells it."""
    ended = [one for one in about.issues if one.tries[-1] == step.number]
    if not ended or not step.has_issue or ended[0].resolved == "rejected":
        return None
    (issue,) = ended
    return issue


def by_need(issues: Sequence[StoryIssue]) -> tuple[list[StoryIssue], list[StoryIssue]]:
    """The issues that need a look, and the others."""
    look = [one for one in issues if status(one) not in ("Resolved", "Went on without it")]
    return look, [one for one in issues if one not in look]


def status(issue: StoryIssue) -> str:
    if issue.resolved is not None:
        said = "Resolved"
    else:
        said = "Unresolved" if issue.without is None else "Went on without it"
    return plain(t"{said}, escalated") if issue.escalated else said


def escalated(issue: StoryIssue) -> str:
    """Why an issue was escalated, or nothing."""
    if issue.ran_out:
        return "".join(map(_ran_out, issue.ran_out))
    return plain(t"It took {ESCALATE} failed tries or more. ") if issue.escalated else ""


def _ran_out(loop: LoopRecord) -> str:
    if loop.ended == "governed":
        return plain(t"The budget refused more after pass {loop.passes}, before it settled. ")
    return plain(t"It ran out of passes after {loop.passes}, before it settled. ")


def answer(issue: StoryIssue, named: Callable[[Next], Template]) -> Template:
    """What resolved an issue, or what the run did without that. `named` says a step."""
    if issue.without is not None:
        return t"Nothing resolved it, and {named(issue.without)}, ended as it should."
    match issue.resolved, issue.then:
        case "tried again", Next() as then:
            return t"Tried again in {named(then)}."
        case "put right", Next() as then:
            return t"Put right by {named(then)}."
        case "rejected", _:
            return t"A person was asked, and rejected it."
        case "taken up again", _:
            return t"The run stopped, and was taken up again."
        case "called again", _:
            return t"A call was made again."
        case (("tried again" | "put right"), None):
            return t"This step put it right."
        case None, None:
            return t"Nothing came after it."
        case None, Next() as then:
            return t"Nothing resolved it. Then came {named(then)}."
        case unreachable:
            assert_never(unreachable)


def step_named(step: Next) -> Template:
    return t"step {step.number}, {step.step}"


__all__ = [
    "ANSWERS",
    "FROM_SPANS",
    "NO_ISSUES",
    "NO_STEPS",
    "OUTCOMES_UNTOLD",
    "WORDS",
    "Came",
    "answer",
    "by_need",
    "came_of",
    "escalated",
    "happened",
    "issue_at",
    "last_line",
    "left_out",
    "listed",
    "outline",
    "status",
    "step_named",
    "stood",
    "unmeasured",
]
