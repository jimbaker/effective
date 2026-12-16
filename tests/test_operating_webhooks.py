"""An outside service's request at a webhook, read as the records the operating verbs act on: a
run request starts its run once, an event is delivered, a request the hook cannot verify acts on
nothing, and a handshake is answered before anything is read; on both engines."""

import asyncio
import json
import secrets
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from _office import office_store, register_office
from fastapi import Request
from fastapi.responses import PlainTextResponse
from fastapi.testclient import TestClient

from effective import nouns, operating, operating_api, runread
from effective.operating_api import HookUnserved, NotVerified, RouteTaken, SignedIn, Webhook, api

TOKEN = "s3cret"


def anyone(request) -> SignedIn:
    """A sign-in no webhook consults."""
    return SignedIn("")


@pytest.fixture(params=["sqlite", "postgres"])
def store(request, tmp_path: Path):
    with office_store(request.param, tmp_path) as opened:
        yield opened


def _mail(request: Request, body: bytes) -> list[operating.RunRequestRecord]:
    """A note started for each message a verified notification names, keyed by its id."""
    if not secrets.compare_digest(request.headers.get("x-token", ""), TOKEN):
        raise NotVerified("mail")
    return [
        operating.RunRequestRecord(
            workflow="note", params={"run_id": value["id"]}, key=value["id"]
        )
        for value in json.loads(body)["value"]
    ]


def _echoed(request: Request) -> PlainTextResponse | None:
    """A subscription's validation: its token echoed as text."""
    token = request.query_params.get("validationToken")
    return None if token is None else PlainTextResponse(token)


def _reviewed(request: Request, body: bytes) -> list[operating.EventRecord]:
    return [operating.EventRecord(name="review:r-1", payload=json.loads(body))]


def served(url: str, queue: str, resumed: list[str]) -> TestClient:
    def resume() -> None:
        operating.work(url, register_office, queue=queue, until_empty=True)
        resumed.append("worked")

    hooks = (
        Webhook("mail", "mail notifications", _mail, handshake=_echoed),
        Webhook("review", "review answers", _reviewed, acts=("event send",)),
    )
    return TestClient(
        api(
            url,
            queue=queue,
            register=register_office,
            authenticate=anyone,
            grants=None,
            resume=resume,
            webhooks=hooks,
        )
    )


def notified(*ids: str) -> bytes:
    return json.dumps({"value": [{"id": one} for one in ids]}).encode()


@pytest.mark.spine
def test_a_notification_starts_each_run_it_names_once(store):
    _, url, queue = store
    resumed: list[str] = []
    client = served(url, queue, resumed)
    for _ in range(2):
        heard = client.post("/hooks/mail", content=notified("m-1"), headers={"x-token": TOKEN})
        assert heard.status_code == 202
    (run,) = operating.runs(url, queue=queue)
    assert (run.run_id, run.state, resumed) == ("m-1", "completed", ["worked", "worked"])


def test_a_handshake_is_answered_before_anything_is_read(store):
    _, url, queue = store
    resumed: list[str] = []
    shaken = served(url, queue, resumed).post("/hooks/mail", params={"validationToken": "v-1"})
    assert (shaken.status_code, shaken.text, resumed) == (200, "v-1", [])


def test_a_request_the_hook_cannot_verify_acts_on_nothing(store):
    _, url, queue = store
    resumed: list[str] = []
    client = served(url, queue, resumed)
    refused = client.post("/hooks/mail", content=notified("m-1"), headers={"x-token": "guess"})
    assert (refused.status_code, resumed, operating.runs(url, queue=queue)) == (401, [], [])


def test_an_event_a_hook_hears_is_delivered(store):
    _, url, queue = store
    resumed: list[str] = []
    heard = served(url, queue, resumed).post("/hooks/review", content=b'{"decision": "ok"}')
    assert (heard.status_code, resumed) == (202, ["worked"])
    with runread.opened(url, queue=queue) as reads:
        assert reads.delivered("review:r-1") == {"decision": "ok"}


START_RUNS = operating.start_runs


def _partly(store, register, wanted, *, queue):
    first = START_RUNS(store, register, wanted[:1], queue=queue)
    raise operating.PartlyStarted([run.task_id for run in first], first, RuntimeError("down"))


def test_a_store_that_fails_partway_asks_the_service_to_send_again(store, monkeypatch):
    _, url, queue = store
    monkeypatch.setattr(operating, "start_runs", _partly)
    resumed: list[str] = []
    heard = served(url, queue, resumed).post(
        "/hooks/mail", content=notified("m-1", "m-2"), headers={"x-token": TOKEN}
    )
    assert (heard.status_code, resumed) == (503, [])
    assert [record["run_id"] for record in heard.json()["records"]] == ["m-1"]


def test_two_routes_on_one_path_are_refused(monkeypatch):
    mail = Webhook("mail", "mail notifications", _mail)
    with pytest.raises(RouteTaken):
        api(
            "sqlite:///unused.db",
            authenticate=anyone,
            grants=None,
            register=register_office,
            webhooks=(mail, mail),
        )
    declared = {verb.name: verb for verb in nouns.verbs(register_office)}
    hooked = replace(declared["run list"], name="hooks mail")
    offered = (hooked, declared["run start"])
    monkeypatch.setattr(operating_api, "verbs", lambda register, **_: offered)
    with pytest.raises(RouteTaken):
        api("sqlite:///unused.db", authenticate=anyone, grants=None, webhooks=(mail,))


def test_a_hook_that_starts_runs_needs_the_system_s_registration():
    mail = Webhook("mail", "mail notifications", _mail)
    review = Webhook("review", "review answers", _reviewed, acts=("event send",))
    with pytest.raises(HookUnserved):
        api("sqlite:///unused.db", authenticate=anyone, grants=None, webhooks=(mail,))
    assert api("sqlite:///unused.db", authenticate=anyone, grants=None, webhooks=(review,))


def test_a_run_request_without_its_key_is_refused_and_starts_nothing(store, monkeypatch):
    _, url, queue = store
    resumed: list[str] = []

    def unkeyed(request, body):
        return [operating.RunRequestRecord(workflow="note", params={"run_id": "m-1"})]

    monkeypatch.setattr(sys.modules[__name__], "_mail", unkeyed)
    refused = served(url, queue, resumed).post("/hooks/mail", content=notified("m-1"))
    assert (refused.status_code, resumed, operating.runs(url, queue=queue)) == (422, [], [])


def test_a_notification_nothing_in_which_is_accepted_starts_no_worker(store):
    _, url, queue = store
    resumed: list[str] = []
    heard = served(url, queue, resumed).post(
        "/hooks/mail", content=notified(), headers={"x-token": TOKEN}
    )
    assert (heard.status_code, resumed) == (202, [])


def test_a_worker_that_does_not_start_asks_the_service_to_send_again(store):
    _, url, queue = store

    def down() -> None:
        raise RuntimeError("the drain job did not start")

    hooks = (Webhook("mail", "mail notifications", _mail),)
    client = TestClient(
        api(
            url,
            queue=queue,
            register=register_office,
            authenticate=anyone,
            grants=None,
            resume=down,
            webhooks=hooks,
        )
    )
    heard = client.post("/hooks/mail", content=notified("m-1"), headers={"x-token": TOKEN})
    assert (heard.status_code, heard.json()["resumed"]) == (503, False)
    assert [record["run_id"] for record in heard.json()["records"]] == ["m-1"]


def test_a_handshake_never_reads_the_body(store):
    _, url, queue = store
    resumed: list[str] = []
    app = served(url, queue, resumed).app
    sent: list[dict] = []

    async def receive():
        raise AssertionError("the handshake read the body")

    async def send(message):
        sent.append(message)

    scope = {
        "type": "http",
        "method": "POST",
        "path": "/hooks/mail",
        "raw_path": b"/hooks/mail",
        "query_string": b"validationToken=v-1",
        "headers": [],
        "http_version": "1.1",
        "scheme": "http",
        "server": ("test", 80),
        "client": ("test", 1),
        "root_path": "",
    }
    asyncio.run(app(scope, receive, send))
    (start, body) = sent
    assert (start["status"], body["body"], resumed) == (200, b"v-1", [])


@pytest.mark.parametrize(
    ("names", "status", "delivered"),
    [(["bad name"], 422, []), (["review:r-1", "bad name"], 503, ["review:r-1"])],
    ids=["refused first", "refused after one was delivered"],
)
def test_an_event_the_verb_refuses_is_partial_only_after_one_was_delivered(
    store, names, status, delivered
):
    _, url, queue = store

    def events(request, body):
        return [operating.EventRecord(name=name, payload={}) for name in names]

    hooks = (Webhook("review", "review answers", events, acts=("event send",)),)
    client = TestClient(
        api(
            url,
            queue=queue,
            authenticate=anyone,
            grants=None,
            resume=lambda: None,
            webhooks=hooks,
        )
    )
    heard = client.post("/hooks/review", content=b"{}")
    assert heard.status_code == status
    assert [record["name"] for record in heard.json()["records"]] == delivered
