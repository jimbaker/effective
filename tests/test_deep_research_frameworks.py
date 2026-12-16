"""The framework tracker: one config for every framework, the question filled by each, and the
answers lined up in one table."""

from typing import Any

import pytest
from pydantic import ValidationError

from effective import config as cfg
from examples.deep_research import __main__ as research
from examples.deep_research import frameworks
from examples.deep_research.frameworks import comparison, track
from examples.deep_research.runner import Incomplete
from examples.deep_research.settings import SEARCHES, Research
from examples.deep_research.tracked import FRAMEWORKS, TRACKED, framework


def rows(markdown: str) -> list[list[str]]:
    """A markdown table's head and body, each row as its cells' text."""
    lines = markdown.splitlines()
    return [
        [cell.strip() for cell in line.strip("|").split("|")] for line in lines[:1] + lines[2:]
    ]


def test_every_framework_is_asked_the_same_cells_under_its_own_name():
    runs = [cfg.resolve(framework(name), Research) for name in FRAMEWORKS]
    assert [run.question for run in runs] == list(FRAMEWORKS)
    assert all(run.cells == runs[0].cells for run in runs)
    assert cfg.history(framework("DBOS"), "question") == ("DBOS",)


def test_the_shared_config_alone_names_no_framework():
    with pytest.raises(cfg.UnboundName):
        cfg.resolve(TRACKED, Research)


def test_the_shared_config_searches_tavily_and_refuses_a_provider_it_has_no_adapter_for():
    assert cfg.resolve(framework("DBOS"), Research).search == "tavily"
    bing = cfg.over(framework("DBOS"), cfg.given("search", "bing"), layer="typo")
    with pytest.raises(ValidationError, match="search"):
        cfg.resolve(bing, Research)


def test_a_cell_the_steps_ran_out_on_reads_unsettled():
    found = {"license": {"value": "MIT", "sources": ["a", "b"]}, "language": None}
    reports = {"DBOS": {"cells": found, "stopped": "steps"}}
    assert rows(comparison(reports, ["license", "language"]))[1:] == [
        ["DBOS", "MIT", "unsettled", "steps"]
    ]


def test_a_framework_whose_research_fails_or_stops_early_keeps_the_others_rows(tmp_path):
    def investigate(store: Any, asked: Research, answer: Any) -> Any:
        if asked.question == "DBOS":
            raise Incomplete(None)
        found = {cell: {"value": asked.question, "sources": []} for cell in asked.cells}
        stopped = "budget" if asked.question == "Restate" else "settled"
        return {"cells": found, "stopped": stopped}

    def unanswered(run: Research, run_id: str) -> Any:
        return run.model

    configs = [framework(name) for name in ("LangGraph", "DBOS", "Restate")]
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(frameworks, "investigate", investigate)
        reports = track(configs, tmp_path, unanswered)
    assert rows(comparison(reports, ["license"]))[1:] == [
        ["LangGraph", "LangGraph", "settled"],
        ["DBOS", "not finished: the research did not complete: None", "failed"],
        ["Restate", "Restate", "budget"],
    ]


@pytest.fixture
def keys(monkeypatch: pytest.MonkeyPatch) -> None:
    for variable in ("JEV_API_KEY", "TAVILY_API_KEY", "BRAVE_SEARCH_API_KEY"):
        monkeypatch.setenv(variable, "unused")


@pytest.mark.usefixtures("keys")
def test_the_command_researches_each_named_framework_with_the_steps_as_a_layer(
    monkeypatch: pytest.MonkeyPatch, tmp_path, capsys
):
    tracked: list[cfg.Config] = []

    def recorded(configs: Any, root: Any, answer: Any) -> Any:
        tracked.extend(configs)
        return {
            cfg.resolve(c, Research).question: {
                "cells": {
                    cell: {"value": f"{cell} of {cfg.resolve(c, Research).question}"}
                    for cell in cfg.resolve(c, Research).cells
                },
                "stopped": "settled",
            }
            for c in configs
        }

    monkeypatch.setattr(frameworks, "track", recorded)
    argv = ["DBOS", "Restate", "--steps", "2", "--search", "brave", "--dir", str(tmp_path)]
    assert research.main(["track", *argv]) == 0
    assert [cfg.history(c, name) for c in tracked for name in ("steps", "search")] == [
        ("cli",)
    ] * 4
    assert [cfg.resolve(c, Research) for c in tracked] == [
        cfg.resolve(framework(name), Research).model_copy(
            update={"steps": 2, "search": "brave", "searches": 2 * SEARCHES}
        )
        for name in ("DBOS", "Restate")
    ]
    head, *body = rows(capsys.readouterr().out)
    assert body == [
        [name, *(f"{cell} of {name}" for cell in head[1:-1]), "settled"]
        for name in ("DBOS", "Restate")
    ]
    assert head == ["framework", "durable", "language", "license", "maintainer", "stopped"]


@pytest.mark.usefixtures("keys")
@pytest.mark.parametrize(("argv", "cap"), [([], 2 * SEARCHES), (["--searches", "0"], 0)])
def test_the_search_cap_is_the_allowance_per_framework_unless_given(
    monkeypatch: pytest.MonkeyPatch, tmp_path, argv, cap
):
    caps: list[int] = []

    def investigate(store: Any, asked: Research, answer: Any) -> Any:
        caps.append(asked.searches)
        return {"cells": {}, "stopped": "leads"}

    monkeypatch.setattr(frameworks, "investigate", investigate)
    assert research.main(["track", "DBOS", "Restate", "--dir", str(tmp_path), *argv]) == 0
    assert caps == [cap, cap]
