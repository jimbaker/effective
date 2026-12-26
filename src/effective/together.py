"""Several systems on one server, behind one login: each keeps its own store, worker, pages, and
roles, and a person moves between the ones their roles open.

    from effective.navigation import App
    from effective.together import Member, together

    app = together(
        [
            Member(App("firm", "Agent firm"), "firm.db", firm, firm_operators, FIRM),
            Member(App("research", "Research"), "research.db", research, its_operators, RESEARCH),
        ],
        origin="http://127.0.0.1:8000",
    )

| the address         | what it serves                                                           |
|---------------------|--------------------------------------------------------------------------|
| `/`                 | the apps a person may open, each with the places in it, or the one app   |
| `/firm/`            | the first system's pages and API, as `serving.server` serves it alone    |
| `/research/`        | the second system's, in the same way                                     |
| `/login`, `/logout` | the one login, as every member's `operating.signin` chooses it           |

**Each deployment assigns its own roles.** The login gives a name and no role. Each member then
looks the name up in its own `operating.people`, and grants the roles it finds there. So a name
must mean the same person in every deployment served together. A person with no role in a member is
answered 403 for its pages and verbs, and is shown no link to it. Its styles, its script, and the
Display page are for anyone, as they are on a server of its own.

**One login** needs one `operating.signin`, so `together` refuses members whose sign-ins differ, or
read their secrets from different stores (`NotTogether`). It refuses `roles_by: claim` too, since a
token's roles do not say which system they are for.

**Each member needs a store of its own**, or it would show and work the runs of another. `together`
refuses two that name one file or one URL. It cannot tell that two URLs reach one database.
"""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from functools import cached_property
from pathlib import Path
from typing import assert_never

from fastapi import FastAPI, Request
from fastapi.responses import RedirectResponse, Response

from effective.navigation import App
from effective.operating import Registration
from effective.operating_api import (
    Authenticate,
    NotAdmitted,
    PageAnswer,
    Sharing,
    SignedIn,
    System,
    front,
    shell_of,
)
from effective.operating_pages import PAGES, Layout, Shell, apps_page, rooted
from effective.runread import located
from effective.serving import LocalSignIn, Operators, Person, behind
from effective.signin import LocalKind, OidcKind, OidcSignIn
from effective.telemetry import SpanSource
from effective.theme import EFFECTIVE, Theme


@dataclass(frozen=True)
class Member:
    """One of the systems served together: where it is served and what a person calls it (`app`),
    and what `serving.server` takes to serve it."""

    app: App
    store: str
    register: Registration
    operators: Operators
    system: System
    spans: SpanSource | None = None
    queue: str = "default"
    layout: Layout | None = None

    @cached_property
    def people(self) -> dict[str, frozenset[str]]:
        """Each person with a role here, and their roles."""
        return {one.name: frozenset(one.roles) for one in self.operators.people if one.roles}


class Why(StrEnum):
    """Why systems cannot be served together."""

    NONE = "name a system to serve"
    PATH = "is not a path of its own: use lowercase letters, digits, and hyphens, once"
    STORE = "has the same store as another system: give each its own"
    SIGNIN = "signs people in unlike the first: operating.signin or its secrets' stores differ"
    CLAIMS = "takes roles from a token, which does not say which system they are for"
    NOBODY = "give someone a role in operating.people: no one could log in"


class NotTogether(ValueError):
    """Systems that cannot share a server: the path of the first that cannot, and why."""

    def __init__(self, why: Why, path: str = "") -> None:
        super().__init__(why, path)
        self.why, self.path = why, path

    def __str__(self) -> str:
        return f"{self.path}: {self.why}" if self.path else str(self.why)


OWN_PATHS = frozenset({"login", "logout", "signin", PAGES, "docs", "redoc", "openapi.json"})
"""The paths of the shared server's own pages, which no member may take."""


def together(
    members: Sequence[Member],
    *,
    origin: str,
    theme: Theme = EFFECTIVE,
    signin: LocalSignIn | OidcSignIn | None = None,
) -> FastAPI:
    """One server of `members`, in the order their apps are shown, with the shared pages in
    `theme`. A local sign-in is served at `origin`, and an OIDC one at its own. A host that builds
    its own sign-in passes it as `signin`, as to `serving.server`, made for `everyone`."""
    _check(members)
    apps = _opened(members)
    first = members[0].operators
    signin = signin or first.model_copy(update={"people": _named(apps), "roles": {}}).sign_in(
        origin, theme
    )

    def opens(name: str) -> Sequence[App]:
        return apps.get(name, ())

    served = {
        one.app.path: behind(
            _within(signin, one),
            one.store,
            one.register,
            one.operators,
            queue=one.queue,
            layout=one.layout,
            spans=one.spans,
            system=one.system,
            sharing=Sharing(one.app.path, theme, opens, one.app.name),
        )
        for one in members
    }
    roles = {one.app.path: one.people for one in members}

    def home(request: Request, who: SignedIn, shell: Shell) -> Response:
        held = [
            (
                app,
                shell_of(
                    served[app.path],
                    rooted(shell.root, app.path),
                    request,
                    SignedIn(who.name, roles[app.path][who.name]),
                ),
            )
            for app in opens(who.name)
        ]
        if len(held) == 1:
            ((_, only),) = held
            return RedirectResponse(rooted(only.root), 303)
        return PageAnswer(apps_page(held, shell))

    app = front(Sharing("", theme, opens), signin, home)
    app.include_router(signin.router())
    for path, one in served.items():
        app.mount(rooted("", path), one)
    app.state.members = served
    return app


def everyone(members: Sequence[Member]) -> list[Person]:
    """Each person with a role in one of `members`, holding the names of the apps they may open in
    place of roles."""
    return _named(_opened(members))


def _named(apps: Mapping[str, Sequence[App]]) -> list[Person]:
    return [Person(name=name, roles=[app.name for app in held]) for name, held in apps.items()]


def _opened(members: Sequence[Member]) -> dict[str, list[App]]:
    """The apps each person may open, by their name."""
    apps: dict[str, list[App]] = {}
    for one in members:
        for name in one.people:
            apps.setdefault(name, []).append(one.app)
    return apps


def _within(signin: LocalSignIn | OidcSignIn, member: Member) -> Authenticate:
    """The login of the shared server as one `member` reads it: the name it gives, with the roles
    that name has here."""
    people = member.people

    def who(request: Request) -> SignedIn:
        name = signin(request).name
        if name not in people:
            raise NotAdmitted(name)
        return SignedIn(name, people[name])

    return who


def _check(members: Sequence[Member]) -> None:
    if not members:
        raise NotTogether(Why.NONE)
    taken, stores = set(OWN_PATHS), set[Path | str]()
    for one in members:
        path = one.app.path
        if path in taken or re.fullmatch(r"[a-z0-9][a-z0-9-]*", path) is None:
            raise NotTogether(Why.PATH, path)
        taken.add(path)
        store = located(one.store)
        store = store.resolve() if isinstance(store, Path) else store
        if store in stores:
            raise NotTogether(Why.STORE, path)
        stores.add(store)
        if _signing(one.operators) != _signing(members[0].operators):
            raise NotTogether(Why.SIGNIN, path)
        match one.operators.signin:
            case OidcKind(roles_by="claim"):
                raise NotTogether(Why.CLAIMS, path)
            case OidcKind() | LocalKind():
                pass
            case unreachable:
                assert_never(unreachable)
    if not any(one.people for one in members):
        raise NotTogether(Why.NOBODY)


def _signing(operators: Operators) -> object:
    """How a deployment signs people in, with the stores its secrets are read from."""
    match operators.signin:
        case OidcKind(client_secret=secret, session=session) as kind:
            scopes = [ref.scope for ref in (secret, session) if ref is not None]
            return kind, [operators.stores.get(scope) for scope in scopes]
        case LocalKind() as kind:
            return kind
        case unreachable:
            assert_never(unreachable)


__all__ = ["OWN_PATHS", "Member", "NotTogether", "Why", "everyone", "together"]
