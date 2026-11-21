"""Kestrel, a fictional world the research runs in offline: a probe, four pages on `.example`
hosts, the searches that find them, what a reader reads on each, and what a reconciler judges
of each quote. `World` answers every op a run asks from these tables, so a run needs no key, no
network and no spend; `examples/research_tape.py` researches in it.

| page  | says                                                                    |
|-------|-------------------------------------------------------------------------|
| news  | the launch, 2031, and the operator, the Orbital Survey Agency            |
| agency| the operator                                                            |
| blog  | a myth that it launched in 2029, and an operator quote not on the page  |
| wiki  | the launch, 2031                                                        |
"""

from typing import Any, assert_never

from effective.cost import Dollars, MeteredInterpreter, Usage
from effective.domain import Answers, AskLLM, CallTool, DomainOp, Judge
from effective.interpreters.web import Fetched, Hit, Page, Searched
from examples.deep_research.judging import RECONCILER, Support
from examples.deep_research.research import Claim, Next, Read

QUESTION = "Kestrel probe"
CELLS = {
    "launch": "the year the Kestrel probe launched",
    "operator": "the agency that operates the Kestrel probe",
}
NEWS = "https://news.example/kestrel"
AGENCY = "https://agency.example/missions/kestrel"
BLOG = "https://blog.example/kestrel-myths"
WIKI = "https://wiki.example/Kestrel"

PAGES = {
    NEWS: "The Kestrel probe launched in 2031. It is run by the Orbital Survey Agency.",
    AGENCY: "Kestrel is operated by the Orbital Survey Agency from its northern station.",
    BLOG: "A popular myth says Kestrel launched in 2029, years before its real flight.",
    WIKI: "Kestrel is a survey probe. Launched: 2031. Operator: Orbital Survey Agency.",
}

LAUNCH_SEED = "Kestrel probe the year the Kestrel probe launched"
OPERATOR_SEED = "Kestrel probe the agency that operates the Kestrel probe"
SUGGESTED = "Kestrel launch date encyclopedia"

SEARCHES = {
    LAUNCH_SEED: [BLOG, NEWS],
    OPERATOR_SEED: [AGENCY, NEWS],
    SUGGESTED: [WIKI],
}


def refutes(query: str) -> bool:
    """A search that names both launch years, as the refuting lead for a contested cell does."""
    return "2029" in query and "2031" in query


READS = {
    NEWS: Read(
        claims=[
            Claim(cell="launch", value="2031", quote="launched in 2031"),
            Claim(
                cell="operator", value="Orbital Survey Agency", quote="the Orbital Survey Agency"
            ),
        ],
        leads=[Next(cell="launch", query=SUGGESTED)],
    ),
    AGENCY: Read(
        claims=[
            Claim(
                cell="operator",
                value="Orbital Survey Agency",
                quote="operated by the Orbital Survey Agency",
            )
        ],
        leads=[Next(cell="operator", query="Orbital Survey Agency missions")],
    ),
    BLOG: Read(
        claims=[
            Claim(cell="launch", value="2029", quote="Kestrel launched in 2029"),
            Claim(
                cell="operator", value="Deep Space Office", quote="run by the Deep Space Office"
            ),
        ],
        leads=[Next(cell="operator", query=SUGGESTED)],
    ),
    WIKI: Read(claims=[Claim(cell="launch", value="2031", quote="Launched: 2031")], leads=[]),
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


def _mentions(messages: Any, text: str) -> bool:
    return any(text in message.content for message in messages)


class World:
    """Search, fetch, a reader and Jev, each answering from the tables above."""

    def __init__(self) -> None:
        self.searched: list[str] = []
        self.read: list[str] = []

    def urls(self, query: str) -> list[str]:
        """The pages a search for `query` finds."""
        return SEARCHES.get(query) or ([WIKI] if refutes(query) else [])

    def run(self, op: DomainOp[Any]) -> Any:
        match op:
            case CallTool() as called:
                return self.tool(called)
            case AskLLM() as asked:
                return self.ask(asked)
            case Judge():
                return Answers.model_validate({"settles": {"p": 0.6}})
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
            case _:
                raise OffTheWorld(op)

    def ask(self, op: AskLLM[Any]) -> Any:
        """The reading of the one page the prompt holds."""
        (url,) = [url for url in PAGES if _mentions(op.messages, url)]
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
}
"""The verdict and value the fake reconciler gives each quote on its page. The blog's 2029 is a
myth the blog debunks; the judgment sees only the quote, so the "no" here is supplied, and the
tests show what a verdict does to the citations."""


class Reconciling(World):
    """The Kestrel world, with a reconciler judging each quote from `SUPPORTED`."""

    def __init__(self) -> None:
        super().__init__()
        self.judged: list[str] = []

    def ask(self, op: AskLLM[Any]) -> Any:
        """A judgment of the longest `SUPPORTED` quote the prompt holds; any other ask is read."""
        if op.model != RECONCILER:
            return super().ask(op)
        quote = max((q for q in SUPPORTED if _mentions(op.messages, q)), key=len)
        self.judged.append(quote)
        verdict, value = SUPPORTED[quote]
        return Support(supports=verdict, value=value, subject="main", reason="r")


PRICE = 0.01
"""What the demo says each read, score and judgment costs, so a budget in dollars has something
to stop: no call is made, so nothing is charged."""


def interpreter(world: World, price: Dollars = 0.0) -> MeteredInterpreter:
    """`world` answering every op, the reader and the reconciler both, each model answer reporting
    `price` dollars."""

    def answer(op: Any) -> tuple[Any, Usage]:
        return world.run(op), Usage(cost=price)

    return MeteredInterpreter(
        llm=answer, tools=world.run, judge=answer, models={RECONCILER: answer}
    )
