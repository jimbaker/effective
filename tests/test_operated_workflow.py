"""`examples/operated_workflow.py`, the system `docs/operating.md` builds the operating pages from,
run by the commands that page gives, on either engine."""

import io
import json
import re
import runpy
import sys
from pathlib import Path
from uuid import uuid4

import pytest
from _office import office_store
from fastapi.testclient import TestClient
from test_agentfirm_story import unsaid

from effective import operating, runread, storyread
from effective.command import run as run_command
from effective.ops import FORMAT_PARAM, GOVERNANCE_PARAM, ROOT_PARAM
from effective.runs import RunState, RunStatus

EXAMPLE = Path(__file__).parent.parent / "examples" / "operated_workflow.py"
system = runpy.run_path(str(EXAMPLE))

HERE = "http://127.0.0.1:8000"
GUIDE = Path(__file__).parent.parent / "docs" / "operating.md"


@pytest.fixture(params=["sqlite", "postgres"])
def store(request, tmp_path: Path):
    with office_store(request.param, tmp_path) as opened:
        yield opened


@pytest.mark.spine
def test_an_order_is_priced_allowed_and_placed_and_every_page_says_what_it_is(
    store, capsys, monkeypatch
):
    _engine, url, queue = store
    where = ["--store", url, "--queue", queue, "--format", "jsonl"]

    def ran(*argv: str, stdin: str = "") -> str:
        monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
        assert run_command(system["program"](), [*argv, *where]) == 0
        return capsys.readouterr().out

    params = json.dumps({"run_id": "o-1", "item": "filter", "count": 12})
    ran("run", "start", "order", "--key", "o-1", "--params", params)
    ran("worker", "start", "--until-empty")
    asked = ran("approval", "list")
    assert json.loads(asked)["summary"] == "spend $480 on filter"
    ran("approval", "approve", "-", "--by", "lead", stdin=asked)
    ran("worker", "start", "--until-empty")
    listed = json.loads(ran("run", "list"))
    assert (listed["summary"], listed["state"]) == ("order 12 of filter", "completed")
    assert "order" in {
        row["row"]["kind"]
        for row in map(json.loads, ran("ledger", "show", listed["run_id"]).splitlines())
    }
    drawn = ran("run", "graph", listed["task_id"], "--view", "phases").splitlines()
    phases = [one["node"]["key"] for one in map(json.loads, drawn) if one["kind"] == "node"]
    assert phases == ["price it", "get it allowed", "place the order"]

    served = []
    monkeypatch.setattr("effective.serving.uvicorn.run", lambda app, **_: served.append(app))
    assert run_command(system["program"](), ["serve", "--store", url, "--queue", queue]) == 0
    with TestClient(served[0], base_url=HERE) as client:
        client.post("/login", data={"name": "ops"}, headers={"origin": HERE})
        assert "order 12 of filter" in client.get("/view/run/list").text
        graph = client.get("/view/run/graph", params={"task": listed["task_id"]}).text
    assert "get it allowed" in graph


ASKED = ("Get the order allowed", "A person answers for what is spent")


@pytest.mark.parametrize(
    ("answer", "last", "issues"),
    [
        ("approve", ("Place the order", "done", "confirmed", "The supplier says: placed o-1"), []),
        ("reject", (ASKED[0], "raised", None, None), [ASKED[0]]),
    ],
)
def test_an_order_s_story_says_why_each_part_was_done_and_who_allowed_it(
    store, answer, last, issues
):
    _engine, url, queue = store
    register = system["register"]
    params = {"run_id": "o-1", "item": "filter", "count": 12}
    operating.start(url, register, "order", params, queue=queue)
    operating.work(url, register, queue=queue, until_empty=True)
    operating.decide(url, operating.approvals(url, queue=queue), answer, by="lead", queue=queue)
    operating.work(url, register, queue=queue, until_empty=True)
    (run,) = operating.runs(url, queue=queue)
    with runread.opened(url, queue=queue) as reads:
        assert unsaid(storyread.reading(reads, register, run.task_id).parts) == []

    def told(view):
        found = storyread.told(url, register, run.task_id, queue=queue, view=view)
        assert found is not None
        return found[1:]

    number, price, asked, *_ = steps = told("story")
    assert [(one.step, one.standing, one.outcome) for one in (number, price)] == [
        ("Take the order number", "confirmed", "o-1 is for 12 of filter"),
        ("Ask the supplier's price", "claimed", "$480 for 12 of filter"),
    ]
    assert (asked.step, asked.reason) == ASKED
    assert [(one.by, one.answer) for one in asked.decided] == [("lead", answer)]
    end = steps[-1]
    assert (end.step, end.ended, end.standing, end.outcome) == last
    assert [one.step for one in told("issues")] == issues


class Terminal(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_the_guide_shows_an_order_s_story_as_a_terminal_prints_it(store, monkeypatch):
    _engine, url, queue = store
    register = system["register"]
    params = {"run_id": "o-1", "item": "filter", "count": 12}
    operating.start(url, register, "order", params, queue=queue)
    operating.work(url, register, queue=queue, until_empty=True)
    operating.decide(url, operating.approvals(url, queue=queue), "approve", by="lead", queue=queue)
    operating.work(url, register, queue=queue, until_empty=True)
    (run,) = operating.runs(url, queue=queue)
    monkeypatch.delenv("EFFECTIVE_FORMAT", raising=False)
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.setattr(sys, "stdout", drawn := Terminal())
    asked = ["run", "story", str(run.task_id), "--store", url, "--queue", queue]
    assert run_command(system["program"](), asked) == 0
    printed = re.sub(r"\x1b\[[\d;]*m", "", drawn.getvalue()).replace(str(run.task_id), "TASK_ID")
    (shown,) = re.findall(r"```text\n(order TASK_ID: .*?)\n```", GUIDE.read_text("utf-8"), re.S)
    assert [line.rstrip() for line in printed.strip().splitlines()] == shown.splitlines()


@pytest.mark.parametrize(
    "second",
    [
        {"run_id": "o-1", "item": "hose", "count": 2},
        {"run_id": "o-2", "item": "hose", "count": -1},
    ],
    ids=["another order under one number", "a negative count"],
)
def test_an_order_that_cannot_be_placed_fails_before_anyone_is_asked(store, second):
    _engine, url, queue = store
    register = system["register"]
    first = {"run_id": "o-1", "item": "filter", "count": 12}
    for params in (first, second):
        operating.start(url, register, "order", params, queue=queue)
        operating.work(url, register, queue=queue, until_empty=True)
    assert [run.state for run in operating.runs(url, queue=queue)] == ["failed", "waiting"]
    (asked,) = operating.approvals(url, queue=queue)
    assert asked.run_id == "o-1"


@pytest.mark.parametrize("mark", [GOVERNANCE_PARAM, FORMAT_PARAM, ROOT_PARAM])
def test_a_run_asked_with_a_param_only_the_substrate_writes_is_refused(store, mark):
    """A null governance pin would start the order ungoverned, past the approval it needs."""
    _engine, url, queue = store
    params = json.dumps({"run_id": "o-1", "item": "hose", "count": 2, mark: None})
    argv = ["run", "start", "order", "--params", params, "--store", url, "--queue", queue]
    assert run_command(system["program"](), argv) != 0
    assert operating.runs(url, queue=queue) == []


def test_a_run_the_system_did_not_write_has_no_words_and_no_phases():
    for name, params in (("order", {}), ("order", None), ("other", {"item": "a", "count": 1})):
        run = RunStatus(uuid4(), name, RunState.READY, "pending", params=params)
        assert system["described"](run) is None
    with pytest.raises(operating.OutsideView):
        system["phase"]("step;tool:other")
