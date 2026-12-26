"""What the store's runs found, read as questions and answers for the people who ask them.

A question is a subject and the facts wanted of it. Each time it is asked is a run, and the runs
that asked the same thing are one question. Questions asked for the same facts are compared, a
subject a row.

| a fact is                | when                                                                |
|--------------------------|---------------------------------------------------------------------|
| settled                  | two sites state one value, and more of them than state any other    |
| stated by one site only  | no second site was found that states it, or the site states two     |
|                          | values                                                              |
| stated differently       | no value has more sites than every other                            |
| not checked              | a page states something for it, and a budget refused its judgment   |
| not found                | no page read states it in words a quote can show                    |
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import cached_property
from typing import Any, Literal, assert_never
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import ValidationError

from effective import operating, runread
from effective.digest import content_digest
from effective.interpreters.web import Fetched
from effective.markdown import plain
from effective.runs import RunStatus
from examples.deep_research.judging import canonical
from examples.deep_research.phases import placed
from examples.deep_research.research import readable
from examples.deep_research.runner import WORKFLOW, Run, asked_of
from examples.deep_research.sites import site


@dataclass(frozen=True)
class Source:
    """A page that states a value, and its own words that state it."""

    url: str
    quote: str

    @property
    def site(self) -> str:
        """The site the research counts the page as, its owner's registrable domain."""
        return site(self.url)

    @property
    def href(self) -> str | None:
        """The page's address, when a browser may open it: a search's results are the open web's
        words, and an address of another scheme could run code here."""
        return self.url if urlsplit(self.url).scheme in ("http", "https") else None


@dataclass(frozen=True)
class Value:
    """A value pages state for a fact, as the first of them spells it, and each of those pages."""

    said: str
    sources: tuple[Source, ...]

    @property
    def sites(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(source.site for source in self.sources))


@dataclass(frozen=True)
class Fact:
    """A fact a question wants: its name, what it asks, its answer once settled, and every other
    value the pages state for it, the most widely stated first. `unchecked` says a quote for it
    was found whose judgment a budget refused."""

    name: str
    asks: str
    settled: Value | None
    others: tuple[Value, ...]
    unchecked: bool = False

    @property
    def unsettled(self) -> str:
        """Why the fact has no answer."""
        match self.others:
            case ():
                return (
                    "Found, but not checked before it stopped" if self.unchecked else "Not found"
                )
            case (Value(sites=(_,)),):
                return "Only one site says"
            case several if len({site for value in several for site in value.sites}) == 1:
                return "One site says two things"
            case _:
                return "Sites disagree"


def label(name: str) -> str:
    """A fact's name as a person reads it."""
    return name.replace("_", " ").capitalize()


def facts_named(cells: Mapping[str, str]) -> str:
    """The names of the facts `cells` ask for, in a sentence."""
    return ", ".join(shown(name, asks)[0].lower() for name, asks in cells.items())


def facts_apart(cells: Mapping[str, str], among: Iterable[Mapping[str, str]]) -> str:
    """The names of the facts `cells` ask for, with what each asks where `among`, which holds
    `cells`, has others of the same names."""
    named = facts_named(cells)
    if sum(facts_named(each) == named for each in among) < 2:
        return named
    each = [shown(name, asks) for name, asks in cells.items()]
    return series([plain(t"{called.lower()} ({asks})") for called, asks in each])


def slug(typed: str) -> str:
    """What a person calls a fact, as the name a config holds it under."""
    return re.sub(r"[^a-z0-9]+", "_", typed.lower()).strip("_")


def shown(name: str, asks: str) -> tuple[str, str]:
    """What a fact is called, and what it asks, as a person reads them. One whose name loses
    something of what they call it, as "P/E" does, asks in that name: "P/E: the latest", or "P/E"
    alone."""
    if slug(asks) == name:
        return asks, asks
    called, colon, said = asks.partition(":")
    if colon and said.strip() and slug(called) == name:
        return called.strip(), said.strip()
    return label(name), asks


def facts(
    cells: Mapping[str, str], report: Mapping[str, Any], *, judged: bool = False
) -> tuple[Fact, ...]:
    """Each fact wanted, with what `report` holds of it: the report of a run whose claims a second
    model `judged`, or that counted them by their quotes alone."""
    return tuple(_fact(name, asks, report, judged) for name, asks in cells.items())


def _fact(name: str, asks: str, report: Mapping[str, Any], judged: bool) -> Fact:
    stated: dict[str, list[Mapping[str, Any]]] = {}
    for claim in report["claims"]:
        if claim["cell"] == name and claim["counted"] is not None:
            stated.setdefault(claim["counted"], []).append(claim)
    values = {counted: _value(counted, claims) for counted, claims in stated.items()}
    answer = report["cells"].get(name)
    settled = None if answer is None else values.pop(answer["value"])
    others = sorted(values.values(), key=lambda value: (-len(value.sites), value.said))
    unchecked = judged and any(
        claim["cell"] == name and claim["located"] and claim["support"] is None
        for claim in report["claims"]
    )
    return Fact(*shown(name, asks), settled, tuple(others), unchecked)


def _value(counted: str, claims: Sequence[Mapping[str, Any]]) -> Value:
    spelled = (claim["value"] for claim in claims if canonical(claim["value"]) == counted)
    sources = {claim["url"]: Source(claim["url"], claim["quote"]) for claim in reversed(claims)}
    return Value(next(spelled, counted), tuple(sources[url] for url in sorted(sources)))


type Ended = Literal["settled", "steps", "leads", "budget", "service limit"]
"""What ends a search: two sites agree on every fact, its rounds or its leads run out, or its own
budget or a limit all questions share refuses more."""


@dataclass(frozen=True)
class Asked:
    """One time a question was asked: the run, what it was asked, and its report once it
    completed."""

    run: RunStatus
    wanted: Run
    report: Mapping[str, Any] | None

    @property
    def at(self) -> datetime | None:
        """When it was asked, which a run's id records."""
        task = self.run.task_id
        return datetime.fromtimestamp(task.time / 1000, UTC) if task.version == 7 else None

    @property
    def under_way(self) -> bool:
        return self.run.state.live

    @cached_property
    def facts(self) -> tuple[Fact, ...]:
        if self.report is None:
            return ()
        return facts(self.wanted.cells, self.report, judged=self.wanted.reconcile is not None)

    @property
    def ended(self) -> Ended | None:
        """What ended its search, once it completed."""
        if self.report is None:
            return None
        match self.report["stopped"], self.report.get("refused"):
            case "settled" | "steps" | "leads" as how, _:
                return how
            case _, "budget":
                return "budget"
            case _:
                return "service limit"

    @property
    def found(self) -> int:
        return sum(fact.settled is not None for fact in self.facts)

    @property
    def day(self) -> str:
        """The day it was asked, as a person reads it."""
        if self.at is None:
            return "an unknown day"
        return plain(t"{self.at:%B} {self.at.day}, {self.at.year}")


type Standing = Literal["answered", "being researched", "did not finish"]
"""Where a question's research stands."""


@dataclass(frozen=True)
class Question:
    """A subject, the facts wanted of it, and each time they were asked, the latest first."""

    asked: tuple[Asked, ...]

    @property
    def latest(self) -> Asked:
        return self.asked[0]

    @property
    def under_way(self) -> Asked | None:
        """The latest time still being researched: not always the latest, since a person may stop
        a later one first."""
        return next((one for one in self.asked if one.under_way), None)

    @property
    def answered(self) -> Asked | None:
        """The latest time it was answered, which a later one under way or failed leaves
        standing."""
        return next((one for one in self.asked if one.report is not None), None)

    @property
    def standing(self) -> Standing:
        """Where its research stands: being researched while any time it was asked is under way,
        and otherwise answered or not by the latest time."""
        if self.under_way is not None:
            return "being researched"
        return "answered" if self.latest.report is not None else "did not finish"

    @property
    def older(self) -> bool:
        """Whether its answer is from before the latest time it was asked, which is under way or
        did not finish."""
        return self.answered is not None and self.answered is not self.latest

    @property
    def asked_on(self) -> str | None:
        """When its answer was asked, said where the answer is `older`."""
        if self.answered is None or not self.older:
            return None
        return plain(t"as asked on {self.answered.day}")

    @cached_property
    def by_name(self) -> Mapping[str, Fact]:
        """Each fact of its answer by its cell's name, so a comparison reads each subject's value
        of a fact under that fact, in whatever order the subject was asked; none before it is
        answered."""
        if self.answered is None:
            return {}
        return dict(zip(self.answered.wanted.cells, self.answered.facts, strict=True))

    @property
    def subject(self) -> str:
        return self.latest.wanted.question

    @property
    def id(self) -> str:
        return question_id(self.subject, self.latest.wanted.cells)

    @cached_property
    def wants(self) -> str:
        return facts_id(self.latest.wanted.cells)


def question_id(subject: str, cells: Mapping[str, str]) -> str:
    """What a question's page is named by: the same for the same question, so a person who asks it
    can be sent there before its run has begun."""
    return content_digest({"question": subject, "cells": dict(cells)})


def facts_id(cells: Mapping[str, str]) -> str:
    """What the page that compares every subject asked for `cells` is named by."""
    return content_digest(dict(cells))


def said(fact: Fact) -> str:
    """What a comparison says of a fact: its settled value, or why it has none and, if any site
    states it, what they said."""
    if fact.settled is not None:
        return fact.settled.said
    if not fact.others:
        return fact.unsettled
    return plain(t"{fact.unsettled}: {series([value.said for value in fact.others])}")


def series(said: Sequence[str]) -> str:
    """Words in a row, for a page to escape as the one text they are."""
    return ", ".join(said)


@dataclass(frozen=True)
class Comparison:
    """Subjects asked the same facts, laid out as a table: a row for each subject, alphabetically,
    and a column for each fact, in the order the first was asked. The comparison page and
    `question compare --wide` both lay it out, so the two say the same."""

    questions: tuple[Question, ...]

    @property
    def cells(self) -> Mapping[str, str]:
        return self.questions[0].latest.wanted.cells

    @property
    def heads(self) -> list[str]:
        """What each fact is called."""
        return [shown(name, asks)[0] for name, asks in self.cells.items()]

    def row(self, one: Question) -> list[Fact]:
        """`one`'s answer to each fact; none before it is answered, when its `standing` says
        where its research stands."""
        return [one.by_name[name] for name in self.cells if one.answered is not None]


def comparison(alike: Iterable[Question]) -> Comparison:
    return Comparison(tuple(sorted(alike, key=lambda one: one.subject.casefold())))


@dataclass(frozen=True)
class Answers:
    """Every question the store holds, the latest asked first, and the runs that are none: another
    workflow's, or ones an earlier release asked otherwise."""

    questions: tuple[Question, ...]
    rest: tuple[RunStatus, ...]

    @cached_property
    def compared(self) -> dict[str, list[Question]]:
        """The questions that want the same facts, by what names those facts (`facts_id`)."""
        alike: dict[str, list[Question]] = {}
        for question in self.questions:
            alike.setdefault(question.wants, []).append(question)
        return alike

    @cached_property
    def asked_of(self) -> dict[str, list[Mapping[str, str]]]:
        """The facts each question about a subject asks for, by the subject."""
        asked: dict[str, list[Mapping[str, str]]] = {}
        for question in self.questions:
            asked.setdefault(question.subject, []).append(question.latest.wanted.cells)
        return asked

    def named(self, one: Question) -> str:
        """What a question goes by: its subject, with the facts it asks for where another asks
        about the same subject."""
        alike = self.asked_of[one.subject]
        if len(alike) == 1:
            return one.subject
        return plain(t"{one.subject}: {facts_apart(one.latest.wanted.cells, alike)}")

    def compares(self, compared: Comparison) -> str:
        """The facts a comparison goes by."""
        groups = [group[0].latest.wanted.cells for group in self.compared.values()]
        return facts_apart(compared.cells, groups)


def answers(store: str, queue: str) -> Answers:
    """The questions of the runs in `queue`, and what each found, read from `store`."""
    with runread.opened(store, queue=queue) as reads:
        runs = reads.runs()  # newest first
        asked = {run.task_id: wanted for run in runs if (wanted := _wanted(run)) is not None}
        results = reads.results(asked)
    grouped: dict[str, list[Asked]] = {}
    rest = []
    for run in runs:
        if (wanted := asked.get(run.task_id)) is None:
            rest.append(run)
            continue
        one = Asked(run, wanted, results.get(run.task_id))
        grouped.setdefault(question_id(wanted.question, wanted.cells), []).append(one)
    return Answers(tuple(Question(tuple(asked)) for asked in grouped.values()), tuple(rest))


def described(asked: operating.ApprovalRecord | RunStatus) -> str | None:
    """What a run researches: its subject, and the facts asked of it. Research asks for no
    approval, so an approval has no words here."""
    match asked:
        case RunStatus():
            if (wanted := _wanted(asked)) is None:
                return None
            asks = facts_named(wanted.cells)
            return plain(t"{wanted.question}: {asks}")
        case operating.ApprovalRecord():
            return None
        case unreachable:
            assert_never(unreachable)


def _wanted(run: RunStatus) -> Run | None:
    if run.task_name != WORKFLOW:
        return None
    try:
        return asked_of(run.params or {})
    except ValidationError:
        return None


@dataclass(frozen=True)
class Round:
    """One round of a search: what it searched the web for, how many of its searches found
    nothing, the addresses of the pages it read, and how many it could not read. A round's ops run
    side by side, so each is in the order of its text."""

    searched: tuple[str, ...]
    empty: int
    read: tuple[str, ...]
    unread: int


def rounds(store: str, queue: str, task: UUID) -> list[Round]:
    """The rounds the run `task` has recorded, in order."""
    with runread.opened(store, queue=queue) as reads:
        recorded = [(placed(one.key.display()), one.state) for one in reads.tape(task)]
    ops: dict[int, list[tuple[str, Any]]] = {}
    for at, state in recorded:
        if at is not None and at[0] is not None:
            ops.setdefault(at[0], []).append((at[1], state))
    return [_round(ops[step]) for step in sorted(ops)]


def _round(ops: Iterable[tuple[str, Any]]) -> Round:
    queries, pages, unread = set[str](), set[str](), set[str]()
    empty = 0
    for op, state in ops:
        match op, state:
            case "search", {"hits": [{"query": str(query)}, *_]}:
                queries.add(query)
            case "search", _:
                empty += 1
            case "fetch", dict():
                fetched = Fetched.model_validate(state)
                (pages if readable(fetched) else unread).add(fetched.url)
            case _:
                continue
    return Round(tuple(sorted(queries)), empty, tuple(sorted(pages)), len(unread - pages))


__all__ = [
    "Answers",
    "Asked",
    "Fact",
    "Question",
    "Round",
    "Source",
    "Value",
    "answers",
    "facts",
    "facts_apart",
    "facts_id",
    "facts_named",
    "label",
    "question_id",
    "rounds",
    "shown",
    "slug",
]
