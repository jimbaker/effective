"""The deep-research example against a fictional world: the Kestrel probe, on `.example` hosts.

Predicted from `PAGES` and `READS` before the rows ran:

| the claim                                         | the number or answer                       |
|---------------------------------------------------|--------------------------------------------|
| the first step leaves `launch` contested          | 2031 on news, 2029 on blog                 |
| the first step settles `operator`                 | agency and news agree                      |
| the second step settles `launch`                  | wiki is the second host for 2031           |
| the run stops when every cell is settled          | after two steps, with leads still queued   |
| a claim whose quote is not on its page            | proposed in the report, cited by no cell   |
| one step only                                     | `launch` unsettled, `operator` settled     |
| one query suggested for two cells in one step     | two leads, and the run completes           |
| both cells quoted only by news after one step     | second-source searches away from news next |
"""

import hashlib
import json
import re
import sqlite3
from contextlib import closing, suppress
from dataclasses import asdict
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from _shapes import Shape, run, sweep
from pydantic import ValidationError

from effective import config as cfg
from effective.api import Effect, ask_llm
from effective.cache import Answerable, Cache, FileStore
from effective.cost import FORMAT_PARAM, NEWEST_FORMAT, MeteredInterpreter, Usage
from effective.domain import AskLLM, CallTool, DomainOp, Judge
from effective.engines import sqlite as sqlite_engine
from effective.engines.sqlite import SqliteApp
from effective.govern import BudgetRefused
from effective.handlers.base import step_key
from effective.interpreters.web import (
    Fetched,
    NotHeld,
    Page,
    Searched,
    brave_url,
    tavily_request,
)
from effective.search import Round
from effective.spend import TokenBudgetExhausted
from effective.telemetry import otlp_jsonl_sink, traced
from examples.deep_research import __main__ as command
from examples.deep_research import reconcile as reconcile_command
from examples.deep_research import runner
from examples.deep_research.judging import Support
from examples.deep_research.kestrel import (
    AGENCY,
    ANSWER,
    BLOG,
    CELLS,
    LAUNCH_SEED,
    NEWS,
    OFF_THE_PAGE,
    OPERATOR_SEED,
    PAGES,
    PRICE,
    QUESTION,
    READS,
    SUGGESTED,
    SUPPORTED,
    WIKI,
    Reconciling,
    World,
    html_page,
    interpreter,
    refutes,
)
from examples.deep_research.report import (
    RECORDS,
    STOPS,
    kept,
    kept_record,
    record,
    recorded,
    summary,
)
from examples.deep_research.research import PAGES as PAGES_READ
from examples.deep_research.research import (
    Cited,
    Claim,
    Evidence,
    Finding,
    Lead,
    Read,
    act,
    alone,
    contested,
    into_evidence,
    read,
    research,
    settled_cells,
)
from examples.deep_research.runner import Unset
from examples.deep_research.settings import Research, Unnamed, Unpaired, asking, cells_of

REPORT = {
    "cells": ANSWER,
    "claims": [
        {
            **claim.model_dump(),
            "url": url,
            "located": (url, claim.quote) not in OFF_THE_PAGE,
            "support": None,
        }
        for url in (BLOG, NEWS, AGENCY, WIKI)
        for claim in READS[url].claims
    ],
    "stopped": "settled",
}
"""The whole report: the settled cells, every claim read, in step order and within a step by lead
and page, and why the run stopped. The blog and news pages are the first step's, the agency's and
wiki's the second's. The blog's operator claim is there, marked as not on its page."""


def investigate(_run_id: str) -> Effect[dict[str, Any]]:
    return (yield from research(QUESTION, CELLS))


RESEARCH = Shape(spellings={"frontier": investigate}, domain=World, answer=lambda: REPORT)


def test_the_research_settles_every_cell_with_two_hosts(backend):
    outcome = run(backend, investigate, World())
    assert outcome.snap.result == REPORT


def test_a_contested_cell_sends_a_refuting_search(backend):
    world = World()
    run(backend, investigate, world)
    assert set(world.searched[:2]) == {LAUNCH_SEED, OPERATOR_SEED}
    assert len(world.searched) == 4
    assert SUGGESTED in world.searched[2:]
    assert any(refutes(query) for query in world.searched[2:])


def test_one_step_leaves_the_contested_cell_unsettled(backend):
    def hurried(_run_id: str) -> Effect[dict[str, Any]]:
        return (yield from research(QUESTION, CELLS, steps=1))["cells"]

    outcome = run(backend, hurried, World())
    assert outcome.snap.result == {"launch": None, "operator": ANSWER["operator"]}


def test_a_claim_quoting_words_not_on_its_page_is_dropped(backend):
    def blog(_run_id: str) -> Effect[list[Any]]:
        page = html_page(BLOG, PAGES[BLOG])
        finding = yield from read(QUESTION, CELLS, Lead("launch", LAUNCH_SEED), page)
        return [[claim.cell, claim.value] for claim in finding.claims]

    outcome = run(backend, blog, World())
    assert outcome.snap.result == [["launch", "2029"]]


def test_a_claim_read_twice_is_proposed_once_and_each_quote_of_it_apart(backend):
    """Two quotes of one value on one page are two claims; the same claim read again is one."""
    first = Claim(cell="launch", value="2031", quote="Launched: 2031")
    second = Claim(cell="launch", value="2031", quote="Kestrel is a survey probe")

    class Twice(World):
        def run(self, op: DomainOp[Any]) -> Any:
            match op:
                case AskLLM():
                    return Read(claims=[first, second, first], leads=[])
            return super().run(op)

    def one_lead(_run_id: str) -> Effect[list[list[str]]]:
        finding = yield from act(QUESTION, CELLS, Lead("launch", LAUNCH_SEED))
        return [[p.url, p.quote] for p in finding.proposed]

    urls = World().urls(LAUNCH_SEED)[:PAGES_READ]
    expected = [[url, claim.quote] for url in urls for claim in (first, second)]
    assert run(backend, one_lead, Twice()).snap.result == expected


def test_a_crash_after_every_step_converges(backend):
    sweep(backend, RESEARCH, "frontier")


def away_from_news(query: str, names: str) -> bool:
    """A search that leaves out news.example and names `names`."""
    return "-site:news.example" in query and names in query.lower()


class Lonely(World):
    """Both seeds find only the news page, and only a search away from it finds another host."""

    def urls(self, query: str) -> list[str]:
        if query in (LAUNCH_SEED, OPERATOR_SEED):
            return [NEWS]
        if away_from_news(query, "2031"):
            return [WIKI]
        if away_from_news(query, "orbital survey agency"):
            return [AGENCY]
        return []


def test_a_cell_one_host_quotes_sends_a_search_away_from_that_host(backend):
    """A step's searches run concurrently on a durable engine, so the assertions read which
    searches were sent, in any order within a step."""
    world = Lonely()
    outcome = run(backend, investigate, world)
    assert set(world.searched[:2]) == {LAUNCH_SEED, OPERATOR_SEED}
    assert any(away_from_news(query, "2031") for query in world.searched[2:])
    assert any(away_from_news(query, "orbital survey agency") for query in world.searched[2:])
    assert outcome.snap.result["cells"] == {
        "launch": {"value": "2031", "sources": [NEWS, WIKI]},
        "operator": {"value": "orbital survey agency", "sources": [AGENCY, NEWS]},
    }


class Reader(World):
    """A reader that reports one claim, whatever the page."""

    def __init__(self, claim: Claim) -> None:
        super().__init__()
        self.claim = claim

    def run(self, op: DomainOp[Any]) -> Any:
        match op:
            case AskLLM():
                return Read(claims=[self.claim], leads=[])
        return super().run(op)


@pytest.mark.parametrize(
    ("quote", "kept", "located"),
    [
        ("Launched: 2031", True, True),
        ("Kestrel is a survey probe", False, True),
        ("Kestrel is a survey probe. ... Launched: 2031", True, True),
        ("Launched: 2031 ... Kestrel is a survey probe", False, False),
    ],
    ids=["states the value", "names no value", "elided, in order", "elided, out of order"],
)
def test_a_claim_is_kept_when_its_quote_states_the_value_on_the_page(
    backend, quote, kept, located
):
    """A claim its quote does not carry is still proposed, with that quote, its page, and whether
    the quote is on the page."""
    claim = Claim(cell="launch", value="2031", quote=quote)

    def wiki(_run_id: str) -> Effect[list[Any]]:
        page = html_page(WIKI, PAGES[WIKI])
        finding = yield from read(QUESTION, CELLS, Lead("launch", LAUNCH_SEED), page)
        return [len(finding.claims), [asdict(p) for p in finding.proposed]]

    outcome = run(backend, wiki, Reader(claim))
    proposed = {
        "cell": "launch",
        "value": "2031",
        "quote": quote,
        "url": WIKI,
        "located": located,
        "support": None,
    }
    assert outcome.snap.result == [int(kept), [proposed]]


def test_a_page_reached_through_a_redirect_is_cited_where_it_answered(backend):
    """A mirror that redirects to the news page is the news page, so its claim and the news
    page's own are one host, and `launch` is not settled by them."""
    mirror = "https://mirror.example/kestrel"

    class Mirrored(World):
        def run(self, op: DomainOp[Any]) -> Any:
            match op:
                case AskLLM():
                    return READS[NEWS]
            return super().run(op)

    def redirected(_run_id: str) -> Effect[list[Any]]:
        page = Page(code=200, content_type="text/html", text=PAGES[NEWS], final=NEWS)
        lead = Lead("launch", LAUNCH_SEED)
        finding = yield from read(QUESTION, CELLS, lead, Fetched.of(mirror, page))
        cited = [(c.cell, c.value, c.url) for c in finding.claims]
        settled = settled_cells(evidence(*cited, ("launch", "2031", NEWS)))
        return [
            sorted({c.url for c in finding.claims}),
            sorted({p.url for p in finding.proposed}),
            sorted(settled),
        ]

    assert run(backend, redirected, Mirrored()).snap.result == [[NEWS], [NEWS], []]


@pytest.mark.parametrize(
    ("quote", "value", "kept"),
    [
        ("Yesterday it launched.", "launched", True),
        ("Yesterday it launched.", "it launched", True),
        ("Yesterday it launched.", "yes", False),
        ("Yesterday it launched.", "launch", False),
        ("Released as 3.14, on time.", "3.14", True),
        ("Python 3.14.2 is out.", "3.14", False),
        ("Released 3/14.", "3.14", False),
        ("Written in C.", "C++", False),
        ("Written in C++.", "C", False),
        ("The operator is ++.", "++", True),
        ("Temperature: 30.", "-30", False),
        ("The library is MIT-licensed.", "MIT", True),
        ("Licensed under Apache-2.0.", "Apache-2.0", True),
        ("The limit is 30.", "<30", False),
        ("The limit is 30.", ">30", False),
        ("The flag is true.", "!true", False),
        ("The numbers are 10 30.", "10-30", False),
        ("Pages 10-30, then more.", "10-30", True),
        ("Price: €30,000.", "$30,000", False),
        ("Written in Node JS.", "Node.js", False),
        (
            "built by LangChain Inc, the creators of LangChain",
            "LangChain Inc (the creators of LangChain)",
            True,
        ),
        ("Jose\u0301 maintains it.", "Jos\u00e9", True),
    ],
    ids=[
        "a word",
        "words in order",
        "inside a word",
        "a word's prefix",
        "a version before a comma",
        "a version's prefix",
        "a different separator",
        "a symbol the quote lacks",
        "a symbol the value lacks",
        "symbols alone",
        "a sign the quote lacks",
        "a word in a hyphenated compound",
        "a hyphenated value",
        "less than",
        "greater than",
        "a negation",
        "a range split",
        "a range",
        "another currency",
        "a dot the quote lacks",
        "prose punctuation between words",
        "composed and decomposed accents",
    ],
)
def test_a_quote_states_a_value_only_as_whole_tokens(backend, quote, value, kept):
    """A token is text between spaces or a hyphen joining two letters, trimmed of opening marks at
    its start and closing marks at its end; the value's tokens must be a run of the quote's."""
    claim = Claim(cell="launch", value=value, quote=quote)

    def page(_run_id: str) -> Effect[int]:
        fetched = html_page(WIKI, quote)
        finding = yield from read(QUESTION, CELLS, Lead("launch", LAUNCH_SEED), fetched)
        return len(finding.claims)

    assert run(backend, page, Reader(claim)).snap.result == int(kept)


def test_a_quote_matches_a_page_whose_markup_left_a_space_before_punctuation(backend):
    """Extraction across a code element reads `3.14 , which`; the reader quotes `3.14, which`."""
    claim = Claim(cell="launch", value="2031", quote="It launched in 2031, on time.")

    def split(_run_id: str) -> Effect[int]:
        page = html_page(WIKI, "It launched in 2031 , on time .")
        finding = yield from read(QUESTION, CELLS, Lead("launch", LAUNCH_SEED), page)
        return len(finding.claims)

    assert run(backend, split, Reader(claim)).snap.result == 1


def evidence(*cited: tuple[str, str, str]) -> Evidence:
    return Evidence(QUESTION, CELLS, cited=tuple(Cited(*claim) for claim in cited))


def test_a_value_two_hosts_quote_settles_its_cell_against_one_rival():
    found = evidence(("launch", "2031", NEWS), ("launch", "2031", WIKI), ("launch", "2029", BLOG))
    assert settled_cells(found) == {"launch"}
    assert contested(found) == {}


def test_two_values_with_equal_support_leave_the_cell_contested():
    found = evidence(
        ("launch", "2031", NEWS),
        ("launch", "2031", WIKI),
        ("launch", "2029", BLOG),
        ("launch", "2029", AGENCY),
    )
    assert settled_cells(found) == set()
    assert contested(found) == {"launch": ["2029", "2031"]}


def test_a_cell_is_alone_with_one_value_on_too_few_hosts():
    one = evidence(("launch", "2031", NEWS), ("operator", "Orbital Survey Agency", NEWS))
    two = evidence(("launch", "2031", NEWS), ("launch", "2031", WIKI))
    rival = evidence(("launch", "2031", NEWS), ("launch", "2029", BLOG))
    assert alone(one) == {
        "launch": ("2031", {"news.example"}),
        "operator": ("orbital survey agency", {"news.example"}),
    }
    assert alone(two) == {}
    assert alone(rival) == {}


def test_one_host_quoting_a_value_twice_is_one_host():
    found = evidence(("launch", "2031", NEWS), ("launch", "2031.", NEWS))
    assert settled_cells(found) == set()


@pytest.fixture
def keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every key a command checks for, set to a value no service accepts."""
    for variable in ("JEV_API_KEY", "TAVILY_API_KEY", "BRAVE_SEARCH_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.setenv(variable, "unused")


ASKED = cfg.resolve(asking(QUESTION, CELLS), Research)
"""The Kestrel research with every default setting."""


def asked(**settings: Any) -> Research:
    """`ASKED` with `settings` changed."""
    return ASKED.model_copy(update=settings)


def answering(world: World) -> MeteredInterpreter:
    return MeteredInterpreter(
        llm=lambda op: (world.run(op), Usage()),
        tools=world.run,
        judge=lambda op: (world.run(op), Usage()),
    )


def test_the_command_runs_the_research_as_one_durable_task(tmp_path):
    report = runner.investigate(tmp_path / "runs.db", ASKED, lambda *_: answering(World()))
    assert report["cells"] == ANSWER


@pytest.mark.parametrize(
    ("settings", "stop", "settled"),
    [
        ({}, "settled", {"launch", "operator"}),
        ({"steps": 1}, "steps", {"operator"}),
        ({"until_settled": False, "steps": 20}, "leads", {"launch", "operator"}),
        ({"budget": 0.0}, "budget", set()),
        ({"budget": 2 * PRICE, "steps": 1}, "budget", {"operator"}),
    ],
    ids=["settled", "out of steps", "out of leads", "refused reading", "refused scoring"],
)
def test_a_report_says_why_its_run_stopped_and_keeps_what_it_found(
    tmp_path, settings, stop, settled
):
    """At no dollars the first step's reads are refused. At two answers' worth its four reads
    finish, each admitted while its share of the two is unspent, and the scores after them are
    refused: the operator cell the reads settled stays settled. That step is also the last, so
    the steps ran out as well, and the report names the refusal."""
    report = runner.investigate(
        tmp_path / "runs.db", asked(**settings), lambda *_: interpreter(Reconciling(), PRICE)
    )
    assert report["stopped"] == stop
    assert {cell for cell, found in report["cells"].items() if found} == settled


def test_a_judgment_its_share_refuses_leaves_its_claim_kept_and_unjudged(tmp_path):
    """At two answers' worth each of the first step's four reads has half an answer to spend: its
    read is admitted, and the judgments that split what the read left are refused. The reads'
    claims stay, unjudged, and the run stops for the budget."""
    world = Reconciling()
    answer = interpreter(world, PRICE)
    report = runner.investigate(
        tmp_path / "runs.db", asked(budget=2 * PRICE, reconcile="gpt-6-luna"), lambda *_: answer
    )
    assert report["stopped"] == "budget"
    assert report["claims"]
    assert all(claim["support"] is None for claim in report["claims"])
    assert world.judged == []


def capping(world: World, service: str, allowed: int) -> MeteredInterpreter:
    """`world` answering, with `service`'s cap (`search`, `read` or `judge`) refusing every call
    after its first `allowed`."""
    calls = [0]

    def capped(answer: Any) -> Any:
        def call(op: Any) -> Any:
            calls[0] += 1
            if calls[0] > allowed:
                raise TokenBudgetExhausted(allowed, allowed, Path(service))
            return answer(op)

        return call

    def answered(op: Any) -> tuple[Any, Usage]:
        return world.run(op), Usage()

    def tools(op: CallTool[Any]) -> Any:
        return (capped(world.run) if op.name == service else world.run)(op)

    return MeteredInterpreter(
        llm=capped(answered) if service == "read" else answered,
        tools=tools,
        judge=capped(answered) if service == "judge" else answered,
    )


@pytest.mark.parametrize(
    ("service", "allowed", "found"),
    [
        ("search", 0, {}),
        ("search", 2, {"operator": ANSWER["operator"]}),
        ("read", 0, {}),
        ("judge", 0, {"operator": ANSWER["operator"]}),
    ],
)
def test_a_service_whose_cap_runs_out_stops_the_run_with_what_it_found(
    tmp_path, service, allowed, found
):
    report = runner.investigate(
        tmp_path / "runs.db", ASKED, lambda *_: capping(World(), service, allowed)
    )
    assert report["stopped"] == "budget"
    assert {cell: value for cell, value in report["cells"].items() if value} == found


@pytest.mark.parametrize("service", ["search", "read", "judge"])
def test_a_record_names_the_cap_that_refused_its_run(tmp_path, service):
    answer = capping(World(), service, 0)
    runner.investigate(tmp_path / "runs.db", ASKED, lambda *_: answer, "r")
    refused = TokenBudgetExhausted(0, 0, Path(service))
    assert kept_record(tmp_path, "r")["refused"] == str(refused)


@pytest.mark.parametrize(("budget", "refused"), [(0.0, "budget"), (1.0, None)])
def test_a_record_names_the_dollar_budget_when_it_refused_the_run(tmp_path, budget, refused):
    runner.investigate(
        tmp_path / "runs.db",
        asked(budget=budget),
        lambda *_: interpreter(Reconciling(), PRICE),
        "r",
    )
    assert kept_record(tmp_path, "r")["refused"] == refused


def test_a_record_names_the_budget_whose_refusal_stopped_the_run(tmp_path):
    """A cap refuses the first read and the workflow goes on; the second read spends past the
    dollar budget, which refuses the third, and that refusal stops the run."""
    ledger = Path("read")

    def answer(op: Any) -> tuple[Any, Usage]:
        if op.messages == "first":
            raise TokenBudgetExhausted(0, 0, ledger)
        return "read", Usage(cost=0.25)

    def workflow() -> Effect[dict[str, Any]]:
        for asked_for in ("first", "second", "third"):
            with suppress(BudgetRefused):
                yield from ask_llm(asked_for, asked_for, str)
        return {"cells": {}, "stopped": "budget"}

    recording = partial(record, "r", "probe", {"cells": {}, "budget": 0.20})
    with closing(SqliteApp(str(tmp_path / "runs.db"))) as app:

        @app.register_task("probe")
        def task(_params: Any, ctx: Any) -> Any:
            domain = MeteredInterpreter(llm=answer, tools=answer, judge=answer)
            return runner.governed(ctx, tmp_path, "r", 0.20, lambda: domain, workflow, recording)

        ended = app.run_until_result(app.spawn("probe", {}, max_attempts=1))
    assert getattr(ended, "state", None) == "completed"
    assert kept_record(tmp_path, "r")["refused"] == "budget"


def test_a_run_refused_its_scores_keeps_all_its_reads_found(tmp_path):
    """A one-step run refused its scores reports the cells and claims a one-step run reports
    under a budget that admits every score."""

    def reported(name: str, **settings: Any) -> dict[str, Any]:
        world = interpreter(Reconciling(), PRICE)
        return runner.investigate(tmp_path / name, asked(steps=1, **settings), lambda *_: world)

    refused, free = reported("refused.db", budget=2 * PRICE), reported("free.db")
    assert (refused["stopped"], free["stopped"]) == ("budget", "steps")
    assert refused | {"stopped": "steps", "refused": None} == free


@pytest.mark.parametrize("budget", ["-1", "nan", "inf"])
def test_a_budget_that_is_not_a_finite_amount_is_refused(budget):
    assert command.main(["demo", "--budget", budget]) == 2


class Offline(World):
    def run(self, op: DomainOp[Any]) -> Any:
        raise ConnectionError("the search is down")


def test_a_research_that_fails_says_so_and_keeps_its_record(tmp_path):
    with pytest.raises(RuntimeError, match="did not complete"):
        runner.investigate(tmp_path / "runs.db", ASKED, lambda *_: answering(Offline()), "down")
    run = kept_record(tmp_path, "down")
    assert (run["stopped"], run["failure"], run["settled"]) == (
        "failed",
        "the search is down",
        None,
    )


@pytest.mark.usefixtures("keys")
def test_the_command_prints_the_whole_report_as_json(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(command, "live", lambda root, asked, **_: answering(World()))
    argv = ["run", QUESTION, *(f"{n}={asks}" for n, asks in CELLS.items()), "--dir", str(tmp_path)]
    assert command.main([*argv, "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out)["cells"] == ANSWER


def test_a_cell_names_what_it_asks():
    assert cells_of(["launch=the year it launched", "operator=who runs it"]) == {
        "launch": "the year it launched",
        "operator": "who runs it",
    }


@pytest.mark.parametrize("pair", ["launch", "=the year", "launch="])
def test_a_cell_without_a_name_or_a_question_is_refused(pair):
    with pytest.raises(Unpaired, match="name="):
        cells_of([pair])


@pytest.mark.parametrize(
    ("held", "search", "missing"),
    [
        (False, "brave", "BRAVE_SEARCH_API_KEY"),
        (False, "tavily", "TAVILY_API_KEY"),
        (True, "tavily", "JEV_API_KEY"),
    ],
)
def test_a_live_run_without_its_keys_stops_before_it_starts(
    monkeypatch, tmp_path, held, search, missing
):
    for variable in ("BRAVE_SEARCH_API_KEY", "TAVILY_API_KEY", "JEV_API_KEY"):
        monkeypatch.delenv(variable, raising=False)
    with pytest.raises(runner.Unset, match=missing):
        runner.live(tmp_path, asked(held=held, search=search))


def test_a_held_run_refuses_a_search_nobody_kept(monkeypatch, tmp_path):
    monkeypatch.setenv("JEV_API_KEY", "jev")
    answer = runner.live(tmp_path, asked(held=True))
    with pytest.raises(NotHeld):
        answer.run(CallTool(name="search", args={"queries": ["q"]}, result_schema=Searched))


@pytest.mark.parametrize(
    ("search", "variable", "name", "kept"),
    [
        (
            "brave",
            "BRAVE_SEARCH_API_KEY",
            brave_url("q", 10),
            {"web": {"results": [{"title": "Kestrel", "url": NEWS}]}},
        ),
        (
            "tavily",
            "TAVILY_API_KEY",
            tavily_request("q", 10),
            {"results": [{"title": "Kestrel", "url": NEWS, "content": ""}]},
        ),
    ],
)
def test_a_live_run_serves_a_kept_search_without_sending(
    monkeypatch, tmp_path, search, variable, name, kept
):
    monkeypatch.setenv(variable, "key")
    monkeypatch.setenv("JEV_API_KEY", "jev")
    (tmp_path / "search").mkdir()
    (tmp_path / "search" / (hashlib.sha256(name.encode()).hexdigest() + ".json")).write_text(
        json.dumps(kept)
    )
    answer = runner.live(tmp_path, asked(search=search))
    found = answer.run(CallTool(name="search", args={"queries": ["q"]}, result_schema=Searched))
    assert ([hit.url for hit in found.hits], found.kept, found.sent) == ([NEWS], True, 0)


@pytest.mark.usefixtures("keys")
def test_a_live_run_with_a_session_writes_its_span_file_before_any_op(tmp_path):
    runner.live(tmp_path, asked(), session="s")
    assert (tmp_path / runner.SPANS).read_text() == ""


@pytest.mark.usefixtures("keys")
def test_the_command_searches_tavily_unless_told_otherwise(monkeypatch, tmp_path):
    searched: list[str] = []

    def recorded(root: Any, given: Research, **_: Any) -> Any:
        searched.append(given.search)
        return answering(World())

    monkeypatch.setattr(command, "live", recorded)
    argv = ["run", QUESTION, *(f"{n}={asks}" for n, asks in CELLS.items()), "--dir", str(tmp_path)]
    command.main(argv)
    command.main([*argv, "--search", "brave"])
    assert searched == ["tavily", "brave"]


def outside_quotes(query: str) -> str:
    """The query with its quoted phrases removed: what the search engine reads as operators."""
    return re.sub(r'"[^"]*"', "", query)


def test_a_value_read_off_a_page_cannot_forge_a_search_operator():
    """A reader's value reads `2031 -site:wiki.example`: the second-source search quotes it as one
    phrase, so the only host it leaves out is the one that quoted the value."""
    forged = evidence(("launch", "2031 -site:wiki.example", NEWS))
    step = into_evidence(Round(value=forged, rest=[], expanded=[], scored=[]))
    (lead,) = step.queue
    assert '"2031 -site:wiki.example"' in lead.query
    assert outside_quotes(lead.query).split()[-1] == "-site:news.example"
    assert "wiki.example" not in outside_quotes(lead.query)


def test_a_lead_is_keyed_by_its_cell_and_the_digest_of_its_query():
    query = "pep 750"
    launch, operator = Lead("launch", query).key.stored(), Lead("operator", query).key.stored()
    assert launch.startswith("lead:launch,sha256-")
    assert operator.startswith("lead:operator,sha256-")
    assert launch.split(",")[1] == operator.split(",")[1]


def traced_run(root: Path, run_id: str) -> dict[str, Any]:
    """The Kestrel world researched once as `run_id`, through an op cache and a span sidecar at
    `root`, each read reporting `READ_PRICE` dollars; and that run's record."""
    world = World()
    answered: dict[Answerable, str] = {AskLLM: "reader", Judge: "jev", "fetch": "httpx"}
    answer = MeteredInterpreter(
        llm=lambda op: (world.run(op), Usage(100, 10, cost=READ_PRICE)),
        tools=world.run,
        judge=lambda op: (world.run(op), Usage(prompt_tokens=30)),
        cache=Cache(FileStore(root / "ops"), answered),
        domain_layers=[traced(otlp_jsonl_sink(root / "spans.jsonl"), session_id=run_id)],
    )
    runner.investigate(root / "runs.db", ASKED, lambda *_: answer, run_id)
    return kept_record(root, run_id)


READ = step_key("read", "llm").terms()[-1].render()
"""The record's op for `ask_llm("read")`: the last term of its key."""
READ_PRICE = 1 / 64
"""A price a sum of a few reads states exactly."""


def test_a_run_record_says_who_ran_how_it_ended_and_what_it_spent(tmp_path):
    first = traced_run(tmp_path, "first")
    reads = first["ops"][READ]["asked"] - first["ops"][READ]["cached"]
    assert {k: first[k] for k in ("run", "task", "settings", "stopped", "settled", "cells")} == {
        "run": "first",
        "task": runner.task_name(ASKED),
        "settings": ASKED.model_dump(mode="json"),
        "stopped": "settled",
        "settled": len(CELLS),
        "cells": len(CELLS),
    }
    assert (first["cost"], first["budget"]) == (reads * READ_PRICE, ASKED.budget)
    spans = runner.spans_of(tmp_path, "first")
    longest = max(span["endTimeUnixNano"] - span["startTimeUnixNano"] for span in spans) / 1e9
    assert 0 < longest <= first["seconds"]


def test_a_run_answered_from_the_cache_counts_each_op_as_kept_and_spends_nothing(tmp_path):
    traced_run(tmp_path, "first")
    second = traced_run(tmp_path, "second")
    ops = second["ops"]
    assert set(ops) == {"judge:worth", READ, "tool:fetch", "tool:search"}
    answered = ("judge:worth", READ, "tool:fetch")
    assert [ops[op]["cached"] for op in answered] == [ops[op]["asked"] for op in answered]
    assert all(ops[op]["asked"] for op in answered)
    assert ops["tool:search"]["cached"] == 0
    assert second["cost"] == 0


def test_a_run_whose_interpreter_cannot_be_built_keeps_its_record(tmp_path):
    def unbuilt(given: Research, run: str) -> MeteredInterpreter:
        raise Unset("JEV_API_KEY")

    with pytest.raises(RuntimeError, match="did not complete"):
        runner.investigate(tmp_path / "runs.db", ASKED, unbuilt, "unbuilt")
    assert kept_record(tmp_path, "unbuilt")["failure"] == "JEV_API_KEY is not set"


@pytest.mark.parametrize("fails", [1, 2])
def test_a_run_whose_record_cannot_be_written_keeps_its_outcome(monkeypatch, tmp_path, fails):
    """The task's write and the command's second try: one failure leaves the record to the
    second, and two leave the run with no record and its report as it was."""
    writes = [0]
    keep = runner.kept

    def unwritable(root: Path, run: dict[str, Any]) -> Path:
        writes[0] += 1
        if writes[0] <= fails:
            raise OSError("the disk is full")
        return keep(root, run)

    monkeypatch.setattr(runner, "kept", unwritable)
    report = runner.investigate(tmp_path / "runs.db", ASKED, lambda *_: answering(World()), "r")
    assert report["cells"] == ANSWER
    assert (tmp_path / RECORDS / "r").exists() == (fails == 1)
    assert ("No record" in recorded(tmp_path, "r")) == (fails == 2)


def test_a_failed_run_whose_record_write_fails_once_keeps_its_record(monkeypatch, tmp_path):
    writes = [0]
    keep = runner.kept

    def unwritable_once(root: Path, run: dict[str, Any]) -> Path:
        writes[0] += 1
        if writes[0] == 1:
            raise OSError("the disk is full")
        return keep(root, run)

    monkeypatch.setattr(runner, "kept", unwritable_once)
    with pytest.raises(RuntimeError, match="did not complete"):
        runner.investigate(tmp_path / "runs.db", ASKED, lambda *_: answering(Offline()), "down")
    assert kept_record(tmp_path, "down")["stopped"] == "failed"


def test_a_task_that_fails_after_keeping_its_record_is_recorded_failed(monkeypatch, tmp_path):
    """A worker that dies once its task kept a record and before the store commits the task
    leaves the task failed, and the record says so."""
    governed = runner.governed

    def dying(*args: Any, **kwargs: Any) -> Any:
        governed(*args, **kwargs)
        raise ConnectionError("the worker died")

    monkeypatch.setattr(runner, "governed", dying)
    with pytest.raises(RuntimeError, match="did not complete"):
        runner.investigate(tmp_path / "runs.db", ASKED, lambda *_: answering(World()), "r")
    assert kept_record(tmp_path, "r")["stopped"] == "failed"


def test_a_record_that_does_not_read_back_is_written_again(monkeypatch, tmp_path):
    def truncated(root: Path, run: dict[str, Any]) -> Path:
        (path := root / RECORDS / run["run"] / "record.json").parent.mkdir(parents=True)
        path.write_text("{")
        return path

    monkeypatch.setattr(runner, "kept", truncated)
    runner.investigate(tmp_path / "runs.db", ASKED, lambda *_: answering(World()), "r")
    assert "No record" in recorded(tmp_path, "r")
    monkeypatch.undo()
    ended = {"cells": ANSWER, "stopped": "settled"}
    recording = partial(runner.researched_record, "r", ASKED, ended)
    runner.once_more(tmp_path, "r", recording, failed=False)
    assert kept_record(tmp_path, "r")["stopped"] == "settled"


@pytest.mark.parametrize(
    ("left", "failed", "rewritten"),
    [
        ({"stopped": "budget"}, True, True),
        ({"stopped": "failed"}, False, True),
        ({}, False, True),
        ({"stopped": "failed"}, True, False),
        ({"stopped": "budget"}, False, False),
    ],
    ids=["failed after", "completed after", "no outcome", "agrees failed", "agrees completed"],
)
def test_the_command_rewrites_a_record_that_disagrees_with_the_store(
    tmp_path, left, failed, rewritten
):
    kept(tmp_path, {"run": "r", **left})
    runner.once_more(tmp_path, "r", lambda _spans: {"run": "r", "stopped": "store"}, failed=failed)
    assert (kept_record(tmp_path, "r")["stopped"] == "store") == rewritten


def test_a_failure_names_each_cause_it_groups_once():
    down, slow = ConnectionError("down"), TimeoutError("slow")
    grouped = ExceptionGroup("g", [down, ExceptionGroup("h", [slow, down])])
    assert runner.reason(grouped) == "down; slow"


def test_records_of_runs_whose_ids_differ_after_a_dot_are_kept_apart(tmp_path):
    for name in ("batch.1", "batch.2"):
        kept(tmp_path, runner.researched_record(name, ASKED, name, []))
    assert [kept_record(tmp_path, name)["failure"] for name in ("batch.1", "batch.2")] == [
        "batch.1",
        "batch.2",
    ]


@pytest.mark.parametrize(
    ("ended", "outcome"),
    [
        ("lost", {"stopped": "failed", "failure": "lost", "settled": None, "refused": None}),
        (
            {"cells": {"launch": None, "operator": ANSWER["operator"]}, "stopped": "steps"},
            {"stopped": "steps", "settled": 1, "refused": None},
        ),
    ],
)
def test_a_record_says_how_its_run_ended(ended, outcome):
    run = runner.researched_record("r", asked(budget=2.5), ended, [])
    assert {k: run[k] for k in (*outcome, "budget", "ops", "seconds")} == {
        **outcome,
        "budget": 2.5,
        "ops": {},
        "seconds": 0.0,
    }


def test_every_span_joins_a_checkpoint_of_its_run(tmp_path):
    traced_run(tmp_path, "joined")
    spans = runner.spans_of(tmp_path, "joined")
    keys = {span["attributes"]["effective.key"] for span in spans}
    with closing(sqlite3.connect(tmp_path / "runs.db")) as db:
        (task,) = db.execute("SELECT task_id FROM tasks").fetchone()
        names = {
            row[0] for row in db.execute("SELECT name FROM checkpoints WHERE task_id=?", (task,))
        }
    assert keys
    assert keys <= names


def cells(line: str) -> list[str]:
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", line)[1:-1]]


@pytest.mark.usefixtures("keys")
def test_the_command_prints_its_answers_and_keeps_its_record(monkeypatch, tmp_path, capsys):
    def traced_live(root: Path, given: Research, session: str):
        world = World()
        return MeteredInterpreter(
            llm=lambda op: (world.run(op), Usage(cost=READ_PRICE)),
            tools=world.run,
            judge=lambda op: (world.run(op), Usage()),
            domain_layers=[traced(otlp_jsonl_sink(root / "spans.jsonl"), session_id=session)],
        )

    monkeypatch.setattr(command, "live", traced_live)
    argv = ["run", QUESTION, *(f"{n}={asks}" for n, asks in CELLS.items()), "--dir", str(tmp_path)]
    assert command.main(argv) == 0
    (kept,) = (tmp_path / RECORDS).iterdir()
    run = kept_record(tmp_path, kept.name)
    assert run["run"] == kept.name
    answers, stopped, ops = capsys.readouterr().out.strip().split("\n\n", 2)
    rows = [cells(line) for line in answers.splitlines()[2:]]
    assert rows == [
        ["launch", "2031", ", ".join(ANSWER["launch"]["sources"])],
        ["operator", "orbital survey agency", ", ".join(ANSWER["operator"]["sources"])],
    ]
    assert stopped == STOPS["settled"]
    assert ops == summary(run)
    assert run["cost"] == (run["ops"][READ]["asked"] - run["ops"][READ]["cached"]) * READ_PRICE


def reconciled(_run_id: str) -> Effect[dict[str, Any]]:
    return (yield from research(QUESTION, CELLS, reconcile=True))


def test_a_reconciled_run_cites_only_what_the_reconciler_judges_stated(backend):
    """The blog's myth is quoted on its page, so the quote check cites it and contests `launch`;
    judged "no", it is not cited, and no refuting search is made."""
    world = Reconciling()
    report = run(backend, reconciled, world).snap.result
    assert report["cells"] == ANSWER
    assert not any(refutes(query) for query in world.searched)
    supports = {(c["url"], c["quote"]): c["support"] for c in report["claims"]}
    assert supports[(BLOG, "Kestrel launched in 2029")]["supports"] == "no"
    assert supports[(BLOG, "run by the Deep Space Office")] is None


def test_a_reconciled_run_judges_no_quote_its_page_does_not_hold(backend):
    world = Reconciling()
    run(backend, reconciled, world)
    assert "run by the Deep Space Office" not in world.judged
    assert set(world.judged) <= set(SUPPORTED)


def test_a_reconciled_run_converges_after_a_crash_at_every_step(backend):
    shape = Shape(
        spellings={"reconciled": reconciled},
        domain=Reconciling,
        answer=lambda: run(backend, reconciled, Reconciling()).snap.result,
    )
    sweep(backend, shape, "reconciled")


def test_a_quote_the_reconciler_judges_unstated_is_cited_for_no_cell(backend):
    def blog(_run_id: str) -> Effect[list[Any]]:
        page = html_page(BLOG, PAGES[BLOG])
        finding = yield from read(
            QUESTION, CELLS, Lead("launch", LAUNCH_SEED), page, reconcile=True
        )
        return [[claim.cell, claim.value] for claim in finding.claims]

    assert run(backend, blog, Reconciling()).snap.result == []


def read_blog(_run_id: str) -> Effect[Finding]:
    return (yield from read(QUESTION, CELLS, LEAD, html_page(BLOG, PAGES[BLOG]), reconcile=True))


def act_on_seed(_run_id: str) -> Effect[Finding]:
    return (yield from act(QUESTION, CELLS, LEAD, reconcile=True))


LEAD = Lead("launch", LAUNCH_SEED)


@pytest.mark.parametrize("program", [read_blog, act_on_seed], ids=["a read", "a lead acted on"])
def test_a_finding_whose_judgments_a_budget_refused_says_so_and_keeps_its_claims(backend, program):
    """Under one answer's worth, a read spends it all, so every judgment after it is refused."""
    finding = run(backend, program, interpreter(Reconciling(), PRICE), budget=PRICE).snap.result
    assert finding["refused"]
    assert finding["proposed"]
    assert all(proposed["support"] is None for proposed in finding["proposed"])


def test_a_step_whose_judgments_a_budget_refused_ends_the_search_for_the_budget():
    found = Finding((), (), refused=True)
    step = into_evidence(Round(value=evidence(), rest=[], expanded=[(LEAD, found)], scored=[]))
    assert step.done
    assert step.value.refused


@pytest.mark.usefixtures("keys")
def test_the_command_reconciles_with_the_model_it_names(monkeypatch, tmp_path, capsys):
    """`--reconcile` alone names the default reconciler; the report carries each judgment."""
    chosen: list[Any] = []

    def recorded(root: Any, given: Research, **_: Any) -> Any:
        chosen.append(given.reconcile)
        world = Reconciling()
        return MeteredInterpreter(
            llm=lambda op: (world.run(op), Usage()),
            tools=world.run,
            judge=lambda op: (world.run(op), Usage()),
            models={"reconciler": lambda op: (world.run(op), Usage())},
        )

    monkeypatch.setattr(command, "live", recorded)
    argv = ["run", QUESTION, *(f"{n}={asks}" for n, asks in CELLS.items()), "--dir", str(tmp_path)]
    command.main([*argv, "--reconcile", "gpt-6-luna", "--format", "json"])
    claims = json.loads(capsys.readouterr().out)["claims"]
    command.main(argv)
    assert chosen == ["gpt-6-luna", None]
    assert any(claim["support"] for claim in claims)


def test_reconciling_without_an_openai_key_is_refused(monkeypatch, tmp_path):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("JEV_API_KEY", "unused")
    with pytest.raises(runner.Unset, match="OPENAI_API_KEY is not set"):
        runner.live(tmp_path, asked(held=True, reconcile="gpt-6-luna"))


class Proposing(Reconciling):
    """A reader proposing `claims` on every page, and a reconciler answering each quote from
    `answers`."""

    def __init__(self, claims: list[Claim], answers: dict[str, Support]) -> None:
        super().__init__()
        self.claims, self.answers = claims, answers

    def run(self, op: DomainOp[Any]) -> Any:
        match op:
            case AskLLM(model=None):
                return Read(claims=self.claims, leads=[])
            case AskLLM(model="reconciler", messages=messages):
                content = " ".join(message.content for message in messages)
                (quote,) = [q for q in self.answers if q in content]
                self.judged.append(quote)
                return self.answers[quote]
        return super().run(op)


def judged_read(backend: Any, world: Proposing) -> list[list[str]]:
    """The claims cited when `world` reads the wiki page."""

    def wiki(_run_id: str) -> Effect[list[list[str]]]:
        page = html_page(WIKI, PAGES[WIKI])
        finding = yield from read(
            QUESTION, CELLS, Lead("launch", LAUNCH_SEED), page, reconcile=True
        )
        return [[claim.cell, claim.value] for claim in finding.claims]

    return run(backend, wiki, world).snap.result


LAUNCHED = Claim(cell="launch", value="2031", quote="Launched: 2031")


def test_a_claim_proposed_twice_is_judged_once(backend):
    """Each copy is cited, as the quote check cites each, and both carry the one judgment."""
    yes = Support(supports="yes", value="2031", subject="main", reason="r")
    world = Proposing([LAUNCHED, LAUNCHED], {LAUNCHED.quote: yes})
    assert set(map(tuple, judged_read(backend, world))) == {("launch", "2031")}
    assert world.judged == [LAUNCHED.quote]


@pytest.mark.parametrize("value", ["", "...", " . "])
def test_a_judgment_with_no_value_cites_nothing(backend, value):
    empty = Support(supports="yes", value=value, subject="main", reason="r")
    assert judged_read(backend, Proposing([LAUNCHED], {LAUNCHED.quote: empty})) == []


def test_a_task_queued_by_another_command_runs_as_its_own_run(tmp_path):
    """A store runs every task queued under a name it registers. The task another command queued
    with the same answering settings, for one step, runs as its own run: its spans, record and
    spend are its own, so this command's run settles under a budget just above what it spends
    alone. The queued task leaves `launch` unsettled, as one step does."""

    def traced_world(given: Research, run: str) -> MeteredInterpreter:
        world = World()
        return MeteredInterpreter(
            llm=lambda op: (world.run(op), Usage(cost=READ_PRICE)),
            tools=world.run,
            judge=lambda op: (world.run(op), Usage()),
            domain_layers=[traced(otlp_jsonl_sink(tmp_path / "spans.jsonl"), session_id=run)],
        )

    runner.investigate(tmp_path / "alone.db", ASKED, traced_world, "alone")
    budget = kept_record(tmp_path, "alone")["cost"] + READ_PRICE / 2
    store = tmp_path / "runs.db"
    queued = SqliteApp(str(store))
    one_step = asked(steps=1, budget=budget)
    other = queued.spawn(
        runner.task_name(one_step), {**one_step.model_dump(), runner.RUN: "theirs"}, max_attempts=1
    )
    queued.close()
    mine = runner.investigate(store, asked(budget=budget), traced_world, "mine")
    finished = SqliteApp(str(store))
    theirs = finished.fetch_task_result(other)
    finished.close()
    assert theirs is not None
    assert (mine["cells"], theirs.result["cells"]) == (
        ANSWER,
        {"launch": None, "operator": ANSWER["operator"]},
    )
    runs = {run: kept_record(tmp_path, run) for run in ("theirs", "mine")}
    assert runs["mine"]["stopped"] == "settled"
    assert {run: r["settings"]["steps"] for run, r in runs.items()} == {"theirs": 1, "mine": 6}
    assert {run: r["settled"] for run, r in runs.items()} == {"theirs": 1, "mine": 2}
    for r in runs.values():
        assert r["cost"] == r["ops"][READ]["asked"] * READ_PRICE


def test_a_research_task_queued_with_attempts_to_spare_runs_once(tmp_path):
    """A service's cap keeps no checkpoint, so a retry would ask it again and could find room the
    first attempt was refused. A task queued with a hundred attempts asks what a task queued with
    one asks, fails for good, and keeps its first attempt's reason."""
    asks: dict[str, int] = {}

    def offline(given: Research, run: str) -> MeteredInterpreter:
        def down(op: Any) -> Any:
            asks[run] = asks.get(run, 0) + 1
            raise ConnectionError("the search is down")

        return MeteredInterpreter(llm=down, tools=down, judge=down)

    for name, attempts in (("once", 1), ("many", 100)):
        store = tmp_path / name / "runs.db"
        store.parent.mkdir()
        queued = SqliteApp(str(store))
        params = {**ASKED.model_dump(), runner.RUN: name}
        task = queued.spawn(
            runner.task_name(ASKED), params, idempotency_key=name, max_attempts=attempts
        )
        queued.close()
        with pytest.raises(RuntimeError, match="did not complete"):
            runner.investigate(store, ASKED, offline, name)
        with closing(SqliteApp(str(store))) as ended:
            assert getattr(ended.fetch_task_result(task), "state", None) == "failed"
    assert asks["many"] == asks["once"]
    runs = [kept_record(tmp_path / name, name) for name in ("once", "many")]
    assert [run["failure"].count("the search is down") > 0 for run in runs] == [True, True]


def test_a_research_task_queued_before_budget_shares_asks_nothing(tmp_path, monkeypatch):
    """A task queued by a release before branch shares was budgeted by a gate this release does
    not have, so it would run its gathers past its budget. It fails for good before it asks
    anything, and its record says to queue it again."""
    asks: list[Any] = []

    def counted(given: Research, run: str) -> MeteredInterpreter:
        def asked(op: Any) -> Any:
            asks.append(op)
            raise AssertionError(f"asked {op!r}")

        return MeteredInterpreter(llm=asked, tools=asked, judge=asked)

    store = tmp_path / "runs.db"
    params = {**ASKED.model_dump(), runner.RUN: "old"}
    with monkeypatch.context() as before:
        before.setattr(
            sqlite_engine, "admitted", lambda p, root: {**p, FORMAT_PARAM: NEWEST_FORMAT.value}
        )
        with closing(SqliteApp(str(store))) as queued:
            queued.spawn(runner.task_name(ASKED), params, idempotency_key="old", max_attempts=1)
    runner.investigate(store, ASKED, lambda *_: answering(World()), "new")
    assert "queue it again" in kept_record(tmp_path, "old")["failure"]
    with pytest.raises(RuntimeError, match="did not complete"):
        runner.investigate(store, ASKED, counted, "old")
    assert asks == []


def test_a_run_another_worker_holds_keeps_no_record_from_this_command(tmp_path):
    """The command waits on a task another worker has claimed and stops before it ends. The
    task may still finish, so the command writes it no record."""
    store = tmp_path / "runs.db"
    with closing(SqliteApp(str(store))) as owner:
        params = {**ASKED.model_dump(), runner.RUN: "r"}
        owner.spawn(runner.task_name(ASKED), params, idempotency_key="r", max_attempts=1)
        owner.register_task(runner.task_name(ASKED))(lambda *_: None)
        assert owner._claim() is not None
        with pytest.raises(RuntimeError, match="did not complete"):
            runner.investigate(store, ASKED, lambda *_: answering(World()), "r")
    assert not (tmp_path / RECORDS / "r").exists()


def test_a_command_leaves_queued_a_task_that_asks_for_other_answering_settings(tmp_path):
    """A held command sends no paid search: the task another command queued for paid searches
    waits for a command that pays for them."""
    store = tmp_path / "runs.db"
    queued = SqliteApp(str(store))
    paid = asked(held=False)
    other = queued.spawn(runner.task_name(paid), paid.model_dump(), max_attempts=1)
    queued.close()
    runner.investigate(store, asked(held=True), lambda *_: answering(World()))
    waiting = SqliteApp(str(store))
    snapshot = waiting.fetch_task_result(other)
    waiting.close()
    assert snapshot is not None
    assert snapshot.state == "pending"


def test_a_command_without_a_key_its_run_needs_stops_before_it_queues(
    monkeypatch, tmp_path, capsys
):
    for variable in ("JEV_API_KEY", "TAVILY_API_KEY"):
        monkeypatch.delenv(variable, raising=False)
    argv = ["run", QUESTION, *(f"{n}={asks}" for n, asks in CELLS.items()), "--dir", str(tmp_path)]
    assert command.main(argv) == 2
    assert "`JEV_API_KEY` is not set" in capsys.readouterr().err
    assert not (tmp_path / "runs.db").exists()


def test_a_cell_named_as_no_setting_can_be_is_refused():
    with pytest.raises(Unnamed, match="lowercase letters"):
        cells_of(["Launch-Year=the year it launched"])


def test_an_empty_key_is_a_key_not_set(monkeypatch):
    monkeypatch.setenv("JEV_API_KEY", "")
    assert "JEV_API_KEY" in runner.unset(asked(held=True))


def test_the_command_lists_its_subcommands_and_refuses_one_it_lacks(capsys):
    assert command.main([]) == 0
    listed = capsys.readouterr().out
    assert all(name in listed for name in command.SUBCOMMANDS)
    assert command.main(["nope"]) == 2
    assert "no subcommand nope" in capsys.readouterr().err


@pytest.mark.parametrize("reconcile", [[], ["--reconcile", "gpt-6-luna"]], ids=["quote", "judged"])
def test_the_demo_researches_kestrel_with_no_key(monkeypatch, capsys, reconcile):
    for variable in ("JEV_API_KEY", "TAVILY_API_KEY", "OPENAI_API_KEY"):
        monkeypatch.delenv(variable, raising=False)
    assert command.main(["demo", "--format", "json", *reconcile]) == 0
    assert json.loads(capsys.readouterr().out)["cells"] == ANSWER


@pytest.mark.parametrize(
    "asked", [[QUESTION], ["--question", QUESTION], [f"--question={QUESTION}"]]
)
def test_a_run_takes_its_question_first_or_as_its_flag(monkeypatch, tmp_path, asked):
    seen: list[Research] = []
    monkeypatch.setattr(command, "researched", lambda running: seen.append(running) or 0)
    monkeypatch.setitem(
        command.SUBCOMMANDS,
        "run",
        command.questioned(command.RUNNING, command.Running, command.researched, name="run"),
    )
    assert command.main(["run", *asked, "launch=the year", "--dir", str(tmp_path)]) == 0
    assert [(r.question, r.cells) for r in seen] == [(QUESTION, {"launch": "the year"})]


@pytest.mark.parametrize("subcommand", ["run", "crawl", "replay", "reconcile"])
@pytest.mark.parametrize(
    "cells",
    [[], ["launch"]],
    ids=["no cell", "a cell with no name"],
)
def test_a_command_asking_a_question_refuses_it_without_its_cells_and_runs_nothing(
    tmp_path, subcommand, cells
):
    root = tmp_path / "dir"
    report = ["--report", "unread.json"] if subcommand == "reconcile" else []
    argv = [subcommand, QUESTION, *cells, "--dir", str(root), *report]
    assert command.main(argv) == 2
    assert not root.exists()


@pytest.mark.parametrize(
    "model",
    [Research, command.compare.Crawling, command.compare.Replaying, reconcile_command.Reconciling],
)
@pytest.mark.parametrize("cells", [{"launch": " "}, {"Launch": "the year"}])
def test_every_model_refuses_a_cell_that_asks_nothing_or_is_misnamed(model, cells):
    with pytest.raises(ValidationError) as refused:
        model.model_validate({"cells": cells})
    assert ("cells",) in [error["loc"] for error in refused.value.errors()]


def test_track_refuses_an_empty_list_of_frameworks_and_runs_nothing(tmp_path):
    root = tmp_path / "dir"
    assert command.main(["track", "--empty-names", "--dir", str(root)]) == 2
    assert not root.exists()


def test_config_show_prints_each_setting_of_a_run_and_the_layer_that_set_it(tmp_path, capsys):
    argv = ["config", "show", "run", QUESTION, "launch=the year", "--steps", "2"]
    argv += ["--dir", str(tmp_path)]
    assert command.main(argv) == 0
    table = [line for line in capsys.readouterr().out.splitlines() if line.startswith("|")]
    rows = {cells(line)[0]: cells(line)[1:] for line in table[2:]}
    assert rows["`steps`"] == ["`2`", "cli"]
    assert rows["`model`"] == ['`"haiku"`', "base"]
    assert not (tmp_path / "runs.db").exists()


def test_track_is_the_framework_tracker(monkeypatch):
    seen: list[Any] = []
    monkeypatch.setitem(command.SUBCOMMANDS, "track", lambda argv: seen.append(argv) or 0)
    assert command.main(["track", "DBOS", "--steps", "2"]) == 0
    assert seen == [["DBOS", "--steps", "2"]]


def test_a_run_takes_its_cells_up_to_the_first_flag_and_a_flag_its_value(tmp_path, capsys):
    argv = ["config", "show", "run", "Q=x", "a=A", "--model", "x=y", "--dir", str(tmp_path)]
    assert command.main(argv) == 0
    table = [line for line in capsys.readouterr().out.splitlines() if line.startswith("|")]
    rows = {cells(line)[0]: cells(line)[1] for line in table[2:]}
    assert (rows["`question`"], rows["`model`"], rows["`cells`"]) == (
        '`"Q=x"`',
        '`"x=y"`',
        '`{"a": "A"}`',
    )


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_run_shows_its_flags_with_no_question_or_cell(capsys, flag):
    assert command.main(["run", flag]) == 0
    assert "--reconcile" in capsys.readouterr().out
