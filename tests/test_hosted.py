"""`effective.serving.hosted`: the operating server a host runs for others, over the store its
deployment names, signed in through its identity provider; and the firm's factory for it."""

import io
import json
import traceback
from collections.abc import Callable
from typing import Any

import httpx2
import pytest
from _databases import empty_database
from _issuer import CLIENT, ISSUER, Issuer
from fastapi.testclient import TestClient

from effective.serving import NotHostable, Operators
from effective.serving import hosted as hosting
from examples.agentfirm.deployment import CONFIG
from examples.agentfirm.deployment import LOCAL as FIRM_LOCAL
from examples.agentfirm.operate import hosted, main

ORIGIN = "https://firm.example"

DEPLOYED = """\
books: {{kind: scripted, at: {books}}}
telemetry:
  sink: {{kind: otlp-jsonl, at: {spans}, content: false}}
operating:
  people:
    - {{name: controller@firm.example, roles: [approver]}}
  signin:
    kind: oidc
    issuer: {issuer}
    client_id: {client}
    origin: {origin}
    scope: operate
    client_secret: null
    session: {{scope: hosted, name: session, purpose: signin}}
    people_by: email
    roles_by: people
    trusted_proxies: []
    app_tokens: false
  stores:
    hosted: {{kind: environ, variables: {{session: FIRM_SESSION_KEY, store: FIRM_STORE}}}}
  store: {{scope: hosted, name: store, purpose: store}}
"""


def firm(capsys, *argv: str, given: str = "") -> list[dict]:
    """The records `firm ARGV` writes, as JSON lines, reading `given` as its standard input."""
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("sys.stdin", io.StringIO(given))
        code = main([*argv, "--format", "jsonl"])
    out = capsys.readouterr().out
    assert code == 0, out
    return [json.loads(line) for line in out.splitlines() if line]


@pytest.fixture
def issuer(monkeypatch) -> Issuer:
    """The issuer every sign-in this test builds reaches, in place of the network."""
    standing = Issuer()
    transport, client = httpx2.MockTransport(standing), httpx2.Client
    monkeypatch.setattr(httpx2, "Client", lambda **settings: client(transport=transport))
    return standing


@pytest.fixture
def deployed(tmp_path, monkeypatch) -> Callable[[str], None]:
    """The firm deployed for others, its store at the URL it is given."""

    def at(store: str) -> None:
        written = tmp_path / "hosted.yaml"
        written.write_text(
            DEPLOYED.format(
                books=tmp_path / "books.json",
                spans=tmp_path / "spans.jsonl",
                issuer=ISSUER,
                client=CLIENT,
                origin=ORIGIN,
            )
        )
        monkeypatch.setenv(CONFIG, f"{FIRM_LOCAL}:{written}")
        monkeypatch.setenv("FIRM_SESSION_KEY", "a session key")
        monkeypatch.setenv("FIRM_STORE", store)

    return at


@pytest.mark.journey
def test_the_firm_hosted_from_an_empty_database_serves_its_requests_to_a_signed_in_person(
    capsys, issuer, deployed
):
    with empty_database("hosted") as store:
        deployed(store)
        firm(capsys, "store", "init", "--store", store)
        (request,) = firm(capsys, "case", "request", "sla-cap", "--store", store)
        firm(capsys, "run", "start", "-", "--store", store, given=json.dumps(request))
        firm(capsys, "worker", "start", "--store", store, "--until-empty")

        client = TestClient(hosted(), base_url=ORIGIN)
        assert client.get("/approval/list").status_code == 401
        token = issuer.token(email="controller@firm.example", scp="operate")
        bearer = {"authorization": f"Bearer {token}"}
        assert "<h2>Open invoices</h2>" in client.get("/", headers=bearer).text
        listed = client.get("/approval/list", headers=bearer)
        assert listed.status_code == 200
        (asked,) = listed.json()["records"]
        assert (
            asked["summary"] == "a credit of $12,000.00 on INV-BOB-2026-09 to acct:bob-operating"
        )


def _operators(**over: Any) -> Operators:
    return Operators.model_validate(
        {
            "people": [],
            "roles": {},
            "signin": {"kind": "local"},
            "stores": {},
            "store": None,
            **over,
        }
    )


@pytest.mark.parametrize(
    ("operators", "lacking"),
    [
        (_operators(store={"scope": "hosted", "name": "store", "purpose": "store"}), "signin"),
        (
            _operators(
                signin={
                    "kind": "oidc",
                    "issuer": ISSUER,
                    "client_id": CLIENT,
                    "origin": ORIGIN,
                    "scope": "operate",
                    "client_secret": None,
                    "session": {"scope": "hosted", "name": "session", "purpose": "signin"},
                    "people_by": "sub",
                    "roles_by": "people",
                    "trusted_proxies": [],
                    "app_tokens": False,
                }
            ),
            "store",
        ),
    ],
    ids=["a local sign-in", "no store"],
)
def test_a_deployment_without_an_identity_provider_or_a_store_is_not_hosted(operators, lacking):
    with pytest.raises(NotHostable) as refused:
        hosting(lambda engine: None, operators)
    assert refused.value.lacking == lacking
    assert f"operating.{lacking}" in str(refused.value)  # the setting to change


@pytest.mark.adversarial
@pytest.mark.parametrize(
    "store",
    [
        "host=localhost password=CANARY-PASSWORD dbname=db",
        "postgresql://u:CANARY-PASSWORD?x%XX@localhost:1/db",
        "/var/lib/firm/runs.db",
        "sqlite:///runs.db?password=front@CANARY-PASSWORD",
        "sqlite://",
        "postgresql://[::1/db",
    ],
    ids=[
        "a connection string",
        "an unreadable URL",
        "a bare path",
        "a SQLite URL with a query",
        "a SQLite URL with no path",
        "a malformed authority",
    ],
)
def test_a_store_named_by_no_url_a_host_opens_is_refused_without_its_text(deployed, issuer, store):
    deployed(store)
    with pytest.raises(NotHostable) as refused:
        hosted()
    assert refused.value.lacking == "store"
    assert "CANARY" not in "".join(traceback.format_exception(refused.value))


def test_a_sqlite_store_is_hosted(tmp_path, deployed, issuer):
    deployed(f"sqlite:///{tmp_path / 'runs.db'}")
    assert TestClient(hosted(), base_url=ORIGIN).get("/run/list").status_code == 401
