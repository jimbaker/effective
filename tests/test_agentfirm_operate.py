"""`firm`, the agent firm's command line: a case requested by one command is started, worked,
approved, and finished by others, each its own process in practice, through effective's operating
commands."""

import io
import itertools
import json
import os
import re
import subprocess
import sys
from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from html import unescape
from pathlib import Path
from typing import Any

import pytest
from _databases import empty_database
from _decide import decide
from _places import reached
from fastapi import FastAPI
from fastapi.testclient import TestClient

from effective import config as cfg
from effective import operating, runread
from effective.operating import RunRequestRecord
from effective.operating_api import SignedIn, api
from effective.permission import ApprovalPolicy, Governance
from effective.serving import Person, server
from examples import agentfirm
from examples.agentfirm import invoices
from examples.agentfirm.accounts import reading
from examples.agentfirm.cases import CASES
from examples.agentfirm.deployment import (
    CONFIG,
    deployment,
    deployment_config,
    described,
    production,
)
from examples.agentfirm.deployment import LOCAL as FIRM_LOCAL
from examples.agentfirm.erp.port import Receive
from examples.agentfirm.erp.scripted import KeptOdoo
from examples.agentfirm.operate import FIRM, main, requested
from examples.agentfirm.pages import DECIDES, HOME, ONE
from examples.agentfirm.phases import PHASES
from examples.agentfirm.qtc.events import Remittance, remit_event

LOCAL = """\
books: {{kind: scripted, at: {books}}}
telemetry:
  sink: {{kind: otlp-jsonl, at: {spans}, content: false}}
operating:
  people:
    - {{name: controller, roles: [approver]}}
    - {{name: clerk, roles: [approver]}}
    - {{name: auditor, roles: [auditor]}}
    - {{name: ops, roles: [operator]}}
"""
RESOLVE = Path(agentfirm.__file__).parent / "resolve.sh"
HERE = "http://testserver"
OWN = {"origin": HERE}


@pytest.fixture
def deployed(tmp_path, monkeypatch):
    """The firm's own deployment, its books and spans kept under `tmp_path`."""
    written = tmp_path / "local.yaml"
    written.write_text(LOCAL.format(books=tmp_path / "books.json", spans=tmp_path / "spans.jsonl"))
    monkeypatch.setenv(CONFIG, f"{FIRM_LOCAL}:{written}")
    return tmp_path


def firm(capsys, *argv: str, given: str = "") -> list[dict]:
    """The records `firm ARGV` writes, as JSON lines, reading `given` as its standard input."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("sys.stdin", io.StringIO(given))
        code = main([*argv, "--format", "jsonl"])
    out = capsys.readouterr().out
    assert code == 0, out
    return [json.loads(line) for line in out.splitlines() if line]


@pytest.fixture(params=["sqlite", "postgres"])
def fresh_store(request, deployed) -> Iterator[str]:
    """A store no one has used: a SQLite file not yet made, or an empty Postgres database."""
    if request.param == "sqlite":
        yield str(deployed / "firm.db")
        return
    with empty_database("firm") as dsn:
        yield dsn


def start(capsys, store: str, case: str | None = None) -> dict:
    """The run started from `case`'s request, or the command's own case when none is named, as
    `case request | run start -` starts it."""
    named = () if case is None else (case,)
    (request,) = firm(capsys, "case", "request", *named, "--store", store)
    (started,) = firm(capsys, "run", "start", "-", "--store", store, given=json.dumps(request))
    return started


def resolve(store: str, case: str) -> None:
    """`case` requested, worked, its first requests approved, and worked again."""
    wanted = requested(store, case, deployment_config())
    operating.start_runs(store, production, [wanted])
    operating.work(store, production, until_empty=True)
    if asked := operating.approvals(store):
        operating.decide(store, asked, "approve", by="controller")
        operating.work(store, production, until_empty=True)


@pytest.mark.journey
def test_the_walkthrough_s_script_posts_the_credit_and_leaves_the_write_off_waiting(tmp_path):
    """`resolve.sh` from an empty directory, under the firm's own deployment."""
    here = {k: v for k, v in os.environ.items() if k != CONFIG}
    path = f"{Path(sys.executable).parent}:{here['PATH']}"
    ran = subprocess.run(
        ["bash", RESOLVE], cwd=tmp_path, env={**here, "PATH": path}, capture_output=True, text=True
    )
    assert ran.returncode == 0, ran.stderr
    (waiting,) = operating.approvals(str(tmp_path / "firm.db"), describe=described)
    assert waiting.summary == "a write-off of $18,000.00 on INV-BOB-2026-09"
    erp = KeptOdoo(tmp_path / "books.json", tuple(CASES.values())).erp()
    assert erp.residual(CASES["sla-cap"].invoice.id) == Decimal("18000.00")


@pytest.mark.journey
def test_a_case_requested_is_started_worked_approved_and_finished_on_either_engine(
    deployed, fresh_store, capsys
):
    """From zero: the store set up, then a case from its request to its completion."""
    store = fresh_store
    firm(capsys, "store", "init", "--store", store)
    started = start(capsys, store)
    firm(capsys, "worker", "start", "--store", store, "--until-empty")

    (asked,) = firm(capsys, "approval", "list", "--store", store)
    assert asked["summary"] == "a credit of $12,000.00 on INV-BOB-2026-09 to acct:bob-operating"
    approving = ("approval", "approve", "-", "--store", store, "--by", "controller")
    (decided,) = firm(capsys, *approving, given=json.dumps(asked))
    assert decided["took_effect"]
    firm(capsys, "worker", "start", "--store", store, "--until-empty")

    states = {
        run["task_id"]: run["state"] for run in firm(capsys, "run", "list", "--store", store)
    }
    assert states[started["task_id"]] == "completed"


def test_a_request_sent_twice_starts_one_run_and_two_requests_start_two(deployed, capsys):
    store = str(deployed / "firm.db")
    requests = [firm(capsys, "case", "request", "sla-cap", "--store", store)[0] for _ in range(2)]
    sent = "\n".join(json.dumps(one) for one in (*requests, requests[0]))
    first, second, again = firm(capsys, "run", "start", "-", "--store", store, given=sent)
    assert first["task_id"] == again["task_id"] != second["task_id"]
    assert len(operating.runs(store)) == 2


def test_a_case_the_firm_holds_no_documents_for_is_refused(deployed, capsys):
    code = main(["case", "request", "acme", "--store", str(deployed / "firm.db")])
    assert code != 0
    refused = capsys.readouterr().err
    assert all(name in refused for name in CASES)
    assert not (deployed / "firm.db").exists()


@pytest.mark.parametrize(
    ("case", "owed", "waiting"),
    [
        ("sla-cap", "18000.00", ["a write-off of $18,000.00 on INV-BOB-2026-09"]),
        ("clean", "0.00", []),
        ("discount", "0.00", []),
    ],
)
def test_a_case_s_first_approval_posts_what_the_contract_owes_and_the_rest_waits(
    deployed, case, owed, waiting
):
    store = str(deployed / "firm.db")
    resolve(store, case)
    assert [
        request.summary for request in operating.approvals(store, describe=described)
    ] == waiting
    erp = KeptOdoo(deployed / "books.json", tuple(CASES.values())).erp()
    assert erp.residual(CASES[case].invoice.id) == Decimal(owed)


def test_a_settled_case_drawn_in_its_phases_passes_through_each_once_in_order(deployed, capsys):
    store = str(deployed / "firm.db")
    resolve(store, "sla-cap")
    (resolved,) = [run for run in operating.runs(store) if run.workflow == "resolve"]

    drawn = firm(
        capsys, "run", "graph", str(resolved.task_id), "--store", store, "--view", "phases"
    )

    nodes = [record["node"] for record in drawn if record["kind"] == "node"]
    edges = [record["edge"] for record in drawn if record["kind"] == "edge"]
    (graph,) = [record["graph"] for record in drawn if record["kind"] == "graph"]
    names = [name for _opener, name in PHASES]
    assert [(node["key"], node["kind"], node["count"]) for node in nodes] == [
        (name, "phase", 1) for name in names
    ]
    assert [(edge["src"], edge["dst"], edge["count"]) for edge in edges] == [
        (before, after, 1) for before, after in itertools.pairwise(names)
    ]
    assert graph["cyclic"] is False
    assert graph["hidden"]  # the ledger reads, still named
    for (opener, _name), node in zip(PHASES, nodes, strict=True):
        assert any(member.startswith(opener) for member in node["members"]), opener


@pytest.mark.parametrize(
    ("case", "workflow"),
    [("sla-cap", "collect"), ("clean", "resolve"), ("discount", "resolve")],
    ids=["a collector", "a clean settlement", "a discount"],
)
def test_a_run_whose_ops_do_not_follow_the_phases_is_refused_them(
    deployed, capsys, case, workflow
):
    """The phases are the SLA settlement's: a run that opens none, or skips one on its way, would
    land its ops in phases they do not belong to."""
    store = str(deployed / "firm.db")
    resolve(store, case)
    run = next(run for run in operating.runs(store) if run.workflow == workflow)

    code = main(["run", "graph", str(run.task_id), "--store", store, "--view", "phases"])

    assert code != 0
    assert "phases" in capsys.readouterr().err


def signed_in(app, name: str) -> TestClient:
    client = TestClient(app)
    chosen = client.post("/login", data={"name": name}, headers=OWN, follow_redirects=False)
    assert chosen.status_code == 303
    return client


@pytest.mark.adversarial
def test_only_an_approver_s_approval_moves_the_firm_s_run_over_http(deployed, capsys):
    store = str(deployed / "firm.db")
    started = start(capsys, store)
    firm(capsys, "worker", "start", "--store", store, "--until-empty")
    app = server(store, production, deployment().operating, origin=HERE, system=FIRM)
    with signed_in(app, "auditor") as auditor, signed_in(app, "clerk") as clerk:
        (asked,) = auditor.get("/approval/list").json()["records"]
        sent = json.dumps(asked) + "\n"
        assert auditor.post("/approval/approve", content=sent, headers=OWN).status_code == 403
        (decision,) = clerk.post("/approval/approve", content=sent, headers=OWN).json()["records"]
        app.state.worker.join(10)
        (again,) = auditor.get("/approval/list").json()["records"]
    assert decision["took_effect"]
    assert (again["task_id"], again["summary"]) == (asked["task_id"], asked["summary"])
    assert again["event"] != asked["event"]
    asked = again

    with signed_in(app, "controller") as controller:
        sent = json.dumps(asked) + "\n"
        assert controller.post("/approval/approve", content=sent, headers=OWN).status_code == 200
        app.state.worker.join(10)
    states = {str(run.task_id): run.state for run in operating.runs(store)}
    assert states[started["task_id"]] == "completed"


def served(store: str) -> FastAPI:
    return server(store, production, deployment().operating, origin=HERE, system=FIRM)


def opened(store: str, name: str) -> TestClient:
    """`name` signed in to the firm's server over `store`."""
    return signed_in(served(store), name)


def read(client: TestClient, path: str) -> str:
    """The words of the page at `path`, each run of white space as one space."""
    answered = client.get(path)
    assert answered.status_code == 200, path
    (body,) = re.findall(r"<main.*?</main>", answered.text, re.DOTALL)
    return " ".join(unescape(re.sub(r"<[^>]+>", " ", body)).split())


BOB = "INV-BOB-2026-09"


@pytest.mark.parametrize(
    ("case", "decisions", "row"),
    [
        ("clean", (), "Erin, September 2026 $50,000.00 $50,000.00 $0.00 $0.00 settled"),
        ("discount", (), "Frank, September 2026 $20,000.00 $19,600.00 $400.00 $0.00 settled"),
        (
            "sla-cap",
            (),
            "Bob, September 2026 $100,000.00 $70,000.00 $0.00 $30,000.00 "
            "waiting for approval of a credit of $12,000.00",
        ),
        (
            "sla-cap",
            ("approve",),
            "Bob, September 2026 $100,000.00 $70,000.00 $12,000.00 $18,000.00 "
            "waiting for approval of a write-off of $18,000.00",
        ),
        (
            "sla-cap",
            ("approve", "approve"),
            "Bob, September 2026 $100,000.00 $70,000.00 $12,000.00 $0.00 written off",
        ),
        (
            "sla-cap",
            ("approve", "reject"),
            "Bob, September 2026 $100,000.00 $70,000.00 $12,000.00 $18,000.00 "
            "write-off refused, and accounts receivable still answers for it",
        ),
    ],
)
def test_the_home_page_says_where_each_invoice_stands(deployed, case, decisions, row):
    store = str(deployed / "firm.db")
    operating.start_runs(store, production, [requested(store, case, deployment_config())])
    operating.work(store, production, until_empty=True)
    for word in decisions:
        operating.decide(store, operating.approvals(store), word, by="controller")
        operating.work(store, production, until_empty=True)

    shown = read(opened(store, "auditor"), "/")

    assert row in shown
    assert not re.search(r"[0-9a-f]{8}-[0-9a-f]{4}-", shown)
    closed = shown.index(row) > shown.index("Closed invoices")
    assert closed is (row.endswith((" settled", " written off")))


def test_the_home_page_is_read_the_same_on_either_engine(deployed, fresh_store):
    """The figures, the request waiting, and how far each invoice has got."""
    operating.store_init(fresh_store)
    for case in ("clean", "discount", "sla-cap"):
        resolve(fresh_store, case)
    shown = read(opened(fresh_store, "auditor"), "/")
    assert "1 waiting for approval 0 failed $18,000 still owed 1 open invoice" in shown
    assert "It was offered to collections and collections lead, and no one took it up." in shown
    reached = "apply the cash 3 decide the credit 2 post the credit 1 collect what is owed 1"
    assert f"{reached} 1 waiting close the invoice 2" in shown


def test_an_invoice_s_page_tells_what_happened_in_order(deployed):
    store = str(deployed / "firm.db")
    resolve(store, "sla-cap")
    shown = read(opened(store, "auditor"), f"/invoices/{BOB}")
    told = (
        "$100,000.00 was billed on September 1, 2026.",
        "The models proposed a credit of $12,000.00, citing MSA-BOB",
        "25% and 5% of the $40,000 covered fee",
        "Approval was asked for a credit of $12,000.00",
        "controller approved the credit",
        "The credit of $12,000.00 was posted as memo 13",
        "A reminder of the $18,000.00 owed was written",
        "Approval was asked for a write-off of $18,000.00",
    )
    places = [shown.find(one) for one in told]
    assert -1 not in places
    assert places == sorted(places)


@pytest.mark.parametrize(
    ("more", "told"),
    [
        (("approval approve",), True),
        (("run history",), True),
        ((), False),
    ],
    ids=["who approves", "who reads the history", "neither"],
)
def test_an_invoice_s_page_tells_how_it_was_settled_to_who_may_read_it(deployed, more, told):
    store = str(deployed / "firm.db")
    resolve(store, "sla-cap")
    needs = ("invoice list", "invoice show", "approval list", "run list", "run show")
    reader = reading_as(store, (*needs, "run story", *more))
    shown = read(reader, f"/invoices/{BOB}")
    for came in (
        "Claimed Proposed a credit of",
        "The contract grants $12,000, 30% of the $40,000 it covers",
        "Approved by controller",
        "$18,000 is owed on INV-BOB-2026-09",
    ):
        assert (came in shown) is told
    assert "/view/run/story?task=" in reader.get(f"/invoices/{BOB}").text


def test_an_invoice_the_firm_does_not_hold_is_not_found(deployed):
    store = str(deployed / "firm.db")
    operating.store_init(store)
    answered = opened(store, "auditor").get("/invoices/INV-NONE")
    assert answered.status_code == 404
    assert "no invoice with this number" in answered.text


@pytest.mark.parametrize("page", ["/", f"/invoices/{BOB}"])
@pytest.mark.parametrize("name", ["auditor", "controller", "ops"])
def test_every_link_on_the_firm_s_pages_opens_for_whoever_reads_them(deployed, name, page):
    store = str(deployed / "firm.db")
    resolve(store, "sla-cap")
    reader = opened(store, name)
    (body,) = re.findall(r"<main.*?</main>", reader.get(page).text, re.DOTALL)
    for at in re.findall(r'href="(/[^"]*)"', body):
        assert reader.get(unescape(at)).status_code == 200, at


def a_store_asking(row: str, measure: str, *terms: str) -> Governance:
    """A policy a store adds to the firm's own, asking about each row of a kind in `terms`."""
    policy = ApprovalPolicy(
        policy="second-look",
        row=row,
        prompt="does the store agree?",
        measure=measure,
        approvers={"controller": 10**9},
        threshold=1,
        terms=terms,
    )
    return Governance(gate="store", policies=(policy,))


def under(deployed, policy: Governance) -> tuple[str, TestClient]:
    """Bob's case worked to its first request in a store that adds `policy`."""
    store = str(deployed / "firm.db")
    operating.store_init(store)
    operating.set_policy(store, policy, by="cfo")
    operating.start_runs(store, production, [requested(store, "sla-cap", deployment_config())])
    operating.work(store, production, until_empty=True)
    return store, opened(store, "controller")


@pytest.mark.parametrize(
    "terms", [("invoice",), ("invoice", "amount"), ("invoice", "amount", "recipient")]
)
def test_a_card_shows_what_a_store_asks_beside_the_firm(deployed, terms):
    """One decision answers the firm's policy and the store's."""
    store, controller = under(deployed, a_store_asking("sla-credit", "amount", *terms))
    card = read(controller, "/approvals")
    assert "Approve a credit of $12,000.00" in card
    assert "does the store agree?" in card
    operating.decide(store, operating.approvals(store), "approve", by="controller")
    operating.work(store, production, until_empty=True)
    assert "controller approved the credit" in read(controller, f"/invoices/{BOB}")
    assert "a write-off of $18,000.00" in read(controller, "/")


def test_a_card_shows_the_review_where_a_store_asks_with_part_of_the_decision(deployed):
    _, controller = under(deployed, a_store_asking("sla-credit", "amount", "decided"))
    assert "The model that reviewed it says" in read(controller, "/approvals")


def test_a_request_the_firm_does_not_know_leads_to_the_operating_list(deployed):
    _, controller = under(deployed, a_store_asking("obligation", "owed", "subject"))
    for page in ("/", "/approvals"):
        assert "does the store agree?" in read(controller, page)
        assert 'href="/view/approval/list"' in controller.get(page).text


def test_a_card_says_when_the_contract_gives_another_credit_than_the_models_proposed(
    deployed,
):
    """Without its critic, the firm's proposer takes the $30,000 the customer claimed."""
    with (deployed / "local.yaml").open("a") as local:
        local.write("critic: false\n")
    store = str(deployed / "firm.db")
    operating.start_runs(store, production, [requested(store, "sla-cap", deployment_config())])
    operating.work(store, production, until_empty=True)
    card = read(opened(store, "controller"), "/approvals")
    assert "The models proposed $30,000.00. The contract's terms give $12,000.00." in card


def test_a_second_payment_is_counted_and_told_once(deployed):
    """A later payment on the invoice leaves the write-off asked of an older balance."""
    store = str(deployed / "firm.db")
    resolve(store, "sla-cap")
    books = KeptOdoo(deployed / "books.json", tuple(CASES.values())).erp()
    more = Receive(document="PAY-BOB-5", customer="bob", amount=Decimal(5000), date="2026-10-20")
    books.perform(more, "PAY-BOB-5")
    later = requested(store, "sla-cap", deployment_config())
    payment = later.params["manifest"]["case"]["payment"]
    payment |= {"id": "PAY-BOB-5", "amount": "5000.00", "received": "2026-10-20", "memo": "more"}
    operating.start_runs(store, production, [later])
    operating.work(store, production, until_empty=True)
    controller = opened(store, "controller")
    assert "$75,000 paid $12,000 credited $13,000 still owed" in read(
        controller, f"/invoices/{BOB}"
    )
    told = read(controller, f"/invoices/{BOB}")
    assert "What is owed has changed since" in read(controller, "/approvals")
    assert told.count("Bob's payment of $70,000.00") == 1
    assert told.count("Bob's payment of $5,000.00") == 1


def test_a_payment_a_collector_applies_is_shown_whole(deployed, fresh_store):
    """Bob sends $20,000 while the credit waits, $2,000 more than the $18,000 it leaves owed."""
    operating.store_init(fresh_store)
    asked = requested(fresh_store, "sla-cap", deployment_config())
    operating.start_runs(fresh_store, production, [asked])
    operating.work(fresh_store, production, until_empty=True)
    books = KeptOdoo(deployed / "books.json", tuple(CASES.values())).erp()
    more = Receive(
        document="PAY-BOB-20", customer="bob", amount=Decimal(20_000), date="2026-10-20"
    )
    books.perform(more, "PAY-BOB-20")
    told = Remittance(
        payment="PAY-BOB-20", amount=2_000_000, received=date(2026, 10, 20), advice="the rest"
    )
    operating.send(fresh_store, remit_event(BOB, 1).stored(), told.model_dump(mode="json"))
    operating.decide(fresh_store, operating.approvals(fresh_store), "approve", by="controller")
    operating.work(fresh_store, production, until_empty=True)
    shown = read(opened(fresh_store, "auditor"), f"/invoices/{BOB}")
    assert "$90,000 paid $12,000 credited $0 still owed" in shown
    assert "settled" in shown


def test_a_discount_given_on_another_queue_is_still_a_discount(deployed):
    """The second run finds the settlement ended, and reads its ending."""
    store = str(deployed / "firm.db")
    resolve(store, "discount")
    again = requested(store, "discount", deployment_config(), queue="other")
    operating.start_runs(store, production, [again], queue="other")
    operating.work(store, production, queue="other", until_empty=True)
    served = server(
        store,
        production,
        deployment().operating,
        queue="other",
        origin=HERE,
        system=FIRM,
    )
    shown = read(signed_in(served, "auditor"), "/")
    assert "Frank, September 2026 $20,000.00 $19,600.00 $400.00 $0.00 settled" in shown


def test_a_request_is_explained_by_the_payment_of_the_run_that_asks(deployed):
    """The invoice's first settlement named a payment the bank never received."""
    store = str(deployed / "firm.db")
    missing = requested(store, "sla-cap", deployment_config())
    missing.params["manifest"]["case"]["payment"] |= {"id": "PAY-NONE", "amount": "100.00"}
    for one in (missing, requested(store, "sla-cap", deployment_config())):
        operating.start_runs(store, production, [one])
        operating.work(store, production, until_empty=True)
    controller = opened(store, "controller")
    for page in ("/", "/approvals"):
        assert "with a payment of $70,000.00. $30,000.00 is still owed." in read(controller, page)
    standing = "waiting for approval of a credit of $12,000.00, and a run stopped"
    assert standing in read(controller, "/")


def test_an_invoice_with_a_period_of_its_own_leaves_the_pages_standing(deployed):
    store = str(deployed / "firm.db")
    odd = requested(store, "sla-cap", deployment_config())
    odd.params["manifest"]["case"]["invoice"]["period"] = "2026-Q3"
    operating.start_runs(store, production, [odd])
    operating.work(store, production, until_empty=True)
    for page in ("/", "/approvals"):
        assert "Bob, 2026-Q3" in read(opened(store, "controller"), page)


def test_two_invoices_of_one_customer_and_month_are_told_apart(deployed, monkeypatch):
    store, one = str(deployed / "firm.db"), CASES["sla-cap"]
    invoice = one.invoice.model_copy(update={"id": f"{one.invoice.id}-2"})
    payment = one.payment.model_copy(update={"id": f"{one.payment.id}-2"})
    again = one.model_copy(update={"invoice": invoice, "payment": payment})
    monkeypatch.setitem(CASES, "again", again)
    asked = [requested(store, name, deployment_config()) for name in ("sla-cap", "again")]
    operating.start_runs(store, production, asked)
    operating.work(store, production, until_empty=True)
    controller = opened(store, "controller")
    names = [f"Bob, September 2026 ({each.invoice.id})" for each in (one, again)]
    for page in ("/", "/approvals"):
        assert all(name in read(controller, page) for name in names)
    assert f"<title>{names[0]}" in controller.get(f"/invoices/{one.invoice.id}").text


def decided(app: FastAPI, client: TestClient, word: str) -> None:
    """The first card on the approvals page, answered by its button as a browser sends it."""
    card = client.get("/approvals").text.split('<article class="card"')[1]
    (record,) = re.findall(r'name="record" value="([^"]*)"', card)
    (back,) = re.findall(r'name="back" value="([^"]*)"', card)
    (act,) = re.findall(rf'formaction="([^"]*/{word})"', card)
    sent = {"record": unescape(record), "back": back, "reason": "checked the contract"}
    answered = decide(client, act, sent, **OWN)
    assert (answered.status_code, answered.headers["location"]) == (303, "/approvals")
    app.state.worker.join(10)


def test_the_controller_decides_from_the_card_and_the_invoice_says_so(deployed):
    """A card says why it is asked and shows the contract. Approving the credit posts it, and the
    write-off then waits in its place."""
    store = str(deployed / "firm.db")
    operating.start_runs(store, production, [requested(store, "sla-cap", deployment_config())])
    operating.work(store, production, until_empty=True)
    app = served(store)
    controller = signed_in(app, "controller")

    asked = read(controller, "/approvals")
    assert "Bob, September 2026 : a credit of $12,000.00" in asked
    assert "with a payment of $70,000.00. $30,000.00 is still owed." in asked
    assert "25% and 5% of the $40,000 covered fee" in asked
    assert "5.1 Availability." in asked

    decided(app, controller, "approve")
    left = read(controller, "/approvals")
    assert "Your approval is recorded: " in left
    assert "a write-off of $18,000.00" in left
    told = read(controller, f"/invoices/{BOB}")
    assert "controller approved the credit: checked the contract" in told


def test_a_decision_by_someone_who_may_not_approve_says_why_it_still_waits(deployed):
    store = str(deployed / "firm.db")
    operating.start_runs(store, production, [requested(store, "sla-cap", deployment_config())])
    operating.work(store, production, until_empty=True)
    app = served(store)
    clerk = signed_in(app, "clerk")
    decided(app, clerk, "approve")
    for page in ("/", "/approvals"):
        assert "Decided, and still waiting:" in read(clerk, page)
    told = read(opened(store, "auditor"), f"/invoices/{BOB}")
    assert re.search(
        r"clerk approved the credit: checked the contract\. It did not take effect: \S", told
    )
    assert "Approval was asked again for a credit" in told
    assert "a credit of $12,000.00" in read(clerk, "/approvals")


def test_only_those_who_may_decide_are_sent_to_the_approvals_page(deployed):
    store = str(deployed / "firm.db")
    resolve(store, "sla-cap")
    auditor, controller = opened(store, "auditor"), opened(store, "controller")
    assert auditor.get("/approvals").status_code == 403
    assert 'href="/approvals"' not in auditor.get("/").text
    assert 'href="/approvals"' in controller.get("/").text


@pytest.mark.parametrize("name", ["controller", "auditor"])
def test_the_firm_s_pages_tell_what_their_verbs_answer(deployed, name):
    """The reviewing model's reason and the contract are on a verb's record for each page that
    shows them: the request's, the invoice's steps, and `invoice contract`."""
    store = str(deployed / "firm.db")
    operating.start_runs(store, production, [requested(store, "sla-cap", deployment_config())])
    operating.work(store, production, until_empty=True)
    reader = opened(store, name)

    def told(path: str, **asked: str) -> list[dict[str, Any]]:
        return reader.get(path, params=asked).raise_for_status().json()["records"]

    (asked,) = told("/approval/list")
    (why,) = [terms["reviewed"] for terms in asked["detail"] if "reviewed" in terms]
    assert any(why in step["said"] for step in told("/invoice/show", invoice=BOB))
    assert why in read(reader, f"/invoices/{BOB}")
    if name == "controller":
        cards = read(reader, "/approvals")
        (contract,) = told("/invoice/contract", invoice=BOB)
        assert why in cards
        assert " ".join(contract["text"].split()) in cards


def test_each_person_lands_on_the_home_page_their_roles_let_them_read(deployed):
    """The people `deploy/local.yaml` names all open it; an operator alone, who may not read
    the requests waiting, lands at Admin."""
    store = str(deployed / "firm.db")
    operating.store_init(store)
    people = deployment({CONFIG: str(FIRM_LOCAL)}).operating
    app = server(store, production, people, origin=HERE, system=FIRM)
    landed = [signed_in(app, one.name).get("/") for one in people.people]
    assert {(page.status_code, page.url.path) for page in landed} == {(200, "/")}

    alone = people.model_copy(update={"people": [Person(name="ops", roles=["operator"])]})
    app = server(store, production, alone, origin=HERE, system=FIRM)
    admin = signed_in(app, "ops").get("/")
    assert (admin.status_code, admin.url.path) == (200, "/view/index")


@pytest.mark.spine
def test_each_person_of_the_firm_reaches_its_invoices_and_their_lists_by_links(deployed, capsys):
    store = str(deployed / "firm.db")
    start(capsys, store)
    firm(capsys, "worker", "start", "--store", store, "--until-empty")
    people = deployment({CONFIG: str(FIRM_LOCAL)}).operating
    app = server(store, production, people, origin=HERE, system=FIRM)
    for one in people.people:
        found = reached(signed_in(app, one.name), "/")
        assert {"/", f"/invoices/{BOB}", "/view/index", "/view/invoice/list"} <= found.paths
        assert found.refused == {}


def test_the_home_page_lists_a_failed_run_with_its_reason(deployed):
    store = str(deployed / "firm.db")
    unknown = RunRequestRecord(workflow="resolve", params={"case": "none"}, key="k")
    operating.start_runs(store, production, [unknown])
    operating.work(store, production, until_empty=True)
    (failed,) = operating.runs(store)
    assert failed.failure
    shown = read(opened(store, "auditor"), "/")
    assert f"A run whose invoice is not known : {' '.join(failed.failure.split())}" in shown


def test_a_run_carries_the_deployment_it_was_started_under(deployed):
    store, config = str(deployed / "firm.db"), deployment_config()
    wanted = requested(store, "sla-cap", config)
    (started,) = operating.start_runs(store, production, [wanted])
    assert started.config == cfg.digest(config)


@pytest.mark.journey
def test_the_firm_s_graph_is_measured_by_its_deployment_s_spans(deployed, capsys, monkeypatch):
    store = str(deployed / "firm.db")
    started = start(capsys, store)
    firm(capsys, "worker", "start", "--store", store, "--until-empty")
    drawn = firm(capsys, "run", "graph", started["task_id"], "--store", store)
    assert [r for r in drawn if r["kind"] == "node" and r["node"]["duration_ns"] is not None]
    served: list = []
    monkeypatch.setattr("effective.serving.uvicorn.run", lambda app, **_: served.append(app))
    assert main(["serve", "--store", store]) == 0

    (app,) = served
    served_at = "http://127.0.0.1:8000"  # the origin `serve` signs in at, by default
    with TestClient(app, base_url=served_at) as auditor:
        landed = auditor.post("/login", data={"name": "auditor"}, headers={"origin": served_at})
        assert "<h2>Open invoices</h2>" in landed.text
        answered = auditor.get("/run/graph", params={"task": started["task_id"]})
    records = answered.json()["records"]

    assert answered.status_code == 200
    assert not [r for r in records if r["kind"] == "diagnostic" and r["finding"] == "unread"]
    assert [r for r in records if r["kind"] == "node" and r["node"]["duration_ns"] is not None]


def test_an_operator_requests_a_case_over_http_and_no_worker_starts(deployed):
    """`case request` over HTTP opens the case and answers with the request `run start` reads; it
    starts no run, so the server resumes no worker after it. An approver may not request one."""
    store = str(deployed / "firm.db")
    app = server(store, production, deployment().operating, origin=HERE, system=FIRM)
    with signed_in(app, "ops") as ops, signed_in(app, "clerk") as clerk:
        assert clerk.post("/case/request?case=discount", headers=OWN).status_code == 403
        answered = ops.post("/case/request?case=discount", headers=OWN)
    assert (answered.status_code, answered.json()["resumed"]) == (200, None)
    (wanted,) = answered.json()["records"]
    asked = RunRequestRecord.model_validate(wanted)
    assert asked.params["manifest"]["case"]["name"] == CASES["discount"].name


# --- the invoice verbs, which read each invoice as the pages do ----------------------------


def test_an_invoice_is_listed_with_the_figures_and_standing_its_page_shows(deployed, capsys):
    store = str(deployed / "firm.db")
    resolve(store, "sla-cap")
    (listed,) = firm(capsys, "invoice", "list", "--store", store)
    figures = {name: Decimal(listed[name]) for name in ("billed", "paid", "credited", "owed")}
    assert figures == {
        "billed": Decimal(100_000),
        "paid": Decimal(70_000),
        "credited": Decimal(12_000),
        "owed": Decimal(18_000),
    }
    row = f"{listed['name']} $100,000.00 $70,000.00 $12,000.00 $18,000.00 {listed['standing']}"
    assert row in read(opened(store, "auditor"), "/")
    assert (listed["invoice"], listed["closed"]) == (BOB, False)


def test_an_invoice_shows_what_happened_to_it_in_order(deployed, capsys):
    store = str(deployed / "firm.db")
    resolve(store, "sla-cap")
    steps = firm(capsys, "invoice", "show", BOB, "--store", store)
    told = [step["said"] for step in steps]
    assert told[0] == "$100,000.00 was billed on September 1, 2026."
    assert any(one.startswith("Approval was asked for a write-off of $18,000.00") for one in told)
    assert [step["at"] for step in steps] == sorted(step["at"] for step in steps)
    assert {step["invoice"] for step in steps} == {BOB}


def test_an_invoice_the_firm_does_not_hold_is_refused(deployed, capsys):
    store = str(deployed / "firm.db")
    resolve(store, "clean")
    assert main(["invoice", "show", "INV-NONE", "--store", store]) == 2
    assert "INV-NONE" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("today", "days", "overdue"),
    [
        (date(2026, 9, 30), 0, False),
        (date(2026, 10, 1), 0, True),
        (date(2026, 10, 1), 1, False),
        (date(2026, 10, 2), 1, True),
    ],
    ids=["the day before", "on the due day", "a day short", "a day past"],
)
def test_an_open_invoice_is_overdue_once_its_days_past_due_reach_the_days_given(
    deployed, capsys, monkeypatch, today, days, overdue
):
    """Bob's invoice, due October 1, still owes $18,000 while the write-off waits; Erin's, paid
    in full, owes nothing and is never overdue."""
    store = str(deployed / "firm.db")
    resolve(store, "clean")
    resolve(store, "sla-cap")
    monkeypatch.setattr(invoices, "today", lambda: today)
    found = firm(capsys, "invoice", "overdue", "--store", store, "--days", str(days))
    assert [(one["invoice"], one["due"]) for one in found] == [(BOB, "2026-10-01")] * overdue


def test_the_invoices_are_read_from_one_reading_of_the_store(deployed, monkeypatch):
    """The requests that wait and the accounts they are placed in come from one snapshot, so a
    request asked between two readings cannot be missing from the account whose run waits on it."""
    store = str(deployed / "firm.db")
    resolve(store, "sla-cap")
    opened_at: list[str] = []
    real = runread.opened

    def counted(*args, **kwargs):
        opened_at.append(args[0])
        return real(*args, **kwargs)

    monkeypatch.setattr(runread, "opened", counted)
    with reading(store, "default") as read:
        (account,) = read.held.values()
    assert account.asked
    assert opened_at == [store]


ASKED = [
    ("/case/request", lambda case: {"params": {"case": case}}),
    ("/view/case/request", lambda case: {"data": {"case": case}}),
]
"""How each surface over HTTP is asked for a case: the route by its query, a page by its form."""


@pytest.mark.adversarial
@pytest.mark.parametrize(("path", "sent"), ASKED, ids=["route", "page"])
def test_a_case_requested_over_http_under_other_books_is_refused_naming_neither(
    deployed, monkeypatch, path, sent
):
    """A store keeps the books of the deployment that first used it; a request under another is
    refused, and the refusal names neither deployment's books, which a server must not publish."""
    store = str(deployed / "firm.db")
    resolve(store, "clean")
    other = deployed / "other.yaml"
    other.write_text(f"books: {{kind: scripted, at: {deployed / 'other.json'}}}\n")
    monkeypatch.setenv(CONFIG, f"{os.environ[CONFIG]}:{other}")
    app = server(store, production, deployment().operating, origin=HERE, system=FIRM)
    with signed_in(app, "ops") as ops:
        answered = ops.post(path, **sent("discount"), headers=OWN)
    assert answered.status_code == 409
    assert "other books" in unescape(answered.text)
    assert str(deployed) not in unescape(answered.text)


@pytest.mark.parametrize(("path", "sent"), ASKED, ids=["route", "page"])
def test_a_case_the_firm_does_not_hold_is_refused_over_http_naming_those_it_does(
    deployed, path, sent
):
    store = str(deployed / "firm.db")
    app = server(store, production, deployment().operating, origin=HERE, system=FIRM)
    with signed_in(app, "ops") as ops:
        answered = ops.post(path, **sent("nope"), headers=OWN)
    assert answered.status_code == 422
    assert all(name in answered.text for name in CASES)


@pytest.mark.adversarial
@pytest.mark.parametrize(("path", "refused"), [("/", 303), (f"/invoices/{BOB}", 403)])
def test_the_firm_s_pages_show_invoices_only_to_whom_the_invoice_verbs_are_granted(
    deployed, path, refused
):
    """A page tells what the invoice verbs tell, so a role granted the runs and the requests and
    not the invoices reads neither."""
    store = str(deployed / "firm.db")
    resolve(store, "sla-cap")
    without = tuple(verb for verb in HOME if not verb.startswith("invoice"))
    shown = reading_as(store, without).get(path, follow_redirects=False)
    assert shown.status_code == refused
    assert BOB not in shown.text.replace(path, "")
    assert reading_as(store, HOME).get(path).status_code == 200


def reading_as(store: str, verbs: tuple[str, ...]) -> TestClient:
    """The firm's server over `store`, to one signed in with a role granted `verbs` alone."""
    app = api(
        store,
        register=production,
        authenticate=lambda _request: SignedIn("reader", frozenset({"reader"})),
        grants={"reader": verbs},
        system=FIRM,
    )
    return TestClient(app)


def test_the_index_s_link_to_an_invoice_waits_for_the_invoice_to_be_named(deployed):
    """The index links to `invoice show` before an invoice is named; its page waits for one, as
    `run show`'s waits for a task, and shows the invoice once named."""
    store = str(deployed / "firm.db")
    resolve(store, "sla-cap")
    auditor = opened(store, "auditor")
    waiting = auditor.get("/view/invoice/show")
    assert (waiting.status_code, "unbound" in waiting.text) == (200, False)
    assert auditor.get("/view/invoice/show", params={"invoice": BOB}).status_code == 200


def test_every_invoice_listed_is_counted_past_due_on_one_day(deployed, capsys, monkeypatch):
    """The clock is read once for a listing, so invoices due the same day are listed as late."""
    store = str(deployed / "firm.db")
    resolve(store, "sla-cap")
    resolve(store, "discount")
    read: list[date] = []
    monkeypatch.setattr(invoices, "today", lambda: read.append(date(2026, 10, 2)) or read[-1])
    assert len(firm(capsys, "invoice", "list", "--store", store)) == 2
    assert len(read) == 1


@pytest.mark.parametrize(
    ("verbs", "path", "link", "shown"),
    [
        (HOME, "/", f"/invoices/{BOB}", True),
        (DECIDES, "/approvals", f"/invoices/{BOB}", False),
        ((*DECIDES, *ONE), "/approvals", f"/invoices/{BOB}", True),
        (ONE, f"/invoices/{BOB}", 'href="/"', True),
    ],
    ids=["home", "approvals", "approvals, with invoices", "one"],
)
def test_a_firm_page_links_only_to_the_pages_its_reader_may_open(
    deployed, verbs, path, link, shown
):
    store = str(deployed / "firm.db")
    resolve(store, "sla-cap")
    page = reading_as(store, verbs).get(path)
    assert page.status_code == 200
    assert (link in page.text) is shown
