"""One question asked of several subjects, as a config composed and resolved, with no research run
and no service: the facts are shared, and each framework fills the question as a layer of its own.

    uv run python examples/configured_research.py

It prints three sections:

| section    | what it shows                                                              |
|------------|----------------------------------------------------------------------------|
| `resolved` | one framework's run, and the layer that set its question                   |
| `digest`   | a digest follows the values: another layer setting the same value keeps it |
| `refused`  | the shared config with no framework, and a layer naming a cell not there   |
"""

import json

from effective import config as cfg
from examples.deep_research.settings import RESEARCH, Research

TRACKED = cfg.union(
    RESEARCH,
    cfg.given("cells.developer", "the company or organization that develops it"),
    cfg.given("cells.language", "the programming language it is written in"),
    cfg.given("cells.license", "the license its source code is released under"),
    cfg.given("cells.durable", "whether a run resumes from its last completed step after a crash"),
)
"""What is asked of every framework: a run's settings, and each fact as a setting of its own. The
question is declared, and each framework fills it."""


def framework(name: str) -> cfg.Config:
    """`TRACKED` asking about `name`, which is the layer that sets the question."""
    return cfg.over(TRACKED, cfg.given("question", name), layer=name)


def section(name: str) -> None:
    print(f"== {name} ==")


def main() -> None:
    langgraph = framework("LangGraph")

    section("resolved")
    print('langgraph = framework("LangGraph")')
    print("cfg.resolve(langgraph, Research) ->")
    print(json.dumps(cfg.resolve(langgraph, Research).model_dump(), indent=2))
    print("cfg.history(langgraph, 'question') ->", cfg.history(langgraph, "question"))

    section("digest")
    same = cfg.over(langgraph, cfg.given("steps", 6), layer="cli")
    fewer = cfg.over(langgraph, cfg.given("steps", 2), layer="cli")
    print("cfg.digest(langgraph)                      ->", cfg.digest(langgraph))
    print('cfg.digest(over(..., given("steps", 6)))   ->', cfg.digest(same))
    print('cfg.digest(over(..., given("steps", 2)))   ->', cfg.digest(fewer))
    print("cfg.digest(framework('Temporal'))          ->", cfg.digest(framework("Temporal")))

    section("refused")
    try:
        cfg.resolve(TRACKED, Research)
    except cfg.UnboundName as refused:
        print("cfg.resolve(TRACKED, Research) -> UnboundName:", refused)
    try:
        cfg.over(TRACKED, cfg.given("cell.license", "MIT"), layer="typo")
    except cfg.Undeclared as refused:
        print('cfg.over(TRACKED, cfg.given("cell.license", "MIT"), ...) -> Undeclared:', refused)


if __name__ == "__main__":
    main()
