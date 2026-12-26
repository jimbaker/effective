"""Who a request to an operating server is: the sign-in a deployment's `operating.signin` chooses.

```yaml
operating:
  signin:
    kind: oidc
    issuer: https://login.example.com/tenant/v2.0
    client_id: 4f1c0d8e-...
    origin: https://firm.example.com      # where browsers reach the server
    scope: operate                        # the scope a program's access token carries
    client_secret: {scope: signin, name: client, purpose: oidc}   # or null: a public client,
                                                                  # or a host's own credential
    session: {scope: signin, name: session, purpose: oidc}        # the key sessions are signed by
    people_by: oid                        # the claim that names a person
    roles_by: people                      # `people`: the roles `operating.people` gives them;
                                          # `claim`: the roles in the token's `roles` claim
    trusted_proxies: [10.0.0.0/8]         # proxies whose X-Forwarded-Host and -Proto count
    app_tokens: false                     # admit application tokens (`idtyp: app`) unscoped
  stores:
    signin: {kind: directory, at: /run/secrets}
```

| kind    | who a person is                                     | where it serves     |
|---------|-----------------------------------------------------|---------------------|
| `local` | anyone who reaches the server, choosing one of the  | this machine only   |
|         | people the deployment names (`serving.LocalSignIn`) |                     |
| `oidc`  | whom an OpenID Connect issuer signs in, by a claim  | any address, at its |
|         | mapped onto the deployment's people or roles        | `origin`            |

**The OIDC sign-in.** The server reads the issuer's discovery document, then its keys, through
one HTTP client. A token is the issuer's for this deployment when a key the issuer publishes for
verifying its algorithm (RS256 or ES256) signed it, its issuer is the configured one, its audience
is `client_id`, it names a subject (`sub`) and when it was issued, and it is in date. The keys are
read again once they are `KEYS_SECONDS` old, so a key the issuer stops publishing stops signing,
and a token naming a key the issuer has not published reads them again at most once every
`REFRESH_SECONDS`.

The claim `people_by` names the person, so it must be one the issuer controls and never gives to
another account: `sub`, or Entra's `oid`. An `email` names a person only when the token says the
issuer verified it (`email_verified: true`), and an issuer that lets an address pass from one
account to another passes the person with it. With `roles_by: people`, the person must be one of
`operating.people`, whose roles they then hold, so the approvers and grants a deployment writes
keep naming people; with `roles_by: claim`, they hold the roles of the token's `roles` claim that
the deployment defines, which the issuer must keep out of what a user can edit. A token that fails
any of these is refused (`NotSignedIn`), which the API answers 401.

A browser logs in through the authorization-code flow with PKCE: `/login` keeps the state and
verifier in a short-lived signed cookie and sends the browser to the issuer; `/signin/callback`
checks the state, redeems the code with the verifier and the client's credential (its secret, a
host's own such as a federated assertion, or none), checks the ID token, which must be issued to
this client, and sets a session cookie for `SESSION_SECONDS`. `/login` also gives the browser a
visit, a random value in a cookie of its own, and the session is signed with the visit its login
began in. A session is valid while its visit matches the one in the browser's visit cookie. Logging
out deletes that cookie, so a callback the logout overtook sets a session no request can use.
`/login` leads a browser that holds such a session to the logout page, where its person chooses
whether to log in: the issuer may still know them, and would log them in again unasked. A program
sends an access token as a bearer: one whose `scp` or `scope` claim carries `scope`, or, where
`app_tokens` admits them, an application token (`idtyp: app`, as Entra marks one).

A request is answered only at `origin`, which is https unless it is this machine: its Host must be
the origin's, and its scheme the origin's, where a proxy whose address or network
`trusted_proxies` names may state both by `X-Forwarded-Host` and `X-Forwarded-Proto`. The sign-in
reads those headers itself, so the server in front of it must pass them through unread: `serve`
runs uvicorn with `proxy_headers=False`, and a host under `uvicorn --factory` passes
`--no-proxy-headers`. A request that acts through a session, sign-out included, must also come
from `origin` (its `Origin` header), so a page on another site cannot act as the person whose
browser it runs in.

The cookies are `HttpOnly` and `SameSite=Lax`, and at an https origin they are `Secure` and named
with the `__Host-` prefix, so no other host, a sibling domain included, can set one in a browser.
Their keys are derived from the key `session` names, for each cookie, the origin, and the client,
so a deployment that shares the key with another refuses its cookies. A session cannot be revoked.
With `roles_by: people`, each request reads the person's roles from the people the sign-in was
built with; with `roles_by: claim`, a session keeps the roles its token claimed, among those the
deployment defines, until it expires. `serve` builds the sign-in, its people and its key, when it
starts, so a change to the deployment or to the stored key takes effect when it starts again.
"""

import base64
import hashlib
import hmac
import math
import posixpath
import re
import secrets
import threading
import time
from collections.abc import Callable, Mapping
from ipaddress import ip_address, ip_network
from typing import Annotated, Any, Literal, assert_never

import httpx2
import jwt
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter

from effective import config as cfg
from effective.config.secrets import Credentials, SecretRef
from effective.display import display_of
from effective.operating_api import NotSignedIn, PageAnswer, SignedIn
from effective.operating_pages import Shell, logout_page, rooted
from effective.theme import EFFECTIVE, Theme

SESSION = "effective-session"
"""The cookie a signed-in browser carries."""

SIGNING_IN = "effective-signin"
"""The cookie that carries a login's state, its verifier, and the page the person asked for, from
`/login` to the callback."""

VISIT = "effective-visit"
"""The cookie that names a browser's visit, from its first `/login` to its logout."""

HOST_COOKIES = {
    SESSION: "__Host-effective-session",
    SIGNING_IN: "__Host-effective-signin",
    VISIT: "__Host-effective-visit",
}
"""Each cookie's name at an https origin: the `__Host-` prefix makes a browser refuse it from
any other host, a sibling domain's included, and keep it to the whole origin."""

SESSION_SECONDS = 8 * 60 * 60
SIGNING_IN_SECONDS = 10 * 60
VISIT_SECONDS = SIGNING_IN_SECONDS + SESSION_SECONDS
"""How long a visit lasts after a `/login`: as long as the latest session that login can start."""
KEYS_SECONDS = 5 * 60
"""How long the issuer's keys are trusted before they are read again."""
REFRESH_SECONDS = 60
"""How often, at most, a token naming a key the issuer has not published reads the keys again."""
ALGORITHMS = ("RS256", "ES256")
"""The signatures an issuer's tokens may carry."""

READS = frozenset({"GET", "HEAD", "OPTIONS"})

SIGNIN = cfg.one_of(
    "kind",
    {
        "local": cfg.record(),
        "oidc": cfg.record(
            issuer=cfg.STR,
            client_id=cfg.STR,
            origin=cfg.STR,
            scope=cfg.STR,
            client_secret=cfg.optional(cfg.SECRET),
            session=cfg.SECRET,
            people_by=cfg.STR,
            roles_by=cfg.STR,
            trusted_proxies=cfg.list_of(cfg.STR),
            app_tokens=cfg.BOOL,
        ),
    },
)
"""A sign-in's config as a deployment declares it, a case for each kind."""


class LocalKind(BaseModel):
    """A person chosen at the server's own page, on this machine only."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    kind: Literal["local"]


class OidcKind(BaseModel):
    """A person an OpenID Connect issuer signs in."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    kind: Literal["oidc"]
    issuer: str
    client_id: str
    origin: str
    scope: str
    client_secret: SecretRef | None
    session: SecretRef
    people_by: str
    roles_by: Literal["people", "claim"]
    trusted_proxies: list[str]
    app_tokens: bool


type SignInKind = Annotated[LocalKind | OidcKind, Field(discriminator="kind")]


type Credential = Callable[[], Mapping[str, str]]
"""The client's credential, as the fields a code redemption sends: a client secret, or a client
assertion such as a federated token."""


class _Held(BaseModel):
    """What a signed cookie holds, and until when, if it expires."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    fields: dict[str, str | list[str]]
    until: int | None


_HELD = TypeAdapter(_Held)
_SIGNED = TypeAdapter(tuple[str, str])
"""A signed cookie as it travels: what it holds, as JSON, and the signature of that JSON."""


_PURPOSE = TypeAdapter(tuple[str, str, str])
"""What a signer's key is derived for: the cookie, the origin, and the client."""


class Signer:
    """The signed-cookie envelope both sign-ins use. It derives its signing key from `key`,
    `purpose` (the cookie), `origin`, and `client`, so two signers whose four differ in any one
    refuse each other's cookies."""

    def __init__(self, key: bytes, purpose: str, origin: str, client: str) -> None:
        derived = _PURPOSE.dump_json((purpose, origin, client))
        self._key = hmac.new(key, derived, hashlib.sha256).digest()

    def signed(self, fields: Mapping[str, str | list[str]], seconds: int | None) -> str:
        """`fields`, signed to expire after `seconds`; `seconds=None` keeps the cookie good until
        the signing key changes."""
        until = None if seconds is None else int(time.time()) + seconds
        held = _HELD.dump_json(_Held(fields=dict(fields), until=until))
        body = held.decode()
        return base64.urlsafe_b64encode(_SIGNED.dump_json((body, self._mac(body)))).decode()

    def read(self, cookie: str) -> Mapping[str, str | list[str]] | None:
        """The fields `cookie` holds, if this signer signed it and it is still in date."""
        try:
            body, mac = _SIGNED.validate_json(base64.urlsafe_b64decode(cookie), strict=True)
            if not hmac.compare_digest(mac.encode(), self._mac(body).encode()):
                return None
            held = _HELD.validate_json(body)
        except ValueError:
            return None
        return held.fields if held.until is None or held.until > time.time() else None

    def _mac(self, body: str) -> str:
        return hmac.new(self._key, body.encode(), hashlib.sha256).hexdigest()


MOST_HELD = 3800
"""The most characters of a login's cookie, which with its name and attributes stays within the
4096 bytes a browser keeps. A login from an address that would pass it lands at home."""


def led_to(request: Request) -> str | None:
    """The page of this server that a login's `to` names, or `None` for any other value. Such a
    path starts with one slash, and is of printable ASCII, with no space and no backslash."""
    to = request.query_params.get("to", "")
    here = to.startswith("/") and not to.startswith("//")
    return to if here and re.fullmatch(r"[!-\[\]-~]+", to) else None


class _Discovered(BaseModel):
    """The parts of an issuer's discovery document a sign-in uses."""

    model_config = ConfigDict(frozen=True, extra="ignore")
    issuer: str
    authorization_endpoint: str
    token_endpoint: str
    jwks_uri: str


class OidcSignIn:
    """The operating API's `authenticate` for a deployment signed in by an OpenID Connect issuer,
    and the routes a browser signs in by. `people` are the deployment's people, each with their
    roles; `roles` every role the deployment defines; and `theme` the look of its page."""

    def __init__(
        self,
        config: OidcKind,
        people: Mapping[str, frozenset[str]],
        roles: frozenset[str],
        credentials: Credentials,
        *,
        credential: Credential | None = None,
        http: httpx2.Client | None = None,
        theme: Theme = EFFECTIVE,
    ) -> None:
        self.config, self.people, self.roles, self.theme = config, people, roles, theme
        self.origin = httpx2.URL(config.origin)
        if self.origin.scheme != "https" and not _loopback(self.origin.host):
            raise InsecureOrigin(config.origin)
        secure = self.origin.scheme == "https"
        self.session_cookie = HOST_COOKIES[SESSION] if secure else SESSION
        self.signing_in_cookie = HOST_COOKIES[SIGNING_IN] if secure else SIGNING_IN
        self.visit_cookie = HOST_COOKIES[VISIT] if secure else VISIT
        self.http = http or httpx2.Client(timeout=10)
        self.credential = credential or self._client_secret(credentials)
        key = credentials(config.session).reveal().encode()
        here = self._origin_text()
        self._sessions = Signer(key, SESSION, here, config.client_id)
        self._signing_in = Signer(key, SIGNING_IN, here, config.client_id)
        self._discovered: _Discovered | None = None
        self._keys: list[dict[str, Any]] = []
        self._keys_read = self._keys_tried = -math.inf
        self._reading = threading.Lock()

    def _client_secret(self, credentials: Credentials) -> Credential:
        ref = self.config.client_secret
        if ref is None:
            return lambda: {}
        return lambda: {"client_secret": credentials(ref).reveal()}

    def __call__(self, request: Any) -> SignedIn:
        """Who a request's bearer token or session names; else `NotSignedIn`."""
        if not self._at_origin(request):
            raise NotSignedIn()
        scheme, _, bearer = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() == "bearer" and bearer:
            return self.from_access_token(bearer)
        if not self._from_origin(request):
            raise NotSignedIn()
        match self._session(request):
            case {"name": str(name), "roles": list(roles), "visit": str(visit)} if (
                visit == self._visit(request)
            ):
                return self._admitted(name, frozenset(roles))
            case _:
                raise NotSignedIn()

    def _session(self, request: Any) -> Mapping[str, str | list[str]] | None:
        """The fields of the session a request carries, if its signature and its age are valid,
        whichever visit it was signed for."""
        return self._sessions.read(request.cookies.get(self.session_cookie, ""))

    def _visit(self, request: Any) -> str | None:
        """The visit a request carries, if it has the form `/login` gives one."""
        visit = request.cookies.get(self.visit_cookie, "")
        return visit if re.fullmatch(r"[\w-]{43}", visit, re.ASCII) else None

    def _overtaken(self, request: Any) -> bool:
        """Whether a request carries a session of a visit its browser has logged out of."""
        held = self._session(request)
        return held is not None and "visit" in held and held["visit"] != self._visit(request)

    def from_id_token(self, token: str) -> SignedIn:
        """The person an ID token from a browser's sign-in names, when it was issued to this
        client (its authorized party, where it names one or has several audiences); else
        `NotSignedIn`."""
        claims = self._claims(token)
        audiences = claims["aud"] if isinstance(claims["aud"], list) else [claims["aud"]]
        party = claims.get("azp")
        if party not in (None, self.config.client_id) or (len(audiences) > 1 and party is None):
            raise NotSignedIn()
        return self._of(claims)

    def from_access_token(self, token: str) -> SignedIn:
        """The person or program an access token names, when it carries the deployment's scope,
        or is an application token (`idtyp: app`) where the deployment admits them; else
        `NotSignedIn`."""
        claims = self._claims(token)
        granted = claims.get("scp", claims.get("scope"))
        delegated = isinstance(granted, str) and self.config.scope in granted.split()
        application = self.config.app_tokens and claims.get("idtyp") == "app"
        if not (delegated or application):
            raise NotSignedIn()
        return self._of(claims)

    def _of(self, claims: Mapping[str, Any]) -> SignedIn:
        named = claims.get(self.config.people_by)
        if not isinstance(named, str) or not named:
            raise NotSignedIn()
        if self.config.people_by == "email" and claims.get("email_verified") is not True:
            raise NotSignedIn()
        held = claims.get("roles")
        listed = (
            frozenset(r for r in held if isinstance(r, str)) if isinstance(held, list) else None
        )
        return self._admitted(named, listed or frozenset())

    def _admitted(self, name: str, claimed: frozenset[str]) -> SignedIn:
        """`name`, with the roles the deployment gives them: their roles among the people, or the
        roles they claim that the deployment defines; refused when they hold none."""
        match self.config.roles_by:
            case "people":
                roles = self.people.get(name)
            case "claim":
                roles = claimed & self.roles
            case unreachable:
                assert_never(unreachable)
        if not roles:
            raise NotSignedIn()
        return SignedIn(name, roles)

    def _claims(self, token: str) -> dict[str, Any]:
        """The claims of a token the issuer signed for this deployment, still in date."""
        try:
            header = jwt.get_unverified_header(token)
        except jwt.InvalidTokenError:
            raise NotSignedIn() from None
        algorithm, kid = header.get("alg"), header.get("kid")
        if algorithm not in ALGORITHMS or not isinstance(kid, str | None):
            raise NotSignedIn()
        key = self._key(kid, algorithm)
        try:
            return jwt.decode(
                token,
                key,
                algorithms=[algorithm],
                audience=self.config.client_id,
                issuer=self.discovered().issuer,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except jwt.InvalidTokenError:
            raise NotSignedIn() from None

    def discovered(self) -> _Discovered:
        """The issuer's discovery document, read once; its `issuer` must be the configured one."""
        if self._discovered is None:
            issuer = httpx2.URL(self.config.issuer)
            where = posixpath.join(issuer.path, ".well-known", "openid-configuration")
            answer = self.http.get(issuer.copy_with(path=where))
            answer.raise_for_status()
            found = _Discovered.model_validate_json(answer.content)
            if found.issuer != self.config.issuer:
                raise IssuerMismatch(self.config.issuer, found.issuer)
            self._discovered = found
        return self._discovered

    def _key(self, kid: str | None, algorithm: str) -> jwt.PyJWK:
        """The issuer's key `kid`, published for verifying `algorithm`. The keys are read again
        once they are `KEYS_SECONDS` old, and a failed read then refuses every token
        (`KeysUnavailable`); a token naming a key they lack reads them again, keeping the ones
        held when that read fails. Either read waits `REFRESH_SECONDS` after the last attempt,
        whether it succeeded or failed. A token naming no key takes the issuer's one eligible
        key, if it has only one."""
        with self._reading:
            stale = time.time() - self._keys_read > KEYS_SECONDS
            if stale and not self._read_keys():
                raise KeysUnavailable(self.config.issuer)
            found = self._eligible(kid, algorithm)
            if not found and self._read_keys():
                found = self._eligible(kid, algorithm)
        match found:
            case [published]:
                try:
                    return jwt.PyJWK(published, algorithm=algorithm)
                except jwt.PyJWKError, jwt.InvalidKeyError:
                    raise NotSignedIn() from None
            case _:
                raise NotSignedIn()

    def _read_keys(self) -> bool:
        """Read the issuer's keys, unless an attempt was made in the last `REFRESH_SECONDS`;
        whether they were read."""
        if time.time() - self._keys_tried <= REFRESH_SECONDS:
            return False
        self._keys_tried = time.time()
        try:
            answer = self.http.get(self.discovered().jwks_uri)
            answer.raise_for_status()
            self._keys = _KEY_SET.validate_json(answer.content).keys
        except httpx2.HTTPError, ValueError:
            return False
        self._keys_read = time.time()
        return True

    def _eligible(self, kid: str | None, algorithm: str) -> list[dict[str, Any]]:
        """The published keys `kid` names, or every key when it names none, that verify
        signatures of `algorithm`: published for signing, or for no use in particular."""
        return [
            key
            for key in self._keys
            if (kid is None or key.get("kid") == kid)
            and key.get("use") in (None, "sig")
            and "verify" in key.get("key_ops", ["verify"])
            and key.get("alg") in (None, algorithm)
        ]

    def _at_origin(self, request: Any) -> bool:
        """Whether a request names the origin's host and scheme, as its own headers say or as a
        trusted proxy states them."""
        host, scheme = request.headers.get("host"), request.url.scheme
        client = request.client.host if request.client is not None else None
        if client is not None and self._trusted(client):
            host = request.headers.get("x-forwarded-host", host)
            scheme = request.headers.get("x-forwarded-proto", scheme)
        return host == self.origin.netloc.decode() and scheme == self.origin.scheme

    def _trusted(self, client: str) -> bool:
        """Whether `client` is a proxy `trusted_proxies` names, by its address or a network."""
        try:
            address = ip_address(client)
        except ValueError:
            return client in self.config.trusted_proxies
        return any(
            address in ip_network(proxy, strict=False)
            for proxy in self.config.trusted_proxies
            if _is_network(proxy)
        )

    def _from_origin(self, request: Any) -> bool:
        """Whether a request may act through a session: it only reads, or it comes from
        `origin`."""
        return request.method in READS or request.headers.get("origin") == self._origin_text()

    def _origin_text(self) -> str:
        return str(self.origin.copy_with(path="")).rstrip("/")

    def _redirect(self, request: Request) -> str:
        return self._origin_text() + rooted(request.scope.get("root_path", ""), "signin/callback")

    def router(self) -> APIRouter:
        """`/login`, which sends a browser to the issuer; `/signin/callback`, where the issuer
        sends it back to start a session; and `/logout`, whose page (`logout_page`) posts to it to
        end one."""
        routes = APIRouter()
        routes.add_api_route("/login", self._sign_in, methods=["GET"])
        routes.add_api_route("/signin/callback", self._called_back, methods=["GET"])
        routes.add_api_route("/logout", self._signed_out, methods=["GET"])
        routes.add_api_route("/logout", self._sign_out, methods=["POST"])
        return routes

    def _sign_in(self, request: Request) -> Response:
        if not self._at_origin(request):
            return Response(status_code=421)
        if self._overtaken(request):
            root = request.scope.get("root_path", "")
            logged_out = RedirectResponse(rooted(root, "logout"), 303)
            self._forget(logged_out, self.session_cookie)
            return logged_out
        visit = self._visit(request) or secrets.token_urlsafe(32)
        state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(48)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
        asked = httpx2.URL(self.discovered().authorization_endpoint).copy_merge_params(
            {
                "client_id": self.config.client_id,
                "response_type": "code",
                "redirect_uri": self._redirect(request),
                "scope": "openid profile email",
                "state": state,
                "code_challenge": challenge.rstrip(b"=").decode(),
                "code_challenge_method": "S256",
            }
        )
        sent = RedirectResponse(str(asked), status_code=307)
        asking = {"state": state, "verifier": verifier, "visit": visit}
        to = led_to(request) or ""
        held = self._signing_in.signed(asking | {"to": to}, SIGNING_IN_SECONDS)
        if len(held) > MOST_HELD:
            held = self._signing_in.signed(asking | {"to": ""}, SIGNING_IN_SECONDS)
        self._cookie(sent, self.signing_in_cookie, held, SIGNING_IN_SECONDS)
        self._cookie(sent, self.visit_cookie, visit, VISIT_SECONDS)
        return sent

    def _called_back(self, request: Request) -> Response:
        root = request.scope.get("root_path", "")
        if not self._at_origin(request):
            return Response(status_code=421)
        match self._signing_in.read(request.cookies.get(self.signing_in_cookie, "")):
            case {
                "state": str(state),
                "verifier": str(verifier),
                "to": str(to),
                "visit": str(visit),
            }:
                pass
            case _:
                return _refused(root)
        returned, code = request.query_params.get("state", ""), request.query_params.get("code")
        if code is None or not secrets.compare_digest(returned.encode(), state.encode()):
            return _refused(root)
        redeemed = self.http.post(
            self.discovered().token_endpoint,
            data={
                "client_id": self.config.client_id,
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": self._redirect(request),
                "code_verifier": verifier,
                **self.credential(),
            },
        )
        if redeemed.status_code == 400 and _error(redeemed) == "invalid_grant":
            return _refused(root)
        redeemed.raise_for_status()
        try:
            person = self.from_id_token(redeemed.json()["id_token"])
        except NotSignedIn:
            refused = _refused(root)
            self._forget(refused, self.session_cookie)
            return refused
        signed_in = RedirectResponse(to or rooted(root), status_code=303)
        session = self._sessions.signed(
            {"name": person.name, "roles": sorted(person.roles), "visit": visit}, SESSION_SECONDS
        )
        self._cookie(signed_in, self.session_cookie, session, SESSION_SECONDS)
        self._forget(signed_in, self.signing_in_cookie)
        return signed_in

    def _signed_out(self, request: Request) -> Response:
        if not self._at_origin(request):
            return Response(status_code=421)
        root = request.scope.get("root_path", "")
        try:
            who = self(request).name
        except NotSignedIn:
            who = None
        logout = None if who is None else "logout"
        display = display_of(request.cookies)
        shell = Shell(root, self.theme, who=who, logout=logout, display=display)
        return PageAnswer(logout_page(shell, rooted(root, "login")))

    def _sign_out(self, request: Request) -> Response:
        if not self._at_origin(request):
            return Response(status_code=421)
        if request.headers.get("origin") != self._origin_text():
            return JSONResponse({"refused": "log out from the server's own pages"}, 403)
        signed_out = RedirectResponse(rooted(request.scope.get("root_path", ""), "logout"), 303)
        self._forget(signed_out, self.session_cookie)
        self._forget(signed_out, self.signing_in_cookie)  # a login not yet called back
        self._forget(signed_out, self.visit_cookie)  # and one whose callback is being answered
        return signed_out

    def _cookie(self, response: Response, name: str, value: str, seconds: int) -> None:
        response.set_cookie(
            name,
            value,
            max_age=seconds,
            path="/",
            secure=self.origin.scheme == "https",
            httponly=True,
            samesite="lax",
        )

    def _forget(self, response: Response, name: str) -> None:
        response.delete_cookie(
            name, path="/", secure=self.origin.scheme == "https", httponly=True, samesite="lax"
        )


def _error(response: httpx2.Response) -> str | None:
    """The OAuth error code a token endpoint's answer names, if it names one."""
    try:
        answer = response.json()
    except ValueError:
        return None
    return answer.get("error") if isinstance(answer, dict) else None


def _refused(root: str) -> Response:
    """The answer to a login that failed, with the address where a browser starts another."""
    return JSONResponse(
        {"refused": str(NotSignedIn()), "start": rooted(root, "login")}, status_code=401
    )


class _KeySet(BaseModel):
    """An issuer's published keys, each a JWK as published."""

    model_config = ConfigDict(frozen=True, extra="ignore")
    keys: list[dict[str, Any]]


_KEY_SET = TypeAdapter(_KeySet)


def _loopback(host: str) -> bool:
    """Whether `host` names this machine."""
    if host == "localhost":
        return True
    try:
        return ip_address(host).is_loopback
    except ValueError:
        return False


def _is_network(proxy: str) -> bool:
    try:
        ip_network(proxy, strict=False)
    except ValueError:
        return False
    return True


class KeysUnavailable(RuntimeError):
    """An issuer whose keys could not be read once those held grew too old to trust: every token
    is refused until they are read."""

    def __init__(self, issuer: str) -> None:
        super().__init__(issuer)
        self.issuer = issuer

    def __str__(self) -> str:
        return f"the keys of the issuer {self.issuer} could not be read, so no token is trusted"


class InsecureOrigin(ValueError):
    """An origin served over plain http that is not this machine: its sessions would travel in
    the clear."""

    def __init__(self, origin: str) -> None:
        super().__init__(origin)
        self.origin = origin

    def __str__(self) -> str:
        return (
            f"the sign-in's origin {self.origin} is served over plain http; serve it over https, "
            "or at localhost to try it on one machine"
        )


class IssuerMismatch(RuntimeError):
    """An issuer whose discovery document names another issuer than the one configured."""

    def __init__(self, configured: str, found: str) -> None:
        super().__init__(configured, found)
        self.configured, self.found = configured, found

    def __str__(self) -> str:
        return (
            f"the issuer {self.configured} publishes a discovery document for {self.found}; "
            "configure the issuer its tokens name"
        )
