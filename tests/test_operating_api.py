"""The operating verbs over HTTP: a list verb answers GET with records, an acting verb takes
records in a POST and answers with records, the approver is the signed-in identity, and an act that
resumes a run starts a worker; on both engines."""

import asyncio
import json
import sys
import threading
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal

import httpx
import httpx2
import pytest
from _html import elements
from _office import office_store, register_office, spawn_office
from fastapi import FastAPI
from fastapi.routing import APIRoute
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator
from pydantic_core import PydanticCustomError

from effective import config as cfg
from effective import nouns, operating, operating_api
from effective.command import Records, Report
from effective.nouns import Noun
from effective.operating import Options
from effective.operating_api import (
    SET_BY_THE_SERVER,
    GrantUnserved,
    NotConfirmable,
    NotSignedIn,
    SignedIn,
    System,
    Worker,
    api,
)
from effective.operating_pages import CHOOSING
from effective.ops import GOVERNANCE_PARAM
from effective.permission import Governance


@pytest.fixture(params=["sqlite", "postgres"])
def store(request, tmp_path: Path):
    with office_store(request.param, tmp_path) as opened:
        yield opened


def signed_in(request) -> SignedIn:
    """The test's sign-in: the approver a header names, if it names one, holding the roles another
    header lists."""
    if (approver := request.headers.get("x-approver")) is None:
        raise NotSignedIn()
    return SignedIn(approver, frozenset(request.headers.get("x-roles", "").split()))


SIGNED_IN = {"x-approver": "controller"}


def served(
    url: str, queue: str, resumed: list[str] | None = None, *, signed: bool = True
) -> TestClient:
    """The office's verbs over HTTP, as the controller signed in when `signed` is true; each
    resume works the queue and is noted in `resumed`."""

    def resume() -> None:
        operating.work(url, register_office, queue=queue, until_empty=True)
        if resumed is not None:
            resumed.append("worked")

    app = api(
        url,
        queue=queue,
        register=register_office,
        authenticate=signed_in,
        grants=None,
        resume=resume,
        system=System(describe=lambda asked: f"write off for {asked.run_id}"),
    )
    return TestClient(app, headers=SIGNED_IN if signed else None)


def lines(records: list[dict]) -> str:
    return "".join(json.dumps(record) + "\n" for record in records)


def test_each_verb_has_a_route():
    app = api("sqlite:///unused.db", register=register_office, authenticate=signed_in, grants=None)
    routed = {
        (route.name, method)
        for route in app.routes
        if isinstance(route, APIRoute) and route.name.count(" ") == 1
        for method in route.methods or ()
    }
    declared = {
        (verb.name, "POST" if verb.acts else "GET") for verb in nouns.verbs(register_office)
    }
    assert routed == declared


@pytest.mark.parametrize(
    ("route", "method", "named", "shown"),
    [
        ("/run/list", "get", "state", lambda schema: "waiting" in json.dumps(schema)),
        ("/run/compare", "get", "config", lambda schema: schema["type"] == "array"),
        ("/budget/grant", "post", "add_depth", lambda schema: schema["minimum"] == 0),
    ],
    ids=["a choice", "a list", "a bound"],
)
def test_a_route_s_schema_names_the_options_a_request_may_set(route, method, named, shown):
    app = api("sqlite:///unused.db", register=register_office, authenticate=signed_in, grants=None)
    parameters = app.openapi()["paths"][route][method]["parameters"]
    found = {one["name"]: one for one in parameters}
    assert not found.keys() & SET_BY_THE_SERVER
    assert all(one["in"] == "query" and one["description"] for one in parameters)
    assert "$ref" not in json.dumps(parameters)
    assert shown(found[named]["schema"])


def _office_paths() -> dict[str, Any]:
    app = api("sqlite:///unused.db", register=register_office, authenticate=signed_in, grants=None)
    return app.openapi()["paths"]


def test_no_parameter_admits_the_null_a_query_cannot_send():
    paths = _office_paths()
    parameters = [
        one for route in paths.values() for op in route.values() for one in op["parameters"]
    ]
    assert "null" not in json.dumps(parameters)


@pytest.mark.parametrize(
    ("route", "method", "selector"),
    [("/run/graph", "get", "task"), ("/approval/approve", "post", "approvals")],
)
def test_a_verb_that_reads_records_names_them_as_its_body_or_its_selector(route, method, selector):
    op = _office_paths()[route][method]
    found = {one["name"]: one for one in op["parameters"]}
    assert not found[selector]["required"]
    body = op["requestBody"]["content"]["application/x-ndjson"]
    assert "kind" in body["schema"]["properties"]
    assert "$ref" not in json.dumps(op["requestBody"])


def test_a_policy_is_described_as_the_body_and_no_file_as_a_parameter():
    op = _office_paths()["/policy/set"]["post"]
    assert "file" not in {one["name"] for one in op["parameters"]}
    assert op["requestBody"]["required"]
    assert "approvers" in json.dumps(op["requestBody"]["content"]["application/json"]["schema"])
    assert "#/$defs/" not in json.dumps(op)


@pytest.mark.spine
def test_an_approval_listed_and_posted_back_is_decided_by_the_signed_in_approver(store):
    engine, url, queue = store
    run_ids = spawn_office(engine)
    resumed: list[str] = []
    client = served(url, queue, resumed)
    listed = client.get("/approval/list")
    assert listed.status_code == 200
    (asked,) = listed.json()["records"]
    assert asked["summary"] == f"write off for {run_ids['write-off']}"
    decided = client.post(
        "/approval/approve", content=lines([asked]), headers={"x-approver": "controller"}
    )
    assert decided.status_code == 200
    (decision,) = decided.json()["records"]
    assert (decision["by"], decision["took_effect"], resumed) == ("controller", True, ["worked"])
    states = {run.workflow: run.state for run in operating.runs(url, queue=queue)}
    assert states["write-off"] == "completed"


def test_a_run_posted_as_a_request_is_started_and_worked(store):
    _, url, queue = store
    resumed: list[str] = []
    client = served(url, queue, resumed)
    request = {"kind": "run-request", "workflow": "note", "params": {"run_id": "r"}, "key": "k"}
    started = client.post("/run/start", content=lines([request]))
    assert (started.status_code, resumed) == (200, ["worked"])
    (run,) = operating.runs(url, queue=queue)
    assert run.state == "completed"


@pytest.mark.parametrize("named", ["by", "store", "queue", "format"])
def test_a_request_that_names_what_the_server_sets_is_refused_and_nothing_acts(store, named):
    engine, url, queue = store
    spawn_office(engine)
    client = served(url, queue)
    (asked,) = operating.approvals(url, queue=queue)
    refused = client.post(
        "/approval/approve",
        params={named: "auditor"},
        content=lines([asked.model_dump(mode="json")]),
        headers={"x-approver": "controller"},
    )
    assert refused.status_code == 422
    assert operating.approvals(url, queue=queue) == [asked]


def test_a_verb_s_refusal_is_a_conflict_with_its_text(store):
    engine, url, queue = store
    spawn_office(engine)
    client = served(url, queue)
    refused = client.post(
        "/approval/approve", params={"approvals": "r-none"}, headers={"x-approver": "controller"}
    )
    assert refused.status_code == 409
    assert "r-none" in refused.json()["refused"]


@pytest.mark.parametrize(
    "query",
    [{"state": "sleeping-ish"}, {"no-such-option": "1"}, {"state": ""}],
    ids=["mistyped", "undeclared", "empty"],
)
def test_an_option_the_verb_cannot_read_is_unprocessable(store, query):
    _, url, queue = store
    assert served(url, queue).get("/run/list", params=query).status_code == 422


def test_a_list_takes_its_options_from_the_query(store):
    engine, url, queue = store
    spawn_office(engine)
    waiting = served(url, queue).get("/run/list", params={"state": "waiting"}).json()["records"]
    assert [run["workflow"] for run in waiting] == ["write-off"]


def test_a_policy_is_sent_as_the_body_and_no_file_on_the_server_is_read(store, tmp_path):
    _, url, queue = store
    client = served(url, queue)
    secret = tmp_path / "secret.json"
    secret.write_text('{"marker": "not for the page"}')
    headers = {"x-approver": "controller"}
    named = client.post("/policy/set", params={"file": str(secret)}, headers=headers)
    assert (named.status_code, "not for the page" in named.text) == (422, False)
    assert client.post("/policy/set", headers=headers).status_code == 422
    office = Governance.model_validate(
        {
            "gate": "office",
            "policies": [
                {
                    "kind": "approval",
                    "policy": "p",
                    "row": "r",
                    "prompt": "?",
                    "approvers": {"controller": 1},
                    "terms": [],
                }
            ],
        }
    )
    sent = client.post("/policy/set", content=office.model_dump_json(), headers=headers)
    assert sent.status_code == 200
    assert [one.revision for one in operating.policy_history(url, queue=queue)] == [1]


@pytest.mark.parametrize(
    ("method", "route", "query", "body"),
    [
        ("POST", "/approval/approve", {"approvals": "r-1"}, b"{}\n"),
        ("POST", "/approval/approve", {}, b"\xff"),
        ("GET", "/workflow/show", {}, b"note"),
    ],
    ids=[
        "a body beside a named input",
        "a body that is not text",
        "a body to a verb that reads none",
    ],
)
def test_a_body_the_verb_cannot_take_is_unprocessable(store, method, route, query, body):
    _, url, queue = store
    answered = served(url, queue).request(
        method, route, params=query, content=body, headers={"x-approver": "controller"}
    )
    assert answered.status_code == 422


def test_a_worker_that_fails_to_start_leaves_the_act_s_records(store):
    _, url, queue = store

    def down() -> None:
        raise RuntimeError("the drain job did not start")

    client = TestClient(
        api(
            url,
            queue=queue,
            register=register_office,
            authenticate=signed_in,
            grants=None,
            resume=down,
        ),
        headers=SIGNED_IN,
    )
    request = {"kind": "run-request", "workflow": "note", "params": {"run_id": "r"}, "key": "k"}
    started = client.post("/run/start", content=lines([request]))
    answered = started.json()
    assert (started.status_code, answered["resumed"]) == (200, False)
    assert [record["workflow"] for record in answered["records"]] == ["note"]
    assert "did not start" in answered["refused"]


def _hosting(resume) -> TestClient:
    """The office's verbs over HTTP, whose declared worker raises if the API ever runs it, so a
    worker starts only through `resume`."""

    def runs_here(chosen, surface):
        raise AssertionError("the API ran the worker itself")

    worked = [
        replace(verb, does=runs_here) if verb.name == "worker start" else verb
        for verb in nouns.verbs(register_office)
    ]
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(operating_api, "verbs", lambda register, **_: worked)
        app = api(
            "sqlite:///unused.db",
            register=register_office,
            authenticate=signed_in,
            grants=None,
            resume=resume,
        )
    return TestClient(app, headers=SIGNED_IN)


@pytest.mark.parametrize(
    ("resume", "answer"),
    [(lambda: None, (200, True)), (None, (409, False))],
    ids=["a host that starts one", "a host that starts none"],
)
def test_worker_start_is_the_host_s_resume(resume, answer):
    started = _hosting(resume).post("/worker/start")
    assert (started.status_code, started.json()["resumed"]) == answer


@pytest.mark.parametrize(
    ("query", "body"),
    [
        ({"store": "elsewhere"}, b""),
        ({"store": ""}, b""),
        ({"until_empty": "true"}, b""),
        ({"until_empty": ""}, b""),
        ({"no-such-option": "1"}, b""),
        ({"no-such-option": ""}, b""),
        ({}, b"\xff"),
    ],
    ids=[
        "an option the server sets",
        "an option the server sets, empty",
        "an option the host's worker takes",
        "an option the host's worker takes, empty",
        "an undeclared option",
        "an undeclared option, empty",
        "a body",
    ],
)
def test_worker_start_reads_its_request_before_it_starts_one(query, body):
    resumed: list[str] = []
    client = _hosting(lambda: resumed.append("worked"))
    refused = client.post("/worker/start", params=query, content=body)
    assert (refused.status_code, resumed) == (422, [])


START_RUNS = operating.start_runs


def _partly(store, register, wanted, *, queue):
    """`start_runs` failing after it started the first run it was asked for."""
    first = START_RUNS(store, register, wanted[:1], queue=queue)
    raise operating.PartlyStarted([run.task_id for run in first], first, RuntimeError("down"))


@pytest.mark.adversarial
@pytest.mark.parametrize("asked", ["workflow show", "run start"])
@pytest.mark.parametrize("listed", [True, False], ids=["granted the list", "not granted it"])
def test_an_unregistered_name_is_refused_with_the_registered_ones_to_a_person_granted_them(
    store, asked, listed
):
    _, url, queue = store
    grants = {"clerk": [asked, *(["workflow list"] if listed else [])]}
    client = TestClient(
        api(url, queue=queue, register=register_office, authenticate=signed_in, grants=grants),
        headers={**SIGNED_IN, "x-roles": "clerk"},
    )
    (send, named) = (client.get, "name") if asked == "workflow show" else (client.post, "workflow")
    refused = send("/" + asked.replace(" ", "/"), params={named: "audit"})
    assert refused.status_code == 409
    assert "'audit'" in refused.json()["refused"]
    assert ("write-off" in refused.json()["refused"]) == listed


def test_an_act_the_verb_refuses_starts_no_worker(store):
    engine, url, queue = store
    spawn_office(engine)
    resumed: list[str] = []
    refused = served(url, queue, resumed).post(
        "/approval/approve", params={"approvals": "r-none"}, headers={"x-approver": "controller"}
    )
    assert (refused.status_code, refused.json()["resumed"], resumed) == (409, False, [])


def test_a_run_asked_under_a_governance_its_caller_chose_is_refused_and_starts_nothing(store):
    _, url, queue = store
    resumed: list[str] = []
    request = {
        "kind": "run-request",
        "workflow": "write-off",
        "params": {"run_id": "r", GOVERNANCE_PARAM: None},
        "key": "k",
    }
    refused = served(url, queue, resumed).post("/run/start", content=lines([request]))
    assert (refused.status_code, refused.json()["resumed"], resumed) == (409, False, [])
    assert operating.runs(url, queue=queue) == []


def test_an_act_refused_partway_keeps_its_records_and_starts_no_worker(store, monkeypatch):
    _, url, queue = store
    monkeypatch.setattr(operating, "start_runs", _partly)
    resumed: list[str] = []
    requests = [
        {"kind": "run-request", "workflow": "note", "params": {"run_id": run}, "key": run}
        for run in ("r-1", "r-2")
    ]
    refused = served(url, queue, resumed).post("/run/start", content=lines(requests))
    answered = refused.json()
    assert (refused.status_code, answered["resumed"], resumed) == (409, False, [])
    assert [record["run_id"] for record in answered["records"]] == ["r-1"]


def _untouched(authenticate, resumed: list[str], *, grants=None, runs: bool = False) -> FastAPI:
    """Routes for the office's verbs under `grants`, whose verbs raise when called. With
    `runs=True`, they return empty records. `resume` records each call in `resumed`, since the API
    reports a `resume` that raises rather than raising."""

    def ran(*args):
        if runs:
            return Records([])
        raise AssertionError("ran before sign-in")

    untouched = [replace(verb, does=ran) for verb in nouns.verbs(register_office)]
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(operating_api, "verbs", lambda register, **_: untouched)
        return api(
            "sqlite:///unused.db",
            register=register_office,
            authenticate=authenticate,
            resume=lambda: resumed.append("worked"),
            grants=grants,
        )


def _asked(
    app: FastAPI, method: str, path: str, headers: Sequence[tuple[bytes, bytes]] = ()
) -> int:
    """The status `app` answers a request with `headers` whose body raises if it is read."""
    sent: list[dict] = []

    async def receive():
        raise AssertionError("read the body before sign-in")

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "method": method,
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"state=waiting",
        "headers": list(headers),
        "http_version": "1.1",
        "scheme": "http",
        "server": ("test", 80),
        "client": ("test", 1),
        "root_path": "",
    }
    asyncio.run(app(scope, receive, send))
    return sent[0]["status"]


def test_every_verb_refuses_a_request_with_no_identity_before_it_reads_anything():
    resumed: list[str] = []
    app = _untouched(signed_in, resumed)
    answered = {
        _asked(app, "POST" if verb.acts else "GET", f"/{verb.noun}/{verb.verb}")
        for verb in nouns.verbs(register_office)
    }
    assert (answered, resumed) == ({401}, [])


def test_a_host_that_fails_to_authenticate_is_a_server_error():
    def broken(request):
        raise RuntimeError("the key set did not load")

    client = TestClient(_untouched(broken, []), raise_server_exceptions=False)
    assert client.get("/run/list").status_code == 500


GRANTS = {"reader": ["run list", "approval list"], "controller": ["approval approve"]}


@pytest.mark.parametrize(
    ("roles", "method", "route", "status"),
    [
        ("reader", "GET", "/approval/list", 200),
        ("reader", "POST", "/policy/set", 403),
        ("reader", "POST", "/approval/approve", 403),
        ("reader controller", "POST", "/approval/approve", 200),
        ("", "GET", "/run/list", 403),
    ],
    ids=[
        "a reader lists",
        "a reader sets no policy",
        "a reader decides nothing",
        "a controller's role grants the decision",
        "no role grants nothing",
    ],
)
def test_a_verb_answers_only_a_person_whose_role_grants_it(roles, method, route, status):
    app = _untouched(signed_in, [], grants=GRANTS, runs=status == 200)
    client = TestClient(app, headers=SIGNED_IN | {"x-roles": roles})
    assert client.request(method, route).status_code == status


@pytest.mark.parametrize("named", ["payroll run", "run list"], ids=["not offered", "it reads"])
def test_a_page_is_not_told_to_confirm_what_is_no_act_of_the_api(named):
    with pytest.raises(NotConfirmable, match=named):
        api("sqlite:///unused.db", authenticate=signed_in, grants=None, confirm={named: False})


def test_a_grant_of_a_verb_the_api_does_not_offer_is_refused_at_mount():
    with pytest.raises(GrantUnserved, match="payroll run"):
        api(
            "sqlite:///unused.db",
            authenticate=signed_in,
            grants={"reader": ["payroll run"]},
        )


def test_a_slow_sign_in_does_not_hold_up_other_requests():
    other_signed_in = threading.Event()
    waited: list[bool] = []

    def slow(request):
        if request.headers.get("x-slow"):
            waited.append(other_signed_in.wait(5))
        else:
            other_signed_in.set()
        return signed_in(request)

    app = api("sqlite:///unused.db", register=register_office, authenticate=slow, grants=None)

    async def both():
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            await asyncio.gather(
                client.get("/run/list", headers=SIGNED_IN | {"x-slow": "1"}),
                client.get("/run/list", headers=SIGNED_IN),
            )

    asyncio.run(both())
    assert waited == [True]


def test_every_verb_refuses_a_person_no_role_grants_before_it_reads_anything():
    resumed: list[str] = []
    app = _untouched(signed_in, resumed, grants={"reader": []})
    reader = [(b"x-approver", b"r"), (b"x-roles", b"reader")]
    answered = {
        _asked(app, "POST" if verb.acts else "GET", f"/{verb.noun}/{verb.verb}", reader)
        for verb in nouns.verbs(register_office)
    }
    assert (answered, resumed) == ({403}, [])


class _Limits(BaseModel):
    limits: dict[str, Any]


@pytest.mark.parametrize(
    ("member", "raw", "value"),
    [
        (cfg.INT, "2", 2),
        (cfg.record(cap=cfg.INT), '{"cap": 3}', {"cap": 3}),
    ],
)
@pytest.mark.parametrize("bound_before", [False, True])
def test_a_query_reads_a_family_member_at_the_family_s_schema(member, raw, value, bound_before):
    base = cfg.declare("limits", cfg.map_of(member))
    if bound_before:
        base = cfg.over(base, cfg.given("limits.a", value, member), layer="base")
    verb = replace(nouns.verbs(register_office)[0], config=base, model=_Limits)
    chosen = operating_api._chosen(verb, {"limits.a": [raw]}, {}, None)
    assert chosen == _Limits(limits={"a": value})


def test_the_worker_drains_once_at_a_time_and_again_for_an_act_made_while_it_drained():
    started, release, runs = threading.Event(), threading.Event(), []

    def drain() -> None:
        runs.append(len(runs))
        if len(runs) == 1:
            started.set()
            release.wait(5)

    worker = Worker(drain)
    worker()
    started.wait(5)
    worker(), worker()
    release.set()
    worker.join(5)
    assert runs == [0, 1]


def test_a_worker_whose_drain_fails_drains_again_on_the_next_act():
    runs: list[int] = []

    def drain() -> None:
        runs.append(len(runs))
        if len(runs) == 1:
            raise RuntimeError("the store went away")

    worker = Worker(drain)
    worker()
    worker.join(5)
    worker()
    worker.join(5)
    assert runs == [0, 1]


def test_a_worker_whose_thread_does_not_start_starts_on_the_next_act(monkeypatch):
    runs: list[int] = []
    worker = Worker(lambda: runs.append(len(runs)))

    class Unstarted(threading.Thread):
        def start(self) -> None:
            raise RuntimeError("no thread")

    monkeypatch.setattr(operating_api, "Thread", Unstarted)
    with pytest.raises(RuntimeError):
        worker()
    monkeypatch.undo()
    worker()
    worker.join(5)
    assert runs == [0]


@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_worker_whose_drain_exits_drains_again_on_the_next_act():
    runs: list[int] = []

    def drain() -> None:
        runs.append(len(runs))
        if len(runs) == 1:
            raise SystemExit(1)

    worker = Worker(drain)
    worker()
    worker.join(5)
    worker()
    worker.join(5)
    assert runs == [0, 1]


def test_a_worker_whose_thread_did_not_start_has_none_to_wait_for(monkeypatch):
    worker = Worker(lambda: None)

    class Unstarted(threading.Thread):
        def start(self) -> None:
            raise RuntimeError("no thread")

    monkeypatch.setattr(operating_api, "Thread", Unstarted)
    with pytest.raises(RuntimeError):
        worker()
    worker.join(5)


def test_a_worker_whose_thread_cannot_be_made_starts_on_the_next_act(monkeypatch):
    runs: list[int] = []
    worker = Worker(lambda: runs.append(len(runs)))

    def unmade(*args, **kwargs):
        raise MemoryError("no thread")

    monkeypatch.setattr(operating_api, "Thread", unmade)
    with pytest.raises(MemoryError):
        worker()
    monkeypatch.undo()
    worker()
    worker.join(5)
    assert runs == [0]


class _Listing(Options):
    numbers: list[int] = Field(default=[])
    """Numbers, a value each time the name is given."""
    flags: list[bool] = Field(default=[])
    """Flags, a value each time the name is given."""
    labels: list[str] | None = None
    """Labels, a value each time the name is given, or none."""
    word: str = ""
    """One word."""


class _Listed(BaseModel):
    kind: Literal["listed"] = "listed"
    numbers: list[int]
    flags: list[bool]
    labels: list[str] | None
    word: str


def _as_given(chosen: _Listing) -> _Listed:
    return _Listed(**chosen.model_dump(exclude={"format"}))


listing = Noun("listing", "the options a request gives")


@listing.verb("listing show", calls=_as_given, acts=False)
def listing_shown(chosen: _Listing) -> _Listed:
    """Show the options a request gives."""
    return _as_given(chosen)


def _listing() -> TestClient:
    """`listing show` over HTTP."""
    return TestClient(_mounted(listing), headers=SIGNED_IN)


def _mounted(noun: Noun) -> FastAPI:
    """`noun`'s verbs over HTTP."""
    return api("sqlite:///unused.db", authenticate=signed_in, grants=None, system=System((noun,)))


@pytest.mark.parametrize(
    ("query", "given"),
    [
        ("numbers=1&numbers=2", {"numbers": [1, 2]}),
        ("flags=true&flags=false", {"flags": [True, False]}),
        ("labels=a&labels=b", {"labels": ["a", "b"]}),
        ("labels=a", {"labels": ["a"]}),
        ("word=", {"word": ""}),
    ],
    ids=["numbers", "flags", "an optional list", "one value", "an empty value"],
)
def test_a_list_option_takes_a_value_each_time_its_name_is_given(query, given):
    answer = _listing().get(f"/listing/show?{query}")
    (record,) = answer.json()["records"]
    assert {name: record[name] for name in given} == given


def test_an_option_that_holds_one_value_given_twice_is_unprocessable():
    assert _listing().get("/listing/show?word=a&word=b").status_code == 422


type _Count = int


class _Counted(Options):
    count: _Count = Field(3, ge=1)
    """How many."""
    limit: int | None = None
    """At most how many, or no limit."""


class _CountRecord(BaseModel):
    kind: Literal["counted"] = "counted"
    count: int


def _counted(chosen: _Counted) -> _CountRecord:
    return _CountRecord(count=chosen.count)


counting = Noun("counting", "a count a request gives")


@counting.verb("counting show", calls=_counted, acts=False)
def counting_shown(chosen: _Counted) -> _CountRecord:
    """Show the count a request gives."""
    return _counted(chosen)


def test_a_parameter_of_a_named_type_keeps_its_default_and_its_bound():
    parameters = _mounted(counting).openapi()["paths"]["/counting/show"]["get"]["parameters"]
    (count,) = [one for one in parameters if one["name"] == "count"]
    assert (count["schema"]["default"], count["schema"]["minimum"]) == (3, 1)


def test_an_option_a_query_leaves_out_is_its_only_null():
    client = TestClient(_mounted(counting), headers=SIGNED_IN)
    assert client.get("/counting/show?limit=null").status_code == 422


@pytest.fixture
def few_digits():
    """An interpreter that converts no integer longer than the fewest digits it allows."""
    before = sys.get_int_max_str_digits()
    sys.set_int_max_str_digits(640)
    yield 640
    sys.set_int_max_str_digits(before)


@pytest.mark.parametrize(("noun", "name"), [(counting, "count"), (listing, "numbers")])
def test_a_number_too_long_to_read_is_unprocessable(few_digits, noun, name):
    client = TestClient(_mounted(noun), headers=SIGNED_IN)
    assert (
        client.get(f"/{noun.name}/show", params={name: "9" * (few_digits + 1)}).status_code == 422
    )


def _discriminated(schema: Any) -> list[dict[str, Any]]:
    """Each union in `schema` that a discriminator selects among."""
    match schema:
        case {"discriminator": dict()}:
            return [
                schema,
                *_discriminated({k: v for k, v in schema.items() if k != "discriminator"}),
            ]
        case dict():
            return [found for value in schema.values() for found in _discriminated(value)]
        case list():
            return [found for value in schema for found in _discriminated(value)]
        case _:
            return []


def test_each_policy_the_schema_admits_names_its_kind():
    body = _office_paths()["/policy/set"]["post"]["requestBody"]["content"]["application/json"]
    (union,) = _discriminated(body["schema"])
    tag = union["discriminator"]["propertyName"]
    assert all(tag in one["required"] for one in union["oneOf"])


@pytest.mark.parametrize(
    ("path", "reason"),
    [
        ("/run/show?task=abc", "UUID"),
        ("/run/graph?task=abc", "UUID"),
        ("/run/compare?runs=abc", "- for a stream"),
    ],
)
def test_an_option_refused_over_http_says_what_it_takes(tmp_path, path, reason):
    """A served refusal keeps a reason written for the reader."""
    store = str(tmp_path / "runs.db")
    operating.store_init(store)
    refused = served(store, "default").get(path)
    assert refused.status_code == 422
    assert reason in refused.json()["refused"]


filed = Noun("filed", "a note filed outside the runs")


class Filing(operating.QueueOptions):
    """The note filed."""

    note: str = "kept"
    """What the note says."""


@filed.verb("filed write", acts=True, resumes=False, writes=())
def _filed(chosen: Filing) -> Report:
    """File a note, which starts no run."""
    return Report(t"filed {chosen.note}")


def test_an_act_that_starts_no_run_resumes_no_worker(tmp_path):
    """An act declared `resumes=False` answers without the host's worker, which it would start
    for nothing."""
    store = str(tmp_path / "runs.db")
    operating.store_init(store)
    started: list[str] = []
    app = api(
        store,
        authenticate=signed_in,
        grants=None,
        resume=lambda: started.append("worker"),
        system=System(nouns=(filed,)),
    )
    answered = TestClient(app, headers=SIGNED_IN).post("/filed/write", content="")
    assert (answered.status_code, answered.json()["resumed"], started) == (200, None, [])


moved = Noun("moved", "notes moved from a place kept here, or from records")


class Moving(operating.QueueOptions):
    """The notes moved."""

    source: str = "local"
    """Where the notes are, or `-` for records."""
    choosing: str = "all"
    """Which of them to move."""


@moved.verb("moved write", acts=True, writes=(), accepts=Governance, positional=("source",))
def _moved(chosen: Moving) -> Report:
    """Move notes."""
    return Report(t"moved {chosen.choosing} from {chosen.source}")


@pytest.mark.parametrize(
    ("sent", "status", "said"),
    [
        ({"choosing": "last"}, 200, "moved last from local"),
        ({CHOOSING: "1"}, 200, "moved all from local"),
        ({"source": "-"}, 422, "The form was empty."),
    ],
    ids=["an option alone", "a table's form", "an empty stream"],
)
def test_a_form_with_no_records_acts_when_its_verb_has_another_source(
    tmp_path, sent, status, said
):
    """A verb that reads records only as an alternative acts on its own default, and its options
    are never taken from what the form says of itself."""
    store = str(tmp_path / "runs.db")
    operating.store_init(store)
    app = api(store, authenticate=signed_in, grants=None, system=System(nouns=(moved,)))
    answered = TestClient(app, headers=SIGNED_IN | {"sec-fetch-site": "same-origin"}).post(
        "/view/moved/write", data=sent
    )
    assert answered.status_code == status
    assert said in answered.text


sealed = Noun("sealed", "letters nobody here can read")


class Letter(BaseModel):
    """A letter whose text has no spelling in JSON, and whose `asks` is no words."""

    model_config = ConfigDict(val_json_bytes="base64")
    text: bytes
    asks: list[int]


class Mailing(operating.QueueOptions):
    """The letters mailed."""

    letters: str = "-"
    """`-` for records."""


@sealed.verb(
    "sealed mail", acts=True, confirms=True, writes=(), accepts=Letter, positional=("letters",)
)
def _mailed(chosen: Mailing, surface: operating.Surface) -> Report:
    """Mail letters."""
    match surface.records(Letter):
        case list() as letters:
            return Report(t"mailed {len(letters)}")
        case refused:
            return Report(t"{refused}")


def test_an_act_on_a_record_with_no_words_shows_the_line_sent_and_acts(tmp_path):
    store = str(tmp_path / "runs.db")
    operating.store_init(store)
    line = '{"text": "__79", "asks": [1, 23]}'
    system = System(nouns=(sealed,))

    def mailed(confirm: dict[str, bool]) -> httpx2.Response:
        app = api(store, authenticate=signed_in, grants=None, system=system, confirm=confirm)
        client = TestClient(app, headers=SIGNED_IN | {"sec-fetch-site": "same-origin"})
        return client.post("/view/sealed/mail", data={"record": line})

    assert line in elements(mailed({}).text, "ul")[0].text
    at_once = mailed({"sealed mail": False})
    assert (at_once.status_code, "mailed 1" in at_once.text) == (200, True)


@pytest.mark.parametrize("asks_first", [True, False], ids=["asked first", "at once"])
def test_a_page_refuses_records_when_one_of_them_cannot_be_read(tmp_path, asks_first):
    store = str(tmp_path / "runs.db")
    operating.store_init(store)
    app = api(
        store,
        authenticate=signed_in,
        grants=None,
        system=System(nouns=(sealed,)),
        confirm={"sealed mail": asks_first},
    )
    client = TestClient(app, headers=SIGNED_IN | {"sec-fetch-site": "same-origin"})
    refused = client.post(
        "/view/sealed/mail", data={"records": '{"text": "__79", "asks": []}\nno record'}
    )
    assert (refused.status_code, "mailed" in refused.text) == (422, False)


def test_a_page_act_that_reads_no_records_ignores_one_it_is_sent(tmp_path):
    store = str(tmp_path / "runs.db")
    operating.store_init(store)
    app = api(store, authenticate=signed_in, grants=None, system=System(nouns=(filed,)))
    client = TestClient(app, headers=SIGNED_IN | {"sec-fetch-site": "same-origin"})
    answered = client.post("/view/filed/write", data={"record": "{}"})
    assert (answered.status_code, "filed kept" in answered.text) == (200, True)


paired = Noun("pair", "two options, each required")


class Pair(operating.QueueOptions):
    """The pair shown."""

    left: str
    """The left one."""
    right: int = Field(ge=1)
    """The right one, at least one."""


@paired.verb("pair show", acts=False, positional=("left", "right"), writes=())
def _paired(chosen: Pair) -> Report:
    """Show the pair."""
    return Report(t"{chosen.left} {chosen.right}")


@pytest.mark.parametrize(
    ("query", "status"),
    [("", 200), ("?right=oops", 422), ("?right=-1", 422), ("?right=1", 200)],
    ids=["neither", "a word", "below its bound", "one of two"],
)
def test_a_page_waiting_for_an_option_checks_those_named_against_the_model(
    tmp_path, query, status
):
    """A page that waits for a required option still refuses one named that the model refuses,
    its bounds included."""
    store = str(tmp_path / "runs.db")
    operating.store_init(store)
    app = api(store, authenticate=signed_in, grants=None, system=System(nouns=(paired,)))
    answered = TestClient(app, headers=SIGNED_IN).get(f"/view/pair/show{query}")
    assert answered.status_code == status
    assert "Field required" not in answered.text


least = {"right": 1}
"""Where `Bounded`'s least right one is read from: its default, read once, at declaration."""


class Bounded(operating.QueueOptions):
    """The pair shown, with a least right one."""

    left: str
    """The left one."""
    least: int = Field(default_factory=lambda: least["right"])
    """The least the right one may be."""
    right: int
    """The right one."""

    @field_validator("right")
    @classmethod
    def _at_least(cls, right: int, info: ValidationInfo) -> int:
        if right < info.data["least"]:
            raise PydanticCustomError("below", "right is below its least")
        return right


bounded = Noun("bounded", "two options, the right one bounded by a default")


@bounded.verb("bounded show", acts=False, positional=("left", "right"), writes=())
def _bounded(chosen: Bounded) -> Report:
    """Show the pair."""
    return Report(t"{chosen.left} {chosen.right}")


def test_a_waiting_page_refuses_what_the_named_request_would_refuse(tmp_path, monkeypatch):
    """A waiting page checks its options over the verb's config, defaults included, so it refuses
    what the request with every option named would refuse, and no more."""
    store = str(tmp_path / "runs.db")
    operating.store_init(store)
    monkeypatch.setitem(least, "right", 5)
    app = api(store, authenticate=signed_in, grants=None, system=System(nouns=(bounded,)))
    client = TestClient(app, headers=SIGNED_IN)
    waiting = client.get("/view/bounded/show", params={"right": 2})
    named = client.get("/view/bounded/show", params={"right": 2, "left": "A"})
    assert waiting.status_code == named.status_code == 200
