"""The framework tracker's config, composed and resolved, with no research run and no service.

    uv run python examples/configured_research.py

It prints three sections, which the README copies between
`<!-- output: examples/configured_research.py#NAME -->` markers:

| section    | what it shows                                                             |
|------------|---------------------------------------------------------------------------|
| `resolved` | one framework's run as the tracker reads it, and the layer that set it    |
| `digest`   | a digest follows the values: another layer setting the same value keeps it |
| `refused`  | the shared config with no framework, and a layer naming a cell not there  |
"""

import json

from effective import config as cfg
from examples.deep_research.settings import Research
from examples.deep_research.tracked import TRACKED, framework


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
