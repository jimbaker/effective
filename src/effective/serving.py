"""A system's operating pages served on this host, signed in as one of the people its
deployment names, for running and trying a system on one machine.

    firm serve --store firm.db
    # open http://127.0.0.1:8000, and choose who to be

`serving(register, operators)` is the `serve` command a system mounts beside its operating
commands. It serves the operating API and its pages (`effective.operating_api.api`) over the
store, works each run an act makes ready in a `Worker` in the same process, and signs a browser in
as the deployment's `operating.signin` chooses: `LocalSignIn` unless it names another kind.

Who may do what is the deployment's `operating` config (`OPERATING`):

```yaml
operating:
  people:
    - {name: controller, roles: [approver]}
    - {name: ops, roles: [operator]}
  roles:                  # optional: adds roles, or redefines ones `ROLES` names
    clerk: [run list, run show, run start]
```

A person's name is the identity they act as, the `--by` of the command line, so an approval rule's
approvers name the same people. `ROLES` gives the roles every deployment starts with:

| role       | may                                                                  |
|------------|----------------------------------------------------------------------|
| `operator` | start, cancel, and work runs, send their events, and read the queue  |
| `approver` | decide approvals, and read the runs they ask about                   |
| `auditor`  | read everything: runs, their graphs and history, approvals, ledgers, |
|            | policies, budgets, and workflows                                     |
| `manager`  | set policies, grant budgets, and revoke approvals, besides what an   |
|            | auditor reads; starting a run and deciding an approval are the       |
|            | operator's and the approver's                                        |

`LocalSignIn` asks no password: anyone who can reach the server may be any person the deployment
names. So `serve` listens only on a loopback address, and refuses any other; a request reaches a
session only when it names the address `serve` listens on as its host, and a request that changes
something must also come from that address as its origin, so a page another site serves cannot
log in or act, even through a name that resolves to this machine. A link on another site opens a
page here as the person logged in, which that site cannot read. Sessions are signed with a key
made when the server starts, so restarting it logs everyone out; logging out clears the browser's
cookie, and a copy of the cookie stays good until the server stops.

A deployment that others reach logs people in through an identity provider instead:
`operating.signin` with the kind `oidc` (`effective.signin`) maps a person the provider logs in
onto the same `operating` config's people and roles, and `serve` then listens on any address the
deployment names.
"""

from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from ipaddress import ip_address
from secrets import token_bytes
from typing import Any, Literal, Self, assert_never
from urllib.parse import parse_qs, urlencode, urlunsplit

import httpx2
import uvicorn
from fastapi import APIRouter, FastAPI, Request
from fastapi.responses import RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, field_validator, model_validator

from effective import config as cfg
from effective import nouns
from effective.cli import Entry, command
from effective.command import Refusal, Said
from effective.config.secrets import SecretRef
from effective.config.stores import STORES, SecretStores, Store, provider
from effective.display import display_of
from effective.graph.layout import elkjs
from effective.markdown import plain
from effective.operating import QueueOptions, Registration, work
from effective.operating_api import (
    EFFECTIVE_ONLY,
    Authenticate,
    Grants,
    NotSignedIn,
    PageAnswer,
    Sharing,
    SignedIn,
    System,
    Worker,
    api,
)
from effective.operating_pages import Layout, Shell, at, login_page, rooted
from effective.postgres import UnreadableDsn, checked
from effective.runread import UnreadableLocation, located
from effective.signin import (
    SESSION,
    SIGNIN,
    LocalKind,
    OidcKind,
    OidcSignIn,
    Signer,
    SignInKind,
    led_to,
)
from effective.telemetry import SpanSource
from effective.theme import EFFECTIVE, Theme

ROLES: Mapping[str, tuple[str, ...]] = nouns.default_roles()
"""The roles a deployment starts with, each the verbs it grants: those whose declarations in
`effective.nouns` name the role (`roles=`)."""


def operating_config(roles: Mapping[str, Sequence[str]] = ROLES) -> cfg.Config:
    """Who operates a deployment, what each role may do, `roles` unless a layer says otherwise,
    which acts a page asks a person to confirm, where that differs from what the verbs declare,
    how a person signs in (`effective.signin`), the stores the sign-in's secrets are read from,
    and the store a hosted server serves, as a secret since a Postgres URL carries its password;
    a layer adds roles and redefines the ones it names, and keeps the rest. A system passes its
    own roles (`System.roles`), so its verbs are granted as their declarations say."""
    return cfg.union(
        cfg.given(
            "operating.people",
            [],
            cfg.list_of(cfg.record(name=cfg.STR, roles=cfg.list_of(cfg.STR))),
        ),
        cfg.given(
            "operating.roles",
            {role: list(verbs) for role, verbs in roles.items()},
            cfg.map_of(cfg.list_of(cfg.STR)),
        ),
        cfg.given("operating.confirm.ask", [], cfg.list_of(cfg.STR)),
        cfg.given("operating.confirm.skip", [], cfg.list_of(cfg.STR)),
        cfg.given("operating.signin", {"kind": "local"}, SIGNIN),
        cfg.given("operating.stores", {}, STORES),
        cfg.given("operating.store", None, cfg.optional(cfg.SECRET)),
    )


OPERATING = operating_config()
"""`operating_config`, for a system with no verbs of its own."""


class Person(BaseModel):
    """Someone who operates a deployment: the name they act as, and the roles they hold."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    name: str
    roles: list[str]


class Confirm(BaseModel):
    """The acts a page asks a person to confirm (`ask`), and those it does at once (`skip`). Any
    other act is as its verb declares it (`confirms`)."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    ask: list[str] = []
    skip: list[str] = []

    @model_validator(mode="after")
    def _one_or_the_other(self) -> Self:
        if both := [name for name in self.ask if name in self.skip]:
            raise ValueError(plain(t"name {both[0]} under ask or under skip, and not both"))
        return self

    @property
    def asks(self) -> dict[str, bool]:
        """Whether a page asks before each act named here."""
        return dict.fromkeys(self.ask, True) | dict.fromkeys(self.skip, False)


class Operators(BaseModel):
    """The `operating` config: the people, the verbs each role grants, the acts a page asks about
    first, the sign-in, and the stores its secrets are read from."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    people: list[Person]
    roles: dict[str, list[str]]
    confirm: Confirm = Confirm()
    signin: SignInKind
    stores: dict[str, Store]
    store: SecretRef | None

    @field_validator("people")
    @classmethod
    def _each_named_once(cls, people: list[Person]) -> list[Person]:
        """A name listed twice would have the roles of one entry alone."""
        named = Counter(person.name for person in people)
        if twice := [name for name, times in named.items() if times > 1]:
            raise ValueError(plain(t"list {twice[0]} once, with every role they have"))
        return people

    @property
    def grants(self) -> Grants:
        return self.roles

    def sign_in(self, origin: str, theme: Theme = EFFECTIVE) -> LocalSignIn | OidcSignIn:
        """The sign-in the config chooses: a local one served at `origin`, with its page in
        `theme`, or an OIDC one at its own."""
        match self.signin:
            case LocalKind():
                return LocalSignIn(self.people, origin, theme)
            case OidcKind() as oidc:
                people = {person.name: frozenset(person.roles) for person in self.people}
                credentials = provider(SecretStores(stores=self.stores))
                return OidcSignIn(oidc, people, frozenset(self.roles), credentials, theme=theme)
            case unreachable:
                assert_never(unreachable)


class LocalSignIn:
    """The operating API's `authenticate` for one host, served at `origin`: a browser logs in as
    one of `people` by choosing them at `/login`, and is that person until it chooses another, logs
    out, or the server stops. Its page is in `theme`. Its cookie is named for its port, since a
    browser shares a host's cookies among its ports, and one server's would replace another's."""

    def __init__(self, people: Sequence[Person], origin: str, theme: Theme = EFFECTIVE) -> None:
        self.people = {person.name: frozenset(person.roles) for person in people}
        self.origin = httpx2.URL(origin)
        self.theme = theme
        self._sessions = Signer(token_bytes(32), SESSION, origin, "local")
        port = self.origin.port
        self.session_cookie = SESSION if port is None else plain(t"{SESSION}-{port}")

    def __call__(self, request: Any) -> SignedIn:
        """Who the request's session names, if it is to this server and it reads or comes from
        this server's pages."""
        held = request.cookies.get(self.session_cookie)
        if held is None or not self._from_here(request):
            raise NotSignedIn()
        match self._sessions.read(held):
            case {"name": str(name)} if name in self.people:
                return SignedIn(name, self.people[name])
            case _:
                raise NotSignedIn()

    def router(self) -> APIRouter:
        """`/login`, where a person chooses who to be, and `/logout`, which ends their session."""
        routes = APIRouter()
        routes.add_api_route("/login", self._chooser, methods=["GET"])
        routes.add_api_route("/login", self._chosen, methods=["POST"])
        routes.add_api_route("/logout", self._signed_out, methods=["POST"])
        return routes

    def _to_here(self, request: Any) -> bool:
        """Whether a request names this server's address as its host."""
        return request.headers.get("host") == self.origin.netloc.decode()

    def _from_here(self, request: Any) -> bool:
        """Whether a request may use a session: it names this server as its host, and it only
        reads or its origin is this server's."""
        if not self._to_here(request):
            return False
        if request.method in {"GET", "HEAD"}:
            return True
        return request.headers.get("origin") == str(self.origin).rstrip("/")

    def _chooser(self, request: Request) -> Response:
        if not self._to_here(request):
            return Response(status_code=421)
        root = request.scope.get("root_path", "")
        led = urlencode({"to": to}) if (to := led_to(request)) is not None else ""
        action = urlunsplit(("", "", rooted(root, "login"), led, ""))
        people = {name: sorted(roles) for name, roles in self.people.items()}
        try:
            who = self(request).name
        except NotSignedIn:
            who = None
        shell = Shell(
            root, self.theme, who=who, logout="logout", display=display_of(request.cookies)
        )
        return PageAnswer(login_page(people, action, shell))

    async def _chosen(self, request: Request) -> Response:
        root = request.scope.get("root_path", "")
        names = parse_qs((await request.body()).decode()).get("name", [])
        if not self._from_here(request) or len(names) != 1 or names[0] not in self.people:
            return self._chooser(request)
        (name,) = names
        chosen = RedirectResponse(led_to(request) or rooted(root), status_code=303)
        session = self._sessions.signed({"name": name}, None)
        chosen.set_cookie(self.session_cookie, session, path="/", httponly=True, samesite="lax")
        return chosen

    def _signed_out(self, request: Request) -> Response:
        root = request.scope.get("root_path", "")
        signed_out = RedirectResponse(rooted(root, "login"), status_code=303)
        if self._from_here(request):
            signed_out.delete_cookie(self.session_cookie, path="/", httponly=True, samesite="lax")
        return signed_out


def server(
    store: str,
    register: Registration,
    operators: Operators,
    *,
    origin: str,
    queue: str = "default",
    layout: Layout | None = None,
    spans: SpanSource | None = None,
    signin: LocalSignIn | OidcSignIn | None = None,
    system: System = EFFECTIVE_ONLY,
) -> FastAPI:
    """The operating API and pages over `store`, signed in as `operators` chooses (served at
    `origin` when the sign-in is local), granting each person the verbs their roles name, working
    each run an act makes ready, measuring a run's graph by the spans `spans` reads, and serving
    what the `system` declares: its verbs beside effective's, its views of a run's graph, its own
    pages, and its theme. A host that builds its own sign-in passes it as `signin`, such as an
    OIDC sign-in with a federated credential in place of a client secret."""
    signin = signin or operators.sign_in(origin, system.theme)
    served = behind(
        signin, store, register, operators, queue=queue, layout=layout, spans=spans, system=system
    )
    served.include_router(signin.router())
    return served


def behind(
    authenticate: Authenticate,
    store: str,
    register: Registration,
    operators: Operators,
    *,
    queue: str = "default",
    layout: Layout | None = None,
    spans: SpanSource | None = None,
    system: System = EFFECTIVE_ONLY,
    sharing: Sharing | None = None,
) -> FastAPI:
    """What `server` serves, behind a login that is served elsewhere: by `server`, or by the
    server the system shares with others (`sharing`)."""
    worker = Worker(lambda: work(store, register, queue=queue, until_empty=True))
    served = api(
        store,
        authenticate=authenticate,
        queue=queue,
        register=register,
        resume=worker,
        grants=operators.grants,
        confirm=operators.confirm.asks,
        layout=layout,
        signin="login",
        logout="logout",
        spans=spans,
        system=system,
        sharing=sharing,
    )
    if not any(one.path == "/" for one in system.pages):

        def to_index(request: Request) -> Response:
            return RedirectResponse(at(request.scope.get("root_path", ""), "index"))

        served.add_api_route("/", to_index, include_in_schema=False)
    served.state.worker = worker
    return served


def hosted(
    register: Registration,
    operators: Operators,
    *,
    queue: str = "default",
    layout: Layout | None = None,
    spans: SpanSource | None = None,
    system: System = EFFECTIVE_ONLY,
) -> FastAPI:
    """The operating server a host runs for others, as `uvicorn --factory` takes it: over the
    store `operating.store` names, read through `operating.stores`, signed in through the
    deployment's identity provider at its origin. A deployment whose sign-in is local, or whose
    store is not a `postgresql://` or `sqlite://` URL that can be read, raises `NotHostable`,
    which names no part of the store. The store's secret is read once, when the factory runs: a
    rotated password takes effect when the server starts again. Run it with `--no-proxy-headers`,
    since the sign-in reads a trusted proxy's forwarded headers itself:

        uvicorn --factory examples.agentfirm.operate:hosted --host 0.0.0.0 --no-proxy-headers
    """
    match operators.signin:
        case LocalKind():
            raise NotHostable("signin")
        case OidcKind(origin=origin):
            pass
        case unreachable:
            assert_never(unreachable)
    if operators.store is None:
        raise NotHostable("store")
    store = provider(SecretStores(stores=operators.stores))(operators.store).reveal()
    if not _hostable(store):
        raise NotHostable("store")
    return server(
        store,
        register,
        operators,
        origin=origin,
        queue=queue,
        layout=layout,
        spans=spans,
        system=system,
    )


def _hostable(store: str) -> bool:
    """Whether `store` is a URL a reader opens: a `sqlite://` file path, or a `postgresql://` URL
    psycopg reads and whose user part is `plain`."""
    try:
        location = located(store) if "://" in store else None
        if isinstance(location, str):
            checked(location)
    except UnreadableLocation, UnreadableDsn, ValueError:
        return False
    return location is not None


class NotHostable(ValueError):
    """A deployment a host cannot serve to others: its sign-in asks no identity, or it names no
    store."""

    def __init__(self, lacking: Literal["signin", "store"]) -> None:
        super().__init__(lacking)
        self.lacking = lacking

    def __str__(self) -> str:
        match self.lacking:
            case "signin":
                return (
                    "a hosted server signs people in through an identity provider: set "
                    "operating.signin to the kind oidc"
                )
            case "store":
                return (
                    "a hosted server serves the store operating.store names, a postgresql:// or "
                    "sqlite:// URL that can be read; name one"
                )


class Listening(BaseModel):
    """Where a server listens."""

    model_config = ConfigDict(use_attribute_docstrings=True)
    host: str = "127.0.0.1"
    """The address to listen on: this machine's, unless the sign-in checks who a person is."""
    port: int = 8000
    """The port to listen on."""


class ServeOptions(Listening, QueueOptions):
    """Serve the operating pages over the store, signed in as a person the deployment names."""


def listen(signin: SignInKind, at: Listening, app: Callable[[str], FastAPI]) -> Said:
    """Serve what `app` gives for the address the server is reached at, until it is stopped, or
    refuse an address its sign-in is not for."""
    port = at.port
    match signin:
        case OidcKind():
            host = at.host
        case LocalKind():
            if (host := _loopback(at.host)) is None:
                return Refusal(
                    t"serve listens only on this machine, not on {at.host}, since its local "
                    t"sign-in asks no password: name localhost, 127.0.0.1, or ::1, or sign "
                    t"in through an identity provider (operating.signin, kind oidc)"
                )
        case unreachable:
            assert_never(unreachable)
    if not 0 < port < 65536:
        return Refusal(t"name a port from 1 to 65535 for serve to listen on, not {port}")
    origin = httpx2.URL(scheme="http", host=host, port=port)
    # The sign-in reads a trusted proxy's forwarded headers itself, so uvicorn passes the peer
    # and the scheme through as they arrived.
    uvicorn.run(app(str(origin)), host=host, port=port, proxy_headers=False)
    return None


def _loopback(host: str) -> str | None:
    """`host` as a browser names it, when it is this machine: `localhost`, an IPv4 loopback
    address in its usual spelling, or `::1`; else `None`."""
    if host == "localhost":
        return host
    try:
        address = ip_address(host)
    except ValueError:
        return None
    if address.version == 4 and address.is_loopback:
        return str(address)
    return "::1" if address == ip_address("::1") else None


def serving(
    register: Registration,
    operators: Callable[[], Operators],
    *,
    layout: Layout | None = elkjs.layout,
    spans: Callable[[], SpanSource | None] = lambda: None,
    system: System = EFFECTIVE_ONLY,
) -> Entry:
    """The `serve` command of a system whose workflows `register` registers, whose deployment's
    `operating` config `operators()` reads, whose deployment's spans `spans()` reads, and whose
    verbs, views of a run's graph, pages, and look `system` declares.
    The pages draw a run's graph by `layout`, the pinned elkjs in its container unless the system
    names another; where that engine cannot run, a graph's page says why and shows its records."""

    def serve(chosen: ServeOptions) -> Said:
        settled = operators()

        def app(origin: str) -> FastAPI:
            return server(
                chosen.store,
                register,
                settled,
                origin=origin,
                queue=chosen.queue,
                layout=layout,
                spans=spans(),
                system=system,
            )

        return listen(settled.signin, chosen, app)

    return Entry(
        "serve the operating pages",
        command(cfg.of(ServeOptions), ServeOptions, serve, name="serve"),
    )


__all__ = [
    "OPERATING",
    "ROLES",
    "SESSION",
    "Listening",
    "LocalSignIn",
    "NotHostable",
    "Operators",
    "Person",
    "ServeOptions",
    "behind",
    "hosted",
    "listen",
    "server",
    "serving",
]
