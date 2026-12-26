"""Deep research's questions, as every surface that mounts the system offers them: the `question`
noun and its verbs (`effective.nouns`).

| verb               | what it does                                                  | roles    |
|--------------------|---------------------------------------------------------------|----------|
| `question request` | writes a request to research each subject, for `run start -`  | operator |
| `question list`    | lists the questions the store's runs asked, and their answers | readers  |
| `question show`    | shows what a question's answer says of each fact              | readers  |
| `question compare` | gives each fact of each subject asked the same facts          | readers  |

The command line spells each as its name (`deep-research question compare --store runs.db`),
HTTP as its route (`GET /question/compare`), and the pages offer each to the roles it is granted
to. A question's reads go through `answers`, the projection the pages read too.
"""

from datetime import datetime
from typing import Literal, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator
from pydantic_core import PydanticCustomError

from effective.command import Format, Refusal, Report
from effective.markdown import plain, table
from effective.nouns import OPERATOR, READERS, Noun
from effective.operating import QueueOptions, RunRequestRecord
from examples.deep_research.answers import (
    Answers,
    Comparison,
    Ended,
    Fact,
    Question,
    Standing,
    answers,
    comparison,
    said,
)
from examples.deep_research.settings import NotACell, Research, Settings, Subject, cells_of


class Requests(Protocol):
    """What writes the request to research a question: the deployment, which names the model that
    judges its claims."""

    def requested(self, asked: Research) -> RunRequestRecord:
        """The request to run `asked`, under a key of its own."""
        ...


question = Noun(
    "question",
    "request research of one subject or several, and list, show, and compare the answers",
    takes=(Requests,),
)


class Requesting(Settings):
    """What a request asks of each subject, and how it is written."""

    subjects: list[Subject] = Field(default=[])
    """What is researched: a run for each subject."""
    fact: list[str] = Field(default=[])
    """A fact to find of each subject, `name="what it asks"`, once for each fact."""
    format: Format = "jsonl"
    """Write the requests as JSON lines, which `run start -` reads, as JSON, or as a table."""


@question.verb(
    "question request",
    acts=False,
    positional=("subjects",),
    roles=(OPERATOR,),
)
def requested(asked: Requesting, deployment: Requests) -> list[RunRequestRecord] | Refusal:
    """Write a request to research each subject, all asking the same facts, for `run start -`.

    Each request names its key, so a request sent twice starts one run."""
    if not asked.subjects or not asked.fact:
        return Refusal('name at least one subject, and one --fact name="what it asks"')
    try:
        cells = cells_of(asked.fact)
    except NotACell as refused:
        return Refusal(t"{refused}")
    settings = asked.model_dump(include=set(Settings.model_fields))
    runs = [Research(question=subject, cells=cells, **settings) for subject in asked.subjects]
    return [deployment.requested(run) for run in runs]


class QuestionRecord(BaseModel):
    """A question the store's runs asked, where its research stands, and when the answer it has
    was asked: older when a later time it was asked is under way or did not finish."""

    model_config = ConfigDict(frozen=True)
    kind: Literal["question"] = "question"
    question: str
    subject: str
    facts: list[str]
    standing: Standing
    asked: datetime | None
    older: bool
    found: int | None
    """How many of the facts that answer settles."""
    cost: float | None
    """The dollars its search spent, of those `allowed`."""
    allowed: float | None
    stopped: Ended | None
    asks: list[str]
    """What each of the `facts` asks, as they were last asked."""
    budget: float
    """The most each asking may spend, in dollars, as it was last asked."""
    steps: int
    """The most rounds it may search, as it was last asked."""


@question.verb("question list", acts=False, roles=READERS)
def listed(chosen: QueueOptions) -> list[QuestionRecord]:
    """List the questions the store's runs asked, the latest asked first.

    A question's answer is older when a later time it was asked is under way or did not
    finish."""
    return [_listed(one) for one in answers(chosen.store, chosen.queue).questions]


def _listed(one: Question) -> QuestionRecord:
    answered, report = one.answered, None if one.answered is None else one.answered.report
    return QuestionRecord(
        question=one.id,
        subject=one.subject,
        facts=list(one.latest.wanted.cells),
        standing=one.standing,
        asked=None if answered is None else answered.at,
        older=one.older,
        found=None if answered is None else answered.found,
        cost=None if report is None else report["cost"],
        allowed=None if answered is None else answered.wanted.budget,
        stopped=None if answered is None else answered.ended,
        asks=list(one.latest.wanted.cells.values()),
        budget=one.latest.wanted.budget,
        steps=one.latest.wanted.steps,
    )


class QuestionNamed(QueueOptions):
    """The question shown."""

    question: str
    """The question, by the name `question list` gives it."""


class StatedRecord(BaseModel):
    """A value a page states for a fact, and the page's own words that state it."""

    model_config = ConfigDict(frozen=True)
    value: str
    url: str
    quote: str


class FactRecord(BaseModel):
    """What a question's answer says of one fact: its value once settled, with the pages that
    state it, or why it has none, which is where the research stands while it has no answer;
    what each page states, the settled value first; and when that answer was asked, older when a
    later time it was asked has no answer."""

    model_config = ConfigDict(frozen=True)
    kind: Literal["fact"] = "fact"
    question: str
    subject: str
    fact: str
    asks: str
    value: str | None
    sources: list[str]
    unsettled: str | None
    stated: list[StatedRecord]
    asked: datetime | None
    older: bool


@question.verb("question show", acts=False, positional=("question",), roles=READERS)
def shown(chosen: QuestionNamed) -> list[FactRecord] | Refusal:
    """Show what a question's answer says of each fact it wants."""
    found = _named(answers(chosen.store, chosen.queue), chosen.question)
    if found is None:
        return Refusal(t"no question {chosen.question} has been asked")
    if found.answered is not None:
        return _facts(found)
    if found.standing == "being researched":
        return Refusal(t"{found.subject} is still being researched")
    return Refusal(t"The research on {found.subject} did not finish")


def _facts(one: Question) -> list[FactRecord]:
    """What `one`'s answer says of each fact it wants, or where its research stands for each
    while it has none."""
    answered = one.answered
    return [
        FactRecord(
            question=one.id,
            subject=one.subject,
            fact=name,
            asks=asks,
            value=None if settled is None else settled.said,
            sources=[] if settled is None else [source.url for source in settled.sources],
            unsettled=_unsettled(one, name),
            stated=[] if answered is None else _stated(one.by_name[name]),
            asked=None if answered is None else answered.at,
            older=one.older,
        )
        for name, asks in one.latest.wanted.cells.items()
        for settled in [None if answered is None else one.by_name[name].settled]
    ]


def _stated(fact: Fact) -> list[StatedRecord]:
    values = [*([] if fact.settled is None else [fact.settled]), *fact.others]
    return [
        StatedRecord(value=value.said, url=source.url, quote=source.quote)
        for value in values
        for source in value.sources
    ]


def _unsettled(one: Question, name: str) -> str | None:
    """Why `one`'s answer settles no value of the fact `name`, or where its research stands
    while it has no answer."""
    if one.answered is None:
        return one.standing
    fact = one.by_name[name]
    return None if fact.settled is not None else fact.unsettled


def _named(held: Answers, question: str) -> Question | None:
    return next((one for one in held.questions if one.id == question), None)


class Comparing(QueueOptions):
    """The facts whose subjects are compared: by their names, or as a question asked them."""

    of: list[str] = Field(default=[])
    """A fact the subjects were asked, by its name, once for each fact."""
    like: str | None = None
    """A question, by the name `question list` gives it, whose subjects asked as it was are
    compared, in place of `--of`; the question asked last when neither is given."""
    wide: bool = False
    """Lay the comparison out as the comparison page does, a row for each subject and a column
    for each fact, in place of a record for each subject's fact."""

    @model_validator(mode="after")
    def _one_way(self) -> Self:
        if self.of and self.like is not None:
            raise PydanticCustomError(
                "chosen_twice",
                "choose the facts by name with --of, or a question asked as you want with --like",
            )
        if self.wide and self.format in ("json", "jsonl"):
            raise PydanticCustomError(
                "wide_is_a_table", "--wide lays the comparison out as a table, in md alone"
            )
        return self


@question.verb("question compare", acts=False, roles=READERS)
def compared(chosen: Comparing) -> list[FactRecord] | Report | Refusal:
    """Compare the subjects asked the same facts, as the comparison page does.

    The comparison lists the subjects alphabetically and gives a row for each fact, as `question
    show` gives a question's. For a subject with no answer yet, each row says whether its
    research continues or ended without an answer."""
    held = answers(chosen.store, chosen.queue)
    if not held.questions:
        return Refusal("no question has been asked")
    alike = _alike(held, chosen)
    if isinstance(alike, Refusal):
        return alike
    laid_out = comparison(alike)
    if chosen.wide:
        return _wide(laid_out)
    return [fact for one in laid_out.questions for fact in _facts(one)]


def _wide(compared: Comparison) -> Report:
    """`compared` as a table, a row for each subject and a column for each fact; a subject with
    no answer says where its research stands in its first."""
    rows = [[_called(one), *_said(one, compared)] for one in compared.questions]
    return Report(table(["Subject", *compared.heads], rows))


def _called(one: Question) -> str:
    """A subject, and when its answer was asked if a later time it was asked has none."""
    if one.asked_on is None:
        return one.subject
    return plain(t"{one.subject} ({one.asked_on})")


def _said(one: Question, compared: Comparison) -> list[str]:
    if facts := compared.row(one):
        return [said(fact) for fact in facts]
    return [one.standing, *[""] * (len(compared.cells) - 1)]


def _alike(held: Answers, chosen: Comparing) -> list[Question] | Refusal:
    """The questions compared: those asked as `--like` names, or for the facts `--of` names, or
    as the question asked last."""
    if chosen.like is not None:
        if (like := _named(held, chosen.like)) is None:
            return Refusal(t"no question {chosen.like} has been asked")
        return held.compared[like.wants]
    if not chosen.of:
        return held.compared[held.questions[0].wants]
    named = [
        alike
        for alike in held.compared.values()
        if set(alike[0].latest.wanted.cells) == set(chosen.of)
    ]
    match named:
        case []:
            return Refusal("no question has asked for these facts")
        case [alike]:
            return alike
        case _:
            each = "; ".join(_wording(alike[0]) for alike in named)
            return Refusal(
                t"these facts were asked in other words, so name a question with --like: {each}"
            )


def _wording(one: Question) -> str:
    asks = ", ".join(plain(t"{name}: {asks}") for name, asks in one.latest.wanted.cells.items())
    return plain(t"{one.id} asked {asks}")
