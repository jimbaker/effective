"""Google Secret Manager as a credential store: a secret read at its latest version, checked
against its checksum, and composed with effective's stores by scope."""

import base64
import traceback
from types import SimpleNamespace

import httpx2
import pytest

google_auth = pytest.importorskip("google.auth", reason="the gcp extra has no free-threaded wheel")
google_crc32c = pytest.importorskip("google_crc32c")

from effective.config import gcp  # noqa: E402 (after the extra's check)
from effective.config.gcp import application_default, identity_token, secret_manager  # noqa: E402
from effective.config.secrets import SecretRef  # noqa: E402
from effective.config.stores import Unread, Unresolved, by_scope, directory, environ  # noqa: E402

PROJECT = "example-project"


def payload(data: bytes, *, checksum: int | None = None) -> dict:
    """Secret Manager's payload for `data`, with its checksum unless another is given."""
    given = google_crc32c.value(data) if checksum is None else checksum
    return {"data": base64.b64encode(data).decode(), "dataCrc32c": str(given)}


def served(payloads: dict[str, dict]) -> tuple[httpx2.Client, list[httpx2.Request]]:
    """A Secret Manager that holds `payloads` by secret id, each at its latest version."""
    sent: list[httpx2.Request] = []

    def handle(request: httpx2.Request) -> httpx2.Response:
        sent.append(request)
        secret = request.url.path.split("/")[-3]
        if secret not in payloads:
            return httpx2.Response(404, json={"error": {"status": "NOT_FOUND"}})
        return httpx2.Response(200, json={"payload": payloads[secret]})

    return httpx2.Client(transport=httpx2.MockTransport(handle)), sent


def ref(name: str, scope: str = "orders") -> SecretRef:
    return SecretRef(scope=scope, name=name, purpose="a test")


def test_a_secret_is_read_at_its_latest_version_with_the_host_s_token():
    http, sent = served({"graph-cert": payload(b"MIIK...\n")})
    store = secret_manager(PROJECT, {"cert": "graph-cert"}, token=lambda: "t", http=http)
    assert store(ref("cert")).reveal() == "MIIK..."
    (request,) = sent
    assert (
        request.url.path
        == "/v1/projects/example-project/secrets/graph-cert/versions/latest:access"
    )
    assert request.headers["authorization"] == "Bearer t"


def test_a_version_stored_without_a_checksum_is_read_unchecked():
    unchecked = {"data": base64.b64encode(b"old").decode()}
    http, _ = served({"graph-cert": unchecked})
    store = secret_manager(PROJECT, {"cert": "graph-cert"}, token=lambda: "t", http=http)
    assert store(ref("cert")).reveal() == "old"


@pytest.mark.adversarial
@pytest.mark.parametrize(
    ("names", "payloads"),
    [
        ({}, {"graph-cert": payload(b"x")}),
        ({"cert": "graph-cert"}, {}),
        ({"cert": "graph-cert"}, {"graph-cert": payload(b"\xff\xfe")}),
        ({"cert": "graph-cert"}, {"graph-cert": {"data": "SYNTHETIC-é-SENSITIVE"}}),
        ({"cert": "graph-cert"}, {"graph-cert": payload(b"123456789", checksum=0)}),
        ({"cert": "graph-cert"}, {"graph-cert": payload(b"\n")}),
    ],
    ids=[
        "unnamed",
        "absent",
        "not UTF-8",
        "not base64",
        "a checksum that fails",
        "nothing but a newline",
    ],
)
def test_a_secret_the_store_cannot_give_is_unresolved_and_carries_no_cause(names, payloads):
    http, _ = served(payloads)
    store = secret_manager(PROJECT, names, token=lambda: "t", http=http)
    with pytest.raises(Unresolved) as raised:
        store(ref("cert"))
    assert (raised.value.__context__, raised.value.__cause__) == (None, None)


TOKEN = "ya29.SYNTHETIC-TOKEN-CANARY"


def _failing(answer) -> httpx2.Client:
    return httpx2.Client(transport=httpx2.MockTransport(answer))


def _refused(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(403, json={"error": {"status": "PERMISSION_DENIED"}})


def _unreachable(request: httpx2.Request) -> httpx2.Response:
    raise httpx2.ConnectError("no route", request=request)


def _corrupt(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(200, headers={"Content-Encoding": "gzip"}, content=b"not gzip")


def _astray(request: httpx2.Request) -> httpx2.Response:
    return httpx2.Response(302, headers={"location": "https://a_b.xn--bcher-kva.example/"})


@pytest.mark.adversarial
@pytest.mark.parametrize(
    ("answer", "reason"),
    [
        (_refused, 403),
        (_unreachable, "ConnectError"),
        (_corrupt, "DecodingError"),
        (_astray, "InvalidCodepoint"),
    ],
    ids=["refused", "unreachable", "unreadable", "redirected to no address"],
)
def test_a_read_that_fails_is_unread_and_holds_no_token(answer, reason):
    store = secret_manager(PROJECT, {"cert": "c"}, token=lambda: TOKEN, http=_failing(answer))
    with pytest.raises(Unread) as raised:
        store(ref("cert"))
    failure = raised.value
    assert (failure.reason, failure.__context__, failure.__cause__) == (reason, None, None)
    held = "".join(traceback.format_exception(failure)) + repr(failure.args)
    frames = traceback.walk_tb(failure.__traceback__)
    held += "".join(repr(frame.f_locals) for frame, _line in frames)
    assert TOKEN not in held


def test_a_host_composes_secret_manager_with_the_other_stores_by_scope(tmp_path, monkeypatch):
    (tmp_path / "firm").mkdir()
    (tmp_path / "firm" / "odoo").write_text("from a file\n")
    monkeypatch.setenv("ORDERS_OPENAI", "from the environment")
    http, _ = served({"graph-cert": payload(b"from Secret Manager")})
    credentials = by_scope(
        {
            "orders": secret_manager(
                PROJECT, {"cert": "graph-cert"}, token=lambda: "t", http=http
            ),
            "openai": environ({"key": "ORDERS_OPENAI"}),
            "firm": directory(tmp_path),
        }
    )
    assert credentials(ref("cert")).reveal() == "from Secret Manager"
    assert credentials(ref("key", "openai")).reveal() == "from the environment"
    assert credentials(ref("odoo", "firm")).reveal() == "from a file"


def test_the_application_default_token_is_found_at_the_first_and_refreshed_when_it_lapses(
    monkeypatch,
):
    refreshed: list[object] = []

    class Credentials(SimpleNamespace):
        def refresh(self, request: object) -> None:
            refreshed.append(request)
            self.valid, self.token = True, "fresh"

    held = Credentials(valid=False, token=None)
    asked: list[object] = []

    def default(*, scopes: list[str]) -> tuple[Credentials, str]:
        asked.append(scopes)
        return held, PROJECT

    monkeypatch.setattr(google_auth, "default", default)
    token = application_default()
    assert asked == []
    assert (token(), token()) == ("fresh", "fresh")
    assert len(refreshed) == 1
    assert asked == [[gcp.CLOUD_PLATFORM]]


def test_an_identity_token_is_fetched_for_its_audience_each_time_it_is_asked_for(monkeypatch):
    import google.oauth2.id_token

    fetched: list[str] = []

    def fetch_id_token(request: object, audience: str) -> str:
        fetched.append(audience)
        return f"id-{len(fetched)}"

    monkeypatch.setattr(google.oauth2.id_token, "fetch_id_token", fetch_id_token)
    token = identity_token("api://AzureADTokenExchange")
    assert fetched == []
    assert (token(), token()) == ("id-1", "id-2")
    assert fetched == ["api://AzureADTokenExchange"] * 2
