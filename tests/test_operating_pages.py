"""The operating pages: each list verb a table, filtered by its options; each acting verb a button
on the rows of the kind it reads, whose selected rows are its input; the act's records the result,
and a stale page's refusal a note to reload. Every page answers through the same admission as the
JSON routes, so a page shows only what the signed-in person's roles grant."""

import json
import re
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlencode
from uuid import uuid4

import pytest
from _decide import confirming, decide
from _html import elements
from _layout import column
from _office import office_store, register_office, spawn_office
from fastapi.testclient import TestClient

from effective import operating
from effective.graph.layout import elkjs
from effective.graph.layout.elkjs import ElkLayoutError
from effective.operating_api import NotSignedIn, SignedIn, System, api, took_effect
from effective.operating_api import Page as OwnPage
from effective.operating_pages import CHOOSING, _called


@pytest.fixture(params=["sqlite", "postgres"])
def store(request, tmp_path: Path):
    with office_store(request.param, tmp_path) as opened:
        yield opened


def signed_in(request) -> SignedIn:
    """The test's sign-in: the approver a header names, holding the roles another header lists."""
    if (approver := request.headers.get("x-approver")) is None:
        raise NotSignedIn()
    return SignedIn(approver, frozenset(request.headers.get("x-roles", "").split()))


GRANTS = {
    "reader": ["run list", "run show", "approval list", "queue show"],
    "tracer": ["run graph"],
    "planner": ["workflow list"],
    "controller": ["approval approve", "approval reject", "event send"],
    "starter": ["run start"],
    "setter": ["policy set"],
    "manager": ["approval revoke"],
    "comparer": ["run compare"],
}


def browser(
    url: str,
    queue: str,
    roles: str = "reader controller",
    describe=None,
    layout=None,
    pages=(),
    resume=None,
    root_path="",
    views=None,
    confirm=None,
) -> TestClient:
    """The office's pages, for the controller holding `roles`; each act works the queue, or
    calls `resume`, a graph's page is laid out by `layout`, and the system's own `pages` and
    `views` are served beside the office's; the pages are served under `root_path`, and `confirm`
    says which acts they ask about."""
    system = System(
        describe=describe or (lambda about: f"write off for {about.run_id}"),
        views=views or {},
        pages=tuple(pages),
    )
    app = api(
        url,
        layout=layout,
        queue=queue,
        register=register_office,
        authenticate=signed_in,
        grants=GRANTS,
        confirm=confirm or {},
        resume=resume or worked(url, queue),
        system=system,
    )
    signed = {"x-approver": "controller", "x-roles": roles}
    return TestClient(app, headers=signed, root_path=root_path)


DESK = OwnPage("/desk", "Desk", lambda _visit: t"<p>decide here</p>", needs=("approval list",))
"""A system's own page, from which a person decides."""


def worked(url: str, queue: str):
    """The host's worker: it works the queue until no run is ready."""
    return lambda: operating.work(url, register_office, queue=queue, until_empty=True)


class Page(HTMLParser):
    """What a page offers: its links, its table cells, its forms' fields and buttons, and each
    fold (`<details>`): whether it opens, its summary, and its `<pre>`."""

    def __init__(self, text: str) -> None:
        super().__init__()
        self.links: list[str] = []
        self.cells: list[str] = []
        self.fields: list[dict[str, str]] = []
        self.buttons: list[dict[str, str]] = []
        self.choices: dict[str, list[str]] = {}
        self.chosen: dict[str, str] = {}
        self.columns: list[str] = []
        self.notes: list[str] = []
        self.folds: list[dict[str, str]] = []
        self._in: str | None = None
        self._fold: str | None = None
        self._open: list[dict[str, str]] = []
        self.feed(text)

    def _menu(self, tag: str, named: dict[str, str]) -> None:
        if tag == "select":
            self.choices[named["name"]] = []
        elif tag == "option":
            menu = list(self.choices)[-1]
            self.choices[menu].append(named["value"])
            if "selected" in named:
                self.chosen[menu] = named["value"]

    def handle_starttag(self, tag, attrs):
        named = {name: value or "" for name, value in attrs}
        self._menu(tag, named)
        if tag == "a":
            self.links.append(named.get("href", ""))
        elif tag in {"input", "textarea", "select"}:
            self.fields.append(named | {"tag": tag})
        elif tag == "button":
            self.buttons.append(named)
        if tag == "details":
            self.folds.append({"open": str("open" in named), "summary": "", "pre": ""})
            self._open.append(self.folds[-1])
        elif tag in {"summary", "pre"} and self._open:
            self._fold = tag
        if tag == "td" or (tag in {"p", "div"} and "note" in named.get("class", "")):
            self._in = tag
            (self.cells if tag == "td" else self.notes).append("")

    def handle_endtag(self, tag):
        if tag == self._in:
            self._in = None
        if tag == self._fold:
            self._fold = None
        if tag == "details":
            self._open.pop()

    def handle_data(self, data):
        if self._fold is not None:
            self._open[-1][self._fold] += data
        if self.lasttag == "th" and data.strip():
            self.columns.append(data)
        if self._in == "td":
            self.cells[-1] += data
        elif self._in is not None:
            self.notes[-1] += data

    def rows(self) -> list[dict]:
        """The records of the checked-off rows the page offers, as their checkboxes carry them."""
        return [json.loads(f["value"]) for f in self.fields if f.get("name") == "record"]

    def acts(self) -> set[str]:
        """The acting verbs the page's buttons send selected rows to, by their route."""
        return {b["formaction"] for b in self.buttons if "formaction" in b}


@pytest.mark.spine
@pytest.mark.parametrize(("act", "ends"), [("approve", "completed"), ("reject", "failed")])
def test_an_approval_listed_on_a_page_is_decided_by_its_button(store, act, ends):
    engine, url, queue = store
    run_ids = spawn_office(engine)
    client = browser(url, queue)
    listed = Page(client.get("/view/approval/list").text)
    (asked,) = listed.rows()
    assert f"write off for {run_ids['write-off']}" in listed.cells
    assert listed.acts() == {"/view/approval/approve", "/view/approval/reject"}
    sent = {"record": json.dumps(asked), "back": "/view/approval/list"}
    decided = decide(client, f"/view/approval/{act}", sent)
    assert decided.status_code == 200
    shown = Page(decided.text)
    assert {act, "controller", "true"} <= set(shown.cells)
    states = {run.workflow: run.state for run in operating.runs(url, queue=queue)}
    assert states["write-off"] == ends


def test_each_box_is_named_for_its_record(store):
    engine, url, queue = store
    spawn_office(engine)
    boxes = elements(browser(url, queue).get("/view/approval/list").text, "input")
    named = [box.attrs for box in boxes if box.attrs.get("type") == "checkbox"]
    records = [json.loads(box["value"]) for box in named]
    assert records
    assert [box["aria-label"] for box in named] == [
        one["summary"] or one["task_id"] for one in records
    ]


@pytest.mark.parametrize(
    ("records", "names"),
    [
        ([{"summary": "settle A", "task_id": "1"}, {"task_id": "2"}], ["settle A", "2"]),
        (
            [{"summary": "settle A", "task_id": "1"}, {"summary": "settle A", "task_id": "2"}],
            ["settle A, 1", "settle A, 2"],
        ),
        ([{"summary": "  ", "task_id": "1"}], ["1"]),
        ([{"id": "7"}, {"amount": 3}], ["7", "row 2"]),
        ([{"name": "a"}, {"name": "a"}], ["a, row 1", "a, row 2"]),
        (
            [{"summary": "a", "run_id": "1", "workflow": "w"}, {"summary": "a", "run_id": "2"}],
            ["a, 1", "a, 2"],
        ),
        (
            [{"summary": "a", "workflow": "w"}, {"summary": "a", "workflow": "w"}],
            ["a, w, row 1", "a, w, row 2"],
        ),
    ],
    ids=["summary or id", "alike", "blank", "a system's own", "one id", "runs", "alike with ids"],
)
def test_no_two_rows_go_by_one_name(records, names):
    assert _called(records) == names


def test_a_page_is_kept_by_no_shared_cache(store):
    _engine, url, queue = store
    client = browser(url, queue)
    for page in ("/view/index", "/view/display", "/view/run/list", "/view/run/show?task=none"):
        assert client.get(page).headers["cache-control"] == "private, no-cache", page


def test_a_form_the_verb_refuses_says_why_and_does_not_send_its_reader_to_reload(store):
    _engine, url, queue = store
    form = "/view/run/start"
    refused = browser(url, queue, "starter").post(form, data={"workflow": "lost", "back": form})
    notes = Page(refused.text).notes
    assert refused.status_code == 409
    assert any("lost" in note for note in notes)
    assert not any("reload it" in note for note in notes)


def test_an_act_sent_with_no_row_chosen_asks_for_one(store):
    engine, url, queue = store
    spawn_office(engine)
    client = browser(url, queue)
    offered = client.get("/view/approval/list").text
    assert f'name="{CHOOSING}"' in offered
    sent = {"reason": "", CHOOSING: "1", "back": "/view/approval/list"}
    refused = client.post("/view/approval/approve", data=sent)
    assert refused.status_code == 422
    assert Page(refused.text).notes == ["Nothing was chosen. Go back and choose at least one row."]


@pytest.mark.parametrize(
    ("role", "path", "sent", "asks"),
    [
        ("controller", "approval/approve", {}, "paste at least one record"),
        ("setter", "policy/set", {}, "paste at least one record"),
        ("starter", "run/start", {}, "name a workflow, or paste at least one record"),
        (
            "starter",
            "run/start",
            {"workflow": "-"},
            "name a workflow, or paste at least one record",
        ),
    ],
)
def test_a_form_sent_empty_names_what_it_takes(store, role, path, sent, asks):
    _engine, url, queue = store
    refused = browser(url, queue, role).post("/view/" + path, data=sent)
    assert refused.status_code == 422
    assert Page(refused.text).notes == [f"The form was empty. Go back and {asks}."]


def test_a_stale_page_s_act_is_refused_with_a_note_to_reload(store):
    engine, url, queue = store
    spawn_office(engine)
    client = browser(url, queue)
    (asked,) = Page(client.get("/view/approval/list").text).rows()
    sent = {"record": json.dumps(asked), "back": "/view/approval/list"}
    decide(client, "/view/approval/approve", sent)
    again = decide(client, "/view/approval/reject", sent)
    assert again.status_code == 409
    shown = Page(again.text)
    assert any("reload it" in note for note in shown.notes)
    assert "/view/approval/list" in shown.links


def test_a_list_page_is_filtered_by_its_verb_s_options(store):
    engine, url, queue = store
    run_ids = spawn_office(engine)
    client = browser(url, queue)
    waiting = Page(client.get("/view/run/list", params={"state": "waiting"}).text)
    assert run_ids["write-off"] in waiting.cells
    assert run_ids["note"] not in waiting.cells
    named = [
        field["name"]
        for field in waiting.fields
        if field.get("type") != "hidden" and field.get("name") != "record"
    ]
    assert named == ["state", "workflow", "config"]  # as declared, in every process


def test_a_page_offers_only_what_the_person_s_roles_grant(store):
    engine, url, queue = store
    spawn_office(engine)
    (asked,) = Page(browser(url, queue).get("/view/approval/list").text).rows()
    client = browser(url, queue, roles="reader")
    index = Page(client.get("/view/index").text)
    assert "/view/approval/list" in index.links
    assert "/view/approval/approve" not in index.links
    assert Page(client.get("/view/approval/list").text).acts() == set()
    assert client.get("/view/approval/approve").status_code == 403
    refused = client.post("/view/approval/approve", data={"record": json.dumps(asked)})
    assert refused.status_code == 403
    assert {run.state for run in operating.runs(url, queue=queue)} >= {"waiting"}


def test_an_act_that_reads_no_rows_is_a_form_of_its_options(store):
    _, url, queue = store
    client = browser(url, queue)
    form = Page(client.get("/view/event/send").text)
    assert {field["name"] for field in form.fields} == {"name", "payload", "run", "back"}
    sent = client.post("/view/event/send", data={"name": "audit", "payload": '{"n": 1}'})
    assert sent.status_code == 200
    assert "audit" in Page(sent.text).cells


def test_an_act_s_field_left_empty_takes_its_default(store):
    _, url, queue = store
    sent = browser(url, queue).post("/view/event/send", data={"name": "audit", "payload": ""})
    assert sent.status_code == 200
    assert "audit" in Page(sent.text).cells


@pytest.mark.adversarial
def test_text_from_the_store_is_shown_and_never_run_as_markup(store):
    engine, url, queue = store
    spawn_office(engine)
    client = browser(url, queue, describe=lambda asked: "<script>alert(1)</script>")
    page = client.get("/view/approval/list").text
    assert "<script>alert(1)</script>" not in page
    assert "<script>alert(1)</script>" in Page(page).cells


@pytest.mark.adversarial
@pytest.mark.parametrize(
    "back",
    [
        "https://evil.example/",
        "//evil.example/",
        "javascript:x",
        "/view/../evil",
        "/view/%2e%2e/signout",
        "/view/..\\signout",
        "http://[",
    ],
)
def test_a_result_links_back_only_to_a_page_of_its_own(store, back):
    engine, url, queue = store
    spawn_office(engine)
    client = browser(url, queue)
    sent = client.post("/view/event/send", data={"name": "audit", "back": back})
    links = Page(sent.text).links
    assert links
    resolved = [unquote(link).replace("\\", "/") for link in links]
    assert all(link.startswith("/view/") and ".." not in link for link in resolved)


def test_an_act_returns_to_the_system_s_own_page_once_it_takes_effect(store):
    """A system's page of its own (a desk of decisions) posts an act with itself as `back`: the act
    that takes effect answers by returning there, and one refused links back to it."""
    engine, url, queue = store
    spawn_office(engine)
    client = browser(url, queue, pages=(DESK,))
    (asked,) = Page(client.get("/view/approval/list").text).rows()
    sent = {"record": json.dumps(asked), "back": "/desk"}

    decided = decide(client, "/view/approval/approve", sent)
    again = decide(client, "/view/approval/reject", sent)

    assert (decided.status_code, decided.headers["location"]) == (303, "/desk")
    states = {run.workflow: run.state for run in operating.runs(url, queue=queue)}
    assert states["write-off"] == "completed"
    assert again.status_code == 409
    assert "/desk" in Page(again.text).links


@pytest.mark.parametrize("act", ["approve", "reject"])
def test_a_decision_is_shown_and_asked_for_again_before_it_is_made(store, act):
    engine, url, queue = store
    run_ids = spawn_office(engine)
    client = browser(url, queue, pages=(DESK,))
    (record,) = Page(client.get("/view/approval/list").text).rows()
    sent = {"record": json.dumps(record), "back": "/desk?of=ann", "reason": "<b>twice</b>"}
    asked = client.post(f"/view/approval/{act}", data=sent)
    told = " ".join(one.text for one in elements(asked.text, "main"))
    assert f"{act.capitalize()} this request?" in told
    assert f"write off for {run_ids['write-off']}" in told
    assert "Reason: <b>twice</b>" in told
    assert "/desk?of=ann" in Page(asked.text).links
    states = {run.workflow: run.state for run in operating.runs(url, queue=queue)}
    assert states["write-off"] == "waiting"
    to, held = confirming(asked)
    assert to == f"/view/approval/{act}"
    assert {name: held[name] for name in sent} == {name: [value] for name, value in sent.items()}


def test_a_decision_one_person_confirmed_is_asked_of_another_who_sends_it(store):
    engine, url, queue = store
    spawn_office(engine)
    client = browser(url, queue)
    (record,) = Page(client.get("/view/approval/list").text).rows()
    asked = client.post("/view/approval/approve", data={"record": json.dumps(record)})
    to, held = confirming(asked)
    as_dana = {"x-approver": "dana"}
    again, meant = confirming(client.post(to, data=held, headers=as_dana))
    states = {run.workflow: run.state for run in operating.runs(url, queue=queue)}
    assert states["write-off"] == "waiting"
    decided = client.post(again, data=meant, headers=as_dana)
    assert "dana" in Page(decided.text).cells


def test_a_revocation_is_asked_about_before_it_is_made(store):
    engine, url, queue = store
    spawn_office(engine)
    client = browser(url, queue, roles="reader manager", pages=(DESK,))
    (record,) = Page(client.get("/view/approval/list").text).rows()
    sent = {"record": json.dumps(record), "reason": "it was a mistake", "back": "/desk"}
    asked = client.post("/view/approval/revoke", data=sent)
    assert "Revoke this approval?" in asked.text
    assert "Reason: it was a mistake" in asked.text
    assert decide(client, "/view/approval/revoke", sent).status_code == 303
    (note,) = Page(client.get("/desk").text).notes
    assert note.startswith("Your revocation is recorded: write off for ")


def test_a_deployment_chooses_the_acts_a_page_asks_about(store):
    engine, url, queue = store
    spawn_office(engine)
    confirm = {"approval approve": False, "event send": True}
    client = browser(url, queue, pages=(DESK,), confirm=confirm)
    (record,) = Page(client.get("/view/approval/list").text).rows()
    event = {"name": "audit", "back": "/desk"}
    asked = client.post("/view/event/send", data=event).text
    assert "Send this event?" in asked
    assert "Name: audit" in asked
    assert elements(asked, "ul") == []
    decide(client, "/view/event/send", event)
    assert Page(client.get("/desk").text).notes == ["Done: Send an event"]
    sent = {"record": json.dumps(record), "back": "/desk"}
    at_once = client.post("/view/approval/approve", data=sent, follow_redirects=False)
    assert at_once.status_code == 303
    (note,) = Page(client.get("/desk").text).notes
    assert note.startswith("Your approval is recorded: ")


def test_requests_a_system_has_no_words_for_are_told_apart_by_their_tasks(store):
    engine, url, queue = store
    spawn_office(engine)
    client = browser(url, queue, describe=lambda _about: None)
    (record,) = Page(client.get("/view/approval/list").text).rows()
    fork = {**record, "task_id": str(uuid4())}  # it waits on its base's request, in its base's run
    for each in (record, fork):
        asked = client.post("/view/approval/approve", data={"record": json.dumps(each)}).text
        assert each["task_id"] in elements(asked, "ul")[0].text


def test_a_page_says_once_that_a_decision_made_from_it_is_recorded(store):
    engine, url, queue = store
    spawn_office(engine)
    client = browser(url, queue, pages=(DESK,), describe=lambda _about: "<i>a write-off</i>; é")
    (record,) = Page(client.get("/view/approval/list").text).rows()
    decide(client, "/view/approval/approve", {"record": json.dumps(record), "back": "/desk"})
    elsewhere = {"hx-request": "true", "hx-current-url": "http://testserver/other"}
    said = "Your approval is recorded: <i>a write-off</i>; é"
    assert Page(client.get("/view/index").text).notes == []
    assert Page(client.get("/desk", headers={"x-approver": "dana"}).text).notes == []
    assert Page(client.get("/desk", headers=elsewhere).text).notes == []
    assert [Page(client.get("/desk").text).notes for _ in range(2)] == [[said], []]


@pytest.mark.parametrize(
    ("back", "words"),
    [
        ("/desk?of=ann%20lee", "a write-off"),
        ("/desks/中文", "a write-off"),
        ("/desks/hello world", "a write-off"),
        ("/desks/ann;bob", "a write-off"),
        ("/desk?of=" + "ann" * 1500, "a write-off"),
        ("/desk", "\N{ROCKET}" * 2000),
    ],
    ids=[
        "a query",
        "letters past ASCII",
        "a space",
        "a semicolon",
        "a long query",
        "a long request",
    ],
)
def test_a_decision_is_said_where_it_was_made_whatever_its_address_and_words(store, back, words):
    engine, url, queue = store
    spawn_office(engine)
    desks = OwnPage("/desks/{desk}", "A desk", lambda _visit: t"<p>decide here</p>", needs=())
    client = browser(url, queue, pages=(DESK, desks), describe=lambda _about: words)
    (record,) = Page(client.get("/view/approval/list").text).rows()
    sent = {"record": json.dumps(record), "back": back}
    decided = decide(client, "/view/approval/approve", sent)
    assert Page(client.get(back.partition("?")[0] + "?of=bob").text).notes == []
    (note,) = Page(client.get(decided.headers["location"]).text).notes
    assert note.startswith("Your approval is recorded")


def test_a_decision_is_said_in_place_on_a_page_whose_address_is_escaped_another_way(store):
    engine, url, queue = store
    spawn_office(engine)
    client = browser(url, queue, pages=(DESK,))
    (record,) = Page(client.get("/view/approval/list").text).rows()
    sent = {"record": json.dumps(record), "back": "/desk?of=ann+lee"}
    decide(client, "/view/approval/approve", sent)
    open_at = {"hx-request": "true", "hx-current-url": "http://testserver/desk?of=ann%20lee"}
    told = [client.get("/desk?of=ann+lee", headers=open_at).text for _ in range(2)]
    assert [len(Page(each).notes) for each in told] == [1, 0]


@pytest.mark.parametrize("home", ["/orders/", "/"], ids=["the root kept", "the root taken off"])
def test_a_decision_is_said_on_the_home_page_of_a_system_under_a_path(store, home):
    engine, url, queue = store
    spawn_office(engine)
    pages = (OwnPage("/", "Orders", lambda _visit: t"<p>decide here</p>", needs=()),)
    client = browser(url, queue, pages=pages, root_path="/orders")
    (record,) = Page(client.get("/view/approval/list").text).rows()
    sent = {"record": json.dumps(record), "back": "/orders/?of=ann"}
    asked = client.post("/view/approval/approve", data=sent)
    _, held = confirming(asked)
    client.post("/view/approval/approve", data=held, follow_redirects=False)
    (note,) = Page(client.get(home + "?of=ann").text).notes
    assert note.startswith("Your approval is recorded")


def test_several_requests_are_decided_together_and_said_so(store):
    engine, url, queue = store
    spawn_office(engine)
    spawn_office(engine)
    client = browser(url, queue, pages=(DESK,))
    records = Page(client.get("/view/approval/list").text).rows()
    sent = {"records": "\n".join(map(json.dumps, records)), "back": "/desk"}
    asked = client.post("/view/approval/reject", data=sent)
    assert "Reject these requests?" in asked.text
    assert decide(client, "/view/approval/reject", sent).status_code == 303
    (note,) = Page(client.get("/desk").text).notes
    assert note == "Your rejections are recorded"


def test_an_act_returns_to_a_page_with_the_options_it_was_opened_by(store):
    _engine, url, queue = store
    client = browser(url, queue, pages=(DESK,))
    sent = {"name": "audit", "back": "/desk?of=ann"}
    answered = client.post("/view/event/send", data=sent, follow_redirects=False)
    assert (answered.status_code, answered.headers["location"]) == (303, "/desk?of=ann")


@pytest.mark.parametrize(
    "back",
    [
        "/desk/../view/index",
        "/desks",
        "//elsewhere/desk",
        "https://elsewhere.example/desk",
        "https://elsewhere.example?/desk",
    ],
)
def test_an_act_returns_only_to_a_page_the_system_names(store, back):
    engine, url, queue = store
    spawn_office(engine)
    client = browser(url, queue, pages=(DESK,))
    sent = client.post("/view/event/send", data={"name": "audit", "back": back})
    assert sent.status_code == 200
    assert back not in Page(sent.text).links


def test_an_act_whose_worker_did_not_start_stays_on_its_result(store):
    """The decision took effect, but no worker started: the person sees why, and the way back."""
    engine, url, queue = store
    spawn_office(engine)

    def stopped():
        raise RuntimeError("the worker job was not started")

    client = browser(url, queue, pages=(DESK,), resume=stopped)
    (asked,) = Page(client.get("/view/approval/list").text).rows()
    sent = {"record": json.dumps(asked), "back": "/desk"}
    decided = decide(client, "/view/approval/approve", sent)
    assert decided.status_code == 200
    assert any("not started" in note for note in Page(decided.text).notes)
    assert "/desk" in Page(decided.text).links


def test_an_act_returns_to_the_system_s_page_under_the_root_it_is_served_at(store):
    engine, url, queue = store
    spawn_office(engine)
    client = browser(url, queue, pages=(DESK,), root_path="/orders")
    (asked,) = Page(client.get("/view/approval/list").text).rows()
    sent = {"record": json.dumps(asked), "back": "/orders/desk"}
    decided = decide(client, "/view/approval/approve", sent)
    assert (decided.status_code, decided.headers["location"]) == (303, "/orders/desk")


@pytest.mark.parametrize(
    ("said", "returned"),
    [
        ({"records": [{"took_effect": True}], "refused": None}, True),
        ({"records": [{"kind": "event"}], "refused": None}, True),
        ({"records": [{"took_effect": True}], "refused": "no worker started"}, False),
        ({"records": [{"took_effect": True}, {"took_effect": False}], "refused": None}, False),
    ],
    ids=[
        "took effect",
        "says nothing of it",
        "the worker did not start",
        "another approver's won",
    ],
)
def test_an_act_returns_only_when_its_answer_is_all_a_person_needs(said, returned):
    assert took_effect(said) is returned


def test_a_page_answers_only_a_signed_in_request(store):
    _, url, queue = store
    client = browser(url, queue)
    assert client.get("/view/run/list", headers={"x-approver": ""}).status_code == 200
    anonymous = TestClient(client.app)
    assert anonymous.get("/view/run/list").status_code == 401
    assert anonymous.get("/view/index").status_code == 401


@pytest.mark.adversarial
@pytest.mark.parametrize(
    "sent",
    [b"name=e&payload=%7B%22m%22%3A%22a%FFb%22%7D", b'name=e&payload={"m": "a\xffb"}'],
    ids=["escaped", "raw"],
)
def test_a_form_that_is_not_utf_8_is_refused_before_anything_acts(store, sent):
    _, url, queue = store
    client = browser(url, queue)
    headers = {"content-type": "application/x-www-form-urlencoded"}
    refused = client.post("/view/event/send", content=sent, headers=headers)
    assert refused.status_code == 422


def test_a_pasted_record_is_read_as_the_verb_reads_its_stream(store):
    _, url, queue = store
    client = browser(url, queue, roles="starter")
    asked = operating.RunRequestRecord(workflow="note", params={"run_id": "r-a\u2028b"}, key="k")
    started = client.post("/view/run/start", data={"records": asked.model_dump_json()})
    assert started.status_code == 200
    assert "r-a\u2028b" in {one.run_id for one in operating.runs(url, queue=queue)}


@pytest.mark.spine
def test_a_run_s_row_links_to_its_graph_for_a_person_who_may_draw_it(store):
    engine, url, queue = store
    spawn_office(engine)
    tasks = {str(run.task_id) for run in operating.runs(url, queue=queue)}
    tracing = Page(browser(url, queue, roles="reader tracer").get("/view/run/list").text)
    assert {f"/view/run/graph?task={task}" for task in tasks} <= set(tracing.links)
    reading = Page(browser(url, queue, roles="reader").get("/view/run/list").text)
    assert not [link for link in reading.links if "/run/graph" in link]


@pytest.mark.spine
def test_a_workflow_s_name_links_to_its_runs_for_a_person_who_may_list_them(store):
    engine, url, queue = store
    run_ids = spawn_office(engine)
    client = browser(url, queue, roles="reader planner")
    listed = Page(client.get("/view/workflow/list").text)
    (notes,) = [link for link in listed.links if link.endswith("workflow=note")]
    shown = Page(client.get(notes).text).cells
    assert (run_ids["note"] in shown, run_ids["write-off"] in shown) == (True, False)

    planning = Page(browser(url, queue, roles="planner").get("/view/workflow/list").text)
    assert not [link for link in planning.links if "/run/list" in link]


def test_a_filter_whose_values_are_known_is_a_menu_that_keeps_what_was_chosen(store):
    engine, url, queue = store
    spawn_office(engine)
    views = {"whole": lambda graph: graph}
    client = browser(url, queue, roles="reader planner", views=views)
    asked = {"state": "waiting", "workflow": "write-off"}
    runs = Page(client.get("/view/run/list", params=asked).text)
    assert runs.choices["workflow"] == ["", "write-off", "note"]
    assert {"waiting", "completed", "failed"} <= set(runs.choices["state"])
    assert runs.chosen == asked

    ungranted = Page(browser(url, queue, roles="reader").get("/view/run/list").text)
    assert set(ungranted.choices) == {"state"}  # the workflows are `workflow list`'s to tell
    assert "workflow" in {field["name"] for field in ungranted.fields}

    tracing = browser(url, queue, roles="tracer", views=views)
    waiting = Page(tracing.get("/view/run/graph").text)  # with no run named yet
    assert {"whole", "unrolled", "cycles"} <= set(waiting.choices["view"])


def test_the_graph_page_opened_with_no_run_asks_for_one(store):
    """The index links to it, so a person may arrive with no run chosen."""
    _, url, queue = store
    opened = browser(url, queue, roles="tracer").get("/view/run/graph")
    assert opened.status_code == 200
    assert "task" in {field["name"] for field in Page(opened.text).fields}


def test_a_graph_is_laid_out_from_top_to_bottom(store):
    """A run's ops follow one another, so a long run laid out sideways is a strip no window
    holds."""
    engine, url, queue = store
    spawn_office(engine)
    (note,) = operating.runs(url, queue=queue, workflow="note")
    laid = []

    def layout(graph):
        laid.append(graph.direction)
        return column(graph)

    client = browser(url, queue, roles="tracer", layout=layout)
    client.get("/view/run/graph", params={"task": str(note.task_id)})
    assert laid == ["DOWN"]


def test_a_column_no_record_fills_is_left_out(store):
    engine, url, queue = store
    spawn_office(engine)
    client = browser(url, queue)
    every = Page(client.get("/view/run/list").text).columns
    done = Page(client.get("/view/run/list", params={"state": "completed"}).text).columns
    assert ("Waiting on" in every, "Waiting on" in done) == (True, False)
    assert {"Task id", "Workflow", "Summary", "State"} <= set(done)


def test_a_run_s_graph_is_drawn_above_its_records_or_its_records_shown_alone(store):
    engine, url, queue = store
    spawn_office(engine)
    (note,) = operating.runs(url, queue=queue, workflow="note")
    tape = [step.key for step in operating.history(url, note.task_id, queue=queue)]
    asked = {"task": str(note.task_id), "view": "cycles"}
    laid = []

    def layout(graph):
        laid.append(graph)
        return column(graph)

    def broken(graph):
        raise ElkLayoutError("elkjs worker exited")

    drawn = browser(url, queue, roles="tracer", layout=layout).get("/view/run/graph", params=asked)
    assert drawn.status_code == 200
    (graph,) = laid
    assert ("<svg" in drawn.text, [node.id for node in graph.nodes]) == (True, tape)
    folded = operating.run_graph(url, [note.task_id], queue=queue, view="cycles")
    (record,) = (r for r in folded if isinstance(r, operating.GraphRecord))
    assert f'data-graph-id="{record.graph.run_id}"' in drawn.text

    for alone in (None, broken):
        shown = browser(url, queue, roles="tracer", layout=alone).get(
            "/view/run/graph", params=asked
        )
        assert (shown.status_code, "<svg" in shown.text) == (200, False)
        assert all(key in "".join(Page(shown.text).cells) for key in tape)
    assert "elkjs worker exited" in "".join(
        Page(
            browser(url, queue, roles="tracer", layout=broken)
            .get("/view/run/graph", params=asked)
            .text
        ).notes
    )


def test_a_structured_value_is_folded_under_its_opening_and_whole_when_opened(store):
    engine, url, queue = store
    spawn_office(engine)
    listed = Page(browser(url, queue).get("/view/approval/list").text)
    (asked,) = listed.rows()

    (detail,) = [fold for fold in listed.folds if fold["pre"].lstrip().startswith("[")]

    assert json.loads(detail["pre"]) == asked["detail"]
    assert detail["summary"].endswith("…")
    assert json.dumps(asked["detail"]).startswith(detail["summary"].removesuffix("…"))
    assert detail["open"] == "False"


TRACEBACK = 'Traceback (most recent call last):\n  File "x.py", line 1\nValueError: no rate\n'
LONG = "a summary that runs on " * 10


RESPONSE = "x" * 200


@pytest.mark.parametrize(
    ("said", "summary"),
    [
        (TRACEBACK, "ValueError: no rate"),
        (f"{TRACEBACK}{RESPONSE}", "x" * 160 + "…"),
        (LONG, LONG.strip()[:160] + "…"),
        ("\n" * 160 + "ValueError: no rate\n", None),
        ("write off" + " " * 200, None),
        ("y" * 160, None),
        ("y" * 161, "y" * 160 + "…"),
    ],
    ids=[
        "many lines, under the last",
        "many lines, under the opening of a long last",
        "one long line, under its opening",
        "one short line among blank ones, whole",
        "a short line with trailing spaces, whole",
        "a line at the limit, whole",
        "a line past the limit, under its opening",
    ],
)
def test_a_long_text_is_folded_and_whole_when_opened(store, said, summary):
    """A traceback shows the exception it ends in; a long line shows its opening."""
    engine, url, queue = store
    spawn_office(engine)
    listed = Page(browser(url, queue, describe=lambda asked: said).get("/view/approval/list").text)
    folded = [fold for fold in listed.folds if fold["pre"] == said]
    if summary is None:
        assert folded == []
        assert said in listed.cells
    else:
        assert [(fold["summary"], fold["open"]) for fold in folded] == [(summary, "False")]


def test_a_long_token_may_break_anywhere_and_a_word_stays_whole(store):
    """A cell's id or event breaks to fit its column; a short word such as a queue's name never
    splits, which would read as two words."""
    engine, url, queue = store
    spawn_office(engine)
    text = browser(url, queue).get("/view/approval/list").text
    (asked,) = Page(text).rows()

    assert f'<span class="token">{asked["event"]}</span>' in text
    assert f"<td>{asked['queue']}</td>" in text
    assert f'write off for <span class="token">{asked["run_id"]}</span>' in text


def test_a_drawn_graph_s_rows_are_folded_and_an_undrawn_graph_s_are_in_sight(store):
    engine, url, queue = store
    spawn_office(engine)
    (note,) = operating.runs(url, queue=queue, workflow="note")
    asked = {"task": str(note.task_id), "view": "cycles"}

    def in_sight(layout) -> list[str]:
        client = browser(url, queue, roles="tracer", layout=layout)
        shown = client.get("/view/run/graph", params=asked).text
        return Page(re.sub(r"<details>.*?</details>", "", shown, flags=re.DOTALL)).cells

    assert in_sight(column) == []
    assert in_sight(None)


@pytest.mark.skipif(not elkjs.available(), reason="no pinned elkjs worker (run `just elk-image`)")
def test_a_run_s_graph_laid_out_by_elkjs_draws_each_of_its_ops(store):
    engine, url, queue = store
    spawn_office(engine)
    (note,) = operating.runs(url, queue=queue, workflow="note")
    client = browser(url, queue, roles="tracer", layout=elkjs.layout)
    shown = client.get("/view/run/graph", params={"task": str(note.task_id)}).text
    tape = [step.key for step in operating.history(url, note.task_id, queue=queue)]
    drawn = shown[shown.index("<svg") : shown.index("</svg>")]
    assert all(f'data-node-id="{key}"' in drawn for key in tape)


def _sent(text: str) -> list[tuple[str, str]]:
    """What the page's filtering form sends unchanged: each named field and its value."""
    (form,) = re.findall(r'<form method="get">.*?</form>', text, re.DOTALL)
    return [(f["name"], f.get("value", "")) for f in Page(form).fields if "name" in f]


def test_a_comparison_s_form_sends_back_the_configs_it_was_opened_with(store):
    _, url, queue = store
    client = browser(url, queue, roles="comparer")
    sent = _sent(client.get("/view/run/compare?config=a&config=b").text)
    assert [value for name, value in sent if name == "config"] == ["a", "b", ""]
    assert _sent(client.get(f"/view/run/compare?{urlencode(sent)}").text) == sent


def test_a_page_asked_for_an_option_no_verb_names_is_unprocessable(store):
    _, url, queue = store
    assert browser(url, queue).get("/view/run/list?bad-name=x").status_code == 422


def test_a_filter_left_empty_filters_nothing(store):
    engine, url, queue = store
    run_ids = spawn_office(engine)
    client = browser(url, queue)
    every = client.get("/view/run/list", params={"state": "", "workflow": "", "config": ""})
    assert every.status_code == 200
    assert set(run_ids.values()) <= set(Page(every.text).cells)


@pytest.mark.parametrize(
    ("roles", "route", "query"),
    [
        ("reader", "/view/run/show", "bad-name=x"),
        ("reader", "/view/run/show", "store=another"),
        ("tracer", "/view/run/graph", "view=a&view=b"),
    ],
    ids=["a malformed name", "an option the server sets", "one value given twice"],
)
def test_a_page_with_no_run_chosen_reads_its_other_options_first(store, roles, route, query):
    _, url, queue = store
    assert browser(url, queue, roles=roles).get(f"{route}?{query}").status_code == 422


def test_a_refused_page_s_form_corrects_the_request_it_refused(store):
    engine, url, queue = store
    spawn_office(engine)
    (note,) = operating.runs(url, queue=queue, workflow="note")
    client = browser(url, queue)
    refused = client.get("/view/run/show?store=another&bad-name=x")
    assert refused.status_code == 422
    sent = [(name, value) for name, value in _sent(refused.text) if name != "task"]
    corrected = client.get(f"/view/run/show?{urlencode([*sent, ('task', str(note.task_id))])}")
    assert corrected.status_code == 200
    assert str(note.task_id) in corrected.text
