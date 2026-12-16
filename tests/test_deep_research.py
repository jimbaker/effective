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
import io
import json
import os
import re
import sqlite3
import subprocess
import sys
import uuid
from collections.abc import Callable, Iterable
from contextlib import closing, suppress
from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from _shapes import Shape, run, sweep
from fastapi.testclient import TestClient
from pydantic import ValidationError

from effective import config as cfg
from effective import operating, runread
from effective.api import Effect, ask_llm
from effective.cache import Answerable, Cache, FileStore
from effective.channels import render
from effective.command import Report
from effective.config.files import layered
from effective.config.stores import Unresolved
from effective.cost import MeteredInterpreter, Usage
from effective.domain import AskLLM, CallTool, DomainOp, Judge, WireNoul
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
from effective.operating import RunRequestRecord
from effective.ops import CONFIG_PARAM
from effective.runs import RunState, RunStatus
from effective.search import Round
from effective.spend import TokenBudgetExhausted
from examples.deep_research import __main__ as command
from examples.deep_research import answers, deployment, judging, kestrel, runner, settings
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
    claim,
    html_page,
    interpreter,
    refutes,
)
from examples.deep_research.phases import phase
from examples.deep_research.report import STOPS, spent, summary, tallies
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
    brief,
    contested,
    into_evidence,
    read,
    research,
    settled_cells,
)
from examples.deep_research.runner import Incomplete
from examples.deep_research.settings import (
    Reconciler,
    Research,
    Unnamed,
    Unpaired,
    asking,
    cells_of,
    questioned,
)

REPORT = {
    "cells": ANSWER,
    "claims": [
        {
            **said.model_dump(include={"cell", "value", "quote", "about"}),
            "url": url,
            "located": (url, said.quote) not in OFF_THE_PAGE,
            "counted": None
            if (url, said.quote) in OFF_THE_PAGE
            else judging.canonical(said.value),
            "support": None,
        }
        for url in (BLOG, NEWS, AGENCY, WIKI)
        for said in READS[url].claims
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
    first = claim(cell="launch", value="2031", quote="Launched: 2031")
    second = claim(cell="launch", value="2031", quote="Kestrel is a survey probe")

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


def test_what_a_page_says_of_something_else_is_no_claim_of_the_subject_s(backend):
    """The reader says whose the value is. A page of another probe, found by a search for this one,
    states nothing of this one, however plainly it states it."""
    said = claim(cell="launch", value="2031", quote="Launched: 2031", about="Merlin probe")
    others = said.model_copy(update={"researched": False})

    def wiki(_run_id: str) -> Effect[list[int]]:
        page = html_page(WIKI, PAGES[WIKI])
        finding = yield from read(QUESTION, CELLS, Lead("launch", LAUNCH_SEED), page)
        return [len(finding.claims), len(finding.proposed)]

    assert run(backend, wiki, Reader(others)).snap.result == [0, 0]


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
    said = claim(cell="launch", value="2031", quote=quote)

    def wiki(_run_id: str) -> Effect[list[Any]]:
        page = html_page(WIKI, PAGES[WIKI])
        finding = yield from read(QUESTION, CELLS, Lead("launch", LAUNCH_SEED), page)
        return [len(finding.claims), [asdict(p) for p in finding.proposed]]

    outcome = run(backend, wiki, Reader(said))
    proposed = {
        "cell": "launch",
        "value": "2031",
        "quote": quote,
        "url": WIKI,
        "located": located,
        "about": "Kestrel probe",
        "counted": "2031" if kept else None,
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
                case AskLLM(messages=asked):
                    (said,) = [m.content for m in asked]
                    assert NEWS in said, "the reader is told whose page it reads"
                    assert mirror not in said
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
    said = claim(cell="launch", value=value, quote=quote)

    def page(_run_id: str) -> Effect[int]:
        fetched = html_page(WIKI, quote)
        finding = yield from read(QUESTION, CELLS, Lead("launch", LAUNCH_SEED), fetched)
        return len(finding.claims)

    assert run(backend, page, Reader(said)).snap.result == int(kept)


@pytest.mark.adversarial
@pytest.mark.parametrize(
    ("page", "value", "kept"),
    [
        ("It launched in 2031.", "31", False),
        ("It launched in 2031.", "20", False),
        ("Python 3.14 is out.", "3", False),
        ("Python 3.14 is out.", "14", False),
        ("It raised 30,000 in all.", "30", False),
        ("The summit agreed.", "mit", False),
        ("In 2031, of 31 probes.", "31", True),
        ("Income fell to -30.", "30", False),
        ("The limit is <30.", "30", False),
        ("Pages 10-30.", "30", False),
        ("Pages 10-30.", "10", False),
        ("It grew 5% in all.", "5", False),
        ("Written in C++.", "C", False),
        ("It launched in 2031[3] at last.", "2031", True),
        ("It launched in 2031-", "2031", True),
        ("It is MIT-licensed.", "MIT", True),
        ("Versions 3, 14.", "3", True),
        ("\u6253\u3061\u4e0a\u3052\u306f2031\u5e74", "\u5e74", True),
    ],
)
def test_a_quote_is_on_its_page_only_as_whole_words(backend, page, value, kept):
    """A reader that quotes a part of a number states the whole of its own quote."""

    def reading(_run_id: str) -> Effect[int]:
        fetched, lead = html_page(WIKI, page), Lead("launch", LAUNCH_SEED)
        return len((yield from read(QUESTION, CELLS, lead, fetched)).claims)

    said = claim(cell="launch", value=value, quote=value)
    assert run(backend, reading, Reader(said)).snap.result == int(kept)


def test_a_quote_matches_a_page_whose_markup_left_a_space_before_punctuation(backend):
    """Extraction across a code element reads `3.14 , which`; the reader quotes `3.14, which`."""
    said = claim(cell="launch", value="2031", quote="It launched in 2031, on time.")

    def split(_run_id: str) -> Effect[int]:
        page = html_page(WIKI, "It launched in 2031 , on time .")
        finding = yield from read(QUESTION, CELLS, Lead("launch", LAUNCH_SEED), page)
        return len(finding.claims)

    assert run(backend, split, Reader(said)).snap.result == 1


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


@pytest.mark.parametrize(
    ("first", "second", "settles"),
    [
        ("https://langchain.com/a", "https://docs.langchain.com/b", False),
        ("https://www.example.co.uk/a", "https://news.example.co.uk/b", False),
        ("https://alice.github.io/a", "https://bob.github.io/b", True),
        ("http://192.0.2.1/a", "http://192.0.2.2/b", True),
        ("https://www.ck/a", "https://docs.www.ck/b", False),
        ("http://[2001:db8::1]/a", "http://[2001:0db8:0:0:0:0:0:1]/b", False),
        ("https://bücher.de/a", "https://xn--bcher-kva.de/b", False),
        ("http://192.0.2.1./a", "http://192.0.2.1/b", False),
        ("https://a.la.invalid/a", "https://b.la.invalid/b", True),
        ("https://faß.de/a", "https://xn--fa-hia.de/b", False),
        ("https://faß.de/a", "https://fass.de/b", True),
        ("langchain.com", "docs.python.org", True),
    ],
    ids=[
        "one owner's two hosts",
        "under a two-part suffix",
        "a shared host's tenants",
        "addresses",
        "an owner named www",
        "one address in two spellings",
        "one name in two scripts",
        "one address with a final dot",
        "under an ending the list does not hold",
        "a name spelled as the fetch spells it",
        "two names a looser spelling joins",
        "two addresses with no scheme",
    ],
)
def test_a_value_settles_on_two_owners_and_not_on_one_owners_two_hosts(first, second, settles):
    found = evidence(("launch", "2031", first), ("launch", "2031", second))
    assert (settled_cells(found) == {"launch"}) == settles


@pytest.mark.parametrize(
    ("url", "excluded"),
    [("https://docs.langchain.com/a", ["-site:langchain.com"]), ("http://[2001:db8::1]/a", [])],
    ids=["a name, by its owner", "an address the search cannot name"],
)
def test_a_second_source_search_excludes_the_sites_it_can_name(url, excluded):
    alone_on = evidence(("launch", "2031", url))
    (lead,) = into_evidence(Round(value=alone_on, rest=[], expanded=[], scored=[])).queue
    assert [w for w in outside_quotes(lead.query).split() if w.startswith("-site:")] == excluded


def test_one_host_quoting_a_value_twice_is_one_host():
    found = evidence(("launch", "2031", NEWS), ("launch", "2031.", NEWS))
    assert settled_cells(found) == set()


KEYS = ("JEV_API_KEY", "TAVILY_API_KEY", "BRAVE_SEARCH_API_KEY", "OPENAI_API_KEY")


@pytest.fixture
def keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every key a live deployment may need, set to a value no service accepts."""
    for variable in KEYS:
        monkeypatch.setenv(variable, "unused")


@pytest.fixture
def no_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    for variable in KEYS:
        monkeypatch.delenv(variable, raising=False)


ASKED = cfg.resolve(asking(QUESTION, CELLS), Research)
"""The Kestrel research with every default setting."""

NAMED = [f"{name}={asks}" for name, asks in CELLS.items()]
"""The Kestrel cells as a command line gives them."""


def asked(**settings: Any) -> Research:
    """`ASKED` with `settings` changed."""
    return ASKED.model_copy(update=settings)


def researched(
    store: Path,
    given: Research,
    answer: Callable[[str], MeteredInterpreter],
    reconcile: Reconciler | None = None,
) -> runner.Researched:
    """`given` started in `store` and worked to its end, its ops answered by `answer` its task."""
    wanted = runner.requested(given, reconcile)
    return runner.investigate(store, runner.registration(answer), wanted)


def report_of(*args: Any, **kwargs: Any) -> dict[str, Any]:
    """The report of the run `researched` works."""
    return researched(*args, **kwargs).report


def deploying(root: Path, **settings: Any) -> deployment.Deployment:
    """The deployment on one machine, its directory `root`, with `settings` changed."""
    config = deployment.deployment_config({})
    changed = {"dir": str(root), **settings}
    return cfg.resolve(layered(config, changed, layer="test"), deployment.Deployment)


def answering(world: World) -> MeteredInterpreter:
    return MeteredInterpreter(
        llm=lambda op: (world.run(op), Usage()),
        tools=world.run,
        judge=lambda op: (world.run(op), Usage()),
    )


def test_the_command_runs_the_research_as_one_durable_task(tmp_path):
    report = report_of(tmp_path / "runs.db", ASKED, lambda _: answering(World()))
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
    report = report_of(
        tmp_path / "runs.db", asked(**settings), lambda _: interpreter(Reconciling(), PRICE)
    )
    assert report["stopped"] == stop
    assert {cell for cell, found in report["cells"].items() if found} == settled


def test_a_judgment_its_share_refuses_leaves_its_claim_kept_and_unjudged(tmp_path):
    """At two answers' worth each of the first step's four reads has half an answer to spend: its
    read is admitted, and the judgments that split what the read left are refused. The reads'
    claims stay, unjudged, and the run stops for the budget."""
    world = Reconciling()
    answer = interpreter(world, PRICE)
    report = report_of(
        tmp_path / "runs.db", asked(budget=2 * PRICE), lambda _: answer, "gpt-6-luna"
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
    report = report_of(tmp_path / "runs.db", ASKED, lambda _: capping(World(), service, allowed))
    assert report["stopped"] == "budget"
    assert {cell: value for cell, value in report["cells"].items() if value} == found


@pytest.mark.parametrize("service", ["search", "read", "judge"])
def test_a_report_names_the_cap_that_refused_its_run(tmp_path, service):
    answer = capping(World(), service, 0)
    report = report_of(tmp_path / "runs.db", ASKED, lambda _: answer)
    assert report["refused"] == str(TokenBudgetExhausted(0, 0, Path(service)))


@pytest.mark.parametrize(("budget", "refused"), [(0.0, "budget"), (1.0, None)])
def test_a_report_names_the_dollar_budget_when_it_refused_the_run(tmp_path, budget, refused):
    answer = interpreter(Reconciling(), PRICE)
    report = report_of(tmp_path / "runs.db", asked(budget=budget), lambda _: answer)
    assert report["refused"] == refused


def test_a_report_s_cost_is_what_its_model_calls_reported(tmp_path):
    world = Reconciling()

    def counted(op: Any) -> tuple[Any, Usage]:
        calls.append(op)
        return world.run(op), Usage(cost=PRICE)

    calls: list[Any] = []
    domain = MeteredInterpreter(llm=counted, tools=world.run, judge=counted)
    report = report_of(tmp_path / "runs.db", ASKED, lambda _: domain)
    assert report["cost"] == pytest.approx(PRICE * len(calls))
    assert calls


def test_a_report_names_the_budget_whose_refusal_stopped_the_run(monkeypatch, tmp_path):
    """A cap refuses the first read and the workflow goes on; the second read spends past the
    dollar budget, which refuses the third, and that refusal stops the run."""

    def answer(op: Any) -> tuple[Any, Usage]:
        if op.messages == "first":
            raise TokenBudgetExhausted(0, 0, Path("read"))
        return "read", Usage(cost=0.25)

    def workflow(*_: Any, **__: Any) -> Effect[dict[str, Any]]:
        for asked_for in ("first", "second", "third"):
            with suppress(BudgetRefused):
                yield from ask_llm(asked_for, asked_for, str)
        return {"cells": {}, "stopped": "budget"}

    monkeypatch.setattr(runner, "research", workflow)
    domain = MeteredInterpreter(llm=answer, tools=answer, judge=answer)
    report = report_of(tmp_path / "runs.db", asked(budget=0.20), lambda _: domain)
    assert report["refused"] == "budget"


def test_a_run_refused_its_scores_keeps_all_its_reads_found(tmp_path):
    """A one-step run refused its scores reports the cells and claims a one-step run reports
    under a budget that admits every score, for what its reads cost."""

    def reported(name: str, **settings: Any) -> dict[str, Any]:
        world = interpreter(Reconciling(), PRICE)
        return report_of(tmp_path / name, asked(steps=1, **settings), lambda _: world)

    refused, free = reported("refused.db", budget=2 * PRICE), reported("free.db")
    assert (refused["stopped"], free["stopped"]) == ("budget", "steps")
    assert refused["cost"] < free["cost"]
    assert refused | {"stopped": "steps", "refused": None, "cost": free["cost"]} == free


@pytest.mark.parametrize("budget", ["-1", "nan", "inf"])
def test_a_budget_that_is_not_a_finite_amount_is_refused(budget):
    assert command.main(["research", QUESTION, "launch=the year", "--budget", budget]) == 2


class Offline(World):
    def run(self, op: DomainOp[Any]) -> Any:
        raise ConnectionError("the search is down")


def test_a_research_that_fails_says_so_and_its_store_says_why(tmp_path):
    with pytest.raises(Incomplete, match="the search is down"):
        report_of(tmp_path / "runs.db", ASKED, lambda _: answering(Offline()))
    (ran,) = operating.runs(tmp_path / "runs.db")
    assert (ran.state, "the search is down" in str(ran.failure)) == ("failed", True)


def test_a_cell_names_what_it_asks():
    assert cells_of(["launch=the year it launched", "operator=who runs it"]) == {
        "launch": "the year it launched",
        "operator": "who runs it",
    }


@pytest.mark.parametrize("pair", ["launch", "=the year", "launch="])
def test_a_cell_without_a_name_or_a_question_is_refused(pair):
    with pytest.raises(Unpaired, match="name="):
        cells_of([pair])


@pytest.mark.usefixtures("no_keys")
@pytest.mark.parametrize(
    ("settings", "missing"),
    [
        ({}, ["JEV_API_KEY", "TAVILY_API_KEY"]),
        ({"search": "brave"}, ["JEV_API_KEY", "BRAVE_SEARCH_API_KEY"]),
        ({"held": True}, ["JEV_API_KEY"]),
        ({"held": True, "reconcile": "gpt-6-luna"}, ["JEV_API_KEY", "OPENAI_API_KEY"]),
        ({"world": "kestrel"}, []),
    ],
)
def test_a_deployment_needs_the_keys_of_the_services_it_uses(
    monkeypatch, tmp_path, settings, missing
):
    """Each key set, the next is the one it lacks, until it lacks none. An empty one is not set."""
    deployed = deploying(tmp_path, **settings)
    for variable in missing:
        monkeypatch.setenv(variable, "")
        with pytest.raises(Unresolved, match=variable):
            deployed.check_keys()
        monkeypatch.setenv(variable, "unused")
    deployed.check_keys()


@pytest.mark.usefixtures("keys")
def test_a_deployment_of_kept_searches_refuses_one_nobody_kept(tmp_path):
    answer = deploying(tmp_path, held=True).answer("s")
    with pytest.raises(NotHeld):
        answer.run(CallTool(name="search", args={"queries": ["q"]}, result_schema=Searched))


@pytest.mark.usefixtures("keys")
@pytest.mark.parametrize(
    ("search", "name", "kept"),
    [
        (
            "brave",
            brave_url("q", 10),
            {"web": {"results": [{"title": "Kestrel", "url": NEWS}]}},
        ),
        (
            "tavily",
            tavily_request("q", 10),
            {"results": [{"title": "Kestrel", "url": NEWS, "content": ""}]},
        ),
    ],
)
def test_a_live_run_serves_a_kept_search_without_sending(tmp_path, search, name, kept):
    (tmp_path / "search").mkdir()
    (tmp_path / "search" / (hashlib.sha256(name.encode()).hexdigest() + ".json")).write_text(
        json.dumps(kept)
    )
    answer = deploying(tmp_path, search=search).answer("s")
    found = answer.run(CallTool(name="search", args={"queries": ["q"]}, result_schema=Searched))
    assert ([hit.url for hit in found.hits], found.kept, found.sent) == ([NEWS], True, 0)


@pytest.mark.parametrize("judged", [False, True], ids=["counted as read", "judged after"])
def test_a_reader_is_held_to_a_whole_answer_only_when_nothing_judges_it(judged):
    """A judge can refuse only what it is shown, and an unjudged claim is counted as it is."""
    page = Page(code=200, content_type="text/html", text="t", final=NEWS)
    asked = brief(QUESTION, CELLS, Lead("launch", LAUNCH_SEED), page, judged=judged)
    (said,) = [m.content for m in render(asked, output=Read).messages]
    assert ("is left out" in said, "come nearest" in said) == (not judged, judged)
    assert ("an SDK's license is not the project's" in said) == (not judged)


@pytest.mark.usefixtures("keys")
def test_each_service_is_capped_at_the_tokens_the_deployment_sets(tmp_path):
    limits = {"claude": 1, "jev": 2, "openai": 3}
    answer = deploying(tmp_path, tokens=limits, reconcile="gpt-6-luna").answer("s")
    asked = (
        AskLLM("q", dict),
        Judge({}, {"q": WireNoul(instructions="q", criteria={})}, dict),
        AskLLM("q", dict, model=judging.RECONCILER),
    )
    for op, limit in zip(asked, limits.values(), strict=True):
        with pytest.raises(TokenBudgetExhausted, match=f"0 of {limit} tokens spent"):
            answer.run(op)


@pytest.mark.usefixtures("keys")
def test_a_live_run_writes_its_span_file_before_any_op(tmp_path):
    deploying(tmp_path).answer("s")
    assert (tmp_path / deployment.SPANS).read_text() == ""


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


READ = step_key("read", "llm").terms()[-1].render()
"""A read's op in a run's tallies: the last term of its key."""
READ_PRICE = 1 / 64
"""A price a sum of a few reads states exactly."""


def traced_answer(root: Path, cached: bool = False) -> Callable[[str], MeteredInterpreter]:
    """The Kestrel world, each read at `READ_PRICE`, its spans in `root`'s span file under the
    run's task, as a live deployment writes them; `cached` keeps its answers in `root` too."""
    world = World()
    answered: dict[Answerable, str] = {AskLLM: "reader", Judge: "jev", "fetch": "httpx"}
    return lambda session: MeteredInterpreter(
        llm=lambda op: (world.run(op), Usage(100, 10, cost=READ_PRICE)),
        tools=world.run,
        judge=lambda op: (world.run(op), Usage(prompt_tokens=30)),
        cache=Cache(FileStore(root / "ops"), answered) if cached else None,
        domain_layers=[deployment.tracing(root, session)],
    )


def traced_run(root: Path, cached: bool = False) -> list[dict[str, Any]]:
    """The spans of the Kestrel research run once in `root`."""
    ended = researched(root / "runs.db", ASKED, traced_answer(root, cached))
    return deployment.spans_of(root, str(ended.task))


def test_a_run_answered_from_the_cache_counts_each_op_as_kept_and_spends_nothing(tmp_path):
    first, second = traced_run(tmp_path, cached=True), traced_run(tmp_path, cached=True)
    read = tallies(first)[READ]
    assert spent(first) == (read.asked - read.cached) * READ_PRICE > 0
    ops = tallies(second)
    assert set(ops) == {"judge:worth", READ, "tool:fetch", "tool:search"}
    answered = ("judge:worth", READ, "tool:fetch")
    assert [ops[op].cached for op in answered] == [ops[op].asked for op in answered]
    assert all(ops[op].asked for op in answered)
    assert ops["tool:search"].cached == 0
    assert spent(second) == 0


def test_a_run_whose_interpreter_cannot_be_built_fails_in_its_first_attempt(tmp_path):
    """A run's first attempt that fails leaves none to retry: one batch ends it."""

    def unbuilt(session: str) -> MeteredInterpreter:
        raise RuntimeError("no interpreter")

    store, register = tmp_path / "runs.db", runner.registration(unbuilt)
    operating.start_runs(store, register, [runner.requested(ASKED)])
    with operating.opened(store, "default") as engine:
        register(engine)
        engine.work_batch()
    (ended,) = operating.runs(store)
    assert (ended.state, "no interpreter" in str(ended.failure)) == ("failed", True)


def test_every_span_joins_a_checkpoint_of_its_run(tmp_path):
    keys = {span["attributes"]["effective.key"] for span in traced_run(tmp_path)}
    with closing(sqlite3.connect(tmp_path / "runs.db")) as db:
        names = {row[0] for row in db.execute("SELECT name FROM checkpoints")}
    assert keys
    assert keys <= names


def test_a_summary_says_what_a_run_spent_of_its_budget_and_how_long_it_took(tmp_path):
    spans = traced_run(tmp_path)
    head, ops = summary(spans, 2.5).split("\n\n")
    seconds = max(s["endTimeUnixNano"] for s in spans) - min(s["startTimeUnixNano"] for s in spans)
    assert head == f"Spent ${spent(spans):.4f} of $2.50 in {seconds / 1e9:.1f} seconds."
    assert [cells(line)[0] for line in ops.splitlines()[2:]] == sorted(tallies(spans))


def test_a_run_with_no_spans_spent_nothing():
    assert summary([], 1.0).startswith("Spent $0.0000 of $1.00 in 0.0 seconds.")


def cells(line: str) -> list[str]:
    return [cell.strip() for cell in re.split(r"(?<!\\)\|", line)[1:-1]]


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


LAUNCHED = claim(cell="launch", value="2031", quote="Launched: 2031")


def test_a_claim_proposed_twice_is_judged_once(backend):
    """Each copy is cited, as the quote check cites each, and both carry the one judgment."""
    yes = Support(supports="yes", value="2031", subject="main", reason="r")
    world = Proposing([LAUNCHED, LAUNCHED], {LAUNCHED.quote: yes})
    assert set(map(tuple, judged_read(backend, world))) == {("launch", "2031")}
    assert world.judged == [LAUNCHED.quote]


def test_a_judgment_is_shown_what_its_quote_is_said_of(backend):
    """One quote said of two parts of the subject is two claims, each judged with what it is said
    of, so a license quoted for an SDK is not judged as the project's."""
    yes = Support(supports="yes", value="2031", subject="main", reason="r")
    parts = ("the Kestrel probe's lander", "the Kestrel probe's orbiter")
    said = [claim(cell="launch", value="2031", quote="Launched: 2031", about=a) for a in parts]

    prompts: list[str] = []

    class Shown(Proposing):
        def run(self, op: DomainOp[Any]) -> Any:
            if isinstance(op, AskLLM) and op.model == "reconciler":
                prompts.append(" ".join(message.content for message in op.messages))
            return super().run(op)

    world = Shown(said, {LAUNCHED.quote: yes})
    judged_read(backend, world)
    assert sorted(next(a for a in parts if a in prompt) for prompt in prompts) == list(parts)


@pytest.mark.parametrize("value", ["", "...", " . "])
def test_a_judgment_with_no_value_cites_nothing(backend, value):
    empty = Support(supports="yes", value=value, subject="main", reason="r")
    assert judged_read(backend, Proposing([LAUNCHED], {LAUNCHED.quote: empty})) == []


def test_each_run_of_a_store_keeps_its_own_spans_and_budget(tmp_path):
    """Two runs worked together, one for a single step. The other settles under a budget just
    above what it spends alone, so no run's spend counts against another's."""
    alone = researched(tmp_path / "alone.db", ASKED, traced_answer(tmp_path))
    budget = spent(deployment.spans_of(tmp_path, str(alone.task))) + READ_PRICE / 2
    store, register = tmp_path / "runs.db", runner.registration(traced_answer(tmp_path))
    wanted = [runner.requested(asked(budget=budget, **more)) for more in ({"steps": 1}, {})]
    one_step, whole = operating.start_runs(store, register, wanted)
    operating.work(store, register, until_empty=True)
    with operating.opened(store, "default") as engine:
        ended = [engine.fetch_task_result(run.task_id) for run in (one_step, whole)]
    assert [snapshot and snapshot.result["cells"] for snapshot in ended] == [
        {"launch": None, "operator": ANSWER["operator"]},
        ANSWER,
    ]
    for started in (one_step, whole):
        spans = deployment.spans_of(tmp_path, str(started.task_id))
        assert spent(spans) == tallies(spans)[READ].asked * READ_PRICE > 0


def test_a_research_task_queued_with_attempts_to_spare_runs_once(tmp_path):
    """A service's cap keeps no checkpoint, so a retry would ask it again and could find room the
    first attempt was refused. A task queued with a hundred attempts asks what a task queued with
    one asks, and fails for good."""
    asks: dict[str, int] = {}

    def offline(session: str) -> MeteredInterpreter:
        def down(op: Any) -> Any:
            asks[session] = asks.get(session, 0) + 1
            raise ConnectionError("the search is down")

        return MeteredInterpreter(llm=down, tools=down, judge=down)

    store, params = tmp_path / "runs.db", runner.requested(ASKED).params
    with closing(SqliteApp(str(store))) as app:
        runner.registration(offline)(app)
        for attempts in (1, 100):
            app.spawn(runner.WORKFLOW, params, max_attempts=attempts)
        while app.work_batch():
            pass
    assert [run.state for run in operating.runs(store)] == ["failed", "failed"]
    once, many = asks.values()
    assert many == once


def test_a_run_started_by_an_earlier_release_is_refused(tmp_path):
    """Its params hold settings the deployment holds now, and it was budgeted by a rule this
    release does not have, so it fails before it asks anything."""
    old = {**ASKED.model_dump(), "held": False, "search": "brave", "run": "a name"}
    store, register = tmp_path / "runs.db", runner.registration(lambda _: answering(Offline()))
    wanted = RunRequestRecord(workflow=runner.WORKFLOW, params=old)
    operating.start_runs(store, register, [wanted])
    operating.work(store, register, until_empty=True)
    (ran,) = operating.runs(store)
    assert ran.state == "failed"
    assert "Extra inputs are not permitted" in str(ran.failure)


@pytest.mark.usefixtures("no_keys")
@pytest.mark.parametrize(
    "command_line",
    [
        ["research", QUESTION, *NAMED],
        ["serve", "--store", "runs.db"],
        ["run", "start", "research", "--store", "runs.db"],
    ],
    ids=["research", "serve", "run start"],
)
def test_a_command_that_would_start_a_run_needs_its_keys_first(
    monkeypatch, tmp_path, capsys, command_line
):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(deployment.CONFIG, raising=False)
    served: list[Any] = []
    monkeypatch.setattr("effective.serving.uvicorn.run", lambda app, **_: served.append(app))
    assert command.main(command_line) == 2
    assert "JEV_API_KEY" in capsys.readouterr().err
    assert served == []


def test_a_worker_without_its_keys_claims_no_run(monkeypatch, tmp_path):
    for variable in KEYS:
        monkeypatch.setenv(variable, "unused")
    deployed, store = deploying(tmp_path), tmp_path / "runs.db"
    operating.start_runs(store, deployment.registration(deployed), [deployed.requested(ASKED)])
    monkeypatch.delenv("TAVILY_API_KEY")
    with pytest.raises(Unresolved, match="TAVILY_API_KEY"):
        operating.work(store, deployment.registration(deployed), until_empty=True)
    assert [run.state for run in operating.runs(store)] == ["ready"]


@pytest.mark.usefixtures("keys")
def test_a_store_answers_every_run_from_one_world(tmp_path):
    """A worker in Kestrel would answer a live question with fiction, so the store refuses it."""
    live, kestrel = (deploying(tmp_path, world=world) for world in ("live", "kestrel"))
    store = tmp_path / "runs.db"
    operating.start_runs(store, deployment.registration(live), [live.requested(ASKED)])
    with pytest.raises(deployment.OtherWorld, match="the world live"):
        operating.work(store, deployment.registration(kestrel), until_empty=True)
    assert [run.state for run in operating.runs(store)] == ["ready"]


@pytest.mark.parametrize("changed", [{"world": "live"}, {"model": "sonnet"}, {"reconcile": None}])
def test_a_run_asked_of_other_services_is_refused_before_it_asks_anything(
    in_kestrel, tmp_path, changed
):
    """A run's config says what answers it, so another deployment's answer would make it false."""
    here, asked_of = (
        deploying(tmp_path / "kept", **({"world": "kestrel", "reconcile": "gpt-6-luna"} | each))
        for each in ({}, changed)
    )
    store = tmp_path / "runs.db"
    (started,) = operating.start_runs(
        store, deployment.registration(here), [asked_of.requested(ASKED)]
    )
    operating.work(store, deployment.registration(here), until_empty=True)
    with operating.opened(str(store), "default") as engine:
        ended = engine.fetch_task_result(started.task_id)
    assert ended is not None
    assert (ended.state, next(iter(changed)) in str(ended.failure)) == ("failed", True)
    assert not (tmp_path / "kept" / deployment.SPANS).exists()


@pytest.mark.parametrize("pairs", [["launch=when", "launch=where"], ["launch=  "]])
def test_a_cell_named_twice_or_that_asks_nothing_is_refused(capsys, pairs):
    assert command.main(["research", QUESTION, *pairs]) == 2
    assert "launch" in capsys.readouterr().err


@pytest.mark.adversarial
def test_a_run_whose_reconciler_was_changed_after_it_was_asked_is_refused(in_kestrel, tmp_path):
    """The run works by its own `reconcile`, so its config alone does not say what it will ask."""
    here = deploying(tmp_path / "kept", world="kestrel")
    wanted, store = here.requested(ASKED), tmp_path / "runs.db"
    changed = wanted.model_copy(update={"params": wanted.params | {"reconcile": "gpt-6-luna"}})
    (started,) = operating.start_runs(store, deployment.registration(here), [changed])
    operating.work(store, deployment.registration(here), until_empty=True)
    with operating.opened(str(store), "default") as engine:
        ended = engine.fetch_task_result(started.task_id)
    assert ended is not None
    assert (ended.state, "reconcile" in str(ended.failure)) == ("failed", True)


@pytest.mark.parametrize("changed", [{"question": " "}, {"cells": {}}])
def test_a_question_with_no_subject_or_no_cell_is_none(changed):
    with pytest.raises(ValidationError):
        Research.model_validate(ASKED.model_dump() | changed)


@pytest.mark.parametrize("steps", ["0", "-1"])
def test_a_run_of_no_steps_is_refused(steps):
    assert command.main(["research", QUESTION, "launch=the year", "--steps", steps]) == 2


def test_a_cell_named_as_no_setting_can_be_is_refused():
    with pytest.raises(Unnamed, match="lowercase letters"):
        cells_of(["Launch-Year=the year it launched"])


def test_the_command_lists_its_subcommands_and_refuses_one_it_lacks(capsys):
    assert command.main([]) == 0
    listed = capsys.readouterr().out
    assert all(name in listed for name in ("research", "question", "run", "serve"))
    assert command.main(["nope"]) == 2
    assert "no subcommand nope" in capsys.readouterr().err


@pytest.fixture
def in_kestrel(monkeypatch, no_keys, tmp_path) -> Path:
    """Deep research deployed as `deploy/kestrel.yaml` sets it, with no key set, its directory
    under `tmp_path`."""
    here = tmp_path / "here.yaml"
    here.write_text(f"dir: {tmp_path / 'kept'}\n")
    kestrel = deployment.LOCAL.with_name("kestrel.yaml")
    monkeypatch.setenv(deployment.CONFIG, f"{kestrel}:{here}")
    return tmp_path / "kept"


@pytest.mark.parametrize("reconcile", ["null", "gpt-6-luna"], ids=["quote", "judged"])
def test_research_deployed_in_kestrel_asks_for_no_key(in_kestrel, tmp_path, capsys, reconcile):
    with (tmp_path / "here.yaml").open("a") as here:
        here.write(f"reconcile: {reconcile}\n")
    assert command.main(["research", QUESTION, *NAMED, "--format", "json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["cells"] == ANSWER
    assert any(claim["support"] for claim in report["claims"]) == (reconcile != "null")
    assert (in_kestrel / deployment.SPANS).exists()


def test_the_command_prints_its_answers_why_it_stopped_and_what_it_spent(in_kestrel, capsys):
    assert command.main(["research", QUESTION, *NAMED]) == 0
    answers, stopped, ops = capsys.readouterr().out.strip().split("\n\n", 2)
    assert [cells(line) for line in answers.splitlines()[2:]] == [
        ["launch", "2031", ", ".join(ANSWER["launch"]["sources"])],
        ["operator", "orbital survey agency", ", ".join(ANSWER["operator"]["sources"])],
    ]
    assert stopped == STOPS["settled"]
    (ran,) = operating.runs(in_kestrel / deployment.STORE)
    assert ops == summary(deployment.spans_of(in_kestrel, str(ran.task_id)), ASKED.budget)


def test_a_question_of_several_subjects_is_a_run_for_each(in_kestrel, monkeypatch, capsys):
    """`question request` starts nothing: `run start -` reads what it wrote, and starts each
    request once however often it is sent."""
    in_kestrel.mkdir()
    store = str(in_kestrel / deployment.STORE)
    facts = [arg for pair in NAMED for arg in ("--fact", pair)]
    asking_ = ["question", "request", QUESTION, "Another probe", *facts, "--steps", "2"]
    assert command.main(asking_) == 0
    requests = capsys.readouterr().out
    assert list(in_kestrel.iterdir()) == []
    for _ in range(2):
        monkeypatch.setattr("sys.stdin", io.StringIO(requests))
        assert command.main(["run", "start", "-", "--store", store]) == 0
    assert command.main(["worker", "start", "--store", store, "--until-empty"]) == 0
    runs = operating.runs(store)
    assert sorted(run.state for run in runs) == ["completed", "completed"]
    with runread.opened(store) as reads:
        asked_ = [runner.asked_of(run.params or {}) for run in reads.runs()]
    assert sorted((run.question, run.steps) for run in asked_) == [
        ("Another probe", 2),
        (QUESTION, 2),
    ]
    assert [run.cells for run in asked_] == [CELLS, CELLS]


KESTREL, MERLIN = kestrel.PROBES


@pytest.fixture
def probed(in_kestrel, monkeypatch, capsys) -> str:
    """A store whose worker answered the Kestrel and Merlin probes, each asked the same facts,
    with no server: `question request`, `run start -`, and `worker start`."""
    in_kestrel.mkdir()
    store = str(in_kestrel / deployment.STORE)
    facts = [f"--fact={name}={asks}" for name, asks in kestrel.FACTS.items()]
    assert command.main(["question", "request", *kestrel.PROBES, *facts]) == 0
    monkeypatch.setattr("sys.stdin", io.StringIO(capsys.readouterr().out))
    assert command.main(["run", "start", "-", "--store", store]) == 0
    assert command.main(["worker", "start", "--store", store, "--until-empty"]) == 0
    capsys.readouterr()
    return store


def table_rows(printed: str) -> list[list[str]]:
    """A markdown table's rows, its head first, each cell's text as written: split at the pipes
    no backslash escapes, and unescaped. The line after the head is its rule."""
    head, _rule, *rows = [line for line in printed.splitlines() if line.startswith("|")]
    return [
        [re.sub(r"\\(.)", r"\1", cell).strip() for cell in re.split(r"(?<!\\)\|", line[1:-1])]
        for line in [head, *rows]
    ]


def said(capsys) -> list[dict[str, Any]]:
    """The records a command wrote as JSON lines."""
    return [json.loads(line) for line in capsys.readouterr().out.splitlines()]


@pytest.mark.parametrize("of", [[], ["--of", "operator", "--of", "launch"]], ids=["last", "named"])
def test_the_subjects_asked_the_same_facts_are_compared_from_the_command_line(probed, capsys, of):
    """`question compare` gives each fact of each subject asked the same facts, those of the
    question asked last or of the facts named, as `question show` gives a question's: its
    settled value, or why it is unsettled."""
    assert command.main(["question", "compare", "--store", probed, "--format", "jsonl", *of]) == 0
    facts = {(one["subject"], one["fact"]): one for one in said(capsys)}
    assert facts[KESTREL, "launch"]["value"] == "2031"
    assert facts[KESTREL, "operator"]["value"] == "Orbital Survey Agency"
    assert (facts[MERLIN, "launch"]["value"], facts[MERLIN, "launch"]["unsettled"]) == (
        None,
        "Sites disagree",
    )
    assert facts[MERLIN, "operator"]["unsettled"] == "Only one site says"


def test_a_comparison_is_chosen_by_its_facts_or_by_a_question_and_not_both(probed, capsys):
    assert command.main(["question", "list", "--store", probed, "--format", "jsonl"]) == 0
    (like, _) = [one["question"] for one in said(capsys)]
    both = ["--like", like, "--of", "launch", "--of", "operator"]
    assert command.main(["question", "compare", "--store", probed, *both]) == 2
    refused = capsys.readouterr()
    assert refused.out == ""
    assert "--of" in refused.err
    assert "--like" in refused.err


@pytest.mark.parametrize(
    "of", [["--of", "launch"], ["--of", "mass", "--of", "launch", "--of", "operator"]]
)
def test_facts_no_question_asked_together_are_not_compared(probed, capsys, of):
    assert command.main(["question", "compare", "--store", probed, *of]) == 2
    refused = capsys.readouterr().err
    assert "no question has asked" in refused
    assert deployment.STORE not in refused


def test_facts_of_one_name_asked_in_other_words_are_compared_as_each_question_asked(
    probed, capsys
):
    """Two questions that name the same facts in other words are told apart: the names alone
    are refused, and a question of either compares the subjects asked as it was."""
    elsewhere = {"launch": "the year its mission began", "operator": "who runs it"}
    asked = settings.Research(question="Osprey probe", cells=elsewhere)
    operating.start_runs(probed, command.production, [deployment.deployment().requested(asked)])
    assert (
        command.main(
            ["question", "compare", "--store", probed, "--of", "launch", "--of", "operator"]
        )
        == 2
    )
    assert "asked in other words" in capsys.readouterr().err
    assert command.main(["question", "list", "--store", probed, "--format", "jsonl"]) == 0
    named = {one["subject"]: one["question"] for one in said(capsys)}
    for subject, alike in [(KESTREL, {KESTREL, MERLIN}), ("Osprey probe", {"Osprey probe"})]:
        like = ["--like", named[subject], "--format", "jsonl"]
        assert command.main(["question", "compare", "--store", probed, *like]) == 0
        assert {row["subject"] for row in said(capsys)} == alike


def test_a_store_no_question_was_asked_in_has_nothing_to_compare(in_kestrel, capsys):
    in_kestrel.mkdir()
    store = str(in_kestrel / deployment.STORE)
    operating.store_init(store)
    assert command.main(["question", "compare", "--store", store]) == 2
    refused = capsys.readouterr().err
    assert "no question has been asked" in refused
    assert deployment.STORE not in refused


def test_each_question_is_listed_with_its_subject_and_where_it_stands(probed, capsys):
    assert command.main(["question", "list", "--store", probed, "--format", "jsonl"]) == 0
    listed = said(capsys)
    assert sorted((one["subject"], one["standing"], one["older"]) for one in listed) == [
        (KESTREL, "answered", False),
        (MERLIN, "answered", False),
    ]
    assert all(one["facts"] == ["launch", "operator"] for one in listed)


def _a_day_later() -> uuid.UUID:
    """A task id a day after now, as a run asked tomorrow has."""
    later = int((datetime.now(UTC) + timedelta(days=1)).timestamp() * 1000)
    random = uuid.uuid4().int & ((1 << 62) - 1)
    return uuid.UUID(int=(later << 80) | (0x7 << 76) | (0b10 << 62) | random)


def test_an_answer_from_before_a_run_that_did_not_finish_is_older_on_every_surface(
    probed, capsys, monkeypatch
):
    """Kestrel asked again and cancelled before its worker took it keeps its answer, which
    `question list`, `question show`, and `question compare` each call older, with the day it
    was asked."""
    (again, _) = [
        deployment.deployment().requested(settings.Research(question=subject, cells=kestrel.FACTS))
        for subject in kestrel.PROBES
    ]
    with monkeypatch.context() as patched:
        patched.setattr(sqlite_engine, "uuid7", _a_day_later)
        (started,) = operating.start_runs(probed, command.production, [again])
    assert command.main(["run", "cancel", str(started.task_id), "--store", probed]) == 0
    capsys.readouterr()
    assert command.main(["question", "list", "--store", probed, "--format", "jsonl"]) == 0
    listed = {one["subject"]: one for one in said(capsys)}
    assert (listed[KESTREL]["standing"], listed[KESTREL]["older"]) == ("did not finish", True)
    asked = listed[KESTREL]["asked"]
    shown = ["question", "show", listed[KESTREL]["question"], "--store", probed]
    assert command.main([*shown, "--format", "jsonl"]) == 0
    assert {(fact["older"], fact["asked"]) for fact in said(capsys)} == {(True, asked)}
    assert command.main(["question", "compare", "--store", probed, "--format", "jsonl"]) == 0
    compared = {(one["subject"], one["fact"]): one for one in said(capsys)}
    launch = compared[KESTREL, "launch"]
    assert (launch["older"], launch["asked"], launch["value"]) == (True, asked, "2031")
    assert compared[MERLIN, "launch"]["older"] is False
    assert command.main(["question", "compare", "--store", probed, "--wide"]) == 0
    _, *rows = table_rows(capsys.readouterr().out)
    wide = {row[0].split(" (")[0]: row[0] for row in rows}
    on = datetime.fromisoformat(asked)
    assert wide[KESTREL] == f"{KESTREL} (as asked on {on:%B} {on.day}, {on.year})"
    assert wide[MERLIN] == MERLIN


def test_a_question_shows_each_fact_and_what_its_answer_says_of_it(probed, capsys):
    assert command.main(["question", "list", "--store", probed, "--format", "jsonl"]) == 0
    named = {one["subject"]: one["question"] for one in said(capsys)}
    shown = ["question", "show", named[MERLIN], "--store", probed, "--format", "jsonl"]
    assert command.main(shown) == 0
    launch, operator = said(capsys)
    assert (launch["fact"], launch["value"], launch["unsettled"]) == (
        "launch",
        None,
        "Sites disagree",
    )
    assert operator["unsettled"] == "Only one site says"
    assert command.main(["question", "show", "nothing", "--store", probed]) == 2
    refused = capsys.readouterr().err
    assert "no question" in refused
    assert deployment.STORE not in refused


def test_a_question_s_standing_is_its_runs_under_way_first():
    """A question with a run still under way is being researched, whatever a later run did."""
    wanted = runner.asked_of(
        {
            **settings.Settings().model_dump(),
            "question": KESTREL,
            "cells": kestrel.FACTS,
            "reconcile": None,
        }
    )

    def asked(state: RunState, report: dict | None = None) -> answers.Asked:
        return answers.Asked(
            RunStatus(uuid.uuid4(), runner.WORKFLOW, state, str(state)), wanted, report
        )

    failed, live = asked(RunState.FAILED), asked(RunState.RUNNING)
    assert answers.Question((failed, live)).standing == "being researched"
    assert answers.Question((failed,)).standing == "did not finish"


@pytest.mark.parametrize("subjects", [[" "], [QUESTION, " "]], ids=["blank", "one blank"])
def test_a_blank_subject_is_refused_before_any_request_is_written(in_kestrel, capsys, subjects):
    assert command.main(["question", "request", *subjects, "--fact", "launch=the year"]) == 2
    assert capsys.readouterr().out == ""


def test_a_run_s_params_name_every_setting_it_was_asked_with():
    """A run started with params that leave a setting out is refused, rather than given today's
    default, which a later release may change; the params' schema says so."""
    with pytest.raises(ValidationError, match="steps"):
        runner.asked_of({"question": QUESTION, "cells": CELLS, "reconcile": None})
    schema = runner.Run.model_json_schema()
    assert set(settings.Settings.model_fields) <= set(schema["required"])
    assert not any("default" in field for field in schema["properties"].values())


def test_a_reader_reads_the_questions_over_http_as_on_the_command_line(probed, monkeypatch):
    auditor = signed_in(Path(probed), "auditor", monkeypatch)
    listed = auditor.get("/question/list").raise_for_status().json()["records"]
    assert sorted(one["subject"] for one in listed) == [KESTREL, MERLIN]
    compared = auditor.get("/question/compare").raise_for_status().json()["records"]
    operated = {(one["subject"], one["fact"]): one["value"] for one in compared}
    assert operated[KESTREL, "operator"] == "Orbital Survey Agency"
    researcher = signed_in(Path(probed), "researcher", monkeypatch)
    blank = researcher.get("/question/request", params={"subjects": "", "fact": "a=A"})
    assert blank.status_code == 422


@pytest.mark.usefixtures("in_kestrel")
@pytest.mark.parametrize(
    "line", [[QUESTION], ["--fact", "launch=the year"], [QUESTION, "--fact", "launch"]]
)
def test_a_request_names_a_subject_and_each_fact_it_wants(capsys, line):
    assert command.main(["question", "request", *line]) == 2
    assert capsys.readouterr().out == ""


def signed_in(store: Path, name: str, monkeypatch) -> TestClient:
    """A browser on the server `deep-research serve` starts over `store`, signed in as `name`."""
    served: list = []
    monkeypatch.setattr("effective.serving.uvicorn.run", lambda app, **_: served.append(app))
    assert command.main(["serve", "--store", str(store)]) == 0
    here = "http://127.0.0.1:8000"
    client = TestClient(served[0], base_url=here)
    client.post("/signin", data={"name": name}, headers={"origin": here}).raise_for_status()
    return client


@pytest.mark.parametrize(
    ("key", "named"),
    [
        ("governed", "step 1: act"),
        ("d:0;gather:0,0;node;lead:a,sha256-9;step;tool:search", "step 1: act"),
        ("d:9;gather:0,0;node;lead:a,sha256-9;step;judge:worth", "step 10: score the new leads"),
        ("cell:launch;it:0;step;llm:group", "after the steps: group spellings"),
    ],
)
def test_a_key_names_its_phase(key, named):
    assert phase(key) == named


@pytest.mark.parametrize(
    "key",
    [
        "cell:launch;step;llm:read",
        "d:0;step;tool:other",
        "d:0;step;llm:search",
        "d:early;step;tool:search",
        "step;tool;knowledge:main",
    ],
)
def test_a_key_the_research_does_not_write_is_outside_its_view(key):
    with pytest.raises(operating.OutsideView):
        phase(key)


FRAMEWORK_FACTS = {
    "license": "License",
    "maintainer": "Maintainer",
    "storage": "Storage",
    "languages": "Languages it has SDKs in",
}
"""The comparison's facts, in the words of the runs whose searches it reuses."""


def _script(name: str, cwd: Path, **env: str) -> subprocess.CompletedProcess[str]:
    """The example's script `name`, run in `cwd` as a person would after `uv sync`, with the
    environment as it is but for `env`."""
    path = f"{Path(sys.executable).parent}:{os.environ['PATH']}"
    script = Path(deployment.__file__).parent / name
    return subprocess.run(
        ["bash", script], cwd=cwd, env={**os.environ, "PATH": path, **env},
        capture_output=True, text=True,
    )  # fmt: skip


@pytest.mark.journey
def test_the_walkthrough_s_script_settles_both_cells_with_no_key(tmp_path, no_keys):
    """`kestrel.sh` from an empty directory, its run then listed from the store. A deployment the
    shell already names is not the one it uses."""
    ran = _script("kestrel.sh", tmp_path, **{deployment.CONFIG: str(tmp_path / "elsewhere.yaml")})
    assert ran.returncode == 0, ran.stderr
    assert STOPS["settled"] in ran.stdout
    (listed,) = operating.runs(str(tmp_path / ".kestrel" / deployment.STORE))
    assert listed.state == "completed"


@pytest.mark.journey
def test_the_comparison_s_script_asks_five_subjects_and_starts_none_without_its_keys(
    tmp_path, no_keys
):
    """`frameworks.sh` from an empty directory with no key: it writes a request for each subject,
    each asked the same facts and judged by the deployment's model, and then refuses for the
    missing key before any run starts, so it spends nothing."""
    ran = _script("frameworks.sh", tmp_path)
    assert ran.returncode == 2
    assert "JEV_API_KEY" in ran.stderr
    lines = (tmp_path / ".deep_research" / "frameworks.jsonl").read_text().splitlines()
    requests = [operating.RunRequestRecord.model_validate_json(line) for line in lines]
    asked = [runner.asked_of(r.params) for r in requests]
    assert sorted(a.question for a in asked) == sorted(
        ["LangGraph", "PydanticAI", "Temporal", "DBOS", "Inngest"]
    )
    assert all(a.cells == FRAMEWORK_FACTS for a in asked)
    assert {a.reconcile for a in asked} == {"gpt-6-luna"}
    assert None not in {r.key for r in requests}
    assert len({r.key for r in requests}) == len(requests)
    assert operating.runs(str(tmp_path / ".deep_research" / deployment.STORE)) == []


@pytest.mark.parametrize(
    "asked", [[QUESTION], ["--question", QUESTION], [f"--question={QUESTION}"]]
)
def test_a_run_takes_its_question_first_or_as_its_flag(asked):
    seen: list[Research] = []
    asks = questioned(
        settings.RESEARCH, Research, lambda given: seen.append(given) or Report(t""), name="q"
    )
    asks([*asked, "launch=the year"])
    assert [(r.question, r.cells) for r in seen] == [(QUESTION, {"launch": "the year"})]


@pytest.mark.parametrize("cells", [[], ["launch"]], ids=["no cell", "a cell with no name"])
def test_a_question_without_its_cells_is_refused_and_runs_nothing(in_kestrel, cells):
    assert command.main(["research", QUESTION, *cells]) == 2
    assert not in_kestrel.exists()


@pytest.mark.parametrize("cells", [{"launch": " "}, {"Launch": "the year"}])
def test_a_run_refuses_a_cell_that_asks_nothing_or_is_misnamed(cells):
    with pytest.raises(ValidationError) as refused:
        Research.model_validate({"cells": cells})
    assert ("cells",) in [error["loc"] for error in refused.value.errors()]


def test_config_show_prints_each_setting_of_a_run_and_the_layer_that_set_it(in_kestrel, capsys):
    argv = ["config", "show", "research", QUESTION, "launch=the year", "--steps", "2"]
    assert command.main(argv) == 0
    table = [line for line in capsys.readouterr().out.splitlines() if line.startswith("|")]
    rows = {cells(line)[0]: cells(line)[1:] for line in table[2:]}
    assert rows["`steps`"] == ["`2`", "cli"]
    assert rows["`pick`"] == ['`"worth"`', "base"]
    assert not in_kestrel.exists()


def test_a_run_takes_its_cells_up_to_the_first_flag_and_a_flag_its_value(capsys):
    argv = ["config", "show", "research", "Q=x", "a=A", "--format", "json"]
    assert command.main(argv) == 0
    table = [line for line in capsys.readouterr().out.splitlines() if line.startswith("|")]
    rows = {cells(line)[0]: cells(line)[1] for line in table[2:]}
    assert (rows["`question`"], rows["`format`"], rows["`cells`"]) == (
        '`"Q=x"`',
        '`"json"`',
        '`{"a": "A"}`',
    )


@pytest.mark.parametrize("flag", ["--help", "-h"])
def test_run_shows_its_flags_with_no_question_or_cell(capsys, flag):
    assert command.main(["research", flag]) == 0
    assert "--budget" in capsys.readouterr().out


@pytest.fixture
def deployed(monkeypatch, keys, tmp_path) -> Path:
    """A live deployment of deep research whose directory is `tmp_path/deployed`, operated by an
    auditor, with every run answered by `traced_answer`."""
    root = tmp_path / "deployed"
    config = tmp_path / "research.yaml"
    people = "people: [{name: auditor, roles: [auditor]}]"
    config.write_text(f"dir: {root}\noperating: {{{people}}}\n")
    monkeypatch.setenv(deployment.CONFIG, f"{deployment.LOCAL}:{config}")
    monkeypatch.setattr(deployment, "live", lambda at, session: traced_answer(at.root)(session))
    return root


def costs(records: Iterable[dict[str, Any]]) -> list[float | None]:
    """The cost of each read node among a graph's records."""
    nodes = (r["node"] for r in records if r["kind"] == "node")
    return [node["cost"] for node in nodes if "llm:read" in node["key"]]


def test_a_research_run_is_operated_and_measured_by_the_deployment(deployed, monkeypatch, capsys):
    """`research` keeps its run in the deployment's store; `run list` lists it; and `run graph` and
    the served run page measure its reads by the deployment's spans."""
    assert command.main(["research", QUESTION, *NAMED]) == 0
    capsys.readouterr()
    store = str(deployed / deployment.STORE)
    where = ["--store", store, "--format", "jsonl"]
    assert command.main(["run", "list", *where]) == 0
    (listed,) = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert (listed["workflow"], listed["state"]) == (runner.WORKFLOW, "completed")
    assert command.main(["run", "graph", listed["task_id"], *where]) == 0
    drawn = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert costs(drawn)
    assert set(costs(drawn)) == {READ_PRICE}

    served: list = []
    monkeypatch.setattr("effective.serving.uvicorn.run", lambda app, **_: served.append(app))
    assert command.main(["serve", "--store", store]) == 0
    (app,) = served
    served_at = "http://127.0.0.1:8000"  # the origin `serve` signs in at, by default
    with TestClient(app, base_url=served_at) as auditor:
        auditor.post("/signin", data={"name": "auditor"}, headers={"origin": served_at})
        answered = auditor.get("/run/graph", params={"task": listed["task_id"]})
    assert answered.status_code == 200
    assert set(costs(answered.json()["records"])) == {READ_PRICE}


def test_the_deployment_registers_the_research(capsys):
    assert command.main(["workflow", "list", "--format", "jsonl"]) == 0
    listed = {json.loads(line)["name"] for line in capsys.readouterr().out.splitlines()}
    assert listed == {runner.WORKFLOW}


def test_runs_asked_the_same_of_the_same_services_are_one_group(tmp_path):
    """Each run carries the config it resolves from, with what answers it, so `run list --config`
    and `run compare` group runs by what they were asked, and of whom."""
    given = {
        "small": deploying(tmp_path).requested(asked(budget=0.5)),
        "large": deploying(tmp_path).requested(asked(budget=1.0)),
        "large again": deploying(tmp_path).requested(asked(budget=1.0)),
        "read by another": deploying(tmp_path, model="sonnet").requested(asked(budget=1.0)),
    }
    digests = {name: wanted.params[CONFIG_PARAM]["digest"] for name, wanted in given.items()}
    assert digests["large"] == digests["large again"]
    assert len(set(digests.values())) == 3
    assert len({wanted.key for wanted in given.values()}) == len(given)


def test_a_question_with_no_answer_says_why(probed, capsys):
    asked = settings.Research(question="Osprey probe", cells=kestrel.FACTS)
    (started,) = operating.start_runs(
        probed, command.production, [deployment.deployment().requested(asked)]
    )
    assert command.main(["question", "list", "--store", probed, "--format", "jsonl"]) == 0
    named = {one["subject"]: one["question"] for one in said(capsys)}
    shown = ["question", "show", named["Osprey probe"], "--store", probed]
    assert command.main(shown) == 2
    assert "Osprey probe is still being researched" in capsys.readouterr().err
    assert command.main(["run", "cancel", str(started.task_id), "--store", probed]) == 0
    capsys.readouterr()
    assert command.main(shown) == 2
    assert "The research on Osprey probe did not finish" in capsys.readouterr().err


def test_a_wide_comparison_is_a_row_for_each_subject_and_a_column_for_each_fact(probed, capsys):
    """`--wide` lays the comparison out as the comparison page does: each settled value, or why
    a fact is unsettled and what the sites said."""
    assert command.main(["question", "compare", "--store", probed, "--wide"]) == 0
    head, *rows = table_rows(capsys.readouterr().out)
    assert head == ["Subject", "Launch", "Operator"]
    by_subject = {row[0]: row[1:] for row in rows}
    assert by_subject[KESTREL] == ["2031", "Orbital Survey Agency"]
    launch, operator = by_subject[MERLIN]
    assert launch.startswith("Sites disagree: ")
    assert operator.startswith("Only one site says")


@pytest.mark.parametrize("format", ["json", "jsonl"])
def test_a_wide_comparison_is_a_table_and_refuses_a_format_for_records(probed, capsys, format):
    wide = ["question", "compare", "--store", probed, "--wide", "--format", format]
    assert command.main(wide) == 2
    refused = capsys.readouterr()
    assert (refused.out, "--wide" in refused.err) == ("", True)
