"""Deep research as a frontier search over leads, stopped by coverage rather than by a model.

A question comes with cells, the facts a satisfactory answer states. A lead is a search aimed at
one cell. Each step acts on the two leads worth most: it searches, fetches the top pages, and has a
model read each page for claims and further leads. By default a claim is cited for its cell only
when its quote states the value in whole tokens and appears on the page, an elided quote as its
parts in order; with `reconcile`, only when its quote is on the page and a second model judges
that it states the value, and that model then groups the spellings of a cell whose values still
disagree when the search ends. A claim cites the page that answered, after redirects, and every
claim read is reported. Jev judges how likely each new lead is to settle its cell, and the merge
folds the claims into the evidence.

| rule                 | holds when                                                            |
|----------------------|-----------------------------------------------------------------------|
| a cell is settled    | two sites or more quote one value, and more than any rival            |
| a cell is contested  | it holds two values, unsettled; a refuting lead joins the queue       |
| a cell is alone      | one value, quoted by too few sites; a lead aimed away from them joins |
| the research is done | every cell settled, the steps or leads run out, a budget refuses      |

The model sees only `brief`: the question, the cells, the lead's cell and one page. The run's
history stays on the tape, and the report is a projection of the evidence.
"""

import hashlib
import re
import unicodedata
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime
from functools import partial
from math import inf
from string.templatelib import Template
from types import MappingProxyType
from typing import Any, Literal, assert_never

from pydantic import BaseModel, ConfigDict

from effective import story
from effective.api import Effect, ask_llm, call_tool, gather, judge
from effective.channels import Field, render
from effective.domain import NoulAnswer
from effective.govern import BudgetRefused
from effective.interpreters.web import (
    FETCH_TOOL,
    SEARCH_TOOL,
    Fetched,
    Page,
    Searched,
    Unreached,
    Unreadable,
)
from effective.judgment import Noul
from effective.keys import Key, Name, Subject, compose_key
from effective.markdown import plain
from effective.query import HOST, search_query
from effective.search import Round, Step, everything, frontier
from examples.deep_research.grouping import grouped
from examples.deep_research.judging import Support, canonical, judge_claim, stated
from examples.deep_research.sites import site
from examples.deep_research.sources import (
    WEB,
    DataSource,
    Records,
    TooOften,
    consulted,
    dollars,
    waited,
)
from examples.deep_research.words import fact, listed

PAGES = 3
"""Pages read per lead, from the top of its search."""
PICKED = 2
"""Leads acted on per step."""
DIGEST = 16
"""Hex digits of a query's digest in its lead's key."""
SITES = 2
"""Sites that must quote a value before its cell is settled."""
UNSCORED = 0.5
REFUTING = 1.0
"""The worth of a refuting lead: a contested cell is looked at before anything else."""
SECOND_SOURCE = 0.9
"""The worth of a second-source lead: a cell one site quotes needs another site next."""


class Claim(BaseModel):
    """What a page states for a cell. The reader says what the page says it of before the value, so
    it decides whose the value is and then reads it. Its fields' docstrings are in the schema the
    reader answers by."""

    model_config = ConfigDict(use_attribute_docstrings=True)
    cell: str
    about: str
    """What the page says this of: the product, project, or company, named from the page's address
    or text."""
    researched: bool
    """Whether `about` belongs to what is researched, by the rule the reader is given."""
    value: str
    quote: str
    """The page's own words that state the value."""


class Next(BaseModel):
    cell: str
    query: str


class Read(BaseModel):
    """What a model read on one page."""

    claims: list[Claim]
    leads: list[Next]


class Worth(BaseModel):
    settles: NoulAnswer


@dataclass(frozen=True)
class Lead:
    """A web search, rendered by `search_query`, and the cell it is for. One query aimed at two
    cells is two leads, read for two different cells; the search behind them is paid for once. A
    lead that names another `source` puts its query to that one."""

    cell: str
    query: str
    source: str = WEB
    after: datetime | None = field(default=None, compare=False)
    """When its source can be asked again, once the source has said it was asked too often."""

    @property
    def key(self) -> Key:
        """`lead:{cell},{digest}`, the digest of the query, so two leads share a key only when they
        are one lead."""
        named = b"" if self.source == WEB else self.source.encode() + b"\n"
        asked = hashlib.sha256(named + self.query.encode())
        digest = "sha256-" + asked.hexdigest()[:DIGEST]
        return compose_key(t"lead:{Name(self.cell)},{Subject(digest)}")


@dataclass(frozen=True)
class Cited:
    cell: str
    value: str
    url: str

    @property
    def site(self) -> str:
        return site(self.url)


@dataclass(frozen=True)
class Proposed:
    """A claim as the reader proposed it, kept whether or not its quote passed `_quoted`, so a
    later judgment of the quote reads what the reader read. `located` says whether the quote is on
    the page, whatever it states: a judgment of its words is worth nothing for a quote the reader
    made up."""

    cell: str
    value: str
    quote: str
    url: str
    located: bool
    about: str = field(kw_only=True)
    """What the reader said the quote is about, which its judgment is shown: one quote said of two
    parts of the subject is two claims."""
    counted: str | None = None
    """The value the claim counts for in its cell, as the report spells it, or `None` when it is
    not cited."""
    support: Support | None = None
    """The reconciling model's judgment of the quote, when the run reconciles and the quote is on
    its page."""


@dataclass(frozen=True)
class Finding:
    claims: tuple[Cited, ...]
    leads: tuple[Lead, ...]
    proposed: tuple[Proposed, ...] = ()
    refused: bool = False
    """Whether a budget refused judging a claim this finding proposed."""
    again: datetime | None = None
    """When the lead's source can be asked, if it was asked too often to answer."""


@dataclass(frozen=True)
class Evidence:
    question: str
    cells: Mapping[str, str]
    """Each cell's name, and what it asks."""
    cited: tuple[Cited, ...] = ()
    worth: Mapping[Lead, float] = field(default_factory=dict)
    """Each lead's worth: Jev's judgment, `REFUTING` or `SECOND_SOURCE`."""
    tried: frozenset[Lead] = frozenset()
    """Every lead acted on or queued, so none is asked twice."""
    proposed: tuple[Proposed, ...] = ()
    """Every claim a reader proposed, once each: in step order, and within a step by lead and
    page, whatever order the reads finished in."""
    steps: int = 0
    """The steps merged into this evidence."""
    queued: int = 0
    """The leads queued for the next step."""
    refused: bool = False
    """Whether a budget refused scoring the leads the last step found, or judging a claim it
    read."""
    sources: Mapping[str, DataSource] = field(default_factory=dict)
    """The sources beside the web, by name."""
    left: float = 0.0
    """What is left of the dollars set aside for sources that charge."""
    passed: tuple[Lead, ...] = ()
    """The leads the last step dropped, their chance not worth their price."""


type Stop = Literal["settled", "steps", "leads", "budget"]
"""Why a run stopped: every cell settled, the steps ran out, no lead was left to act on, or a
budget refused a step."""


NO_SOURCES: Mapping[str, DataSource] = MappingProxyType({})
"""The sources of a run that asks only the web."""


type Pick = Callable[[Sequence[Lead], Evidence], Sequence[int]]


def research(
    question: str,
    cells: Mapping[str, str],
    *,
    steps: int = 6,
    pick: Pick | None = None,
    second_source: bool = True,
    until_settled: bool = True,
    reconcile: bool = False,
    sources: Sequence[DataSource] = (),
    aside: float = 0.0,
) -> Effect[dict[str, Any]]:
    """Research `question` until every cell is settled, `steps` or the leads run out, or a budget
    refuses a call. Refused while acting (a search, a fetch or a read), the report holds the
    evidence of the steps before, and that step is dropped whole, the claims its other leads read
    included; refused only while scoring or judging, that step's reads too, a claim whose judgment
    was refused left unjudged; its `stopped` says which end it met. The
    report's `cells` gives each cell's value and the pages that state it, or `None` for a cell
    left unsettled; its `claims` lists every claim a reader proposed, kept by `_quoted` or not.

    | setting               | what it changes                                        |
    |-----------------------|--------------------------------------------------------|
    | `pick`                | which leads a step acts on: `worth_most` by default    |
    | `second_source=False` | a cell one site quotes gets no search away from it     |
    | `until_settled=False` | every lead is explored until `steps` run out           |
    | `reconcile=True`      | a claim is cited when the `RECONCILER` model judges    |
    |                       | that its quote states its value, for the main subject, |
    |                       | under the value in the judgment's canonical form; and  |
    |                       | a cell still contested at the end has its values       |
    |                       | grouped (`one_spelling`), unless a budget stopped it   |
    | `sources`             | what may be asked beside the web, each about any cell  |
    | `aside`               | the dollars those that charge may be paid, together    |"""
    for cell in cells:
        compose_key(t"cell:{Name(cell)}")
    seeds = [seed(question, cells, cell) for cell in cells]
    named = {source.name: source for source in sources}
    start = Evidence(
        question, cells, tried=frozenset(seeds), queued=len(seeds), sources=named, left=aside
    )
    evidence = yield from frontier(
        seeds,
        partial(act, question, cells, reconcile=reconcile, sources=named),
        partial(into_evidence, second_source=second_source, until_settled=until_settled),
        initial=start,
        steps=steps,
        pick=choosing(pick or worth_most),
        key=lambda lead: lead.key,
        children=lambda finding: finding.leads,
        score=partial(worth, sources=named),
    )
    stop = stopped(evidence, steps, until_settled=until_settled)
    if reconcile and stop != "budget":
        evidence = yield from one_spelling(evidence)
        stop = stopped(evidence, steps, until_settled=until_settled)
    return answered(evidence, stop)


def seed(question: str, cells: Mapping[str, str], cell: str) -> Lead:
    """The web search a cell starts from."""
    return Lead(cell, search_query(t"{question} {cells[cell]}"))


def _ended(result: dict[str, Any], evidence: Evidence, stop: Stop) -> story.Outcome:
    cells = result["cells"]
    found_first = sorted(cells.items(), key=lambda cell: cell[1] is None)
    said = "; ".join(
        plain(t"{fact(name)}: {found['value'] if found else 'not settled'}")
        for name, found in found_first
    )
    return story.Outcome(t"{ENDS[stop]}. {said}", standing="checked")


ENDS: Mapping[Stop, str] = {
    "settled": "Every fact is settled",
    "steps": "It had looked as often as it was allowed",
    "leads": "It had nowhere left to look",
    "budget": "A limit on what it may spend stopped it",
}


@story.step(
    "Stop, and give the answer",
    reason="What the sites agree on ends the search, not a model that says it is done",
    outcome=_ended,
)
def answered(evidence: Evidence, stop: Stop) -> dict[str, Any]:
    return {
        "cells": report(evidence),
        "claims": [_shown(p) for p in evidence.proposed],
        "stopped": stop,
    }


def one_spelling(evidence: Evidence) -> Effect[Evidence]:
    """`evidence` with the values of each contested cell grouped by the reconciling model, so two
    spellings of one value count together when the cell is settled. A budget that refuses a
    grouping leaves that cell's values apart, asks for no later one, and is why the run stopped."""
    question = evidence.question
    for cell, values in contested(evidence).items():
        names, refused = yield from grouped(question, cell, evidence.cells[cell], values)
        if refused:
            return replace(evidence, refused=True)
        evidence = replace(
            evidence,
            cited=tuple(
                replace(c, value=names[canonical(c.value)]) if c.cell == cell else c
                for c in evidence.cited
            ),
            proposed=tuple(
                replace(p, counted=names[p.counted]) if p.cell == cell and p.counted else p
                for p in evidence.proposed
            ),
        )
    return evidence


def stopped(evidence: Evidence, steps: int, *, until_settled: bool = True) -> Stop:
    """Why the search that left `evidence` stopped, by the first of these that holds.

    | what the evidence shows                                     | why it stopped |
    |-------------------------------------------------------------|----------------|
    | a limit refused a score, a judgment, or a grouping          | `budget`       |
    | every cell is settled, and the search was to stop there     | `settled`      |
    | no lead is left                                             | `leads`        |
    | it took every step it was allowed                           | `steps`        |
    | leads and steps are left: a limit refused a step while its  | `budget`       |
    | leads were acted on, which gives back the evidence before   |                |"""
    if evidence.refused:
        return "budget"
    if until_settled and settled_cells(evidence) == set(evidence.cells):
        return "settled"
    if evidence.queued == 0:
        return "leads"
    if evidence.steps == steps:
        return "steps"
    return "budget"


def _shown(proposed: Proposed) -> dict[str, Any]:
    support = None if proposed.support is None else proposed.support.model_dump(mode="json")
    return {**asdict(proposed), "support": support}


def _stated(claims: Sequence[Cited]) -> str:
    """What pages say of each fact: the values, and the sites that state each."""
    said = dict[str, dict[str, dict[str, None]]]()
    for claim in claims:
        said.setdefault(claim.cell, {}).setdefault(claim.value, {})[claim.site] = None
    return "; ".join(plain(t"{fact(cell)}: {_valued(values)}") for cell, values in said.items())


def _valued(values: Mapping[str, Iterable[str]]) -> str:
    """Each value with the sites that state it: `2029 (blog.example) or 2031 (news.example)`."""
    return " or ".join(plain(t"{value} ({_named_or_counted(by)})") for value, by in values.items())


def _named_or_counted(sites: Iterable[str]) -> str:
    """Sites in a sentence: by name while they are few, and then how many."""
    named = list(sites)
    return listed(named) if len(named) <= SITES else plain(t"{len(named)} sites")


def _looked(
    finding: Finding,
    question: str,
    cells: Any,
    lead: Lead,
    *,
    sources: Mapping[str, DataSource],
    **_: Any,
) -> story.Outcome:
    if finding.again is not None:
        source = sources[lead.source]
        return story.Outcome(t"{source.called} was asked too often, so “{lead.query}” waits")
    if lead.source == WEB:
        asked, nothing, found = plain(t"“{lead.query}”"), "found no page that answers", "found"
    else:
        asked = plain(t"{sources[lead.source].called}, asked for “{lead.query}”")
        nothing, found = "states no answer", "states"
    if not finding.claims:
        return story.Outcome(t"{asked} {nothing}")
    return story.Outcome(t"{asked} {found} {_stated(finding.claims)}", standing="claimed")


def _asking(source: DataSource, lead: Lead) -> str:
    return plain(t"asking {source.called} for “{lead.query}”")


def _to_open(urls: Sequence[str], searched: Searched) -> story.Outcome:
    if not urls:
        return story.Outcome(t"It found nothing")
    found = len({hit.url for hit in searched.hits})
    of = plain(t"the first {len(urls)} of {found}") if len(urls) < found else "all"
    return story.Outcome(t"{listed(dict.fromkeys(map(site, urls)))}, {of} that it found")


@story.step(
    "Choose which pages to open",
    reason="A search puts its likeliest pages first, and a model is paid to read each one opened",
    outcome=_to_open,
)
def first_found(searched: Searched) -> list[str]:
    return list(dict.fromkeys(hit.url for hit in searched.hits))[:PAGES]


def _opened(fetched: Fetched, url: str) -> story.Outcome:
    if readable(fetched):
        return story.Outcome(t"{url}")
    return story.Outcome(t"{url} could not be read", standing="refused")


@story.step(
    "Open a page",
    reason="A fact is quoted from its page, not from a search's summary of it",
    outcome=_opened,
)
def fetched_page(url: str) -> Effect[Fetched]:
    return call_tool(FETCH_TOOL, {"url": url, "main": True}, Fetched)


@story.step(
    "Search, and read what it finds",
    reason="Only a page's own words can state a fact",
    outcome=_looked,
)
def act(
    question: str,
    cells: Mapping[str, str],
    lead: Lead,
    *,
    reconcile: bool = False,
    sources: Mapping[str, DataSource] = NO_SOURCES,
) -> Effect[Finding]:
    if lead.source == WEB:
        fetching = yield from found_on_the_web(lead.query)
    else:
        source = sources[lead.source]
        if lead.after is not None:
            yield from waited(source, lead.after)
        reply = yield from consulted(source, lead.query)
        match reply.outcome:
            case TooOften(again=again):
                return Finding((), (), again=again)
            case Records(pages=held):
                fetching = held
            case unreachable:
                assert_never(unreachable)
    pages = [page for page in fetching if readable(page)]
    reads = yield from gather(
        [partial(read, question, cells, lead, page, reconcile=reconcile) for page in pages]
    )
    claims = tuple(claim for found in reads for claim in found.claims)
    # A cell's first search is where asking each other source about it is proposed, once.
    elsewhere = sources if lead == seed(question, cells, lead.cell) else ()
    suggested = (new for found in reads for new in found.leads)
    leads = tuple(
        dict.fromkeys((*suggested, *(Lead(lead.cell, lead.query, name) for name in elsewhere)))
    )
    proposed = tuple(dict.fromkeys(p for found in reads for p in found.proposed))
    return Finding(claims, leads, proposed, refused=any(found.refused for found in reads))


def found_on_the_web(query: str) -> Effect[list[Fetched]]:
    searched = yield from call_tool(SEARCH_TOOL, {"queries": [query]}, Searched)
    urls = first_found(searched)
    return (yield from gather([partial(fetched_page, url) for url in urls]))


def readable(fetched: Fetched) -> bool:
    match fetched.outcome:
        case Page(text=text):
            return bool(text)
        case Unreadable() | Unreached():
            return False
        case unreachable:
            assert_never(unreachable)


def _read(
    finding: Finding, question: str, cells: Any, lead: Any, fetched: Fetched, **_: Any
) -> story.Outcome:
    queries = listed(dict.fromkeys(plain(t"“{found.query}”") for found in finding.leads))
    leads_to = plain(t". It suggests a search for {queries}") if queries else ""
    if finding.claims:
        return story.Outcome(t"{_stated(finding.claims)}{leads_to}", standing="claimed")
    if finding.proposed:
        said = plain(t"What it said of {fetched.url} did not hold")
        return story.Outcome(t"{said}{leads_to}", standing="refused")
    return story.Outcome(t"Nothing on {fetched.url} answers{leads_to}")


@story.step(
    "Have a model read the page",
    reason="It says what the page states, and quotes the words that state it",
    outcome=_read,
)
def read(
    question: str,
    cells: Mapping[str, str],
    lead: Lead,
    fetched: Fetched,
    *,
    reconcile: bool = False,
) -> Effect[Finding]:
    match fetched.outcome:
        case Page() as page:
            pass
        case Unreadable() | Unreached():
            return Finding((), ())
        case unreachable:
            assert_never(unreachable)
    prompt = render(brief(question, cells, lead, page, judged=reconcile), output=Read)
    found = yield from ask_llm("read", prompt.messages, Read)
    text = _words(page.text)
    # A claim cites the page that answered, after redirects, so two addresses of one page are one
    # site. The reader is shown that address too, since it may be all that says whose page it is.
    leads = tuple(
        Lead(n.cell, n.query) for n in found.leads if n.cell in cells and n.query.strip()
    )
    proposed = tuple(
        Proposed(
            c.cell,
            c.value,
            c.quote,
            page.final,
            _located(_parts(c.quote), text),
            about=c.about,
            counted=canonical(c.value) if not reconcile and _quoted(c, text) else None,
        )
        for c in found.claims
        if c.cell in cells and c.researched
    )
    refused = False
    if reconcile:
        proposed, refused = yield from _judged(question, cells, proposed)
    claims = tuple(Cited(p.cell, p.counted, p.url) for p in proposed if p.counted is not None)
    return Finding(claims, leads, proposed, refused)


def _judged(
    question: str, cells: Mapping[str, str], proposed: Sequence[Proposed]
) -> Effect[tuple[tuple[Proposed, ...], bool]]:
    """Each proposed claim with the reconciling model's judgment, when its quote is on its page:
    a judgment of words the page does not hold is worth nothing. It counts for the value the model
    judges its quote to state. A claim proposed twice is judged once, so both copies carry one
    judgment. A claim whose judgment a budget refused stays unjudged, and the second value says
    whether one was."""
    located = list(dict.fromkeys(p for p in proposed if p.located))
    judged = yield from gather([partial(_judgment, question, cells, asdict(p)) for p in located])
    support = dict(zip(located, judged, strict=True))
    after = []
    for claim in proposed:
        found = support.get(claim)
        counted = canonical(found.value) if found is not None and stated(found) else None
        after.append(replace(claim, support=found, counted=counted))
    return tuple(after), any(s is None for s in judged)


def _supported(
    support: Support | None, question: str, cells: Any, claim: Mapping[str, Any]
) -> story.Outcome:
    said = plain(t"{fact(claim['cell'])}: {claim['value']}")
    match support:
        case None:
            return story.Outcome(t"{said}. Not judged, as a limit was reached", standing="refused")
        case Support(reason=why) if stated(support):
            return story.Outcome(t"{said}. The words say so: {why}", standing="checked")
        case Support(reason=why):
            return story.Outcome(t"{said}. The words do not say so: {why}", standing="refused")
        case unreachable:
            assert_never(unreachable)


@story.step(
    "Have a second model judge the quote",
    reason="Words can hold a value and not answer the question",
    outcome=_supported,
)
def _judgment(
    question: str, cells: Mapping[str, str], claim: Mapping[str, Any]
) -> Effect[Support | None]:
    """`claim`'s judgment, or `None` when a budget refuses it."""
    try:
        return (yield from judge_claim(question, cells, claim))
    except BudgetRefused:
        return None


OWN = t"""that project's company, or the part of it that the cell asks about, such as its SDK?
  Another part does not belong: an SDK's license is not the project's."""
ANY_PART = t"that project's own SDK, repository, or company?"
COMPLETE = t"""The words quoted must answer all that the cell asks. A cell that asks for a default,
  a first, or a main one is not answered by a page that only names one, and is left out."""
NEAREST = t"""Report a value the page gives, and quote the words that come nearest to answering all
  that the cell asks, such as those that say it is the default or the main one."""
"""What a reader is told belongs to the project, and what it is asked of a value. `OWN` and
`COMPLETE` are for claims counted as they are. `ANY_PART` and `NEAREST` are for claims a model then
judges, since it can refuse only what it is shown."""


def brief(
    question: str, cells: Mapping[str, str], lead: Lead, page: Page, *, judged: bool = False
) -> Template:
    """What the model sees of the research: the question, the cells, the cell this lead is for,
    and one page, fenced as data because it comes from the open web. Never the evidence so far."""
    asked = [t"- {name}: {asks}\n" for name, asks in cells.items()]
    focus, url, text = lead.cell, page.final, page.text
    claims, leads = Field(list[Claim]), Field(list[Next])
    belonging, quoting = (ANY_PART, NEAREST) if judged else (OWN, COMPLETE)
    return t"""What is researched, a question or the name of one subject: {question}
The cells an answer must state:
{asked}This page was found while looking for the cell `{focus}`.

The page's address and text:
{url:data}
{text:data}

Report the cells this page answers, each with its value and the page's own words that state it.
- Say first what the page says it of: the product, project, or company, by name. A license file,
  say, is its repository's, which only the address may name. Then say whether it belongs to
  {question}: is it that, or {belonging}
  A search finds pages of other projects too, and theirs do not belong, however alike their work,
  nor does a copy.
- {quoting}
- Give the value alone, in the page's words and as short as they allow, with no comment added.
- Quote one passage exactly as it appears, with ... where you skip anything between.
A page that answers no cell has no claims: {claims}
Suggest web searches that could state a cell this page leaves open, or contradict one it states:
{leads}"""


def _likely(settles: float, lead: Lead, sources: Mapping[str, DataSource]) -> story.Outcome:
    asked = plain(t"“{lead.query}”")
    if lead.source != WEB:
        asked = _asking(sources[lead.source], lead)
    return story.Outcome(
        t"{settles:.0%} likely to settle {fact(lead.cell)}: {asked}", standing="claimed"
    )


@story.step(
    "Judge what a search would be worth",
    reason="A page suggests more searches than there is money for",
    outcome=_likely,
)
def worth(lead: Lead, sources: Mapping[str, DataSource] = NO_SOURCES) -> Effect[float]:
    query, cell = lead.query, lead.cell
    if lead.source != WEB:
        source = sources[lead.source]
        called, holds = source.called, source.holds
        settles = Noul(true="its answer states the value", false="it does not")
        judged = yield from judge(
            "worth",
            t"""Research needs the value of {cell}, and proposes asking {called} for {query}.
It holds {holds}. Will its answer state the value of the cell? {settles}""",
            Worth,
        )
        return judged.settles.p
    settles = Noul(true="its top results state the value", false="they do not")
    judged = yield from judge(
        "worth",
        t"""Research needs the value of {cell}, and proposes a web search for {query}.
Will that search's top results state the value of the cell? {settles}""",
        Worth,
    )
    return judged.settles.p


def in_order(queue: Sequence[Lead], evidence: Evidence) -> Sequence[int]:
    return range(min(PICKED, len(queue)))


PICKS: dict[str, Pick] = {}
"""Each way a step picks its leads, by the name a run's settings give it."""


def gain(lead: Lead, evidence: Evidence) -> float:
    """What a lead is worth, less the share of the money left for sources that asking it costs."""
    worth = evidence.worth.get(lead, UNSCORED)
    price = _price(lead, evidence)
    if not price:
        return worth
    return worth - (price / evidence.left if evidence.left > 0 else inf)


def _price(lead: Lead, evidence: Evidence) -> float:
    return 0.0 if lead.source == WEB else evidence.sources[lead.source].price


def worth_most(queue: Sequence[Lead], evidence: Evidence) -> Sequence[int]:
    ranked = sorted(range(len(queue)), key=lambda i: -gain(queue[i], evidence))
    return ranked[:PICKED]


def askable(queue: Sequence[Lead], evidence: Evidence) -> list[int]:
    """The positions a round may pick from. It goes through the leads that are ready, the best
    first, by these rows. It goes through the resting ones, whose source said "too often", only
    when it may pick none of those.

    | the lead                                                  | the round may pick it |
    |-----------------------------------------------------------|-----------------------|
    | searches the web                                          | yes                   |
    | asks a source that takes one at a time and has one, or    | no                    |
    | costs more than is left                                   |                       |
    | asks any other source                                     | yes: its price is     |
    |                                                           | taken from what is    |
    |                                                           | left, and its source  |
    |                                                           | has one               |"""

    def affordable(positions: Iterable[int]) -> list[int]:
        found = list[int]()
        left, taken = evidence.left, set[str]()
        for i in sorted(positions, key=lambda i: -gain(queue[i], evidence)):
            if queue[i].source != WEB:
                source = evidence.sources[queue[i].source]
                if source.name in taken or source.price > left:
                    continue
                if source.one_at_a_time:
                    taken.add(source.name)
                left -= source.price
            found.append(i)
        return sorted(found)

    ready = [i for i, lead in enumerate(queue) if lead.after is None]
    resting = [i for i, lead in enumerate(queue) if lead.after is not None]
    return affordable(ready) or affordable(resting)


PICKS |= {"worth": worth_most, "in order": in_order, "everything": everything}


def _standing(evidence: Evidence, cell: str) -> str:
    """Where a fact stands, in words."""
    quoted = _sites(evidence, cell)
    if (value := _settled(quoted)) is not None:
        return plain(t"settled at {value}, by {_named_or_counted(sorted(quoted[value]))}")
    match sorted((value, sorted(sites)) for value, sites in quoted.items()):
        case []:
            return "no page has stated it"
        case [(value, sites)]:
            return plain(t"only {listed(sites)} says {value}")
        case values:
            return plain(t"sites disagree, {_valued(dict(values))}")


def _standings(evidence: Evidence, cells: Iterable[str]) -> str:
    return "; ".join(plain(t"{fact(cell)}: {_standing(evidence, cell)}") for cell in cells)


def _chosen(picked: Sequence[int], queue: Sequence[Lead], evidence: Evidence) -> story.Outcome:
    made: dict[str, list[Lead]] = defaultdict(list)
    for lead in (queue[i] for i in picked):
        made[lead.cell].append(lead)
    waits = len(queue) - len(picked)
    later = plain(t". {waits} more left for later") if waits else ""
    if not evidence.steps:
        return story.Outcome(t"{listed(map(fact, made))}, as nothing is read yet{later}")
    each = "; ".join(
        plain(t"{fact(cell)}, as {_standing(evidence, cell)}: {_to_ask(leads, evidence)}")
        for cell, leads in made.items()
    )
    return story.Outcome(t"{each}{later}")


def _to_ask(leads: Sequence[Lead], evidence: Evidence) -> str:
    """The searches of the web a round makes for a fact, and what it asks other sources."""
    searches = [_priced(lead, evidence) for lead in leads if lead.source == WEB]
    asks = [
        plain(t"ask {evidence.sources[lead.source].called} for {_priced(lead, evidence)}")
        for lead in leads
        if lead.source != WEB
    ]
    return listed([*([plain(t"search for {listed(searches)}")] if searches else []), *asks])


def _priced(lead: Lead, evidence: Evidence) -> str:
    """A search, and what it was judged to be worth when a model judged it: one the evidence calls
    for is worth what the rules say (`REFUTING`, `SECOND_SOURCE`)."""
    judged = evidence.worth.get(lead)
    if (price := _price(lead, evidence)) and judged is not None:
        of = plain(t"{dollars(price)} of the {dollars(evidence.left)} left for records")
        return plain(t"“{lead.query}” ({of}, judged {judged:.0%} likely to settle it)")
    if lead.after is not None:
        return plain(t"“{lead.query}” once it can be asked again, as nothing else is left")
    if judged is None or judged in (REFUTING, SECOND_SOURCE):
        return plain(t"“{lead.query}”")
    return plain(t"“{lead.query}” (judged {judged:.0%} likely to settle it)")


def choosing(pick: Pick) -> Pick:
    """`pick`, over the leads a round may ask, told as the step that begins the round."""

    def picked(queue: Sequence[Lead], evidence: Evidence) -> Sequence[int]:
        open_to = askable(queue, evidence)
        return [open_to[i] for i in pick([queue[i] for i in open_to], evidence)]

    return story.step(
        "Choose where to look",
        reason="Each search costs money, and may settle nothing",
        outcome=_chosen,
    )(picked)


def _weighed(after: Step[Lead, Evidence], step: Any, **_: Any) -> story.Outcome:
    evidence = after.value
    stands = _standings(evidence, evidence.cells)
    passed = "".join(plain(t". {_not_worth(lead, evidence)}") for lead in evidence.passed)
    return story.Outcome(t"{stands}{passed}", standing="checked")


def _not_worth(lead: Lead, evidence: Evidence) -> str:
    source, worth = evidence.sources[lead.source], evidence.worth.get(lead, UNSCORED)
    return plain(
        t"Not worth {dollars(source.price)} of the {dollars(evidence.left)} left: "
        t"{_asking(source, lead)}, judged {worth:.0%} likely to settle {fact(lead.cell)}"
    )


@story.step(
    "Weigh what the pages say",
    reason="A fact is settled when two sites or more give one value, and fewer give any other",
    outcome=_weighed,
)
def into_evidence(
    step: Round[Lead, Finding, Evidence], *, second_source: bool = True, until_settled: bool = True
) -> Step[Lead, Evidence]:
    before = step.value
    cited = before.cited + tuple(c for _, finding in step.expanded for c in finding.claims)
    new = (p for _, finding in step.expanded for p in finding.proposed)
    proposed = tuple(dict.fromkeys((*before.proposed, *new)))
    worth = {**before.worth, **dict(step.scored)}
    answered = [lead for lead, finding in step.expanded if finding.again is None]
    left = before.left - sum(_price(lead, before) for lead in answered)
    evidence = replace(before, cited=cited, worth=worth, proposed=proposed, left=left)
    question, asks = before.question, before.cells
    refuting = [
        Lead(cell, search_query(t"{question} {asks[cell]} {values:either}"))
        for cell, values in contested(evidence).items()
    ]
    second_sources = [
        Lead(cell, search_query(t"{question} {asks[cell]} {value:phrase} {_named(sites):exclude}"))
        for cell, (value, sites) in alone(evidence).items()
        if second_source
    ]
    worth |= dict.fromkeys(refuting, REFUTING)
    worth |= dict.fromkeys(second_sources, SECOND_SOURCE)
    # A source rests for every lead that asks it, those found this round among them.
    resting = {
        **{lead.source: lead.after for lead in step.rest if lead.after is not None},
        **{x.source: finding.again for x, finding in step.expanded if x.source != WEB},
    }

    def rested(leads: Iterable[Lead]) -> list[Lead]:
        return [replace(lead, after=resting.get(lead.source)) for lead in leads]

    put_back = [lead for lead, finding in step.expanded if finding.again is not None]
    kept = rested((*step.rest, *put_back))
    found_now = rested(lead for lead, _ in step.scored)
    candidates = [*kept, *found_now, *refuting, *second_sources]
    settled = settled_cells(evidence) if until_settled else set()
    queue: list[Lead] = []
    passed: list[Lead] = []
    tried = set(before.tried)
    judged = replace(evidence, worth=worth)
    for lead in candidates:
        if lead.cell in settled or (lead in tried and lead not in kept):
            continue
        if _price(lead, evidence) and gain(lead, judged) <= 0:
            passed.append(lead)
        elif lead not in queue:
            queue.append(lead)
        tried.add(lead)
    found = any(finding.leads for _, finding in step.expanded)
    unjudged = any(finding.refused for _, finding in step.expanded)
    evidence = replace(
        evidence,
        worth=worth,
        tried=frozenset(tried),
        steps=before.steps + 1,
        queued=len(queue),
        passed=tuple(passed),
        refused=unjudged or (found and not step.scored),
    )
    return Step(queue, evidence, done=unjudged or (until_settled and settled == set(before.cells)))


def _named(sites: set[str]) -> list[str]:
    """The sites a search can exclude by name, which an IPv6 address is not."""
    return sorted(s for s in sites if HOST.match(s))


def _sites(evidence: Evidence, cell: str) -> dict[str, set[str]]:
    """Each value quoted for `cell`, and the sites quoting it."""
    quoted: dict[str, set[str]] = defaultdict(set)
    for claim in evidence.cited:
        if claim.cell == cell:
            quoted[canonical(claim.value)].add(claim.site)
    return quoted


def settled_cells(evidence: Evidence) -> set[str]:
    return {cell for cell in evidence.cells if _settled(_sites(evidence, cell)) is not None}


def _settled(quoted: Mapping[str, set[str]]) -> str | None:
    ranked = sorted(quoted.items(), key=lambda vh: -len(vh[1]))
    if not ranked or len(ranked[0][1]) < SITES:
        return None
    if len(ranked) > 1 and len(ranked[1][1]) >= len(ranked[0][1]):
        return None
    return ranked[0][0]


def contested(evidence: Evidence) -> dict[str, list[str]]:
    """Each unsettled cell quoted with two values or more, and its values."""
    return {
        cell: sorted(quoted)
        for cell in evidence.cells
        if len(quoted := _sites(evidence, cell)) > 1 and _settled(quoted) is None
    }


def alone(evidence: Evidence) -> dict[str, tuple[str, set[str]]]:
    """Each cell quoted with one value by fewer than `SITES` sites, its value and those sites."""
    return {
        cell: (value, sites)
        for cell in evidence.cells
        if len(quoted := _sites(evidence, cell)) == 1
        for value, sites in quoted.items()
        if len(sites) < SITES
    }


def report(evidence: Evidence) -> dict[str, Any]:
    answer: dict[str, Any] = {}
    for cell in evidence.cells:
        value = _settled(_sites(evidence, cell))
        sources = sorted(
            {c.url for c in evidence.cited if c.cell == cell and canonical(c.value) == value}
        )
        answer[cell] = None if value is None else {"value": value, "sources": sources}
    return answer


ELISION = re.compile(r"\.\.\.|\u2026")


def _quoted(claim: Claim, page: str) -> bool:
    """The quote states the claim's value as whole tokens, and it is on `page`."""
    parts = _parts(claim.quote)
    return _states(" ".join(parts), canonical(claim.value)) and _located(parts, page)


def _parts(quote: str) -> list[str]:
    """The quote's parts, split at an elision, each as `_words` writes it."""
    return [_words(part) for part in ELISION.split(quote) if part.strip()]


def _located(parts: Sequence[str], page: str) -> bool:
    """The quote has parts, and each is on `page`, as whole words, after the part before it."""
    at = 0
    for part in parts:
        while (found := page.find(part, at)) >= 0:
            at = found + len(part)
            if not (_divided(page, found) or _divided(page, at)):
                break
            at = found + 1
        else:
            return False
    return len(parts) > 0


SIGNS = "-\u2212\u2013+<>\u2264\u2265\u00b1~"
"""Marks before a number that make it another value: a sign, a bound, or a range's dash, written
as a hyphen, a minus sign, or an en dash."""
MEASURED = re.compile(r"[%\u2030]|[-\u2212\u2013]\d")
"""What after a number makes it another value: a percentage, or a range it opens."""


def _divided(page: str, at: int) -> bool:
    """Whether `at` is inside a word or a number of `page`: "31" does not quote "2031", "3.1" does
    not quote "3.14", "30" does not quote "-30", "<30", "10-30", or "30%", and "C" does not quote
    "C++". Any other mark may come between, such as the footnote's in "2031[3]". A script that
    writes no spaces has no such place to tell."""
    before, after = page[max(at - 2, 0) : at], page[at : at + 2]
    if before[-1:] in SIGNS and before and after[:1].isdigit():
        return True
    if before[-1:].isdigit() and MEASURED.match(after):
        return True
    if before[-1:].isalpha() and re.match(r"[+#]", after):
        return True
    if re.fullmatch(r".?\d", before) and re.fullmatch(r"[.,]\d", after):
        return True
    if re.fullmatch(r"\d[.,]", before) and re.match(r"\d", after):
        return True
    return _spelled(before[-1:]) and _spelled(after[:1])


def _spelled(mark: str) -> bool:
    """Whether `mark` is a digit, or a letter of a script that has cases."""
    return mark.isdigit() or mark.lower() != mark.upper()


OPENING = "\"'([{\u00ab\u201c\u2018"
"""Marks prose opens a word with, trimmed from a token's start."""
CLOSING_MARKS = "\"')]}\u00bb\u201d\u2019.,;:!?\u3002\uff0c\u3001\uff1b\uff1a\uff01\uff1f"
"""Marks prose closes a word with, trimmed from a token's end, so "Inc." in a value is "Inc," in a
quote. An operator a value opens with, as in "<30" or "!true", is kept."""
JOINING = re.compile(r"(?<=[^\W\d_])-(?=[^\W\d_])")
"""A hyphen between two letters, as in "MIT-licensed"; "10-30", "x86-64" and "-30" keep theirs."""


def _tokens(text: str) -> list[str]:
    """`text` split at spaces and at hyphens joining two letters, each piece trimmed of `OPENING`
    at its start and `CLOSING_MARKS` at its end."""
    pieces = (part for word in text.split() for part in JOINING.split(word))
    return [token for piece in pieces if (token := piece.lstrip(OPENING).rstrip(CLOSING_MARKS))]


def _states(quote: str, value: str) -> bool:
    """`value`'s tokens are a run of `quote`'s: "yes" is not in "yesterday", "3.14" is not in
    "3.14.2", and "C++" is not "C". Punctuation inside a token joins it, so "Language:Python" does
    not state "Python"; and a script written without spaces is one token to a sentence, so its
    value is found only when it is the whole of one."""
    said, sought = _tokens(quote), _tokens(value)
    width = len(sought)
    return width > 0 and any(
        said[at : at + width] == sought for at in range(len(said) - width + 1)
    )


CLOSING = re.compile(r" ([,.;:!?)\]])")
"""A space before closing punctuation, which extraction leaves where markup split the text."""


def _words(text: str) -> str:
    return CLOSING.sub(r"\1", " ".join(unicodedata.normalize("NFC", text).lower().split()))
