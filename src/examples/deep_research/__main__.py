"""The `deep-research` command: research a question on the open web, or in Kestrel, offline.

    deep-research research "Kestrel probe" launch="the year it launched" \\
        operator="the agency that operates it" [--steps N] [--budget DOLLARS] [--format json]
    deep-research question request "LangGraph" "Temporal" --fact license="..." | \\
        deep-research run start - --store .deep_research/runs.db

From a checkout, `uv run deep-research ...`; installed, `uvx --from 'effective[research]'
deep-research ...`.

`question request` writes a request for each subject, all asking the same facts, for `run start -`
to start; a worker, or `serve`, then works the runs. `research` is the whole of that for one
question: it starts a run in the deployment's store, works the store's ready runs, and prints the
settled cells, why the run stopped, and what its spans say it spent, or with `--format json` the
whole report. Each `name="what it asks"` is a cell, a fact the answer must state, and each flag
sets one of a run's settings (`settings.SETTINGS`), as the layer `cli` over its default. `config
show` before the line prints each setting with the layers that set it, and `config check`
validates them; neither runs the research (`effective.cli`).

What answers a run, the search API, the models, and their keys, is the deployment
`RESEARCH_CONFIG` names (`deployment.py`). In a deployment whose `world` is `kestrel`, a fictional
web answers, with no key, network, or spend, as `kestrel.sh` runs it. The operating commands (`run
list`, `run graph`, `worker start`, and the rest) and `serve` are effective's, over the
deployment's runs. """

import sys
from collections.abc import Sequence
from typing import Any, Literal

from pydantic import RootModel

from effective import config as cfg
from effective.cli import Entry, configurable, group
from effective.command import Command, Refusal, Report, Said, run
from effective.config.stores import Unread, Unresolved
from effective.markdown import markdown
from effective.operating_api import System
from effective.serving import Operators, serving
from effective.telemetry import SpanSource
from examples.deep_research.answers import described
from examples.deep_research.deployment import (
    OtherWorld,
    deployment,
    production,
    registration,
    spans_of,
)
from examples.deep_research.pages import PAGES
from examples.deep_research.phases import VIEWS
from examples.deep_research.questions import Requests, question
from examples.deep_research.report import STOPS, answers, summary
from examples.deep_research.runner import Incomplete, investigate
from examples.deep_research.settings import RESEARCH, Research, questioned

RUNNING = cfg.union(RESEARCH, cfg.given("format", "table"))
"""A run's settings, and how its report is printed."""


class Running(Research):
    """A research run from the command line, and how it is printed."""

    format: Literal["table", "json"]
    """Print the settled cells as a table, or the whole report as JSON."""


def researched(running: Running) -> Said:
    """Start the run in the deployment's store, work it, and print what it found and spent."""
    asked = Research.model_validate(running.model_dump(exclude={"format"}))
    deployed = deployment()
    deployed.check_keys()
    deployed.root.mkdir(parents=True, exist_ok=True)
    try:
        ended = investigate(deployed.store, registration(deployed), deployed.requested(asked))
    except Incomplete as failed:
        return Refusal(t"{failed}")
    report = ended.report
    if running.format == "json":
        return RootModel[dict[str, Any]](report)
    spans, charged = spans_of(deployed.root, str(ended.task)), report.get("charged", 0.0)
    spent = summary(spans, asked.budget, charged)
    cells, stopped = answers(report["cells"]), STOPS[report["stopped"]]
    return Report(markdown(t"{cells}\n\n{stopped}\n\n{spent}"))


DEEP_RESEARCH = System(
    nouns=(question,),
    provides={Requests: deployment},
    describe=described,
    views=VIEWS,
    pages=PAGES,
)
"""Deep research, as each surface mounts it: its questions, its runs in its terms, its views of a
run, and its pages."""


def _operators() -> Operators:
    """Who operates the deployment. `serve` works the runs its pages start, so it is refused here,
    before it serves one, when a key they need does not resolve."""
    deployed = deployment()
    deployed.check_keys()
    return deployed.operating


def _spans() -> SpanSource:
    """The deployment's spans, which `run graph` and the served pages measure a run by."""
    return deployment().telemetry.source()


def program() -> Command:
    """The `deep-research` command line: its own commands, and effective's operating commands
    (`effective.nouns`) and server (`effective.serving`) over the deployment's runs."""
    return configurable(
        group(
            "deep-research",
            research=Entry(
                'research one question and print its answer, its cells name="what it asks"',
                questioned(RUNNING, Running, researched, name="deep-research research"),
            ),
            **DEEP_RESEARCH.commands(production, spans=_spans),
            serve=serving(production, _operators, spans=_spans, system=DEEP_RESEARCH),
        )
    )


def main(argv: Sequence[str] | None = None) -> int:
    """The `deep-research` command line."""
    try:
        return run(program(), sys.argv[1:] if argv is None else argv)
    except (OtherWorld, Unresolved, Unread) as refused:
        said = Refusal(t"{refused:code}")
    return run(lambda _argv: said, [])


if __name__ == "__main__":
    sys.exit(main())
