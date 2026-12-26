"""`budget show` and `budget grant`: the runs waiting on a grant of more budget, and the grants
that let them go on, on both engines."""

import io
import json
import sys
from pathlib import Path

import pytest
from _decide import decide
from _html import elements
from _office import office_store
from fastapi.testclient import TestClient

from effective import nouns, operating, runread
from effective.api import ask_llm
from effective.budget import (
    Grant,
    MeasuredBudget,
    budget_grant_name,
    chain_grant_name,
    depth_grant_name,
    round_grant_name,
)
from effective.cli import group
from effective.command import run as run_command
from effective.cost import MeteredInterpreter, Usage
from effective.handlers.durable import DurableHandler
from effective.operating_api import Page, SignedIn, System, api
from effective.parked import answer
from effective.permission import Unregistered

COST = 0.001
"""What each model call of a spending run costs."""


def _three_asks():
    a = yield from ask_llm("ask1", "m1", str)
    b = yield from ask_llm("ask2", "m2", str)
    c = yield from ask_llm("ask3", "m3", str)
    return {"a": a, "b": b, "c": c}


def register_spending(engine) -> None:
    """A workflow of three asks under a ceiling of one and a half asks' cost: the first two spend
    past it, so its run waits on a grant of dollars before the third."""

    @engine.register_task("spend")
    def spending(params, ctx):
        interpreter = MeteredInterpreter(
            llm=lambda _op: ("ans", Usage(prompt_tokens=10, completion_tokens=5, cost=COST)),
            tools=lambda _op: None,
        )
        budget = MeasuredBudget(overall=1.5 * COST, run_id=params["run_id"], on_exhaust="park")
        return DurableHandler(ctx, interpreter, budget=budget).run(_three_asks)


@pytest.fixture(params=["sqlite", "postgres"])
def store(request, tmp_path: Path):
    """A store holding one run waiting on a grant of dollars: the engine, the URL, the queue."""
    with office_store(request.param, tmp_path) as (engine, url, queue):
        operating.start(url, register_spending, "spend", {"run_id": "r-spend"}, queue=queue)
        operating.work(url, register_spending, queue=queue, until_empty=True)
        yield engine, url, queue


def budget(argv, capsys, monkeypatch, stdin: str = "") -> tuple[int, list[dict]]:
    """The `budget` commands run on `argv` with `stdin`: the exit code, and the records written."""
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    code = run_command(group("budget", **nouns.commands(register_spending)), argv)
    return code, [json.loads(line) for line in capsys.readouterr().out.splitlines() if line]


def test_budget_show_lists_a_run_waiting_on_dollars(store):
    _, url, queue = store
    (asked,) = operating.budget_requests(url, queue=queue)
    with runread.opened(url, queue=queue) as reads:
        (parked,) = reads.parks()
    assert (asked.workflow, asked.run_id, asked.axis) == ("spend", "r-spend", "dollars")
    assert asked.since == parked.parked_since


@pytest.mark.spine
def test_budget_show_piped_to_budget_grant_lets_the_run_finish(store, capsys, monkeypatch):
    _, url, queue = store
    where = ["--store", url, "--queue", queue, "--format", "jsonl"]
    _, requests = budget(["budget", "show", *where], capsys, monkeypatch)
    assert [request["kind"] for request in requests] == ["budget-request"]
    stream = "".join(json.dumps(request) + "\n" for request in requests)
    granting = ["budget", "grant", "-", "--by", "controller", "--add-dollars", "0.01", *where]
    code, (granted,) = budget(granting, capsys, monkeypatch, stream)
    assert (code, granted["took_effect"], granted["grant"]["add_dollars"]) == (0, True, 0.01)
    operating.work(url, register_spending, queue=queue, until_empty=True)
    assert operating.queue_counts(url, queue=queue).runs == {"completed": 1}
    code, _ = budget(granting, capsys, monkeypatch, stream)
    assert code == 2


@pytest.mark.parametrize(
    "flags",
    [
        [],
        ["--add-dollars", "-1"],
        ["--add-dollars", "0.01", "--by", ""],
        ["--add-depth", "1"],
    ],
    ids=["nothing to grant", "a negative grant", "no one granting", "a grant of another axis"],
)
def test_a_grant_that_names_no_grant_or_no_one_is_refused_and_the_run_waits(
    store, capsys, monkeypatch, flags
):
    _, url, queue = store
    (asked,) = operating.budget_requests(url, queue=queue)
    argv = ["budget", "grant", str(asked.task_id), "--by", "controller", *flags]
    code, _ = budget([*argv, "--store", url, "--queue", queue], capsys, monkeypatch)
    assert code == 2
    assert operating.budget_requests(url, queue=queue) == [asked]


@pytest.mark.parametrize("frame", ["", "q;", "gather:0,0;"], ids=["plain", "scoped", "gathered"])
@pytest.mark.parametrize(
    ("named", "axis"),
    [
        (budget_grant_name("r", 0), "dollars"),
        (depth_grant_name("r", generation=0, depth=1), "depth"),
        (chain_grant_name("r", 0), "generations"),
        (round_grant_name("r", generation=0, rounds=2), "rounds"),
    ],
)
def test_a_park_s_name_says_the_axis_it_asks_and_the_run_whatever_frames_enclose_it(
    frame, named, axis
):
    assert operating._grant_requested(f"{frame}{named.stored()}") == (axis, "r")


@pytest.mark.parametrize("name", ["approve:r,0", "q;event"], ids=["an approval", "an event"])
def test_a_park_that_asks_no_grant_names_no_axis(name):
    assert operating._grant_requested(name) is None


def test_a_batch_refused_partway_names_the_grants_that_stand(store, monkeypatch):
    _, url, queue = store
    operating.start(url, register_spending, "spend", {"run_id": "r-again"}, queue=queue)
    operating.work(url, register_spending, queue=queue, until_empty=True)
    first, second = operating.budget_requests(url, queue=queue)
    delivered = []

    def refusing_the_second(app, park, payload, *, by):
        if delivered:
            raise Unregistered(str(by), 1)
        delivered.append(park.wake_event)
        return answer(app, park, payload, by=by)

    monkeypatch.setattr(operating, "answer", refusing_the_second)
    granted = Grant(add_dollars=0.01)
    with pytest.raises(operating.PartlyDecided) as partly:
        operating.grant(url, [first, second], granted, by="controller", queue=queue)
    assert [g.task_id for g in partly.value.given] == [first.task_id]
    assert operating.budget_requests(url, queue=queue) == [second]


def test_a_batch_holding_a_run_that_moved_on_is_refused_whole(store):
    _, url, queue = store
    operating.start(url, register_spending, "spend", {"run_id": "r-again"}, queue=queue)
    operating.work(url, register_spending, queue=queue, until_empty=True)
    live, moved = operating.budget_requests(url, queue=queue)
    operating.cancel(url, moved.task_id, queue=queue)
    with pytest.raises(operating.NotWaiting):
        operating.grant(url, [live, moved], Grant(add_dollars=0.01), by="c", queue=queue)
    assert operating.budget_requests(url, queue=queue) == [live]


def test_a_budget_request_whose_axis_its_park_does_not_ask_is_refused_and_every_run_waits(store):
    _, url, queue = store
    operating.start(url, register_spending, "spend", {"run_id": "r-again"}, queue=queue)
    operating.work(url, register_spending, queue=queue, until_empty=True)
    held = operating.budget_requests(url, queue=queue)
    forged = [held[0], held[1].model_copy(update={"axis": "depth"})]
    with pytest.raises(operating.NotABudgetRequest):
        operating.grant(url, forged, Grant(add_dollars=0.01, add_depth=1), by="c", queue=queue)
    assert operating.budget_requests(url, queue=queue) == held


def pages(url: str, queue: str) -> TestClient:
    """The operating pages over the store, and one of a system's own, as the cfo sees them."""
    cfo = SignedIn("cfo", frozenset())
    desk = Page("/desk", "Desk", lambda _visit: t"<p>decide here</p>", needs=())
    system = System(pages=(desk,))
    return TestClient(
        api(
            url,
            queue=queue,
            authenticate=lambda _request: cfo,
            grants=None,
            resume=lambda: operating.work(url, register_spending, queue=queue, until_empty=True),
            system=system,
        )
    )


@pytest.mark.parametrize(
    ("answer", "asks", "says", "told"),
    [
        ({"add_dollars": "5"}, "Grant this budget request?", "Add dollars: 5", "grant"),
        ({"stop": "true"}, "Refuse this budget request?", "Stop: true", "refusal"),
    ],
    ids=["more budget", "a stop"],
)
def test_a_page_asks_about_the_answer_to_a_budget_request_before_it_is_given(
    store, answer, asks, says, told
):
    _, url, queue = store
    client = pages(url, queue)
    (wanted,) = operating.budget_requests(url, queue=queue)
    sent = {"record": wanted.model_dump_json(), "back": "/desk", **answer}
    asked = client.post("/view/budget/grant", data=sent).text
    assert elements(asked, "h1")[0].text == asks
    assert "more dollars for spend r-spend" in elements(asked, "ul")[0].text
    assert says in asked
    assert operating.budget_requests(url, queue=queue) == [wanted]
    decide(client, "/view/budget/grant", sent)
    assert f"Your {told} is recorded: more dollars for spend r-spend" in client.get("/desk").text
    assert operating.budget_requests(url, queue=queue) == []


def test_a_page_asks_nothing_about_a_grant_of_nothing(store):
    _, url, queue = store
    (wanted,) = operating.budget_requests(url, queue=queue)
    refused = pages(url, queue).post(
        "/view/budget/grant", data={"record": wanted.model_dump_json(), "add_dollars": ""}
    )
    assert refused.status_code == 422
    assert "give an amount to add" in refused.text
