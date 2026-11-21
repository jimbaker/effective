"""The `deep-research` command: research a question on the open web, or in Kestrel, offline.

    deep-research run "Kestrel probe" launch="the year it launched" \\
        operator="the agency that operates it" [--steps N] [--dir DIR] [--held] [--model M] \\
        [--search tavily|brave] [--reconcile gpt-6-luna] [--format json] [--show]
    deep-research demo [--reconcile gpt-6-luna] [--format json]
    deep-research track [NAME ...] [--steps N] [--search ...] [--searches N] [--held]
    deep-research crawl|replay QUESTION CELL ... --dir DIR [...]
    deep-research reconcile QUESTION CELL ... --report REPORT.json [...]

From a checkout, `uv run deep-research ...`; installed, `uvx --from 'effective[research]'
deep-research ...`.

`run` is a research's config (`settings.RESEARCH`) on the command line: each flag sets one
setting, as the layer `cli` over its defaults, and `--show` prints each setting with the layers
that set it, and runs nothing (`effective.cli`). Each cell is `name="what it asks"`. The run lives
in a durable SQLite store at `DIR/runs.db`. Search is Tavily's API with `TAVILY_API_KEY`, or with
`--search brave` Brave's with `BRAVE_SEARCH_API_KEY`. Every response is kept in `DIR/search`, so
`--held` replays a run's searches, from the provider `--search` names, with no key and no spend.
Pages are read by `claude -p` on the subscription, and leads are judged by Jev, with
`JEV_API_KEY`. Each of the three spends against its own cap in `DIR`, checked before every call.
Reads, judgments and pages are kept in `DIR/ops` by their content, so a run that asks nothing new
spends nothing. With `--reconcile`, OpenAI's model judges each claim whose quote is on its page,
with `OPENAI_API_KEY`, and a claim is cited only when it judges the quote to state the value for
the question's own subject (`reconciler.py`). It prints the settled cells, why the run stopped and
what it spent, or with `--format json` the whole report: the cells and every claim proposed, with
its judgment. Each run keeps its record in `DIR/records` (`report.record`).

`demo` researches the fictional Kestrel probe (`kestrel.py`), with no key, network or spend.
`track` is `frameworks.py`'s, `crawl` and `replay` are `compare.py`'s, and `reconcile` is
`reconcile.py`'s.
"""

import sys
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, RootModel

from effective import config as cfg
from effective.cli import command
from effective.command import Refusal, Report, Said, run
from effective.markdown import Markdown, markdown, table
from examples.deep_research import compare, frameworks, kestrel, reconcile
from examples.deep_research.report import STOPS, answers, recorded
from examples.deep_research.runner import investigate, live, unset
from examples.deep_research.settings import (
    BUDGET,
    RESEARCH,
    Budget,
    Reconciler,
    Research,
    asking,
    chosen,
    questioned,
)

type Format = Literal["table", "json"]

FORMAT = cfg.given("format", "table")
"""How a run prints its report: its settled cells as a table, or the whole report as JSON."""

RUNNING = cfg.union(RESEARCH, cfg.given("dir", ".deep_research"), FORMAT)
"""A research's settings and the process's: the directory its store, caps and kept answers live
in, and how it prints its report."""


class Running(Research):
    """A research run from the command line: the run, and where and how it is kept and printed."""

    dir: str
    """The directory that keeps the run's store, caps, kept answers, spans and records."""
    format: Format
    """Print the settled cells as a table, or the whole report as JSON."""

    def asked(self) -> Research:
        """The run alone, as its task keeps it."""
        return Research.model_validate(self.model_dump(exclude={"dir", "format"}))


DEMO = cfg.union(
    cfg.given("reconcile", None, cfg.optional(cfg.STR)), cfg.given("budget", BUDGET), FORMAT
)
"""The demo's settings: whether to reconcile, its budget in dollars at `kestrel.PRICE` an answer,
and how to print its report."""


class Demo(BaseModel):
    """The fictional Kestrel probe researched offline: no key, network or spend."""

    model_config = ConfigDict(use_attribute_docstrings=True)
    reconcile: Reconciler | None
    """The model the fictional reconciler stands in for."""
    budget: Budget
    """The demo's budget, at `kestrel.PRICE` an answer."""
    format: Format
    """Print the settled cells as a table, or the whole report as JSON."""


def printed(report: dict[str, Any], format: Format, after: Markdown | None = None) -> Said:
    """A run's settled cells and why it stopped, then `after`; or the whole report as JSON."""
    if format == "json":
        return RootModel[dict[str, Any]](report)
    cells = markdown(t"{answers(report['cells'])}\n\n{STOPS[report['stopped']]}")
    return Report(cells if after is None else markdown(t"{cells}\n\n{after}"))


def researched(running: Running) -> Said:
    asked = running.asked()
    if missing := unset(asked):
        return Refusal(t"{missing[0]:code} is not set")
    root = Path(running.dir)
    root.mkdir(parents=True, exist_ok=True)
    run_id = str(uuid4())
    report = investigate(
        root / "runs.db", asked, lambda given, run: live(root, given, session=run), run_id
    )
    return printed(report, running.format, recorded(root, run_id))


def demonstrated(demo: Demo) -> Said:
    config = chosen(
        asking(kestrel.QUESTION, kestrel.CELLS),
        held=True,
        reconcile=demo.reconcile,
        budget=demo.budget,
    )
    asked = cfg.resolve(config, Research)
    with tempfile.TemporaryDirectory() as directory:
        report = investigate(
            Path(directory) / "runs.db",
            asked,
            lambda *_: kestrel.interpreter(kestrel.Reconciling(), kestrel.PRICE),
        )
    return printed(report, demo.format)


DOES = {
    "run": 'research a question on the open web, its cells name="what it asks"',
    "demo": "research the fictional Kestrel probe, offline: no key, network or spend",
    "track": "research each framework Effective is compared with, as one table",
    "crawl": "crawl a question breadth first into a corpus a replay reads",
    "replay": "compare research policies against a crawled corpus, spending nothing",
    "reconcile": "judge a report's claims with a second model and settle each cell",
}
"""What each subcommand does, as `deep-research` with no subcommand lists them."""

SUBCOMMANDS: dict[str, Callable[[Sequence[str]], Said]] = {
    "run": questioned(RUNNING, Running, researched, name="deep-research run"),
    "demo": command(DEMO, Demo, demonstrated, name="deep-research demo"),
    "track": frameworks.tracked,
    "crawl": compare.crawl,
    "replay": compare.replaying,
    "reconcile": reconcile.command,
}


def dispatched(argv: Sequence[str]) -> Said:
    match argv:
        case [name, *rest] if name in SUBCOMMANDS:
            return SUBCOMMANDS[name](rest)
        case [] | ["-h" | "--help", *_]:
            return Report(table(["subcommand", "what it does"], list(DOES.items())))
        case [name, *_]:
            return Refusal(t"no subcommand {name}: one of {', '.join(SUBCOMMANDS)}")


def main(argv: Sequence[str] | None = None) -> int:
    return run(dispatched, sys.argv[1:] if argv is None else argv)


if __name__ == "__main__":
    sys.exit(main())
