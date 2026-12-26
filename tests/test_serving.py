"""`effective.serving`: a system's operating pages on one machine, where a browser signs in as a
person the deployment names, and each person does what their roles grant."""

import json
import time
from base64 import urlsafe_b64decode, urlsafe_b64encode
from typing import Any, Literal
from urllib.parse import parse_qs, urlsplit

import pytest
from _decide import decide
from _html import elements
from _office import office_store, register_office, spawn_office
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from effective import config as cfg
from effective import nouns, operating
from effective.cli import group
from effective.command import run as run_command
from effective.config.files import layered
from effective.graph.layout import elkjs
from effective.nouns import Noun, verbs
from effective.operating import QueueOptions
from effective.operating_api import Page, System
from effective.serving import (
    OPERATING,
    ROLES,
    SESSION,
    Operators,
    operating_config,
    server,
    serving,
)
from effective.theme import Theme

HERE = "http://testserver"
"""Where a test's server is served: the address `TestClient` sends its requests to."""

PEOPLE = [
    {"name": "controller", "roles": ["approver"]},
    {"name": "ops", "roles": ["operator"]},
    {"name": "auditor", "roles": ["auditor"]},
]


class Deployed(BaseModel):
    operating: Operators


def operators(tree: dict[str, Any]) -> Operators:
    """The `operating` config one YAML file's tree sets over `OPERATING`."""
    return cfg.resolve(layered(OPERATING, {"operating": tree}, layer="deploy"), Deployed).operating


@pytest.fixture(params=["sqlite", "postgres"])
def store(request, tmp_path):
    with office_store(request.param, tmp_path) as opened:
        yield opened


def signed_in_as(client: TestClient, name: str) -> TestClient:
    """`client`, signed in as `name` by choosing them on the sign-in page."""
    chosen = client.post(
        "/login",
        data={"name": name},
        headers={"origin": "http://testserver"},
        follow_redirects=False,
    )
    assert chosen.status_code == 303
    return client


def lines(records: list[dict]) -> str:
    return "".join(json.dumps(record) + "\n" for record in records)


def test_every_verb_a_default_role_grants_is_one_a_system_offers():
    offered = {verb.name for verb in verbs(register_office)}
    assert {verb for granted in ROLES.values() for verb in granted} <= offered


def test_an_auditor_may_use_every_verb_that_changes_nothing():
    """An auditor reads everything, so every verb that leaves the store as it was, a comparison of
    runs as much as a list of them, is one the auditor's role grants."""
    reading = {verb.name for verb in verbs(register_office) if not verb.acts}
    assert reading - set(ROLES["auditor"]) == set()


def test_a_manager_reads_whatever_an_auditor_reads_and_neither_starts_nor_decides():
    assert set(ROLES["auditor"]) <= set(ROLES["manager"])
    acts = {"run start", "worker start", "approval approve", "approval reject"}
    assert acts.isdisjoint(ROLES["manager"])


def test_a_deployment_adds_roles_and_redefines_some_and_keeps_the_rest():
    found = operators(
        {"people": PEOPLE, "roles": {"clerk": ["run list"], "auditor": ["run list"]}}
    )
    assert found.roles["clerk"] == ["run list"]
    assert found.roles["auditor"] == ["run list"]
    assert found.roles["approver"] == list(ROLES["approver"])


def test_the_page_that_chooses_who_to_be_wears_the_system_s_theme(tmp_path):
    store = f"sqlite:///{tmp_path / 'runs.db'}"
    people = operators({"people": PEOPLE})
    with TestClient(
        server(store, register_office, people, origin=HERE, system=System(theme=Theme("Desk")))
    ) as c:
        (header,) = elements(c.get("/login").text, "header")
    assert "Desk" in header.text


@pytest.mark.journey
def test_each_person_signs_in_and_does_what_their_roles_grant(store):
    engine, url, queue = store
    spawn_office(engine)
    app = server(url, register_office, operators({"people": PEOPLE}), origin=HERE, queue=queue)
    with TestClient(app) as auditor, TestClient(app) as ops, TestClient(app) as controller:
        signed_in_as(auditor, "auditor")
        signed_in_as(ops, "ops")
        signed_in_as(controller, "controller")
        (asked,) = auditor.get("/approval/list").json()["records"]
        own = {"origin": "http://testserver"}

        assert (
            auditor.post("/approval/approve", content=lines([asked]), headers=own).status_code
            == 403
        )
        assert (
            ops.post("/approval/approve", content=lines([asked]), headers=own).status_code == 403
        )
        decided = controller.post("/approval/approve", content=lines([asked]), headers=own)
        assert decided.status_code == 200
        app.state.worker.join(10)

    (decision,) = decided.json()["records"]
    assert decision["by"] == "controller"
    states = {run.workflow: run.state for run in operating.runs(url, queue=queue)}
    assert states["write-off"] == "completed"


def test_a_system_with_no_home_lands_a_person_on_the_index(tmp_path):
    with office_store("sqlite", tmp_path) as (_engine, url, queue):
        app = server(url, register_office, operators({"people": PEOPLE}), origin=HERE, queue=queue)
        landed = signed_in_as(TestClient(app), "auditor").get("/")
    assert landed.status_code == 200
    assert landed.url.path == "/view/index"


def test_the_index_names_who_is_signed_in_and_lists_only_what_they_may_do(tmp_path):
    app = server(
        str(tmp_path / "runs.db"), register_office, operators({"people": PEOPLE}), origin=HERE
    )
    with TestClient(app) as client:
        page = signed_in_as(client, "auditor").get("/view/index").text
    (who,) = [found for found in elements(page, "div") if found.attrs.get("class") == "who"]
    assert "auditor" in who.text
    assert "/view/policy/list" in page
    assert "/view/approval/approve" not in page


@pytest.mark.adversarial
@pytest.mark.parametrize(
    ("cookie", "origin", "name"),
    [
        ("forged", None, None),
        (None, "http://elsewhere.example", "controller"),
        (None, "http://testserver", "nobody"),
    ],
    ids=["a forged session", "a sign-in from another site", "a person the deployment lacks"],
)
def test_no_one_is_signed_in_but_by_this_server_s_own_choice(tmp_path, cookie, origin, name):
    app = server(
        str(tmp_path / "runs.db"), register_office, operators({"people": PEOPLE}), origin=HERE
    )
    with TestClient(app) as client:
        if cookie is not None:
            client.cookies.set(SESSION, cookie)
        if name is not None:
            client.post(
                "/login", data={"name": name}, headers={"origin": origin}, follow_redirects=False
            )
        assert client.get("/approval/list").status_code == 401


@pytest.mark.adversarial
def test_a_local_session_lasts_while_its_server_runs_and_ends_with_it(tmp_path, monkeypatch):
    """A local session names its person for as long as the server that signed it runs, a day
    later too, and a server started again, with a key of its own, signs no one in by it."""
    store, people = str(tmp_path / "runs.db"), operators({"people": PEOPLE})
    with TestClient(server(store, register_office, people, origin=HERE)) as client:
        signed_in_as(client, "ops")
        session = client.cookies[SESSION]
        later = time.time() + 86_400
        monkeypatch.setattr(time, "time", lambda: later)
        assert client.get("/run/list").status_code != 401  # signed in: the store answers
    with TestClient(server(store, register_office, people, origin=HERE)) as again:
        again.cookies.set(SESSION, session)
        assert again.get("/run/list").status_code == 401


def test_a_browser_stays_signed_in_to_each_server_it_opens_on_this_machine(tmp_path):
    """A browser keeps one set of cookies for a host, whatever the port."""
    people = operators({"people": PEOPLE})
    first, second = (f"http://127.0.0.1:{port}" for port in (8100, 8101))
    held = {}
    clients = []
    for origin in (first, second):
        store = str(tmp_path / f"{len(clients)}.db")
        client = TestClient(server(store, register_office, people, origin=origin), origin)
        client.post(
            "/login", data={"name": "ops"}, headers={"origin": origin}, follow_redirects=False
        )
        held |= dict(client.cookies)
        clients.append(client)
    for client in clients:
        client.cookies.clear()
        client.cookies.update(held)
        assert client.get("/run/list").status_code != 401  # signed in: the store answers


@pytest.mark.journey
def test_a_person_who_signs_in_from_a_page_is_brought_back_to_it(tmp_path):
    app = server(
        str(tmp_path / "runs.db"), register_office, operators({"people": PEOPLE}), origin=HERE
    )
    asked = "/view/run/list?workflow=note&state=failed"
    with TestClient(app) as client:
        (form, *_others) = elements(client.get(asked).text, "form")
        chosen = client.post(
            form.attrs["action"],
            data={"name": "ops"},
            headers={"origin": HERE},
            follow_redirects=False,
        )
        assert (chosen.status_code, chosen.headers["location"]) == (303, asked)


@pytest.mark.parametrize("mounted", [True, False], ids=["mounted", "behind a proxy"])
@pytest.mark.parametrize(
    "asked", ["/view/run/list?state=failed", "/item/a%20b", "/item/caf%C3%A9", "/item/a%23b%3Fc"]
)
def test_a_sign_in_under_a_path_leads_back_under_it(tmp_path, mounted, asked):
    """A server mounted at a path is sent the whole of it, and one behind a proxy only what
    follows the path the proxy serves it at."""
    item = Page("/item/{name}", "Item", lambda _visit: t"<p>one</p>", ("run list",))
    app = server(
        str(tmp_path / "runs.db"),
        register_office,
        operators({"people": PEOPLE}),
        origin=HERE,
        system=System(pages=(item,)),
    )
    outer = FastAPI()
    outer.mount("/office", app)
    client, sent = (
        (TestClient(outer), "/office" + asked)
        if mounted
        else (TestClient(app, root_path="/office"), asked)
    )
    led = client.get(sent, follow_redirects=False)
    to = parse_qs(urlsplit(led.headers["location"]).query)["to"]
    chosen = client.post(
        "/office/login" if mounted else "/login",
        params={"to": to},
        data={"name": "ops"},
        headers={"origin": HERE},
        follow_redirects=False,
    )
    assert chosen.headers["location"] == "/office" + asked


@pytest.mark.adversarial
@pytest.mark.parametrize(
    "to",
    [
        "http://elsewhere.example/",
        "//elsewhere.example/",
        "/\\elsewhere.example/",
        "/\t/elsewhere.example/",
        "javascript:alert(1)",
        "view/run/list",
        "",
    ],
)
def test_a_sign_in_leads_only_to_a_page_of_this_server(tmp_path, to):
    app = server(
        str(tmp_path / "runs.db"), register_office, operators({"people": PEOPLE}), origin=HERE
    )
    with TestClient(app) as client:
        chosen = client.post(
            "/login",
            params={"to": to},
            data={"name": "ops"},
            headers={"origin": HERE},
            follow_redirects=False,
        )
    assert (chosen.status_code, chosen.headers["location"]) == (303, "/")


def test_a_link_on_another_site_opens_a_page_as_the_person_signed_in(tmp_path):
    """A browser sends a `Lax` cookie with a link it follows from another site, and not with what
    that site's page posts, frames, or fetches."""
    app = server(
        str(tmp_path / "runs.db"), register_office, operators({"people": PEOPLE}), origin=HERE
    )
    with TestClient(app) as client:
        signed_in_as(client, "ops")
        (cookie,) = client.cookies.jar
    assert (cookie.get_nonstandard_attr("SameSite") or "").lower() == "lax"


def test_a_session_acts_only_from_this_server_s_pages(tmp_path):
    app = server(
        str(tmp_path / "runs.db"), register_office, operators({"people": PEOPLE}), origin=HERE
    )
    with TestClient(app) as client:
        signed_in_as(client, "ops")
        request = {
            "kind": "run-request",
            "workflow": "note",
            "params": {"run_id": "r"},
            "key": "k",
        }
        sent = client.post(
            "/run/start", content=lines([request]), headers={"origin": "http://elsewhere.example"}
        )
    assert sent.status_code == 401


@pytest.mark.parametrize(
    ("flags", "named"),
    [
        (["--host", "0.0.0.0"], "0.0.0.0"),
        (["--host", "::ffff:127.0.0.1"], "::ffff:127.0.0.1"),
        (["--host", "example.com"], "example.com"),
        (["--port", "0"], "0"),
    ],
    ids=["every address", "a mapped address", "a name", "any port"],
)
def test_serve_listens_only_on_this_machine_at_a_port_it_names(tmp_path, capsys, flags, named):
    program = group(
        "office", serve=serving(register_office, lambda: operators({"people": PEOPLE}))
    )
    code = run_command(program, ["serve", "--store", str(tmp_path / "runs.db"), *flags])
    assert code == 2
    assert named in capsys.readouterr().err


@pytest.mark.adversarial
def test_a_site_that_names_this_machine_as_itself_neither_signs_in_nor_acts(tmp_path):
    app = server(
        str(tmp_path / "runs.db"), register_office, operators({"people": PEOPLE}), origin=HERE
    )
    hostile = {"host": "hostile.example", "origin": "http://hostile.example"}
    with TestClient(app, base_url="http://hostile.example") as client:
        client.post("/login", data={"name": "ops"}, headers=hostile, follow_redirects=False)
        assert SESSION not in client.cookies
    with TestClient(app) as client:
        signed_in_as(client, "ops")
        session = client.cookies[SESSION]
    with TestClient(app, base_url="http://hostile.example") as client:
        client.cookies.set(SESSION, session)
        request = {
            "kind": "run-request",
            "workflow": "note",
            "params": {"run_id": "r"},
            "key": "k",
        }
        assert (
            client.post("/run/start", content=lines([request]), headers=hostile).status_code == 401
        )
        assert client.get("/run/list").status_code == 401


@pytest.mark.adversarial
@pytest.mark.parametrize(
    "shape",
    [
        lambda name, mac: {name: 1, mac: 2},
        lambda name, mac: [[name], mac],
        lambda name, mac: [name, mac, "more"],
        lambda name, mac: [name, "é"],
    ],
    ids=["an object", "a name that is no text", "a third item", "a signature that is no hex"],
)
def test_a_session_of_another_shape_signs_no_one_in(tmp_path, shape):
    app = server(
        str(tmp_path / "runs.db"), register_office, operators({"people": PEOPLE}), origin=HERE
    )
    with TestClient(app) as client:
        signed_in_as(client, "ops")
        name, mac = json.loads(urlsafe_b64decode(client.cookies[SESSION]))
        reshaped = urlsafe_b64encode(json.dumps(shape(name, mac)).encode()).decode()
        client.cookies.set(SESSION, reshaped)
        assert client.get("/run/list").status_code == 401


def test_a_person_who_logs_out_is_asked_who_to_be_before_they_see_a_page_again(tmp_path):
    app = server(
        str(tmp_path / "runs.db"), register_office, operators({"people": PEOPLE}), origin=HERE
    )
    with TestClient(app) as client:
        page = signed_in_as(client, "auditor").get("/view/index").text
        (out,) = [one for one in elements(page, "form") if one.attrs.get("action") == "/logout"]
        client.post(out.attrs["action"], headers={"origin": HERE})
        assert client.get("/view/index").url.path == "/login"


def test_a_page_that_reads_itself_again_is_told_no_one_is_logged_in(tmp_path):
    app = server(
        str(tmp_path / "runs.db"), register_office, operators({"people": PEOPLE}), origin=HERE
    )
    with TestClient(app) as client:
        again = client.get("/view/index", headers={"hx-request": "true"}, follow_redirects=False)
    assert again.status_code == 401


def test_pages_offer_a_logout_only_where_the_host_has_one(tmp_path):
    from effective.operating_api import SignedIn, api

    app = api(
        str(tmp_path / "runs.db"),
        register=register_office,
        authenticate=lambda request: SignedIn("ops", frozenset({"operator"})),
        grants=None,
    )
    with TestClient(app) as client:
        assert not elements(client.get("/view/index").text, "form")


@pytest.mark.skipif(not elkjs.available(), reason="no pinned elkjs worker (run `just elk-image`)")
def test_serve_draws_a_run_s_graph_for_the_person_who_started_it(tmp_path, monkeypatch):
    """`serve` supplies the pinned layout engine, so a system gets its graphs drawn by naming
    none; the role that starts a run may open its graph."""
    served: list[Any] = []
    monkeypatch.setattr("effective.serving.uvicorn.run", lambda app, **_: served.append(app))
    with office_store("sqlite", tmp_path) as (engine, url, _queue):
        spawn_office(engine)
    program = group(
        "office", serve=serving(register_office, lambda: operators({"people": PEOPLE}))
    )
    assert run_command(program, ["serve", "--store", url]) == 0
    here = "http://127.0.0.1:8000"
    with TestClient(served[0], base_url=here) as client:
        client.post("/login", data={"name": "ops"}, headers={"origin": here})
        (run, *_) = operating.runs(url)
        shown = client.get("/view/run/graph", params={"task": str(run.task_id)})
    assert (shown.status_code, "<svg" in shown.text) == (200, True)


@pytest.mark.parametrize(
    ("host", "served"),
    [("0:0:0:0:0:0:0:1", "::1"), ("127.0.0.1", "127.0.0.1"), ("localhost", "localhost")],
    ids=["an expanded spelling", "an address", "the name"],
)
def test_serve_listens_at_the_address_as_a_browser_names_it(tmp_path, monkeypatch, host, served):
    listened: list[str] = []
    monkeypatch.setattr(
        "effective.serving.uvicorn.run", lambda app, host, port, **_: listened.append(host)
    )
    program = group(
        "office", serve=serving(register_office, lambda: operators({"people": PEOPLE}))
    )
    run_command(program, ["serve", "--store", str(tmp_path / "runs.db"), "--host", host])
    assert listened == [served]


class _Shown(QueueOptions):
    """Options of a system's own verb."""


class _Shelved(BaseModel):
    kind: Literal["shelved"] = "shelved"


def _shelved(chosen: _Shown) -> _Shelved:
    """What the shelf holds."""
    return _Shelved()


def test_a_system_s_verbs_are_granted_as_their_declarations_say_unless_a_layer_redefines():
    shelf = Noun("shelf", "a system's own noun")
    shelf.verb("shelf show", calls=_shelved, acts=False, roles=(nouns.AUDITOR,))(_shelved)
    config = operating_config(System((shelf,)).roles)
    granted = cfg.resolve(config, Deployed).operating.roles
    assert "shelf show" in granted["auditor"]
    assert "shelf show" not in granted["approver"]
    redefined = layered(
        config, {"operating": {"roles": {"auditor": ["run list"]}}}, layer="deploy"
    )
    assert cfg.resolve(redefined, Deployed).operating.roles["auditor"] == ["run list"]


def test_a_deployment_names_an_act_its_pages_ask_about(store):
    engine, url, queue = store
    spawn_office(engine)
    chosen = operators({"people": PEOPLE, "confirm": {"ask": ["run cancel"]}})
    client = TestClient(server(url, register_office, chosen, origin=HERE, queue=queue))
    signed_in_as(client, "ops")
    (run,) = operating.runs(url, queue=queue, workflow="write-off")
    task = {"task": str(run.task_id)}
    asked = client.post("/view/run/cancel", data=task, headers={"origin": HERE})
    assert "Cancel this run?" in asked.text
    assert operating.runs(url, queue=queue, workflow="write-off") == [run]
    decide(client, "/view/run/cancel", task, origin=HERE)
    (after,) = operating.runs(url, queue=queue, workflow="write-off")
    assert after.state == "cancelled"


def test_an_act_is_not_both_asked_about_and_done_at_once():
    with pytest.raises(ValueError, match="name run cancel under ask or under skip"):
        operators({"confirm": {"ask": ["run cancel"], "skip": ["run cancel"]}})


def test_a_person_listed_twice_is_refused_since_one_entry_would_hide_the_other():
    twice = [{"name": "ann", "roles": ["operator"]}, {"name": "ann", "roles": ["auditor"]}]
    with pytest.raises(ValueError, match="list ann once, with every role they have"):
        operators({"people": twice})
