"""What the framework tracker asks of each framework, as a config: the cells over `RESEARCH`'s
settings, shared, and each framework fills the question as a layer of its own. Reading it needs no
service, so `examples/configured_research.py` resolves it offline."""

from effective import config as cfg
from examples.deep_research.settings import RESEARCH

TRACKED = cfg.union(
    RESEARCH,
    cfg.union(
        cfg.given("cells.maintainer", "the company or project that maintains it"),
        cfg.given("cells.language", "the programming language of its main SDK"),
        cfg.given("cells.license", "the license its source code is released under"),
        cfg.given(
            "cells.durable", "whether a run resumes from its last completed step after a crash"
        ),
    ),
)
"""What is asked of every framework. The question is declared, and each framework fills it."""


def framework(name: str) -> cfg.Config:
    """`TRACKED` asking about `name`, which is the layer that sets the question."""
    return cfg.over(TRACKED, cfg.given("question", name), layer=name)


FRAMEWORKS = ("LangGraph", "Temporal", "DBOS", "Restate", "Pydantic AI")
"""The frameworks Effective is compared with, which the tracker asks about by default."""
