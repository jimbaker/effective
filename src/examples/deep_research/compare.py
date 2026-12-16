"""Compare research policies on a frozen corpus.

    deep-research crawl "PEP 750 template strings" \\
        version="..." accepted="..." --dir CORPUS [--steps 3] [--searches 60] [--search brave]
    deep-research replay "PEP 750 template strings" \\
        version="..." accepted="..." --dir CORPUS --truth version=3.14 --truth accepted=2025

`crawl` is live and spends: it explores breadth first, every queued lead at every step, past the
point where cells settle, so every search, page, reading and judgment it reaches is kept in the
corpus, and it prints what it spent and a summary of the ops it asked, from the record it keeps
beside the corpus (`runner.investigate`).
`replay` spends nothing: each policy runs against the corpus as a closed world, where an op the
corpus holds is answered from it and any other op is answered empty and counted as a miss. A
policy's misses say how far it left the ground the crawl covered. `--search` selects the provider
for crawling and replay, Tavily by default; replay with the provider the corpus was crawled with.

The corpus is one crawl of one question, so a replay is deterministic: it compares policies on
that corpus, and says nothing of how a policy varies with a live reader.
"""

import sqlite3
import sys
import tempfile
from collections import Counter
from collections.abc import Mapping, Sequence
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
from threading import Lock
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict

from effective import config as cfg
from effective.cache import Answerable, Cache, FileStore
from effective.command import Refusal, Report, Said, run
from effective.cost import MeteredInterpreter, Usage
from effective.domain import Answers, AskLLM, CallTool, Judge
from effective.handlers.base import step_key
from effective.interpreters.jev import MODEL as JEV_MODEL
from effective.interpreters.web import (
    FETCH_TOOL,
    SEARCH_TOOL,
    Fetched,
    HeldSearch,
    NotHeld,
    Searched,
    SearchProvider,
    Unreached,
)
from effective.markdown import Markdown, markdown
from effective.markdown import table as markdown_table
from examples.deep_research.report import STOPS, recorded
from examples.deep_research.research import UNSCORED, Read, Stop
from examples.deep_research.runner import investigate, live, unset
from examples.deep_research.settings import (
    Cells,
    Research,
    Unnamed,
    Unpaired,
    asking,
    cells_of,
    chosen,
    questioned,
)

READER = "haiku"
"""The model the corpus's readings were asked of, which names them in the op cache."""

POLICIES: dict[str, dict[str, Any]] = {
    "worth, second source": {"pick": "worth", "second_source": True},
    "worth": {"pick": "worth", "second_source": False},
    "in order, second source": {"pick": "in order", "second_source": True},
    "breadth, second source": {"pick": "everything", "second_source": True},
}


@dataclass(frozen=True)
class ReadOnly:
    """A store that answers from `inner` and keeps nothing, so a replay never writes the corpus."""

    inner: FileStore

    def read(self, digest: str) -> bytes | None:
        return self.inner.read(digest)

    def write(self, digest: str, value: bytes) -> None:
        return None


@dataclass
class Closed:
    """The corpus at `root` as a closed world, its searches kept from `provider`, counting each op
    it does not hold by kind."""

    root: Path
    provider: SearchProvider
    misses: Counter[str] = field(default_factory=Counter)
    _counting: Lock = field(default_factory=Lock, repr=False)

    def _missed(self, kind: str) -> None:
        """Count a miss: a gather's branches answer on threads of their own, and `+=` on a
        counter is a read and a write another thread can come between."""
        with self._counting:
            self.misses[kind] += 1

    def answer(self, asked: Research, run: str) -> MeteredInterpreter:
        """The corpus answering a run, whatever it asks: a closed world has one interpreter."""
        return self.interpreter()

    def interpreter(self) -> MeteredInterpreter:
        held = HeldSearch(self.root / "search", provider=self.provider)

        def tool(op: CallTool[Any]) -> Any:
            match op.name:
                case name if name == SEARCH_TOOL:
                    try:
                        return held(op)
                    except NotHeld:
                        self._missed("search")
                        return Searched(hits=[])
                case name if name == FETCH_TOOL:
                    self._missed("fetch")
                    return Fetched.of(op.args["url"], Unreached(reason="not in the corpus"))
            raise LookupError(f"the corpus answers search and fetch, not {op.name!r}")

        def read(op: AskLLM[Any]) -> tuple[Read, Usage]:
            self._missed("read")
            return Read(claims=[], leads=[]), Usage()

        def judge(op: Judge[Any]) -> tuple[Answers, Usage]:
            self._missed("judgment")
            return Answers.model_validate({"settles": {"p": UNSCORED}}), Usage()

        answered: dict[Answerable, str] = {AskLLM: READER, Judge: JEV_MODEL, FETCH_TOOL: "httpx"}
        store = ReadOnly(FileStore(self.root / "ops"))
        return MeteredInterpreter(llm=read, tools=tool, judge=judge, cache=Cache(store, answered))


@dataclass(frozen=True)
class Scored:
    policy: str
    correct: int
    settled: int
    steps: int
    asked: Mapping[str, int]
    misses: Mapping[str, int]
    stopped: Stop


ASKED = {
    "search": "tool:search",
    "fetch": "tool:fetch",
    "read": step_key("read", "llm").stored(),
    "judgment": "judge:",
}


def replay(
    root: Path,
    question: str,
    cells: Mapping[str, str],
    steps: int,
    truth: Mapping[str, str],
    provider: SearchProvider,
) -> list[Scored]:
    """Each policy against the corpus at `root`, as its own durable task in a fresh store."""
    scored = []
    for name, policy in POLICIES.items():
        closed = Closed(root, provider)
        config = chosen(asking(question, dict(cells)), steps=steps, held=True, search=provider)
        asked = cfg.resolve(chosen(config, layer="policy", **policy), Research)
        with tempfile.TemporaryDirectory() as scratch:
            store = Path(scratch) / "runs.db"
            report = investigate(store, asked, closed.answer)
            with closing(sqlite3.connect(store)) as db:
                names = [row[0] for row in db.execute("SELECT name FROM checkpoints")]
        answers = {cell: (found or {}).get("value") for cell, found in report["cells"].items()}
        scored.append(
            Scored(
                policy=name,
                correct=sum(answers.get(cell) == value for cell, value in truth.items()),
                settled=sum(value is not None for value in answers.values()),
                steps=len({n.split(";")[0] for n in names if n.startswith("d:")}),
                asked={kind: sum(mark in n for n in names) for kind, mark in ASKED.items()},
                misses=dict(closed.misses),
                stopped=report["stopped"],
            )
        )
    return scored


HEADS = {"search": "searches", "fetch": "fetches", "read": "reads", "judgment": "judgments"}


def table(scored: list[Scored], cells: int) -> Markdown:
    """A markdown table: each policy's correct cells and steps, each kind of op it asked, with
    how many of those the corpus did not hold, and why its run stopped."""
    head = ["policy", "correct", "steps", *HEADS.values(), "stopped"]
    rows = [
        [
            s.policy,
            t"{s.correct} of {cells}",
            s.steps,
            *(t"{s.asked[kind]} ({s.misses.get(kind, 0)} missed)" for kind in HEADS),
            s.stopped,
        ]
        for s in scored
    ]
    return markdown_table(head, rows)


CRAWLING = cfg.union(
    cfg.declare("question", cfg.STR),
    cfg.declare("dir", cfg.STR),
    cfg.given("steps", 3),
    cfg.given("searches", 60),
    cfg.given("search", "tavily"),
)
"""A crawl's settings but its cells, which the command line binds."""


class Crawling(BaseModel):
    """Crawl a question breadth first into a corpus a replay reads."""

    model_config = ConfigDict(use_attribute_docstrings=True)
    question: str
    """What is researched: a subject, such as a framework's name."""
    cells: Cells
    """The facts a satisfactory answer states, each `name="what it asks"`."""
    dir: str
    """The corpus: the directory its kept searches, answers, spans and records go in."""
    steps: int
    """Breadth-first steps; each acts on every lead queued."""
    searches: int
    """Search requests the corpus may send, counting earlier crawls into it."""
    search: SearchProvider
    """The search API: Tavily with `TAVILY_API_KEY`, or Brave with `BRAVE_SEARCH_API_KEY`."""


REPLAYING = cfg.union(CRAWLING, cfg.given("truth", [], cfg.list_of(cfg.STR)))
"""A replay's settings: a crawl's, and the true value of each cell scored."""


class Replaying(Crawling):
    """Compare research policies against a crawled corpus, spending nothing."""

    truth: list[str]
    """A cell's true value, `name=value`, once for each cell scored."""


def crawled(asked: Crawling) -> Report | Refusal:
    """Crawl the question into `asked.dir`, and print why it stopped and what it spent."""
    root = Path(asked.dir)
    root.mkdir(parents=True, exist_ok=True)
    crawl = chosen(
        asking(asked.question, asked.cells),
        steps=asked.steps,
        model=READER,
        searches=asked.searches,
        search=asked.search,
        pick="everything",
        until_settled=False,
    )
    research = cfg.resolve(crawl, Research)
    if missing := unset(research):
        return Refusal(t"{missing[0]:code} is not set")
    run_id = str(uuid4())
    report = investigate(
        root / "crawl.db",
        research,
        lambda given, run: live(root, given, session=run),
        run_id,
    )
    return Report(markdown(t"{STOPS[report['stopped']]}\n\n{recorded(root, run_id)}"))


def replayed(asked: Replaying) -> Report | Refusal:
    """Score each policy against the corpus in `asked.dir`, and print the comparison."""
    try:
        truth = cells_of(asked.truth)
    except (Unpaired, Unnamed) as refused:
        return Refusal(t"{refused}")
    root = Path(asked.dir)
    scored = replay(root, asked.question, asked.cells, asked.steps, truth, asked.search)
    return Report(table(scored, len(truth)))


crawl = questioned(CRAWLING, Crawling, crawled, name="deep-research crawl", required="--dir DIR")
replaying = questioned(
    REPLAYING, Replaying, replayed, name="deep-research replay", required="--dir DIR"
)


def compare(argv: Sequence[str]) -> Said:
    """`crawl ...` or `replay ...`, as the first argument names."""
    match argv:
        case ["crawl", *rest]:
            return crawl(rest)
        case ["replay", *rest]:
            return replaying(rest)
        case [] | ["-h" | "--help", *_]:
            return Report(t"crawl or replay QUESTION CELL... --dir DIR")
        case _:
            return Refusal(t"compare crawls or replays: crawl QUESTION CELL... or replay ...")


def main(argv: Sequence[str] | None = None) -> int:
    return run(compare, sys.argv[1:] if argv is None else argv)


if __name__ == "__main__":
    raise SystemExit(main())
