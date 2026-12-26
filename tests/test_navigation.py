"""A person reaches every page their roles open by links from Admin. The id a page needs comes with
the link, or the page asks for it."""

import pytest
from _html import elements
from _office import OFFICE, office_store, register_office, spawn_office
from _places import reached
from fastapi.testclient import TestClient

from effective import operating, operating_api
from effective.markdown import plain
from effective.navigation import heading, links, plural, sections, trail
from effective.nouns import default_roles, verbs
from effective.operating_api import SignedIn, api
from examples.agentfirm.operate import FIRM

ROLES = default_roles()
VERBS = verbs(register_office)
ADMIN = "/view/index"
ON_ROWS = {
    "approval approve": "approval list",
    "approval reject": "approval list",
    "approval revoke": "approval list",
    "budget grant": "budget show",
}
"""The acts that are buttons on a list's rows, each with the verb whose page has them."""


def granted(*names: str):
    return [verb for verb in VERBS if verb.name in names]


def page_of(verb: str) -> str:
    return "/view/" + verb.replace(" ", "/")


def client_of(url: str, queue: str, *names: str) -> TestClient:
    app = api(
        url,
        queue=queue,
        register=register_office,
        authenticate=lambda _request: SignedIn("pat", frozenset({"held"})),
        grants={"held": list(names)},
    )
    return TestClient(app)


@pytest.fixture
def office(tmp_path):
    """A write-off that waits for approval, a note that completed, and a policy in force."""
    with office_store("sqlite", tmp_path) as (engine, url, queue):
        spawn_office(engine)
        operating.set_policy(url, OFFICE, by="dana", queue=queue)
        yield url, queue


@pytest.mark.spine
@pytest.mark.parametrize("role", sorted(ROLES))
def test_a_role_s_pages_are_each_within_four_clicks_of_admin(office, role):
    client = client_of(*office, *ROLES[role])
    found = reached(client, ADMIN)
    for verb in ROLES[role]:
        assert page_of(ON_ROWS.get(verb, verb)) in found.paths, verb
    buttons = [verb for verb in ROLES[role] if ON_ROWS.get(verb) == "approval list"]
    assert {page_of(verb) for verb in buttons} <= found.acts
    assert found.refused == {}
    assert max(found.clicks.values()) <= 4


@pytest.mark.parametrize("verb", [one.name for one in VERBS])
def test_a_page_granted_alone_is_reached(tmp_path, verb):
    with office_store("sqlite", tmp_path) as (_engine, url, queue):
        found = reached(client_of(url, queue, verb), ADMIN)
    assert page_of(verb) in found.paths
    assert found.refused == {}


@pytest.mark.parametrize(
    "names",
    [
        ("run list", "run cancel"),
        ("run list", "run graph", "ledger show", "run cancel"),
        ("run start", "run show"),
        ("policy history", "policy show"),
        ("run history", "run graph"),
        ("approval list", "run show"),
        ("workflow list", "run list"),
        ("approval list", "run history"),
    ],
    ids=" and ".join,
)
def test_pages_granted_together_are_each_reached(office, names):
    found = reached(client_of(*office, *names), ADMIN)
    assert {page_of(name) for name in names} <= found.paths
    assert found.refused == {}


@pytest.mark.parametrize(
    ("noun", "name"),
    [("run", "Runs"), ("policy", "Policies"), ("key", "Keys"), ("status", "Statuses")],
)
def test_a_section_is_named_for_the_things_it_holds(noun, name):
    assert plural(noun) == name


def test_a_report_on_some_of_a_noun_s_things_leaves_a_form_for_the_rest():
    firm = [one for one in FIRM.verbs() if one.name in {"invoice overdue", "invoice show"}]
    (invoices,) = sections(firm)
    assert {one.verb for one in invoices.places} == {"invoice overdue", "invoice show"}


def test_a_section_says_what_its_first_place_holds_in_a_sentence():
    (runs,) = sections(granted("run graph"))
    assert runs.about.startswith("A run's graph")


def test_an_act_is_named_for_what_it_does():
    acts = {one.name for section in sections(VERBS) for one in section.places if one.acts}
    assert {"Start a run", "Send an event", "Start a worker"} <= acts


def test_a_list_leads_its_section_and_goes_by_the_section_s_name():
    (runs,) = [one for one in sections(VERBS) if one.noun == "run"]
    assert (runs.places[0].name, runs.places[0].verb) == ("Runs", "run list")
    (history,) = sections(granted("policy history"))
    assert (history.name, [one.name for one in history.places]) == ("Policies", ["History"])


@pytest.mark.parametrize(
    ("state", "stops"), [("waiting", True), ("completed", False), ({"owed": 1}, False)]
)
def test_a_run_is_canceled_from_its_page_until_it_ends(state, stops):
    (show,) = granted("run show")
    record = {"task_id": "t", "run_id": "r", "state": state, "summary": "settle it"}
    over = heading(granted("run list", "run show", "run cancel"), show, record)
    assert over.title == "settle it"
    assert over.above is not None
    assert over.above.name == "Runs"
    assert ("Cancel" in {one.name for one in over.beside}) is stops


@pytest.mark.parametrize(
    ("verb", "record", "said"),
    [
        ("run list", None, ("Runs",)),
        ("run compare", None, ("Compare", "Runs")),
        ("approval list", None, ("Approvals", "Admin")),
        ("approval approve", None, ("Approve an approval", "Approvals")),
        ("run show", {"task_id": "t", "summary": "settle it"}, ("Details", "settle it")),
        ("run history", {"task_id": "t", "summary": "settle it"}, ("History", "settle it")),
        ("run show", None, ("Run show", "Runs")),
        ("run history", None, ("Run history", "Runs")),
    ],
)
def test_a_page_is_told_from_the_others_by_the_names_that_lead_to_it(verb, record, said):
    (shown,) = granted(verb)
    assert trail(heading(VERBS, shown, record)) == said


@pytest.mark.parametrize("record", [{"summary": "asked of no run"}, {"task_id": None}])
def test_a_record_that_names_no_run_leads_to_none(record):
    (listed,) = granted("approval list")
    assert links(VERBS, listed, record) == {}


def test_a_run_the_store_does_not_hold_leads_back_to_the_runs(office):
    client = client_of(*office, "run list", "run show", "run graph")
    missing = client.get("/view/run/graph?task=01a275c9-82b8-73f9-ab01-40189a3787de").text
    (above,) = [one for one in elements(missing, "p") if one.attrs.get("class") == "above"]
    assert above.text == "Runs"
    assert "/view/run/list" in {link.attrs["href"] for link in elements(missing, "a")}


def test_a_ledger_that_several_runs_share_is_headed_by_its_own_id(office, monkeypatch):
    url, queue = office
    first, second = operating.runs(url, queue=queue)
    shared = [one.model_copy(update={"run_id": "shared"}) for one in (first, second)]
    monkeypatch.setattr(operating, "runs", lambda *_args, **_kwargs: shared)
    client = client_of(url, queue, "run list", "ledger show", "run cancel")
    shown = client.get("/view/ledger/show?run=shared")
    (title,) = elements(shown.text, "h1")
    assert title.text == "shared"
    assert "/view/run/cancel" not in shown.text
    waiting = {one.task_id for one in shared if one.state == "waiting"}
    found = reached(client, ADMIN)
    assert {plain(t"/view/run/cancel?task={task}") for task in waiting} <= set(found.clicks)


@pytest.mark.parametrize("spelled", ["{}", "{{{}}}", "urn:uuid:{}"])
def test_a_run_s_page_is_headed_by_the_run_its_id_names(office, spelled):
    url, queue = office
    run = operating.runs(url, queue=queue)[0]
    shown = client_of(url, queue, "run show").get(
        "/view/run/show", params={"task": spelled.format(run.task_id)}
    )
    (title,) = elements(shown.text, "h1")
    assert title.text == (run.summary or run.workflow)


def test_an_act_s_form_named_two_runs_asks_which(office):
    form = client_of(*office, "run cancel").get("/view/run/cancel?task=one&task=two").text
    (task,) = [one for one in elements(form, "input") if one.attrs["name"] == "task"]
    assert (task.attrs["value"], "readonly" in task.attrs) == ("", False)


def test_a_page_about_a_missing_run_is_headed_by_its_one_reading(office, monkeypatch):
    read_again, read_to = [], operating_api.read_to

    def counted(served, verb, *rest):
        read_again.append(verb.name)
        return read_to(served, verb, *rest)

    monkeypatch.setattr(operating_api, "read_to", counted)
    missing = client_of(*office, "run list", "run show").get(
        "/view/run/show?task=01a275c9-82b8-73f9-ab01-40189a3787de"
    )
    assert (missing.status_code, read_again) == (409, [])


@pytest.mark.adversarial
def test_a_link_fills_in_which_run_to_cancel_and_nothing_else_an_act_sends(office):
    client = client_of(*office, "run cancel", "event send")
    opened = client.get("/view/event/send?name=paid&payload=1&run=r").text
    sent = {one.attrs["name"]: one.attrs["value"] for one in elements(opened, "input")}
    assert (sent["name"], sent["payload"], sent["run"]) == ("", "", "")
    (task,) = [
        one
        for one in elements(client.get("/view/run/cancel?task=not-a-run").text, "input")
        if one.attrs["name"] == "task"
    ]
    assert (task.attrs["type"], task.attrs["value"]) == ("text", "not-a-run")
    assert "readonly" in task.attrs
    (asked,) = [
        one
        for one in elements(client.get("/view/run/cancel").text, "input")
        if one.attrs["name"] == "task"
    ]
    assert "readonly" not in asked.attrs
