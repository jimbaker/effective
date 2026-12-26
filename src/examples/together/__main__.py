"""Serve the agent firm and deep research together, behind one login:

    bash src/examples/together/together.sh
    # open http://127.0.0.1:8000, and choose who to be

Each is set up by its own deployment, as `firm serve` and `deep-research serve` set it up: the
firm's by `FIRM_CONFIG`, and deep research's by `RESEARCH_CONFIG`. What a person may do in each is
in that deployment's `operating.people`:

| person       | in the firm                 | in deep research                     |
|--------------|-----------------------------|--------------------------------------|
| `ops`        | starts cases and reads them | has no role                          |
| `researcher` | has no role                 | asks questions and reads the answers |
| `controller` | decides credits             | asks questions and reads the answers |
| `cfo`        | sets policies and reads     | asks questions and reads the answers |
| `auditor`    | reads                       | reads                                |
| `admin`      | may use every verb          | may use every verb                   |
"""

import sys
from collections.abc import Sequence

from pydantic import ConfigDict

from effective import config as cfg
from effective.cli import Entry, command, group
from effective.command import Command, Refusal, Said, run
from effective.config.stores import Unread, Unresolved
from effective.graph.layout import elkjs
from effective.navigation import App
from effective.serving import Listening, listen
from effective.together import Member, NotTogether, together
from examples.agentfirm import deployment as firm
from examples.agentfirm.operate import FIRM
from examples.deep_research import deployment as research
from examples.deep_research.__main__ import DEEP_RESEARCH


class Serving(Listening):
    """Serve the firm and deep research, signed in as a person their deployments name."""

    model_config = ConfigDict(use_attribute_docstrings=True)
    firm: str = "firm.db"
    """The firm's store."""


def members(firm_store: str) -> list[Member]:
    """The firm over `firm_store`, and deep research over its deployment's own store."""
    credits, questions = firm.deployment(), research.deployment()
    questions.check_keys()
    return [
        Member(
            App("firm", "Agent firm", "Settle what a customer withheld from an invoice."),
            firm_store,
            firm.production,
            credits.operating,
            FIRM,
            spans=credits.telemetry.source(),
            layout=elkjs.layout,
        ),
        Member(
            App("research", "Deep research", "Ask a question, and read its answer with sources."),
            str(questions.store),
            research.production,
            questions.operating,
            DEEP_RESEARCH,
            spans=questions.telemetry.source(),
            layout=elkjs.layout,
        ),
    ]


def serve(chosen: Serving) -> Said:
    """Serve both until the server is stopped."""
    served = members(chosen.firm)
    return listen(
        served[0].operators.signin, chosen, lambda origin: together(served, origin=origin)
    )


def program() -> Command:
    """The command line: `serve`."""
    return group(
        "together",
        serve=Entry(
            "serve the firm and deep research behind one login",
            command(cfg.of(Serving), Serving, serve, name="serve"),
        ),
    )


def main(argv: Sequence[str] | None = None) -> int:
    """The command line, which refuses deployments that cannot be served together."""
    try:
        return run(program(), sys.argv[1:] if argv is None else argv)
    except (NotTogether, Unresolved, Unread) as refused:
        said = Refusal(t"{refused}")
    return run(lambda _argv: said, [])


if __name__ == "__main__":
    sys.exit(main())
