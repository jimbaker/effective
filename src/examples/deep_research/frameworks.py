"""Track the frameworks Effective is compared with: one research run per framework, each asking
the same cells, so the answers line up in one table.

    deep-research track [NAME ...] [--steps N] [--search tavily|brave]
        [--searches N] [--dir DIR] [--held]

With no names it tracks `FRAMEWORKS`. Each run is `TRACKED` with the framework as the layer that
fills its question, and `--steps`, `--search`, `--searches` and `--held` as the layer `cli` over
that (`tracked.py`); each run's task keeps the run it resolves to (`settings.Research`). The
keys, the spend caps and the kept searches are the research command's (`examples.deep_research`).
The caps are kept in `DIR` and count every request sent from it, by this run and by earlier ones,
so they are shared by every framework a run tracks. Each framework's run writes its spans to
`DIR/spans.jsonl` and keeps its record in `DIR/records`, as a research run does. The search cap
is `--searches`, by default the research command's allowance for each framework tracked. A
framework the caps stop keeps the cells it settled, and its row says it stopped for the `budget`;
one whose research fails gets a row saying why, and the frameworks before and after it keep
theirs.
"""

import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, assert_never

from pydantic import BaseModel, ConfigDict

from effective import config as cfg
from effective.cli import command
from effective.command import Refusal, Report, run
from effective.cost import MeteredInterpreter
from effective.interpreters.web import SearchProvider
from effective.markdown import Markdown, table
from examples.deep_research.runner import investigate, live, unset
from examples.deep_research.settings import SEARCHES, Research, chosen
from examples.deep_research.tracked import FRAMEWORKS, framework


def track(
    configs: Sequence[cfg.Config],
    root: Path,
    answer: Callable[[Research, str], MeteredInterpreter],
) -> dict[str, dict[str, Any] | str]:
    """Each config's research report by its question, run in `root/runs.db` with
    `answer(run, run_id)` answering its ops; or, for a research that did not complete, why. Each
    run keeps its record in `root` (`runner.investigate`)."""
    reports: dict[str, dict[str, Any] | str] = {}
    for config in configs:
        asked = cfg.resolve(config, Research)
        try:
            reports[asked.question] = investigate(root / "runs.db", asked, answer)
        except RuntimeError as failed:
            reports[asked.question] = str(failed)
    return reports


def comparison(reports: Mapping[str, Mapping[str, Any] | str], cells: Sequence[str]) -> Markdown:
    """A markdown table, a row for each framework, a column for each of `cells` and one for why
    its research stopped: `unsettled` where no two hosts agreed before it stopped, and `not
    finished` with the reason where the research did not complete."""
    rows = []
    for name, report in reports.items():
        match report:
            case str() as reason:
                rows.append([name, t"not finished: {reason}", *[""] * (len(cells) - 1), "failed"])
            case Mapping() as ended:
                found = ended["cells"]
                rows.append(
                    [
                        name,
                        *(found[c]["value"] if found.get(c) else "unsettled" for c in cells),
                        ended["stopped"],
                    ]
                )
            case unreachable:
                assert_never(unreachable)
    return table(["framework", *cells, "stopped"], rows)


TRACKING = cfg.union(
    cfg.given("names", list(FRAMEWORKS), cfg.list_of(cfg.STR)),
    cfg.given("steps", None, cfg.optional(cfg.INT)),
    cfg.given("search", None, cfg.optional(cfg.STR)),
    cfg.given("searches", None, cfg.optional(cfg.INT)),
    cfg.given("held", None, cfg.optional(cfg.BOOL)),
    cfg.given("dir", ".deep_research"),
)
"""The tracker's settings: which frameworks, and the layer `cli` it lays over each one's."""


class Tracking(BaseModel):
    """Research each framework Effective is compared with, and print one table."""

    model_config = ConfigDict(use_attribute_docstrings=True)
    names: list[str]
    """The frameworks to research."""
    steps: int | None
    """Steps each framework's research may take, or the research command's."""
    search: SearchProvider | None
    """The search API, or the research command's."""
    searches: int | None
    """Search requests the directory may send, or the research command's allowance for each
    framework tracked."""
    held: bool | None
    """Replay the searches kept in the directory, with no search key and no search spend."""
    dir: str
    """The directory that keeps the runs' store, caps, kept answers, spans and records."""


def tracking(asked: Tracking) -> Report | Refusal:
    """Research each named framework, and report the table."""
    if not asked.names:
        return Refusal(t"track asks at least one framework")
    root = Path(asked.dir)
    searches = SEARCHES * len(asked.names) if asked.searches is None else asked.searches
    configs = [
        chosen(
            framework(name),
            steps=asked.steps,
            search=asked.search,
            searches=searches,
            held=asked.held,
        )
        for name in asked.names
    ]
    if missing := unset(cfg.resolve(configs[0], Research)):
        return Refusal(t"{missing[0]:code} is not set")
    root.mkdir(parents=True, exist_ok=True)
    reports = track(configs, root, lambda run, run_id: live(root, run, session=run_id))
    return Report(comparison(reports, list(cfg.resolve(configs[0], Research).cells)))


tracked = command(
    TRACKING,
    Tracking,
    tracking,
    name="deep-research track",
    positional=("names",),
    usage="Usage: deep-research track [NAME...] [OPTIONS]",
)
"""The command `track [NAME...] [FLAG...]`."""


def main(argv: Sequence[str] | None = None) -> int:
    return run(tracked, sys.argv[1:] if argv is None else argv)


if __name__ == "__main__":
    sys.exit(main())
