"""`examples/operated_workflow.py`, the system `docs/operating.md` builds the operating pages from,
run by the commands that page gives, on either engine."""

import io
import json
import runpy
from pathlib import Path
from uuid import uuid4

import pytest
from _office import office_store
from fastapi.testclient import TestClient

from effective import operating
from effective.command import run as run_command
from effective.ops import FORMAT_PARAM, GOVERNANCE_PARAM, ROOT_PARAM
from effective.runs import RunState, RunStatus

EXAMPLE = Path(__file__).parent.parent / "examples" / "operated_workflow.py"
system = runpy.run_path(str(EXAMPLE))

HERE = "http://127.0.0.1:8000"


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
    drawn = ran("run", "graph", listed["task_id"], "--view", "stages").splitlines()
    stages = [one["node"]["key"] for one in map(json.loads, drawn) if one["kind"] == "node"]
    assert stages == ["price it", "get it allowed", "place the order"]

    served = []
    monkeypatch.setattr("effective.serving.uvicorn.run", lambda app, **_: served.append(app))
    assert run_command(system["program"](), ["serve", "--store", url, "--queue", queue]) == 0
    with TestClient(served[0], base_url=HERE) as client:
        client.post("/signin", data={"name": "ops"}, headers={"origin": HERE})
        assert "order 12 of filter" in client.get("/view/run/list").text
        graph = client.get("/view/run/graph", params={"task": listed["task_id"]}).text
    assert "get it allowed" in graph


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


def test_a_run_the_system_did_not_write_has_no_words_and_no_stages():
    for name, params in (("order", {}), ("order", None), ("other", {"item": "a", "count": 1})):
        run = RunStatus(uuid4(), name, RunState.READY, "pending", params=params)
        assert system["described"](run) is None
    with pytest.raises(operating.OutsideView):
        system["stage"]("step;tool:other")
