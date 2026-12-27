"""Compare ways of picking leads on a frozen corpus, spending nothing.

    export RESEARCH_CONFIG=deploy/local.yaml:deploy/crawl.yaml
    deep-research research "PEP 750 template strings" version="..." accepted="..." \\
        --steps 3 --pick everything --no-until-settled
    python -m examples.deep_research.policies "PEP 750 template strings" \\
        version="..." accepted="..." --truth version=3.14 --truth accepted=2025

The first command is live and spends. It explores breadth first, every queued lead at every step,
past the point where cells settle, so every search, page, reading, and judgment it reaches is kept
in the deployment's directory: the corpus. The second runs each policy against the corpus of the
same deployment as a closed world, where an op the corpus holds is answered from it, and any other
is answered empty and counted as a miss. A policy's misses say how far it left the ground the crawl
covered.

The corpus is one crawl of one question, so a replay is deterministic: it compares policies on that
corpus, and says nothing of how a policy varies with a live reader.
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

from effective import config as cfg
from effective.cache import Answerable, Cache, FileStore
from effective.command import Refusal, Report
from effective.command import run as run_command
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
from effective.markdown import Markdown
from effective.markdown import table as markdown_table
from examples.deep_research.deployment import Deployment, deployment
from examples.deep_research.judging import canonical
from examples.deep_research.research import UNSCORED, Read, Stop
from examples.deep_research.runner import investigate, registration, requested
from examples.deep_research.settings import (
    RESEARCH,
    NotACell,
    Research,
    cells_of,
    questioned,
)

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
    """The corpus `root` keeps as a closed world, its searches kept from `provider` and its pages
    read by `reader`, counting each op it does not hold by kind."""

    root: Path
    provider: SearchProvider
    reader: str
    misses: Counter[str] = field(default_factory=Counter)
    _counting: Lock = field(default_factory=Lock, repr=False)

    def _missed(self, kind: str) -> None:
        """Count a miss: a gather's branches answer on threads of their own, and `+=` on a
        counter is a read and a write another thread can come between."""
        with self._counting:
            self.misses[kind] += 1

    def answer(self, session: str) -> MeteredInterpreter:
        """What answers a run from the corpus, whichever run it is."""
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

        answered: dict[Answerable, str] = {
            AskLLM: self.reader,
            Judge: JEV_MODEL,
            FETCH_TOOL: "httpx",  # the name `deployment` keeps pages under
        }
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


def replay(corpus: Deployment, asked: Research, truth: Mapping[str, str]) -> list[Scored]:
    """`asked` under each policy against what `corpus` keeps, each as a run in a fresh store."""
    scored = []
    for name, policy in POLICIES.items():
        closed = Closed(corpus.root, corpus.search, corpus.model)
        wanted = requested(asked.model_copy(update=policy))
        with tempfile.TemporaryDirectory() as scratch:
            store = Path(scratch) / "runs.db"
            report = investigate(store, registration(closed.answer), wanted).report
            with closing(sqlite3.connect(store)) as db:
                names = [row[0] for row in db.execute("SELECT name FROM checkpoints")]
        answers = {cell: (found or {}).get("value") for cell, found in report["cells"].items()}
        scored.append(
            Scored(
                policy=name,
                correct=sum(answers.get(c) == canonical(value) for c, value in truth.items()),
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


REPLAYING = cfg.over(
    cfg.union(RESEARCH, cfg.given("truth", [], cfg.list_of(cfg.STR))),
    cfg.given("steps", 3),
    layer="replay",
)
"""A replay's settings: a run's, at the crawl's steps, and the true value of each cell scored."""


class Replaying(Research):
    """Compare ways of picking leads on the corpus a deployment keeps, spending nothing."""

    truth: list[str]
    """A cell's true value, `name=value`, once for each cell scored."""


def replayed(asked: Replaying) -> Report | Refusal:
    """Score each policy against the deployment's corpus, and print the comparison."""
    try:
        truth = cells_of(asked.truth)
    except NotACell as refused:
        return Refusal(t"{refused}")
    corpus = deployment()
    if corpus.reconcile is not None:
        return Refusal("a replay checks quotes alone: set the deployment's reconcile to null")
    research = Research.model_validate(asked.model_dump(exclude={"truth"}))
    return Report(table(replay(corpus, research, truth), len(truth)))


def main(argv: Sequence[str] | None = None) -> int:
    command = questioned(REPLAYING, Replaying, replayed, name="policies")
    return run_command(command, sys.argv[1:] if argv is None else argv)


if __name__ == "__main__":
    sys.exit(main())
