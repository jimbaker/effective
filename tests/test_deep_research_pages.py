"""Deep research's own pages (`examples.deep_research.pages`), read and used as a person with a
browser does: every question is asked, started, and read over HTTP, in Kestrel, the example's
fictional web. Its Kestrel probe settles both facts; its Merlin probe settles neither, since two
sites give two launch years and one site alone names the operator.
"""

import re
import threading
from contextlib import nullcontext
from html import unescape
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import pytest
from _html import elements
from fastapi.testclient import TestClient
from pydantic import field_validator
from tdom import html
from test_deep_research import in_kestrel, no_keys, signed_in, table_rows

from effective import operating
from effective.api import Effect, call_tool, scoped
from effective.command import Report
from effective.handlers.durable import DurableHandler
from effective.interpreters.web import Fetched, Page, Unreached
from effective.keys import Key
from effective.markdown import plain
from effective.nouns import Noun
from effective.operating import QueueOptions
from effective.operating_api import SignedIn, System, Worker, api
from effective.runs import RunState, RunStatus
from examples.deep_research import __main__ as command
from examples.deep_research import answers, deployment, kestrel, pages, runner
from examples.deep_research.runner import Run
from examples.deep_research.settings import Research

__all__ = ["in_kestrel", "no_keys"]

KESTREL, MERLIN = kestrel.PROBES
FACTS = "Launch: the year it launched\nOperator: the agency that operates it"
OPERATING = re.compile(r"\b(task|queue|cell|lead|workflow|run|worker|checkpoint)s?\b", re.I)
"""Words of the machinery, which a reader has no use for."""

pytestmark = pytest.mark.usefixtures("in_kestrel")


@pytest.fixture
def store(in_kestrel) -> str:
    in_kestrel.mkdir()
    made = str(in_kestrel / deployment.STORE)
    operating.store_init(made)
    return made


@pytest.fixture
def researcher(store, monkeypatch) -> TestClient:
    return signed_in(Path(store), "researcher", monkeypatch)


@pytest.mark.parametrize(
    ("name", "asks"),
    [
        ("researcher", True),
        ("controller", True),
        ("cfo", True),
        ("admin", True),
        ("auditor", False),
    ],
)
def test_whoever_operates_the_research_may_ask_a_question(store, monkeypatch, name, asks):
    home = signed_in(Path(store), name, monkeypatch).get("/").raise_for_status().text
    assert ('href="/ask"' in home) == asks


def text(shown: str) -> str:
    """What a page's main part, or a fragment of one, says."""
    _, main, body = shown.partition("<main")
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", main + body or shown)).split())


def review(client: TestClient, *subjects: str, facts: str = FACTS, **typed: str) -> str:
    asked = {"subjects": "\n".join(subjects), "facts": facts, **typed}
    return client.get("/ask", params=asked).raise_for_status().text


def posted(client: TestClient, shown: str) -> Any:
    """The answer to pressing the button of the page's one form that posts."""
    main = shown[shown.index("<main") :]
    (form,) = re.findall(r'<form method="post".*?</form>', main, flags=re.S)
    (action,) = re.findall(r'action="([^"]+)"', form)
    fields: dict[str, list[str]] = {}
    for name, value in re.findall(r'name="([^"]+)"\s+value="([^"]*)"', form):
        fields.setdefault(name, []).append(unescape(value))
    here = {"origin": "http://127.0.0.1:8000"}
    return client.post(unescape(action), data=fields, headers=here, follow_redirects=False)


def worked() -> None:
    """Wait for the server's own worker, which starting a question sets to work."""
    for thread in threading.enumerate():
        if thread.name == "effective-worker":
            thread.join(30)


def answered(client: TestClient, *subjects: str, **typed: str) -> str:
    """The page a person is sent to once they start `subjects`, read once they are answered."""
    started = posted(client, review(client, *subjects, **typed))
    assert started.status_code == 303
    worked()
    return client.get(started.headers["location"]).raise_for_status().text


@pytest.mark.journey
def test_a_person_asks_reviews_starts_and_reads_an_answer_with_its_sources(researcher, store):
    assert 'href="/ask"' in researcher.get("/").text
    shown = review(researcher, KESTREL, limit="0.50")
    assert "allowed $0.50" in text(shown)
    assert operating.runs(store) == []
    said = answered(researcher, KESTREL)
    launch, operator = re.findall(r'<article class="card">.*?</article>', said, flags=re.S)
    assert re.findall(r"<title>(.*?)</title>|<h1>(.*?)</h1>", said) == [
        (f"{KESTREL}, Effective", ""),
        ("", KESTREL),
    ]
    assert "2031" in text(launch).partition("Other sites say otherwise")[0]
    assert "2029" in text(launch).partition("Other sites say otherwise")[2]
    assert "Orbital Survey Agency" in text(operator)
    assert "Other sites" not in operator, "the blog's quote of another operator is not on its page"
    assert f'href="{kestrel.NEWS}"' in launch
    assert "launched in 2031" in text(launch)
    assert "two sites agree on every fact" in text(said)
    home = text(researcher.get("/").text)
    assert KESTREL in home
    assert "2 of 2" in home


@pytest.mark.spine
def test_the_operating_pages_say_what_each_run_researches_and_open_its_steps(researcher, store):
    """From the workflow, to its runs, each in words, to the steps one took: no page on the way
    asks a person to know a run by its id."""
    answered(researcher, KESTREL)
    (started,) = operating.runs(store)
    workflows = researcher.get("/view/workflow/list").text
    (workflow,) = re.findall(r'href="(/view/workflow/show[^"]*)"', workflows)
    (runs,) = re.findall(r'href="(/view/run/list\?[^"]*)"', researcher.get(workflow).text)
    listed = researcher.get(runs).text
    assert f"{KESTREL}: launch, operator" in text(listed)
    (graph,) = set(re.findall(r'href="(/view/run/graph[^"]*)"', listed))
    assert str(started.task_id) in graph
    assert "step 1: act" in text(researcher.get(graph).text)


def test_questions_whose_facts_differ_only_in_what_they_ask_have_their_own_names(researcher):
    for asks in ("the year it launched", "the month it launched"):
        answered(researcher, KESTREL, MERLIN, facts=f"Launch: {asks}")
    home = researcher.get("/").text
    links = dict(re.findall(r'<a href="(/(?:questions|compare)/[^"]+)">(.*?)</a>', home, re.S))
    assert len(links) == 6
    assert len(set(links.values())) == len(links)
    titles = {*(re.findall(r"<title>(.*?)</title>", researcher.get(at).text)[0] for at in links)}
    assert len(titles) == len(links)


def test_a_run_of_another_workflow_or_release_is_described_by_no_words():
    for name, params in (("other", {}), (runner.WORKFLOW, {"question": "asked before"})):
        run = RunStatus(uuid4(), name, RunState.READY, "pending", params=params)
        assert answers.described(run) is None


def test_a_fact_that_does_not_settle_says_why_and_what_each_site_says(researcher):
    said = answered(researcher, MERLIN, facts=FACTS + "\nMass: how much it weighs")
    launch, mass, operator = sorted(
        map(text, re.findall(r"<article.*?</article>", said, flags=re.S))
    )
    assert "Sites disagree" in launch
    assert "2034" in launch
    assert "2036" in launch
    assert "Only one site says" in operator
    assert "Harbor Institute" in operator
    assert "Not found" in mass


def test_subjects_asked_for_the_same_facts_are_compared_a_subject_a_row(researcher):
    said = text(answered(researcher, KESTREL, MERLIN))
    assert said.index(KESTREL) < said.index("2031") < said.index(MERLIN) < said.index("2034")
    assert re.search(r'href="/compare/', researcher.get("/").text)


def test_starting_twice_from_one_review_researches_once_and_asking_again_researches_anew(
    researcher, store
):
    shown = review(researcher, KESTREL)
    assert [posted(researcher, shown).status_code for _ in range(2)] == [303, 303]
    worked()
    assert len(operating.runs(store)) == 1
    said = answered(researcher, KESTREL)
    assert len(operating.runs(store)) == 2
    assert len(re.findall(r"Asked on [\w ,:]+?, completed", text(said))) == 2


def test_asking_again_fills_in_the_form_and_allows_more_of_what_stopped_it(researcher):
    """A budget of one cent stops the question before any fact settles."""
    said = answered(researcher, KESTREL, limit="0.01")
    assert "spent what it was allowed" in text(said)
    assert "Needs a look" in text(researcher.get("/").text)
    (again,) = re.findall(r'href="(/ask\?[^"]+)"', said)
    typed = {name: one for name, (one,) in parse_qs(urlsplit(unescape(again)).query).items()}
    assert (typed["subjects"], typed["facts"], typed["limit"]) == (KESTREL, FACTS, "0.02")
    assert "Ready to start" in researcher.get(unescape(again)).text


def test_a_question_under_way_asks_for_its_page_again_and_can_be_stopped(researcher, store):
    (wanted,) = pages.asked_for({"subjects": KESTREL, "facts": FACTS})
    production, deployed = command.production, deployment.deployment()
    operating.start_runs(store, production, [deployed.requested(wanted)])
    at = f"/questions/{answers.question_id(KESTREL, wanted.cells)}"
    shown = researcher.get(at).text
    assert re.search(rf'data-refresh hx-get="{at}" hx-trigger="every \d+s"', shown)
    assert "waiting for its turn" in text(shown)
    assert 'hx-get="/"' in researcher.get("/").text
    assert posted(researcher, shown).headers["location"] == at
    stopped = researcher.get(at).text
    assert "hx-trigger" not in stopped
    assert "It was stopped" in text(stopped)


def test_an_auditor_reads_every_answer_and_is_offered_no_question_to_ask(
    researcher, store, monkeypatch
):
    said = answered(researcher, KESTREL)
    (record,) = re.findall(r'href="(/ask\?[^"]+)"', said)
    auditor = signed_in(Path(store), "auditor", monkeypatch)
    at = f"/questions/{answers.question_id(KESTREL, pages.wanted_facts(FACTS))}"
    for path in ("/", at):
        shown = auditor.get(path).raise_for_status().text
        assert KESTREL in shown
        assert "/ask" not in shown
    assert auditor.get(unescape(record)).status_code == 403
    assert posted(auditor, review(researcher, KESTREL)).status_code == 403
    assert len(operating.runs(store)) == 1


@pytest.mark.parametrize(
    ("typed", "field", "said"),
    [
        ({"facts": FACTS}, "subjects", "at least one subject"),
        ({"subjects": " ", "facts": " ", "limit": "lots"}, "subjects", "at least one subject"),
        ({"subjects": KESTREL}, "facts", "at least one fact"),
        ({"subjects": KESTREL, "facts": "2031: when"}, "facts", "Begin each fact with a letter"),
        ({"subjects": KESTREL, "facts": "Launch:"}, "facts", "Begin each fact with a letter"),
        ({"subjects": KESTREL, "facts": "A b: x\na-b: y"}, "facts", "Two facts are called A b"),
        ({"subjects": KESTREL, "facts": FACTS, "limit": "lots"}, "limit", "an amount in dollars"),
        ({"subjects": KESTREL, "facts": FACTS, "limit": "nan"}, "limit", "an amount in dollars"),
        ({"subjects": KESTREL, "facts": FACTS, "limit": "-1"}, "limit", "an amount in dollars"),
        ({"subjects": KESTREL, "facts": FACTS, "limit": ""}, "limit", "an amount in dollars"),
    ],
)
def test_a_question_that_cannot_be_asked_says_at_the_field_what_to_change_and_offers_no_start(
    researcher, typed, field, said
):
    shown = researcher.get("/ask", params=typed).raise_for_status().text
    (wrong,) = [one for one in elements(shown) if "aria-invalid" in one.attrs]
    assert (wrong.attrs["name"], wrong.attrs["aria-invalid"]) == (field, "true")
    (told,) = [
        one for one in elements(shown) if one.attrs.get("id") == wrong.attrs["aria-describedby"]
    ]
    assert said in told.text
    assert [one for one in elements(shown) if "autofocus" in one.attrs] == [wrong]
    fields = {
        one.attrs["name"]: one for one in elements(shown) if one.tag in {"input", "textarea"}
    }
    kept = {name: fields[name].attrs.get("value", fields[name].text) for name in typed}
    assert kept == typed
    assert 'method="post"' not in shown[shown.index("<main") :]


def test_facts_in_ordinary_words_are_named_by_themselves_and_read_back_as_typed():
    cells = pages.wanted_facts("Who owns it?\n\n  License: the license it is under  ")
    assert cells == {"who_owns_it": "Who owns it?", "license": "the license it is under"}
    assert pages.wanted_facts(pages._typed(cells)) == cells


def test_facts_a_command_named_or_a_person_abbreviated_are_read_back_as_the_same_question():
    assert pages.wanted_facts(pages._typed({"eps_": "a share's profit"})) == {
        "eps_": "a share's profit"
    }
    cells = pages.wanted_facts("EBITDA: for 2025\nP/E: the latest")
    assert list(cells) == ["ebitda", "p_e"]
    assert pages.wanted_facts(pages._typed(cells)) == cells
    assert [fact.name for fact in answers.facts(cells, {"claims": [], "cells": {}})] == [
        "EBITDA",
        "P/E",
    ]


@pytest.mark.parametrize(
    "cells",
    [{"year": "Year: 2031"}, {"p_e": "P/E"}, {"who_owns_it": "Who owns it?"}, {"a": "b: c"}],
)
def test_asking_again_asks_for_the_same_facts(cells):
    assert pages.wanted_facts(pages._typed(cells)) == cells


def test_a_fact_typed_alone_is_called_what_was_typed():
    cells = pages.wanted_facts("P/E\nEBITDA")
    held = answers.facts(cells, {"claims": [], "cells": {}})
    assert [fact.name for fact in held] == ["P/E", "EBITDA"]


def test_what_the_review_shows_is_what_the_question_is_started_with(researcher, store):
    """A fraction of a cent is rounded before the page shows it, and a look is the rounds named."""
    shown = review(researcher, KESTREL, limit="0.014", look="3")
    assert "allowed $0.01" in text(shown)
    posted(researcher, shown)
    worked()
    (question,) = answers.answers(store, "default").questions
    wanted = question.latest.wanted
    assert (wanted.budget, wanted.steps) == (0.01, 3)
    assert (wanted.pick, wanted.second_source, wanted.until_settled) == ("worth", True, True)


def test_a_question_given_rounds_no_look_names_is_asked_again_with_as_many(researcher):
    shown = review(researcher, KESTREL, look="100")
    assert "as before, 100 rounds" in text(shown)
    (wanted,) = pages.asked_for({"subjects": KESTREL, "facts": FACTS, "look": "100"})
    assert wanted.steps == 100


def test_a_question_asked_twice_is_under_way_until_both_are_done(researcher, store, monkeypatch):
    """Stopping the later one leaves the earlier to run, and each Stop names the one it stops. The
    server's worker is held still, or it would answer the earlier one meanwhile."""
    monkeypatch.setattr(Worker, "__call__", lambda _: None)
    deployed = deployment.deployment()
    (wanted,) = pages.asked_for({"subjects": KESTREL, "facts": FACTS})
    for _ in range(2):
        operating.start_runs(store, command.production, [deployed.requested(wanted)])
    at = f"/questions/{answers.question_id(KESTREL, wanted.cells)}"
    for waiting in (True, False):
        posted(researcher, researcher.get(at).text)
        shown = researcher.get(at).text
        assert ("hx-trigger" in shown, "Ask again" in shown) == (waiting, not waiting)
    home = text(researcher.get("/").text)
    assert "0 being researched" in home
    assert KESTREL in home.partition("Stopped before an answer")[2]


def test_an_earlier_answer_stands_and_says_when_it_was_asked(researcher, store):
    answered(researcher, KESTREL)
    (wanted,) = pages.asked_for({"subjects": KESTREL, "facts": FACTS})
    deployed = deployment.deployment()
    operating.start_runs(store, command.production, [deployed.requested(wanted)])
    at = f"/questions/{answers.question_id(KESTREL, wanted.cells)}"
    posted(researcher, researcher.get(at).text)
    said = text(researcher.get(at).text)
    assert "It was stopped" in said
    assert said.index("What follows was found when it was asked on") < said.index("2031")


@pytest.mark.parametrize(
    "outcome",
    [
        Unreached(reason="no answer"),
        Page(code=200, content_type="text/html", text="", final=kestrel.NEWS),
    ],
    ids=["no answer", "no text"],
)
def test_a_page_the_reader_was_not_given_is_not_among_those_read(researcher, monkeypatch, outcome):
    monkeypatch.setattr(kestrel, "html_page", lambda url, _: Fetched.of(url, outcome))
    said = text(answered(researcher, KESTREL))
    assert "could not be read" in said
    assert "Read http" not in said


def test_each_round_names_the_pages_it_read_and_why_the_next_was_made(researcher):
    said = text(re.sub("</?span[^>]*>", "", answered(researcher, KESTREL)))
    first, second = said.partition("Choose where to look")[2].split("Choose where to look")
    assert all(url in first for url in (kestrel.NEWS, kestrel.BLOG, kestrel.AGENCY))
    assert kestrel.WIKI in second
    assert "launch, as sites disagree, 2029 (blog.example) or 2031 (news.example)" in second
    assert second.index("sites disagree") < second.index(kestrel.WIKI)


CLAIM = {"cell": "a", "quote": "q", "located": True, "support": None}


@pytest.mark.parametrize(
    ("claims", "judged", "why"),
    [
        ([("https://a.example/1", "v"), ("https://a.example:443/2", "v")], False, "Only one"),
        ([("https://a.example/1", "v"), ("https://a.example/2", "w")], False, "One site says two"),
        ([("https://a.example/1", "v"), ("https://b.example/2", "w")], False, "Sites disagree"),
        ([("https://a.example/1", None)], True, "Found, but not checked"),
        ([("https://a.example/1", None)], False, "Not found"),
    ],
)
def test_an_unsettled_fact_counts_sites_as_the_research_does(claims, judged, why):
    said = [CLAIM | {"url": url, "value": "v", "counted": counted} for url, counted in claims]
    (fact,) = answers.facts({"a": "b"}, {"claims": said, "cells": {}}, judged=judged)
    assert fact.unsettled.startswith(why)


def test_the_pages_say_nothing_of_the_machinery_before_the_operator_s_section(researcher):
    said = answered(researcher, MERLIN)
    asked = [researcher.get("/").text, researcher.get("/ask").text, review(researcher, KESTREL)]
    for shown in [*asked, said]:
        assert OPERATING.findall(text(shown).partition("For an operator")[0]) == []


@pytest.mark.parametrize(
    ("report", "steps", "allowed"),
    [
        ({"stopped": "budget", "refused": "budget"}, 6, (2.0, 6)),
        ({"stopped": "budget", "refused": "searches"}, 6, (1.0, 6)),
        ({"stopped": "steps", "refused": None}, 6, (1.0, 12)),
        ({"stopped": "steps", "refused": None}, 12, (1.0, 12)),
        ({"stopped": "leads", "refused": None}, 4, (1.0, 4)),
        ({"stopped": "steps", "refused": None}, 20, (1.0, 20)),
        (None, 3, (1.0, 3)),
    ],
)
def test_another_try_is_allowed_more_of_what_stopped_the_last(report, steps, allowed):
    wanted = runner.Run(
        question="q", cells={"a": "b"}, steps=steps, budget=1, pick="worth", second_source=True,
        until_settled=True, reconcile=None,
    )  # fmt: skip
    ran = RunStatus(uuid4(), runner.WORKFLOW, RunState.COMPLETED, "completed")
    assert pages.allowed_again(answers.Asked(ran, wanted, report)) == allowed


def test_what_a_page_of_the_web_says_is_shown_as_words_and_only_a_web_address_is_a_link():
    wanted = Research(
        question="q", cells={"a": "b"}, steps=1, budget=1, pick="worth", second_source=True,
        until_settled=True,
    )  # fmt: skip
    claims = [
        {
            "cell": "a",
            "url": url,
            "quote": "<script>x</script>",
            "value": "v",
            "counted": "v",
            "located": True,
            "support": None,
        }
        for url in ("javascript:alert(1)", "https://site.example/a")
    ]
    (fact,) = answers.facts(wanted.cells, {"claims": claims, "cells": {}})
    shown = str(html(pages._fact(fact)))
    assert "<script>" not in shown
    assert "javascript:" not in shown
    assert re.findall(r'href="([^"]+)"', shown) == ["https://site.example/a"]


def _searching() -> Effect[Any]:
    """Another workflow whose one key is spelled as a research's search would be."""
    return (yield from scoped(Key.parse("d:0"), lambda: call_tool("search", {}, dict)))


def test_another_workflow_s_run_is_no_question(store, monkeypatch):
    class Nothing:
        def run(self, op):
            return {}

    def register(engine: Any) -> None:
        @engine.register_task("other")
        def task(params, ctx):
            return DurableHandler(ctx, Nothing()).run(_searching)

    (wanted,) = pages.asked_for({"subjects": KESTREL, "facts": FACTS})
    params = deployment.deployment().requested(wanted).params
    operating.start(store, register, "other", params)
    operating.work(store, register, until_empty=True)
    held = answers.answers(store, "default")
    assert held.questions == ()
    assert [run.task_name for run in held.rest] == ["other"]
    shown = signed_in(Path(store), "researcher", monkeypatch).get("/").text
    assert "No question has been answered yet" in text(shown)


@pytest.mark.parametrize("path", ["/questions/none", "/compare/none"])
def test_an_address_that_names_no_question_is_not_found(researcher, path):
    assert researcher.get(path).status_code == 404


def test_the_answers_are_read_without_opening_an_engine_that_writes(
    researcher, store, monkeypatch
):
    posted(researcher, review(researcher, KESTREL))
    worked()
    held = answers.answers(store, "default")

    def refused(*args, **kwargs):
        raise AssertionError("a reader opened an engine that writes")

    monkeypatch.setattr(answers.operating, "opened", refused)
    assert answers.answers(store, "default") == held
    assert held.questions[0].latest.report is not None


def test_subjects_asked_the_same_facts_in_another_order_are_compared_fact_by_fact(researcher):
    """A store reads a run's cells in jsonb's order, the same for the same names however they
    were asked, so each subject's values stand under the fact they answer."""
    answered(researcher, KESTREL)
    answered(researcher, MERLIN, facts="\n".join(reversed(FACTS.splitlines())))
    (compared,) = re.findall(r'href="(/compare/[^"]+)"', researcher.get("/").text)
    page = researcher.get(unescape(compared)).text
    heads = [text(head) for head in re.findall(r"<th>(.*?)</th>", page, flags=re.S)]
    rows = {
        text(cells[0]): dict(zip(heads, map(text, cells), strict=True))
        for cells in (
            re.findall(r"<td[^>]*>(.*?)</td>", row, flags=re.S)
            for row in re.findall(r"<tr><td>.*?</tr>", page, flags=re.S)
        )
    }
    assert "2031" in rows[KESTREL]["Launch"]
    assert "2034" in rows[MERLIN]["Launch"]
    assert "Orbital Survey Agency" in rows[KESTREL]["Operator"]
    assert "Harbor Institute" in rows[MERLIN]["Operator"]


def test_a_question_s_latest_answer_is_its_newest_run_as_the_store_lists_them(store, monkeypatch):
    """A store lists runs newest first. A task id is no clock: two ids made within a millisecond
    may sort either way, so the newer run here has the smaller id."""
    (wanted,) = pages.asked_for({"subjects": KESTREL, "facts": FACTS})
    params = deployment.deployment().requested(wanted).params
    newer, older = UUID(int=1), UUID(int=2)
    runs = [
        RunStatus(task, runner.WORKFLOW, RunState.COMPLETED, "completed", params=params)
        for task in (newer, older)
    ]

    class Listed:
        def runs(self):
            return runs

        def results(self, task_ids):
            return {task: {"claims": [], "cells": {}} for task in task_ids}

    monkeypatch.setattr(answers.runread, "opened", lambda *_, **__: nullcontext(Listed()))
    (question,) = answers.answers(store, "default").questions
    assert question.latest.run.task_id == newer


def test_an_earlier_answer_compared_with_the_others_says_when_it_was_asked(researcher, store):
    """A subject asked again, and stopped before it was answered, is compared by the answer it
    had, which says when it was asked; a subject answered last says nothing of when."""
    answered(researcher, KESTREL, MERLIN)
    (wanted, _) = pages.asked_for({"subjects": f"{KESTREL}\n{MERLIN}", "facts": FACTS})
    operating.start_runs(store, command.production, [deployment.deployment().requested(wanted)])
    at = f"/questions/{answers.question_id(KESTREL, wanted.cells)}"
    posted(researcher, researcher.get(at).text)
    (compared,) = re.findall(r'href="(/compare/[^"]+)"', researcher.get("/").text)
    rows = {
        text(row).split(" ")[0]: text(row)
        for row in re.findall(r"<tr><td>.*?</tr>", researcher.get(unescape(compared)).text, re.S)
    }
    assert re.search(r"as asked on \w+ \d+, \d{4}", rows["Kestrel"])
    assert "2031" in rows["Kestrel"]
    assert "as asked on" not in rows["Merlin"]


def test_the_ask_page_requests_the_runs_the_comparison_s_script_does(monkeypatch, no_keys, capsys):
    """The facts typed on the Ask page as the README gives them, of the script's subjects, make
    the requests `question request` writes for `frameworks.sh`, under the same deployment, but for
    each request's own key."""
    here = deployment.LOCAL.parent
    monkeypatch.setenv(deployment.CONFIG, f"{here / 'local.yaml'}:{here / 'frameworks.yaml'}")
    readme = (here.parent / "README.md").read_text()
    (typed_facts,) = re.findall(r"```text\n(License\n.*?)```", readme, flags=re.S)
    script = (here.parent / "frameworks.sh").read_text()
    (subjects,) = re.findall(r"question request ([\w ]+?) \\", script)
    typed = {"subjects": "\n".join(subjects.split()), "facts": typed_facts, "limit": "1.00"}
    on_the_page = [deployment.deployment().requested(one) for one in pages.asked_for(typed)]
    asked = [f"{name}={asks}" for name, asks in re.findall(r'--fact (\w+)="([^"]+)"', script)]
    requesting = ["question", "request", *subjects.split(), *(f"--fact={a}" for a in asked)]
    assert command.main(requesting) == 0
    by_cli = [
        operating.RunRequestRecord.model_validate_json(line)
        for line in capsys.readouterr().out.splitlines()
    ]
    assert [r.params for r in on_the_page] == [r.params for r in by_cli]


def reading_as(store: str, verbs: tuple[str, ...]) -> TestClient:
    """The server over `store`, to one signed in with a role granted `verbs` alone."""
    app = api(
        store,
        register=command.production,
        authenticate=lambda _request: SignedIn("reader", frozenset({"operator"})),
        grants={"operator": verbs},
        system=command.DEEP_RESEARCH,
    )
    return TestClient(app)


def test_a_page_offers_only_what_the_server_grants(researcher, store):
    """The pages offer an act, a comparison, and a search's story by the grants the server was
    given, whatever the deployment's roles say."""
    answered(researcher, KESTREL, MERLIN)
    compared, kept = pages.COMPARES[-1], (*pages.READS, "run start")
    offers = ("Ask a question", "/compare/", "Choose where to look")
    told = (*pages.READS, "run story")
    grants = [kept, pages.ASKS, (*pages.READS, compared), told, (*told, "run history")]
    shown = []
    for verbs in grants:
        reader = reading_as(store, verbs)
        at = reader.get("/question/list").json()["records"][0]["question"]
        landed = [reader.get("/"), reader.get(f"/questions/{at}")]
        assert [page.url.path for page in landed] == ["/", f"/questions/{at}"]
        said = "".join(page.text for page in landed)
        shown.append([offer for offer in offers if offer in said])
    assert shown == [[], [offers[0]], [offers[1]], [], [offers[2]]]


def test_a_question_is_refused_a_reader_not_granted_the_question_verbs(researcher, store):
    answered(researcher, KESTREL)
    (listed,) = researcher.get("/question/list").json()["records"]
    at = f"/questions/{listed['question']}"
    assert reading_as(store, ("run list", "run show")).get(at).status_code == 403
    assert reading_as(store, pages.READS).get(at).status_code == 200


@pytest.mark.parametrize(
    ("stopped", "refused", "ended"),
    [
        ("settled", None, "settled"),
        ("budget", "budget", "budget"),
        ("budget", "9 of 8 tokens spent (/srv/spend)", "service limit"),
    ],
)
def test_what_ended_a_search_names_no_place_the_server_keeps_its_spending(stopped, refused, ended):
    run = RunStatus(uuid4(), runner.WORKFLOW, RunState.COMPLETED, "completed")
    report = {"stopped": stopped, "refused": refused}
    assert answers.Asked(run, Run.model_construct(), report).ended == ended


def test_the_question_verbs_answer_what_a_question_s_page_tells(researcher):
    said = text(answered(researcher, KESTREL))
    (listed,) = researcher.get("/question/list").json()["records"]
    facts = researcher.get("/question/show", params={"question": listed["question"]})
    stated = [one for fact in facts.json()["records"] for one in fact["stated"]]
    assert {one["quote"] for one in stated} == quotes(researcher, listed["question"])
    assert (listed["found"], listed["stopped"]) == (2, "settled")
    assert plain(t"${listed['cost']:.2f} spent of ${listed['allowed']:.2f}") in said


def quotes(client: TestClient, question: str) -> set[str]:
    shown = client.get(f"/questions/{question}").text
    facts = shown[shown.index("What it found") : shown.index("How it looked")]
    return {unescape(one) for one in re.findall(r"<q>(.*?)</q>", facts, flags=re.S)}


@pytest.mark.parametrize("path", ["/question/compare", "/view/question/compare"])
def test_a_request_the_options_refuse_names_no_store(path):
    """A refusal of a request's options says which option and why, and never the server's store,
    whose URL may hold a password."""
    app = api(
        "postgresql://reader:hunter2secret@db.invalid/runs",
        register=command.production,
        authenticate=lambda _request: SignedIn("reader", frozenset({"auditor"})),
        grants=None,
        system=command.DEEP_RESEARCH,
    )
    refused = TestClient(app).get(path, params={"like": "x", "of": "launch"})
    assert refused.status_code == 422
    assert not {"hunter2secret", "db.invalid"} & set(re.findall(r"[\w.]+", refused.text))
    assert "--like" in unescape(refused.text)


class Located(QueueOptions):
    """A store under `/srv`, as a validator that quotes what it was given checks it."""

    @field_validator("store")
    @classmethod
    def _under_srv(cls, store: str) -> str:
        PurePosixPath(store).relative_to("/srv")
        return store


@pytest.mark.parametrize("path", ["/located/show", "/view/located/show"])
def test_a_validator_s_own_reason_is_not_served(path):
    """A validator's exception may quote the value it was given, the server's store among them,
    so a server says only which option it refused."""
    located = Noun("located", "a store under /srv")

    @located.verb("located show", acts=False, writes=())
    def shown(chosen: Located) -> Report:
        """Say where the store is."""
        return Report(t"under /srv")

    app = api(
        "postgresql://reader:hunter2secret@db.invalid/runs",
        authenticate=lambda _request: SignedIn("reader", frozenset()),
        grants=None,
        system=System(nouns=(located,)),
    )
    refused = TestClient(app).get(path)
    assert refused.status_code == 422
    assert "hunter2secret" not in refused.text
    assert "store" in refused.text


def test_a_question_s_form_offers_each_subject_and_fact_it_was_asked_with_and_one_more(researcher):
    asked = {"subjects": ["Kestrel"], "fact": ["a=A", "b=B"]}
    page = researcher.get("/view/question/request", params=asked).text
    offered = [
        (one.attrs["name"], one.attrs["value"])
        for one in elements(page, "input")
        if one.attrs["type"] == "text"
    ]
    assert [value for name, value in offered if name == "subjects"] == ["Kestrel", ""]
    assert [value for name, value in offered if name == "fact"] == ["a=A", "b=B", ""]


@pytest.mark.parametrize("path", ["/question/request", "/view/question/request"])
def test_a_refused_subject_is_named_by_its_place_in_the_list(researcher, path):
    asked = researcher.get(path, params={"subjects": ["good", " "], "fact": "a=A"})
    assert asked.status_code == 422
    assert "subjects.1" in asked.text


def test_the_comparison_page_and_the_command_line_lay_out_the_same_table(
    researcher, store, capsys
):
    """The page and `question compare --wide` render one projection, so their cells agree."""
    answered(researcher, KESTREL, MERLIN)
    (compared,) = re.findall(r'href="(/compare/[^"]+)"', researcher.get("/").text)
    page = researcher.get(unescape(compared)).text
    on_the_page = [
        [text(cell) for cell in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, flags=re.S)]
        for row in re.findall(r"<tr>.*?</tr>", page, flags=re.S)
    ]
    capsys.readouterr()
    assert command.main(["question", "compare", "--store", store, "--wide"]) == 0
    assert table_rows(capsys.readouterr().out) == on_the_page
