"""`effective.serving`: a system's operating pages on one machine, where a browser signs in as a
person the deployment names, and each person does what their roles grant."""

import json
import time
from base64 import urlsafe_b64decode, urlsafe_b64encode
from typing import Any, Literal

import pytest
from _html import elements
from _office import office_store, register_office, spawn_office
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
from effective.operating_api import System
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
        "/signin",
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
        (header,) = elements(c.get("/signin").text, "header")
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
        assert client.get("/view/index").status_code == 401
        page = signed_in_as(client, "auditor").get("/view/index").text
    assert "Signed in as auditor" in page
    assert "/view/ledger/show" in page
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
                "/signin", data={"name": name}, headers={"origin": origin}, follow_redirects=False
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
        client.post("/signin", data={"name": "ops"}, headers=hostile, follow_redirects=False)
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


def test_pages_link_a_sign_in_only_where_the_host_has_one(tmp_path):
    from effective.operating_api import SignedIn, api

    app = api(
        str(tmp_path / "runs.db"),
        register=register_office,
        authenticate=lambda request: SignedIn("ops", frozenset({"operator"})),
        grants=None,
    )
    with TestClient(app) as client:
        assert "Sign in as someone else" not in client.get("/view/index").text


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
        client.post("/signin", data={"name": "ops"}, headers={"origin": here})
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
