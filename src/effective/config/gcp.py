"""Google Cloud's secret store as a credential store, the `gcp-secret-manager` kind in
`effective.config.stores`; it needs the `gcp` extra. It reads the service's REST API:
Secret Manager (lint: public-prose: the vendor service this store reads).

    credentials = by_scope({
        "graph": secret_manager("example-project", {"cert": "graph-cert-pfx-b64"},
                                token=application_default()),
        "openai": dotenv(".env", {"key": "OPENAI_API_KEY"}),
    })

It holds `SecretRef(scope, name, ...)` as the latest version of the secret it names for `name`,
in its project, as UTF-8 with one trailing newline dropped, as the directory store reads a file.
A binary credential is stored as base64 text, and its caller decodes it.

A secret is read at each call with a token for the host's identity: `application_default` gives
Application Default Credentials, which are the user's locally and the service account on Cloud
Run, found when the first token is asked for. The payload is checked against the CRC32C checksum
the service sends with it; a version stored before the service kept checksums arrives without
one, and is read unchecked. `identity_token` gives the host's identity token for an audience,
which a service outside Google can trust in place of a secret.

A secret the store does not name, one the service does not hold (404), and a payload that is
not base64, fails its checksum, or is not UTF-8 raise `Unresolved`. Another unsuccessful response,
a failure to reach the service, and an answer that cannot be read raise `Unread`, naming the
status or the failure. Neither
carries an exception, a request, or a response from the read, since a request holds the host's
token. A failure to find the host's identity propagates from `google.auth`.
"""

import base64
from collections.abc import Callable, Mapping
from contextlib import suppress
from pathlib import PurePosixPath
from typing import Any

import httpx2

try:
    import google.auth
    import google.auth.exceptions
    import google.auth.transport.requests
    import google.oauth2.id_token
    import google_crc32c
except ImportError as missing:
    raise ImportError("effective.config.gcp needs the gcp extra: effective[gcp]") from missing

from effective.config.secrets import Credentials, Secret, SecretRef
from effective.config.stores import Unread, Unresolved
from effective.interpreters.web import Authorization

SECRET_MANAGER = httpx2.URL("https://secretmanager.googleapis.com")
CLOUD_PLATFORM = "https://www.googleapis.com/auth/cloud-platform"
STORE = "Secret Manager"


def secret_manager(
    project: str,
    secrets: Mapping[str, str],
    *,
    token: Callable[[], str],
    http: httpx2.Client | None = None,
) -> Credentials:
    """The store that reads, at each call, the latest version of the secret `secrets` names for
    a reference's name, in `project`."""
    named, client = dict(secrets), http or httpx2.Client(timeout=30)

    def resolved(ref: SecretRef) -> Secret:
        if (secret := named.get(ref.name)) is None:
            raise Unresolved(ref, STORE)
        path = PurePosixPath(
            "/v1/projects", project, "secrets", secret, "versions", "latest:access"
        )
        status, body = _access(client, SECRET_MANAGER.copy_with(path=str(path)), token())
        if status is None:
            raise Unread(ref, STORE, body)
        if status == httpx2.codes.NOT_FOUND:
            raise Unresolved(ref, STORE)
        if not httpx2.codes.is_success(status):
            raise Unread(ref, STORE, status)
        value = _payload(body.get("payload", {})) if isinstance(body, dict) else None
        if not (held := (value or "").removesuffix("\n")):
            raise Unresolved(ref, STORE)
        return Secret(ref, held)

    return resolved


def _access(client: httpx2.Client, url: httpx2.URL, token: str) -> tuple[int | None, Any]:
    """The status and the JSON body of a read of `url` with `token`, or `None` and the name of
    the failure when the request failed: the service could not be reached, or its answer could
    not be read. Each exception, request, and response of
    the read stays in this frame, since each holds the token, and the caller raises from its own;
    a body that is not JSON reads as `None`."""
    try:
        answered = client.get(
            url, headers={"Authorization": Authorization("Bearer", token).render()}
        )
    except (httpx2.RequestError, UnicodeError) as failed:  # the latter for a redirect's host name
        return None, type(failed).__name__
    body = None
    with suppress(ValueError):
        body = answered.json()
    return answered.status_code, body


def _payload(payload: Mapping[str, Any]) -> str | None:
    """A payload's text, or None when it is not base64, fails its checksum, or is not UTF-8.
    Every failure is caught here and the caller raises outside any handler, so no exception
    holding the payload rides along."""
    try:
        data = base64.b64decode(payload.get("data", ""), validate=True)
        checksum = payload.get("dataCrc32c")
        if checksum is not None and int(checksum) != google_crc32c.value(data):
            return None
        return data.decode()
    except ValueError, TypeError:
        return None


class NoCredentials(OSError):
    """The host's Application Default Credentials, not found or not refreshed: named by the type
    of Google's failure alone, since its message can name a credentials file's path."""

    def __init__(self, failure: str) -> None:
        super().__init__(failure)
        self.failure = failure

    def __str__(self) -> str:
        return f"the host's Application Default Credentials gave no token: {self.failure}"


def application_default() -> Callable[[], str]:
    """A token for the host's Application Default Credentials, found when the first token is
    asked for and refreshed when it lapses; `NoCredentials` when they give none."""
    found: list[Any] = []

    def token() -> str:
        try:
            if not found:
                credentials, _ = google.auth.default(scopes=[CLOUD_PLATFORM])
                found.append(credentials)
            credentials = found[0]
            if not credentials.valid:
                credentials.refresh(google.auth.transport.requests.Request())
        except google.auth.exceptions.GoogleAuthError as failed:
            raise NoCredentials(type(failed).__name__) from failed
        return credentials.token

    return token


def identity_token(audience: str) -> Callable[[], str]:
    """The host's identity token for `audience`, fetched each time it is asked for: on a host in
    Google Cloud, from its metadata server, as the service account the host runs as, so another
    service that trusts Google's tokens for that account admits it in place of a secret. A caller
    keeps what it exchanges the token for."""

    def token() -> str:
        return google.oauth2.id_token.fetch_id_token(
            google.auth.transport.requests.Request(), audience
        )

    return token
