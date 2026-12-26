"""`effective.signin`'s OIDC sign-in, against an issuer this module stands in for: a browser signs
in through the code flow, a program by a bearer token, and each is refused when its token, its
session, or its host is not the deployment's."""

import base64
import hashlib
import json
import time
from collections.abc import Callable, Iterator
from typing import Any
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx2
import jwt
import pytest
from _issuer import CLIENT, ISSUER, SIGNING, Issuer
from _office import office_store, register_office
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from fastapi.testclient import TestClient
from jwt.algorithms import ECAlgorithm

from effective.cli import group
from effective.command import run as run_command
from effective.config.secrets import Secret, SecretRef
from effective.config.stores import EnvironStore
from effective.operating_api import NotSignedIn
from effective.serving import Operators, server, serving
from effective.signin import (
    KEYS_SECONDS,
    REFRESH_SECONDS,
    SESSION,
    SESSION_SECONDS,
    SIGNING_IN_SECONDS,
    InsecureOrigin,
    IssuerMismatch,
    KeysUnavailable,
    OidcKind,
    OidcSignIn,
)

ORIGIN = "https://firm.example"
SESSION_KEY = SecretRef(scope="signin", name="session", purpose="oidc")
CLIENT_SECRET = SecretRef(scope="signin", name="client", purpose="oidc")
HELD = {SESSION_KEY: "a session key", CLIENT_SECRET: "the client's secret"}

PEOPLE = [
    {"name": "controller@firm.example", "roles": ["approver"]},
    {"name": "auditor@firm.example", "roles": ["auditor"]},
]


HOST_SESSION = "__Host-effective-session"
"""The session cookie at an https origin, which only that host may set."""


def credentials(ref: SecretRef) -> Secret:
    return Secret(ref, HELD[ref])


@pytest.fixture
def issuer() -> Issuer:
    return Issuer()


def oidc(**over: Any) -> OidcKind:
    return OidcKind.model_validate(
        {
            "kind": "oidc",
            "issuer": ISSUER,
            "client_id": CLIENT,
            "origin": ORIGIN,
            "scope": "operate",
            "client_secret": CLIENT_SECRET,
            "session": SESSION_KEY,
            "people_by": "email",
            "roles_by": "people",
            "trusted_proxies": [],
            "app_tokens": False,
            **over,
        }
    )


def operators(config: OidcKind) -> Operators:
    return Operators.model_validate(
        {
            "people": PEOPLE,
            "roles": {"approver": ["run list", "run start"], "auditor": ["run list", "run show"]},
            "signin": config.model_dump(),
            "stores": {},
            "store": None,
        }
    )


@pytest.fixture
def served(tmp_path, issuer) -> Iterator[Callable[..., TestClient]]:
    """A server signed in by the issuer, at `ORIGIN` unless a test names another base."""
    with office_store("sqlite", tmp_path) as (_, store, _):

        def client(config: OidcKind | None = None, base: str = ORIGIN) -> TestClient:
            config = config or oidc()
            deployed = operators(config)
            people = {p.name: frozenset(p.roles) for p in deployed.people}
            signin = OidcSignIn(
                config,
                people,
                frozenset(deployed.roles),
                credentials,
                http=httpx2.Client(transport=httpx2.MockTransport(issuer)),
            )
            app = server(store, register_office, deployed, origin=ORIGIN, signin=signin)
            return TestClient(app, base_url=base)

        yield client


def signed_in(client: TestClient, issuer: Issuer, **claims: Any) -> int:
    """The callback's status once `client` has signed in as the issuer names `claims`."""
    sent = client.get("/login", follow_redirects=False)
    assert sent.status_code == 307
    asked = parse_qs(urlsplit(sent.headers["location"]).query)
    code = issuer.code_for(**claims)
    return client.get(
        "/signin/callback",
        params={"code": code, "state": asked["state"][0]},
        follow_redirects=False,
    ).status_code


@pytest.mark.spine
def test_a_browser_signs_in_through_the_issuer_as_one_of_the_deployment_s_people(served, issuer):
    client = served()
    assert client.get("/run/list").status_code == 401
    sent = client.get("/login", follow_redirects=False)
    asked = parse_qs(urlsplit(sent.headers["location"]).query)
    assert asked["redirect_uri"] == [ORIGIN + "/signin/callback"]

    called_back = client.get(
        "/signin/callback",
        params={"code": issuer.code_for(email="controller@firm.example"), "state": asked["state"]},
        follow_redirects=False,
    )
    assert called_back.status_code == 303
    assert client.get("/run/list").status_code == 200
    assert "controller@firm.example" in client.get("/view/index").text

    (form,) = issuer.redeemed
    verifier = form["code_verifier"][0]
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
    assert challenge.rstrip(b"=").decode() == asked["code_challenge"][0]
    assert form["client_secret"] == [HELD[CLIENT_SECRET]]


@pytest.mark.parametrize(
    ("roles_by", "claims", "admitted"),
    [
        ("people", {"email": "controller@firm.example"}, True),
        ("people", {"email": "stranger@elsewhere.example"}, False),
        ("people", {"sub": "no email"}, False),
        ("claim", {"email": "anyone@firm.example", "roles": ["auditor", "unknown"]}, True),
        ("claim", {"email": "anyone@firm.example", "roles": ["unknown"]}, False),
        ("claim", {"email": "anyone@firm.example"}, False),
    ],
    ids=["one of the people", "a stranger", "no name", "a role", "no known role", "no roles"],
)
def test_a_signed_in_identity_is_admitted_only_with_a_role_the_deployment_gives(
    served, issuer, roles_by, claims, admitted
):
    client = served(oidc(roles_by=roles_by))
    assert signed_in(client, issuer, **claims) == (303 if admitted else 401)
    assert (client.get("/run/list").status_code == 200) == admitted
    if not admitted:
        assert HOST_SESSION not in client.cookies


def called_back(client: TestClient, issuer: Issuer, asked: str) -> str:
    """Where `client` lands once it has logged in from the page `asked`."""
    led = client.get(asked, follow_redirects=False)
    sent = client.get(led.headers["location"], follow_redirects=False)
    state = parse_qs(urlsplit(sent.headers["location"]).query)["state"][0]
    code = issuer.code_for(email="controller@firm.example")
    landed = client.get(
        "/signin/callback", params={"code": code, "state": state}, follow_redirects=False
    )
    return landed.headers["location"]


def test_a_person_the_issuer_logs_in_is_brought_back_to_the_page_they_asked_for(served, issuer):
    asked = "/view/run/list?state=failed"
    assert called_back(served(), issuer, asked) == asked


@pytest.mark.adversarial
@pytest.mark.parametrize("to", ["//elsewhere.example/", "https://elsewhere.example/", "/\\a"])
def test_a_login_through_the_issuer_leads_only_to_a_page_of_this_server(served, issuer, to):
    led = "/login?" + urlencode({"to": to})
    client = served()
    sent = client.get(led, follow_redirects=False)
    state = parse_qs(urlsplit(sent.headers["location"]).query)["state"][0]
    code = issuer.code_for(email="controller@firm.example")
    landed = client.get(
        "/signin/callback", params={"code": code, "state": state}, follow_redirects=False
    )
    assert landed.headers["location"] == "/"


def test_a_person_who_logs_out_stays_out_until_they_choose_to_log_in(served, issuer):
    """The issuer still knows them, so a page left open in another tab waits for their choice."""
    client = served()
    signed_in(client, issuer, email="controller@firm.example")
    assert "<button>Logout</button>" in client.get("/logout").text
    out = client.post("/logout", headers={"origin": ORIGIN})
    assert (out.status_code, out.url.path) == (200, "/logout")
    assert 'href="/login"' in out.text
    left_open = {"hx-request": "true", "hx-current-url": f"{ORIGIN}/view/run/list?state=waiting"}
    read_again = client.get("/view/run/list", headers=left_open, follow_redirects=False)
    assert read_again.status_code == 401
    assert 'href="/login?to=%2Fview%2Frun%2Flist%3Fstate%3Dwaiting"' in read_again.text


@pytest.mark.adversarial
def test_a_login_under_way_at_a_logout_starts_no_session(served, issuer):
    client = served()
    sent = client.get("/login", follow_redirects=False)
    state = parse_qs(urlsplit(sent.headers["location"]).query)["state"][0]
    client.post("/logout", headers={"origin": ORIGIN})
    code = issuer.code_for(email="controller@firm.example")
    called_back = client.get("/signin/callback", params={"code": code, "state": state})
    assert called_back.status_code == 401
    assert issuer.redeemed == []


@pytest.mark.adversarial
def test_a_callback_that_a_logout_overtakes_leaves_no_one_logged_in(served, issuer, monkeypatch):
    """The browser's next page waits for its person to choose the login: the issuer still knows
    them, and would log them in again unasked."""
    client = served()
    redeem = issuer.token

    def logged_out_meanwhile(*args: Any, **claims: Any) -> str:
        client.post("/logout", headers={"origin": ORIGIN}, follow_redirects=False)
        return redeem(*args, **claims)

    monkeypatch.setattr(issuer, "token", logged_out_meanwhile)
    assert signed_in(client, issuer, email="controller@firm.example") == 303
    assert HOST_SESSION in client.cookies
    assert client.get("/run/list").status_code == 401

    landed = client.get("/view/run/list")
    assert (landed.status_code, landed.url.path) == (200, "/logout")
    assert 'href="/login"' in landed.text

    monkeypatch.setattr(issuer, "token", redeem)
    assert signed_in(client, issuer, email="controller@firm.example") == 303
    assert client.get("/run/list").status_code == 200


def test_a_login_begun_in_one_tab_leaves_the_session_of_another(served, issuer):
    client = served()
    signed_in(client, issuer, email="controller@firm.example")
    client.get("/login", follow_redirects=False)
    assert client.get("/run/list").status_code == 200


@pytest.mark.parametrize("to", ["/view/run/graph?" + "pick=a&" * 1000, "/" + '"' * 900])
def test_a_page_whose_address_a_cookie_cannot_carry_leaves_the_login_to_land_at_home(
    served, issuer, to
):
    client = served()
    sent = client.get("/login", params={"to": to}, follow_redirects=False)
    assert len(sent.headers["set-cookie"]) < 4096
    state = parse_qs(urlsplit(sent.headers["location"]).query)["state"][0]
    code = issuer.code_for(email="controller@firm.example")
    landed = client.get(
        "/signin/callback", params={"code": code, "state": state}, follow_redirects=False
    )
    assert landed.headers["location"] == "/"


@pytest.mark.adversarial
def test_an_open_page_s_unreadable_address_leads_back_to_the_page_it_read(served):
    left_open = {"hx-request": "true", "hx-current-url": "https://["}
    refused = served().get("/view/run/list", headers=left_open, follow_redirects=False)
    assert refused.status_code == 401
    assert 'href="/login?to=%2Fview%2Frun%2Flist"' in refused.text


def test_a_callback_whose_state_is_not_the_one_sent_is_refused(served, issuer):
    client = served()
    client.get("/login", follow_redirects=False)
    code = issuer.code_for(email="controller@firm.example")
    called_back = client.get("/signin/callback", params={"code": code, "state": "another"})
    assert called_back.status_code == 401
    assert issuer.redeemed == []


def test_a_code_the_issuer_no_longer_redeems_is_a_sign_in_to_start_again(served, issuer):
    client = served()
    sent = client.get("/login", follow_redirects=False)
    state = parse_qs(urlsplit(sent.headers["location"]).query)["state"][0]
    called_back = client.get("/signin/callback", params={"code": "spent", "state": state})
    assert called_back.status_code == 401
    assert called_back.json()["start"] == "/login"


@pytest.mark.parametrize(
    ("claims", "admitted"),
    [
        ({"scp": "operate read"}, True),
        ({"scope": "operate"}, True),
        ({"idtyp": "app"}, False),
        ({"scp": "read"}, False),
        ({}, False),
    ],
    ids=["delegated, scp", "delegated, scope", "an application", "another scope", "no scope"],
)
def test_a_program_s_bearer_token_is_admitted_with_the_deployment_s_scope(
    served, issuer, claims, admitted
):
    token = issuer.token(email="auditor@firm.example", **claims)
    answer = served().get("/run/list", headers={"authorization": f"Bearer {token}"})
    assert answer.status_code == (200 if admitted else 401)


@pytest.mark.adversarial
@pytest.mark.parametrize(
    "token",
    [
        lambda issuer: issuer.token(email="auditor@firm.example", scp="operate", aud="other"),
        lambda issuer: issuer.token(email="auditor@firm.example", scp="operate", iss="other"),
        lambda issuer: issuer.token(email="auditor@firm.example", scp="operate", exp=1),
        lambda issuer: issuer.token(
            rsa.generate_private_key(public_exponent=65537, key_size=2048),
            email="auditor@firm.example",
            scp="operate",
        ),
        lambda issuer: issuer.token(kid="k2", email="auditor@firm.example", scp="operate"),
        lambda issuer: jwt.encode(
            {"iss": ISSUER, "aud": CLIENT, "exp": 2**40, "email": "auditor@firm.example"},
            "",
            algorithm="none",
        ),
    ],
    ids=[
        "another audience",
        "another issuer",
        "expired",
        "another key",
        "an unknown key",
        "unsigned",
    ],
)
def test_a_token_the_issuer_did_not_sign_for_this_deployment_is_refused(served, issuer, token):
    answer = served().get("/run/list", headers={"authorization": f"Bearer {token(issuer)}"})
    assert answer.status_code == 401


def _forged(session: str) -> str:
    """`session` with its signature kept and what it holds changed to another person's."""
    held, mac = json.loads(base64.urlsafe_b64decode(session))
    swapped = held.replace("controller@firm.example", "auditor@firm.example")
    assert swapped != held
    return base64.urlsafe_b64encode(json.dumps([swapped, mac]).encode()).decode()


@pytest.mark.adversarial
@pytest.mark.parametrize(
    "tampered",
    [
        _forged,
        lambda session: session[:-8] + "AAAAAAAA",
        lambda session: "garbage",
    ],
    ids=["another person's name", "a broken signature", "no session"],
)
def test_a_session_the_server_did_not_sign_is_refused(served, issuer, tampered):
    client = served()
    signed_in(client, issuer, email="controller@firm.example")
    session = client.cookies[HOST_SESSION]
    client.cookies.set(HOST_SESSION, tampered(session))
    assert client.get("/run/list").status_code == 401


def carried(client: TestClient, to: TestClient) -> TestClient:
    """`to`, holding every cookie `client` holds."""
    for name, value in client.cookies.items():
        to.cookies.set(name, value)
    return to


@pytest.mark.adversarial
def test_a_session_signed_under_another_key_is_refused(served, issuer, monkeypatch):
    client = served()
    signed_in(client, issuer, email="controller@firm.example")
    assert carried(client, served()).get("/run/list").status_code == 200
    monkeypatch.setitem(HELD, SESSION_KEY, "another key")
    fresh = carried(client, served())
    assert fresh.get("/run/list").status_code == 401


@pytest.mark.adversarial
@pytest.mark.parametrize(
    ("base", "headers", "proxies", "admitted"),
    [
        (ORIGIN, {}, [], True),
        ("https://other.example", {}, [], False),
        ("http://firm.example", {}, [], False),
        (
            "http://internal:8080",
            {"x-forwarded-host": "firm.example", "x-forwarded-proto": "https"},
            ["testclient"],
            True,
        ),
        (
            "http://internal:8080",
            {"x-forwarded-host": "firm.example", "x-forwarded-proto": "https"},
            [],
            False,
        ),
    ],
    ids=["the origin", "another host", "plain http", "a trusted proxy", "an untrusted proxy"],
)
def test_a_request_is_answered_only_at_the_deployment_s_origin(
    served, issuer, base, headers, proxies, admitted
):
    token = issuer.token(email="auditor@firm.example", scp="operate")
    client = served(oidc(trusted_proxies=proxies), base=base)
    answer = client.get("/run/list", headers={"authorization": f"Bearer {token}", **headers})
    assert answer.status_code == (200 if admitted else 401)
    assert (client.get("/login", headers=headers, follow_redirects=False).status_code == 307) == (
        admitted
    )


@pytest.mark.adversarial
def test_a_session_acts_and_signs_out_only_from_the_deployment_s_own_pages(served, issuer):
    client = served()
    signed_in(client, issuer, email="controller@firm.example")
    refused = client.post("/logout", headers={"origin": "https://elsewhere.example"})
    assert refused.status_code == 403
    assert client.get("/run/list").status_code == 200
    client.post("/logout", headers={"origin": ORIGIN}, follow_redirects=False)
    assert client.get("/run/list").status_code == 401


class _Later:
    """The clock `effective.signin` reads, `seconds` ahead of the real one; the test client's
    cookie jar keeps the real clock, so it still sends what the server is to refuse."""

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds

    def time(self) -> float:
        return time.time() + self.seconds


@pytest.mark.adversarial
def test_a_sign_in_in_progress_expires(served, issuer, monkeypatch):
    client = served()
    sent = client.get("/login", follow_redirects=False)
    state = parse_qs(urlsplit(sent.headers["location"]).query)["state"][0]
    monkeypatch.setattr("effective.signin.time", _Later(SIGNING_IN_SECONDS + 1))
    code = issuer.code_for(email="controller@firm.example")
    called_back = client.get("/signin/callback", params={"code": code, "state": state})
    assert called_back.status_code == 401


@pytest.mark.adversarial
def test_a_session_expires(served, issuer, monkeypatch):
    client = served()
    signed_in(client, issuer, email="controller@firm.example")
    assert client.get("/run/list").status_code == 200
    monkeypatch.setattr("effective.signin.time", _Later(SESSION_SECONDS + 1))
    assert client.get("/run/list").status_code == 401


@pytest.mark.adversarial
def test_a_session_acts_only_from_the_deployment_s_own_pages(served, issuer):
    client = served()
    signed_in(client, issuer, email="controller@firm.example")
    started = {"workflow": "office", "params": {}}
    elsewhere = client.post(
        "/run/start", json=started, headers={"origin": "https://elsewhere.example"}
    )
    assert elsewhere.status_code == 401
    here = client.post("/run/start", json=started, headers={"origin": ORIGIN})
    assert here.status_code != 401


@pytest.mark.adversarial
def test_a_failed_sign_in_ends_the_session_the_browser_held(served, issuer):
    client = served()
    signed_in(client, issuer, email="controller@firm.example")
    assert signed_in(client, issuer, email="stranger@elsewhere.example") == 401
    assert client.get("/run/list").status_code == 401


def test_an_issuer_whose_discovery_names_another_issuer_is_refused(issuer):
    signin = OidcSignIn(
        oidc(issuer="https://issuer.example/tenant/v2.0/"),
        {},
        frozenset(),
        credentials,
        http=httpx2.Client(transport=httpx2.MockTransport(issuer)),
    )
    with pytest.raises(IssuerMismatch):
        signin.discovered()


def test_serve_signed_in_by_an_issuer_listens_beyond_this_machine(tmp_path, monkeypatch):
    listened: list[tuple[str, dict[str, Any]]] = []
    monkeypatch.setattr(
        "effective.serving.uvicorn.run",
        lambda app, host, port, **settings: listened.append((host, settings)),
    )
    monkeypatch.setenv("FIRM_SESSION_KEY", "a session key")
    monkeypatch.setenv("FIRM_CLIENT_SECRET", "the client's secret")
    deployed = operators(oidc()).model_copy(
        update={
            "stores": {
                "signin": EnvironStore(
                    kind="environ",
                    variables={"session": "FIRM_SESSION_KEY", "client": "FIRM_CLIENT_SECRET"},
                )
            }
        }
    )
    program = group("office", serve=serving(register_office, lambda: deployed))
    store = str(tmp_path / "runs.db")
    code = run_command(program, ["serve", "--store", store, "--host", "0.0.0.0"])
    # The sign-in reads forwarded headers itself, from the proxies it trusts, so uvicorn must
    # leave the peer and the scheme as they arrived.
    assert (code, listened) == (0, [("0.0.0.0", {"proxy_headers": False})])


def test_an_application_token_is_admitted_without_the_scope_only_where_the_deployment_says(
    served, issuer
):
    token = issuer.token(email="auditor@firm.example", idtyp="app")
    headers = {"authorization": f"Bearer {token}"}
    assert served().get("/run/list", headers=headers).status_code == 401
    assert served(oidc(app_tokens=True)).get("/run/list", headers=headers).status_code == 200


@pytest.mark.adversarial
@pytest.mark.parametrize(
    "claims",
    [
        {"email": "controller@firm.example", "email_verified": False},
        {"email": "controller@firm.example", "email_verified": "true"},
        {"email": "controller@firm.example", "email_verified": None},
    ],
    ids=["unverified", "verified as text", "verification absent"],
)
def test_an_email_the_issuer_has_not_verified_names_no_one(served, issuer, claims):
    client = served()
    assert signed_in(client, issuer, **claims) == 401
    assert client.get("/run/list").status_code == 401


@pytest.mark.adversarial
@pytest.mark.parametrize(
    "claims",
    [
        {"sub": None},
        {"iat": None},
        {"aud": [CLIENT, "another-client"]},
        {"aud": [CLIENT, "another-client"], "azp": "another-client"},
        {"azp": "another-client"},
    ],
    ids=[
        "no subject",
        "no issue time",
        "two audiences, no authorized party",
        "two audiences, another party",
        "another party",
    ],
)
def test_an_id_token_must_be_issued_to_this_client_about_a_subject(served, issuer, claims):
    client = served()
    assert signed_in(client, issuer, email="controller@firm.example", **claims) == 401


@pytest.mark.adversarial
def test_the_session_is_a_cookie_only_the_origin_s_host_may_set(served, issuer):
    client = served()
    signed_in(client, issuer, email="controller@firm.example")
    fresh = carried(client, served())
    fresh.cookies.set(SESSION, fresh.cookies.pop(HOST_SESSION))
    assert fresh.get("/run/list").status_code == 401
    (cookie,) = [c for c in client.cookies.jar if c.name == HOST_SESSION]
    assert (cookie.secure, cookie.path, cookie.domain_specified) == (True, "/", False)


@pytest.mark.adversarial
def test_a_session_from_another_deployment_with_the_same_key_is_refused(served, issuer):
    client = served()
    signed_in(client, issuer, email="controller@firm.example")
    other = served(oidc(origin="https://other.example"), base="https://other.example")
    carried(client, other)
    assert other.get("/run/list").status_code == 401


def signin_over(issuer: Issuer, **over: Any) -> OidcSignIn:
    return OidcSignIn(
        oidc(**over),
        {"auditor@firm.example": frozenset({"auditor"})},
        frozenset({"auditor"}),
        credentials,
        http=httpx2.Client(transport=httpx2.MockTransport(issuer)),
    )


@pytest.mark.adversarial
def test_a_key_the_issuer_stops_publishing_stops_signing_once_the_keys_are_read_again(
    issuer, monkeypatch
):
    signin = signin_over(issuer)
    retired = issuer.key
    signin.from_access_token(issuer.token(email="auditor@firm.example", scp="operate"))
    issuer.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    issuer.published = [(issuer.key, SIGNING)]
    monkeypatch.setattr("effective.signin.time", _Later(KEYS_SECONDS + 1))
    forged = issuer.token(retired, email="auditor@firm.example", scp="operate")
    with pytest.raises(NotSignedIn):
        signin.from_access_token(forged)


@pytest.mark.adversarial
def test_tokens_naming_keys_the_issuer_lacks_read_its_keys_at_most_once_a_while(issuer):
    signin = signin_over(issuer)
    signin.from_access_token(issuer.token(email="auditor@firm.example", scp="operate"))
    read = issuer.key_reads
    for kid in ("invented-1", "invented-2", "invented-3"):
        with pytest.raises(NotSignedIn):
            signin.from_access_token(issuer.token(kid=kid, email="auditor@firm.example"))
    unsigned = jwt.encode({"email": "auditor@firm.example"}, "", algorithm="none")
    with pytest.raises(NotSignedIn):
        signin.from_access_token(unsigned)
    assert issuer.key_reads - read <= 1


@pytest.mark.adversarial
@pytest.mark.parametrize(
    ("fields", "kid", "admitted"),
    [
        (SIGNING, "k1", True),
        ({"kid": "k1", "use": "enc"}, "k1", False),
        ({"kid": "k1", "key_ops": ["encrypt"]}, "k1", False),
        ({"kid": "k1", "key_ops": ["verify"]}, "k1", True),
        ({"kid": "k1", "alg": "ES256"}, "k1", False),
        ({"kid": "k1", "alg": "RS256"}, "k1", True),
        ({}, None, True),
    ],
    ids=[
        "a signing key",
        "an encryption key",
        "a key for encrypting",
        "a key for verifying",
        "a key for another algorithm",
        "a key for this algorithm",
        "the one key, unnamed",
    ],
)
def test_only_a_key_published_for_verifying_this_algorithm_checks_a_token(
    issuer, fields, kid, admitted
):
    issuer.published = [(issuer.key, fields)]
    token = issuer.token(kid=kid, email="auditor@firm.example", scp="operate")
    signin = signin_over(issuer)
    if admitted:
        assert signin.from_access_token(token).name == "auditor@firm.example"
    else:
        with pytest.raises(NotSignedIn):
            signin.from_access_token(token)


@pytest.mark.adversarial
def test_a_token_naming_no_key_is_refused_when_the_issuer_publishes_several(issuer):
    other = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    issuer.published = [(issuer.key, {}), (other, {})]
    token = issuer.token(kid=None, email="auditor@firm.example", scp="operate")
    with pytest.raises(NotSignedIn):
        signin_over(issuer).from_access_token(token)


@pytest.mark.parametrize(
    ("origin", "allowed"),
    [
        ("https://firm.example", True),
        ("http://localhost:8000", True),
        ("http://127.0.0.1:8000", True),
        ("http://firm.example", False),
    ],
)
def test_an_origin_served_over_plain_http_is_this_machine_s(issuer, origin, allowed):
    if allowed:
        signin_over(issuer, origin=origin)
    else:
        with pytest.raises(InsecureOrigin):
            signin_over(issuer, origin=origin)


def test_a_token_signed_by_an_elliptic_curve_key_is_checked_by_it(issuer):
    key = ec.generate_private_key(ec.SECP256R1())
    public = ECAlgorithm.to_jwk(key.public_key(), as_dict=True)
    signin = signin_over(issuer)
    issuer.published = [(issuer.key, SIGNING)]
    now = int(time.time())
    claims = {"iss": ISSUER, "aud": CLIENT, "sub": "s", "iat": now, "exp": now + 300}
    token = jwt.encode(
        {**claims, "email": "auditor@firm.example", "email_verified": True, "scp": "operate"},
        key,
        algorithm="ES256",
        headers={"kid": "ec1"},
    )
    issuer.extra_keys = [{**public, "kid": "ec1", "use": "sig"}]
    assert signin.from_access_token(token).name == "auditor@firm.example"


@pytest.mark.adversarial
def test_a_failed_read_of_the_keys_waits_as_a_successful_one_does(issuer, monkeypatch):
    signin = signin_over(issuer)
    signin.from_access_token(issuer.token(email="auditor@firm.example", scp="operate"))
    monkeypatch.setattr("effective.signin.time", _Later(REFRESH_SECONDS + 1))
    published = issuer.published
    issuer.published = None
    read = issuer.key_reads
    for kid in ("invented-1", "invented-2", "invented-3"):
        with pytest.raises((NotSignedIn, httpx2.HTTPError, KeysUnavailable)):
            signin.from_access_token(issuer.token(kid=kid, email="auditor@firm.example"))
    assert issuer.key_reads - read == 1
    issuer.published = published


@pytest.mark.adversarial
def test_a_token_signed_for_another_kind_of_key_than_it_names_is_refused(issuer):
    key = ec.generate_private_key(ec.SECP256R1())
    now = int(time.time())
    token = jwt.encode(
        {
            "iss": ISSUER,
            "aud": CLIENT,
            "sub": "s",
            "iat": now,
            "exp": now + 300,
            "email": "auditor@firm.example",
            "email_verified": True,
            "scp": "operate",
        },
        key,
        algorithm="ES256",
        headers={"kid": "k1"},
    )
    with pytest.raises(NotSignedIn):
        signin_over(issuer).from_access_token(token)


@pytest.mark.adversarial
def test_keys_too_old_to_trust_that_cannot_be_read_again_refuse_every_token(issuer, monkeypatch):
    signin = signin_over(issuer)
    token = issuer.token(email="auditor@firm.example", scp="operate")
    signin.from_access_token(token)
    monkeypatch.setattr("effective.signin.time", _Later(KEYS_SECONDS + 1))
    issuer.published = None
    read = issuer.key_reads
    for _ in range(2):
        with pytest.raises(KeysUnavailable):
            signin.from_access_token(token)
    assert issuer.key_reads - read == 1
