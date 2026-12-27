"""Kestrel, a fictional world the research runs in offline: two probes, the pages about them on
`.example` hosts, the searches that find them, what a reader reads on each, and what a reconciler
judges of each quote. `World` answers every op a run asks from these tables, so a run needs no key,
network, or spend; `examples/research_tape.py` researches in it.

| page   | says                                                                   |
|--------|------------------------------------------------------------------------|
| news   | the launch, 2031, and the operator, the Orbital Survey Agency          |
| agency | the operator                                                           |
| blog   | a myth that it launched in 2029, and an operator quote not on the page |
| wiki   | the launch, 2031                                                       |

Those four are about the Kestrel probe, whose facts settle. Two more are about the Merlin probe,
whose facts do not: they give different launch years, and one alone names the operator.

A deployment may let its runs ask two sources beside that web (`SOURCES`):

| source                | holds                                 | price | limit               |
|-----------------------|---------------------------------------|-------|---------------------|
| the mission registry  | each probe's launch and operator      | none  | one ask at a time   |
| the telemetry archive | what each probe measured, as an orbit | $0.25 | none                |

The web disagrees about the final orbit of either probe, and the archive holds it as measured.
"""

import time
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any, assert_never

from effective.cost import Dollars, MeteredInterpreter, Usage
from effective.domain import Answers, AskLLM, CallTool, DomainOp, Judge
from effective.interpreters.web import Fetched, Hit, Page, Searched
from effective.layers import DomainLayer
from examples.deep_research.grouping import Grouping
from examples.deep_research.judging import RECONCILER, Support
from examples.deep_research.research import Claim, Next, Read
from examples.deep_research.sources import SOURCE_TOOL, DataSource, Records, Reply, TooOften

QUESTION = "Kestrel probe"
CELLS = {
    "launch": "the year the Kestrel probe launched",
    "operator": "the agency that operates the Kestrel probe",
}
NEWS = "https://news.example/kestrel"
AGENCY = "https://agency.example/missions/kestrel"
BLOG = "https://blog.example/kestrel-myths"
WIKI = "https://wiki.example/Kestrel"
MERLIN, MERLIN_NEWS = "https://wiki.example/Merlin", "https://news.example/merlin"
FORUM, CLUB = "https://forum.example/kestrel-orbit", "https://club.example/kestrel-orbit"
MERLIN_FORUM = "https://forum.example/merlin-orbit"
MERLIN_CLUB = "https://club.example/merlin-orbit"

PAGES = {
    NEWS: "The Kestrel probe launched in 2031. It is run by the Orbital Survey Agency.",
    AGENCY: "Kestrel is operated by the Orbital Survey Agency from its northern station.",
    BLOG: "A popular myth says Kestrel launched in 2029, years before its real flight.",
    WIKI: "Kestrel is a survey probe. Launched: 2031. Operator: Orbital Survey Agency.",
    MERLIN_NEWS: "The Merlin probe launched in 2034, and has been silent since.",
    MERLIN: "Merlin is a relay probe. Launched: 2036. Operator: the Harbor Institute.",
    FORUM: "Final orbits, as I remember them. Kestrel: 480 km.",
    CLUB: "Final orbits, from our own sightings. Kestrel: 512 km.",
    MERLIN_FORUM: "Final orbits, as I remember them. Merlin: 900 km.",
    MERLIN_CLUB: "Final orbits, from our own sightings. Merlin: 870 km.",
}

REGISTERED = "https://registry.example/kestrel-launch"
REGISTERED_TO = "https://registry.example/kestrel-operator"
MERLIN_REGISTERED = "https://registry.example/merlin-launch"
MERLIN_REGISTERED_TO = "https://registry.example/merlin-operator"
MEASURED = "https://archive.example/kestrel-orbit"
MERLIN_MEASURED = "https://archive.example/merlin-orbit"

RECORDS = {
    REGISTERED: "Kestrel probe. Registered as launched in 2031.",
    REGISTERED_TO: "Kestrel probe. Registered to the Orbital Survey Agency.",
    MERLIN_REGISTERED: "Merlin probe. Registered as launched in 2034.",
    MERLIN_REGISTERED_TO: "Merlin probe. Registered to the Harbor Institute.",
    MEASURED: "Kestrel probe. Final orbit as measured: 512 km.",
    MERLIN_MEASURED: "Merlin probe. Final orbit as measured: 870 km.",
}
"""What each record of the sources beside the web says."""

HELD = {
    ("registry", "Kestrel probe the year it launched"): REGISTERED,
    ("registry", "Kestrel probe the agency that operates it"): REGISTERED_TO,
    ("registry", "Merlin probe the year it launched"): MERLIN_REGISTERED,
    ("registry", "Merlin probe the agency that operates it"): MERLIN_REGISTERED_TO,
    ("archive", "Kestrel probe the final orbit it settled in"): MEASURED,
    ("archive", "Merlin probe the final orbit it settled in"): MERLIN_MEASURED,
}
"""The record each source holds on a query, and none on any other."""

LAUNCH_SEED = "Kestrel probe the year the Kestrel probe launched"
OPERATOR_SEED = "Kestrel probe the agency that operates the Kestrel probe"
SUGGESTED = "Kestrel launch date encyclopedia"

PROBES = ("Kestrel probe", "Merlin probe")
FACTS = {"launch": "the year it launched", "operator": "the agency that operates it"}
"""The probes, and facts to ask of both."""
ORBIT = {"orbit": "the final orbit it settled in"}
"""A fact the web disagrees about, and the telemetry archive holds."""

SOURCES: Mapping[str, DataSource] = {
    "registry": DataSource(
        name="registry",
        called="the mission registry",
        holds="the launch and the operator each probe was registered with",
        one_at_a_time=True,
    ),
    "archive": DataSource(
        name="archive",
        called="the telemetry archive",
        holds="measurements each probe sent back, such as its orbit",
        price=0.25,
    ),
}
"""The sources beside the web, by name."""

EVERY = timedelta(seconds=20)
"""How long after an answer the mission registry can be asked again."""

LIKELY = {
    ("registry", "launch"): 0.8,
    ("registry", "operator"): 0.8,
    ("registry", "orbit"): 0.1,
    ("archive", "orbit"): 0.9,
}
"""How likely the fake Jev judges a source to settle a fact; any other, 5%."""

SEARCHES = {
    LAUNCH_SEED: [BLOG, NEWS],
    OPERATOR_SEED: [AGENCY, NEWS],
    SUGGESTED: [WIKI],
    "Kestrel probe the year it launched": [BLOG, NEWS],
    "Kestrel probe the agency that operates it": [AGENCY, NEWS],
    "Merlin probe the year it launched": [MERLIN_NEWS, MERLIN],
    "Merlin probe the agency that operates it": [MERLIN],
    "Kestrel probe the final orbit it settled in": [FORUM, CLUB],
    "Merlin probe the final orbit it settled in": [MERLIN_FORUM, MERLIN_CLUB],
}


def refutes(query: str) -> bool:
    """A search that names both launch years, as the refuting lead for a contested cell does."""
    return "2029" in query and "2031" in query


def claim(cell: str, value: str, quote: str, about: str = "Kestrel probe") -> Claim:
    """A claim of what the page it is read on is about."""
    return Claim(cell=cell, about=about, researched=True, value=value, quote=quote)


def states(cell: str, value: str, quote: str, about: str = "Kestrel probe") -> Read:
    """The reading of a page that states one fact, and suggests nothing."""
    return Read(claims=[claim(cell, value, quote, about)], leads=[])


READS = {
    NEWS: Read(
        claims=[
            claim(cell="launch", value="2031", quote="launched in 2031"),
            claim(
                cell="operator", value="Orbital Survey Agency", quote="the Orbital Survey Agency"
            ),
        ],
        leads=[Next(cell="launch", query=SUGGESTED)],
    ),
    AGENCY: Read(
        claims=[
            claim(
                cell="operator",
                value="Orbital Survey Agency",
                quote="operated by the Orbital Survey Agency",
            )
        ],
        leads=[Next(cell="operator", query="Orbital Survey Agency missions")],
    ),
    BLOG: Read(
        claims=[
            claim(cell="launch", value="2029", quote="Kestrel launched in 2029"),
            claim(
                cell="operator", value="Deep Space Office", quote="run by the Deep Space Office"
            ),
        ],
        leads=[Next(cell="operator", query=SUGGESTED)],
    ),
    WIKI: Read(claims=[claim(cell="launch", value="2031", quote="Launched: 2031")], leads=[]),
    MERLIN_NEWS: Read(
        claims=[
            claim(
                cell="launch",
                value="2034",
                quote="Merlin probe launched in 2034",
                about="Merlin probe",
            )
        ],
        leads=[],
    ),
    MERLIN: Read(
        claims=[
            claim(cell="launch", value="2036", quote="Launched: 2036", about="Merlin probe"),
            claim(
                cell="operator",
                value="Harbor Institute",
                quote="the Harbor Institute",
                about="Merlin probe",
            ),
        ],
        leads=[],
    ),
    FORUM: states("orbit", "480 km", "Kestrel: 480 km", "Kestrel probe"),
    CLUB: states("orbit", "512 km", "Kestrel: 512 km", "Kestrel probe"),
    MERLIN_FORUM: states("orbit", "900 km", "Merlin: 900 km", "Merlin probe"),
    MERLIN_CLUB: states("orbit", "870 km", "Merlin: 870 km", "Merlin probe"),
    REGISTERED: states("launch", "2031", "launched in 2031"),
    REGISTERED_TO: states("operator", "Orbital Survey Agency", "the Orbital Survey Agency"),
    MERLIN_REGISTERED: states("launch", "2034", "launched in 2034", "Merlin probe"),
    MERLIN_REGISTERED_TO: states(
        "operator", "Harbor Institute", "the Harbor Institute", "Merlin probe"
    ),
    MEASURED: states("orbit", "512 km", "as measured: 512 km"),
    MERLIN_MEASURED: states("orbit", "870 km", "as measured: 870 km", "Merlin probe"),
}


def html_page(url: str, text: str) -> Fetched:
    """A page that answered 200 with HTML whose text is `text`."""
    return Fetched.of(url, Page(code=200, content_type="text/html", text=text, final=url))


class OffTheWorld(LookupError):
    """An op the Kestrel world holds no answer for."""

    def __init__(self, op: DomainOp[Any]) -> None:
        super().__init__(op)
        self.op = op

    def __str__(self) -> str:
        return f"the Kestrel world does not answer {self.op!r}"


def likely(op: Judge[Any]) -> float:
    """How likely the fake Jev judges a search, or an ask of a source, to settle its fact."""
    asked = op.state.get("cell")
    for name, source in SOURCES.items():
        if source.called in op.state.values():
            chances = (p for (at, cell), p in LIKELY.items() if (at, cell) == (name, asked))
            return next(chances, 0.05)
    return 0.6


def _mentions(messages: Any, text: str) -> bool:
    return any(text in message.content for message in messages)


class World:
    """Search, fetch, a reader, Jev, and the sources beside the web, each answering from the
    tables above. The registry limits how often it is asked by the clock `now` reads."""

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        self.searched: list[str] = []
        self.read: list[str] = []
        self._now, self._again = now, datetime.min.replace(tzinfo=UTC)

    def urls(self, query: str) -> list[str]:
        """The pages a search for `query` finds."""
        return SEARCHES.get(query) or ([WIKI] if refutes(query) else [])

    def run(self, op: DomainOp[Any]) -> Any:
        match op:
            case CallTool() as called:
                return self.tool(called)
            case AskLLM() as asked:
                return self.ask(asked)
            case Judge() as judged:
                return Answers.model_validate({"settles": {"p": likely(judged)}})
            case unreachable:
                assert_never(unreachable)

    def tool(self, op: CallTool[Any]) -> Any:
        match op:
            case CallTool(name="search", args={"queries": [str(query)]}):
                self.searched.append(query)
                hits = [Hit(query=query, title=url, url=url) for url in self.urls(query)]
                return Searched(hits=hits)
            case CallTool(name="fetch", args={"url": str(url)}):
                return html_page(url, PAGES[url])
            case CallTool(name=name, args={"source": str(source), "query": str(query)}) if (
                name == SOURCE_TOOL and source in SOURCES
            ):
                return self.reply(source, query)
            case _:
                raise OffTheWorld(op)

    def reply(self, source: str, query: str) -> Reply:
        """What `source` holds on `query`, or when it can be asked again."""
        now = datetime.fromtimestamp(self._now(), UTC)
        if SOURCES[source].one_at_a_time:
            if now < self._again:
                return Reply(outcome=TooOften(again=self._again))
            self._again = now + EVERY
        url = HELD.get((source, query))
        held = [] if url is None else [html_page(url, RECORDS[url])]
        return Reply(outcome=Records(pages=held))

    def ask(self, op: AskLLM[Any]) -> Any:
        """The reading of the one page the prompt holds."""
        (url,) = [url for url in (*PAGES, *RECORDS) if _mentions(op.messages, url)]
        self.read.append(url)
        return READS[url]


ANSWER = {
    "launch": {"value": "2031", "sources": [NEWS, WIKI]},
    "operator": {"value": "orbital survey agency", "sources": [AGENCY, NEWS]},
}


OFF_THE_PAGE = {(BLOG, "run by the Deep Space Office")}
"""The claims whose quote is not on their page: the blog's operator claim."""


SUPPORTED = {
    "launched in 2031": ("yes", "2031"),
    "the Orbital Survey Agency": ("yes", "Orbital Survey Agency"),
    "operated by the Orbital Survey Agency": ("yes", "Orbital Survey Agency"),
    "Kestrel launched in 2029": ("no", ""),
    "Launched: 2031": ("yes", "2031"),
    "Merlin probe launched in 2034": ("yes", "2034"),
    "Launched: 2036": ("yes", "2036"),
    "the Harbor Institute": ("yes", "Harbor Institute"),
    "Kestrel: 480 km": ("yes", "480 km"),
    "Kestrel: 512 km": ("yes", "512 km"),
    "Merlin: 900 km": ("yes", "900 km"),
    "Merlin: 870 km": ("yes", "870 km"),
    "launched in 2034": ("yes", "2034"),
    "as measured: 512 km": ("yes", "512 km"),
    "as measured: 870 km": ("yes", "870 km"),
}
"""The verdict and value the fake reconciler gives each quote on its page. The blog's 2029 is a
myth the blog debunks; the judgment sees only the quote, so the "no" here is supplied, and the
tests show what a verdict does to the citations."""


class Reconciling(World):
    """The Kestrel world, with a reconciler judging each quote from `SUPPORTED`."""

    def __init__(self, now: Callable[[], float] = time.time) -> None:
        super().__init__(now)
        self.judged: list[str] = []

    def ask(self, op: AskLLM[Any]) -> Any:
        """A judgment of the longest `SUPPORTED` quote the prompt holds; any other ask is read."""
        if op.model != RECONCILER:
            return super().ask(op)
        if op.response_schema is Grouping:
            return Grouping(entities=[])  # each value keeps the group it is in
        quote = max((q for q in SUPPORTED if _mentions(op.messages, q)), key=len)
        self.judged.append(quote)
        verdict, value = SUPPORTED[quote]
        why = "It names the year of a myth" if verdict == "no" else "It states the value outright"
        return Support(supports=verdict, value=value, subject="main", reason=why)


PRICE = 0.01
"""What each read, score, and judgment says it costs, so a budget in dollars has something to
stop: no call is made, so nothing is charged."""


def interpreter(
    world: World, price: Dollars = 0.0, domain_layers: Sequence[DomainLayer] = ()
) -> MeteredInterpreter:
    """`world` answering every op, the reader and the reconciler both, each model answer reporting
    `price` dollars, under `domain_layers`."""

    def answer(op: Any) -> tuple[Any, Usage]:
        return world.run(op), Usage(cost=price)

    return MeteredInterpreter(
        llm=answer,
        tools=world.run,
        judge=answer,
        models={RECONCILER: answer},
        domain_layers=domain_layers,
    )
