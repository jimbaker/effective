"""The operating verbs over HTTP, from the one declaration the command line is built from
(`nouns.verbs`), so a dashboard, a webhook, or an agent acts as the command line does.

| a verb that       | answers   | its options               | the records it reads        |
|-------------------|-----------|---------------------------|-----------------------------|
| lists or shows    | `GET`     | the query string          |                             |
| acts              | `POST`    | the query string          | the body, a record a line   |

Each route is `/{noun}/{verb}`, named for its verb. It answers with `{"records": [...],
"refused": null, "resumed": null}`: a refusal is 409 with its text in `refused`, beside the
records of whatever the verb did before it, and a request the verb cannot read is 422. A list
option takes a value each time the query names it, and any other option is named once. Each value
is text where its schema is text, else JSON, as the command line reads a flag (`cli.decoded`).
A body is a verb's input only for a verb that reads records, in place of naming
its input; a request that gives both, or a body to a verb that reads none, is refused.

Every verb answers only a signed-in request: the host's `authenticate` names the identity a request
carries and the roles it holds, or refuses it as `NotSignedIn`, 401, before the verb reads
anything, since what the verbs list is the system's own data. Under `grants`, a verb answers only a
person one of whose roles grants it, and refuses anyone else as `NotPermitted`, 403. The server
sets what a request may not: the store and its queue, which the API is mounted on, and `by`, which
is the authenticated identity; a query option naming any of them is refused before anything acts. A
webhook authenticates its service through its own verifier. A verb opens no file on the server, so
a policy is sent as the body.

A system's webhooks take an outside service's requests at `/hooks/{name}`. Each hook answers
the service's handshake, if it asks one, before it reads anything; then it reads the request,
verifying it, as the run requests and events the verbs act on, and they go through the verbs the
hook declares, `run start` and `event send`, which the API offers when it is mounted. A request
the hook cannot verify is 401, and a batch the verb refuses, such as a run request without its
key, is 422; neither acts. A batch with nothing in it to act on is 202 and starts no worker. A
batch the verbs act on is 202 once a worker starts, and 503 when the store fails partway or no
worker starts, beside the records of what was done, so the service sends it again: each run
starts once under its key, and the first event delivered under a name stands.

A worker starts through the host's `resume`: in this process where the host keeps one, or as a
job where the host scales to zero and throttles a request's work once it answers. An act that
succeeds calls it before answering, unless its verb says it leaves no run for a worker
(`resumes=False`), and so does `POST /worker/start`, once its request is read as any other is.
`resumed` is `null` for a read and for an act that leaves no run, and, for any other act, whether
a worker started. An act
the verb refuses is 409 and starts none; an act that succeeds is 200 even when its worker fails
to start, with that failure in `refused` beside the act's records, which stand. `Worker` is the
`resume` a host that keeps a worker in its process gives: a drain in a thread of its own.
"""

import json
import re
from collections.abc import Awaitable, Callable, Collection, Iterable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import PurePosixPath
from string.templatelib import Template
from threading import Lock, Thread
from types import MappingProxyType
from typing import Any, TextIO, assert_never, get_args
from urllib.parse import parse_qs, urlencode, urlunsplit

from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, ValidationError
from pydantic_core import ErrorDetails
from starlette.routing import Route, compile_path

from effective import config as cfg
from effective.cli import COMMAND_NAME, Entry, decoded, options_refused
from effective.command import Records, Refusal, Report, Said, jsonl
from effective.config.combinator import (
    ListOf,
    Mistyped,
    Optional,
    Path,
    Schema,
    bindings,
    declared_at,
    over_bindings,
    path,
)
from effective.graph.view import RunGraph
from effective.markdown import markdown, plain
from effective.nouns import Noun, Provided, commands, default_roles, verbs
from effective.operating import (
    VIEWS,
    Acting,
    Describe,
    EventRecord,
    FileName,
    Measured,
    OutsideView,
    Registration,
    RunRequestRecord,
    State,
    Surface,
    Verb,
    View,
    WorkerStarted,
    WorkflowRecord,
    all_views,
    records_in,
    workflows,
)
from effective.operating_pages import (
    GRAPHED,
    LISTED,
    PAGES,
    SCRIPT,
    Layout,
    at,
    back_to,
    drawn,
    form_page,
    graph_of,
    index_page,
    list_page,
    page,
    refused_page,
    result_page,
    rooted,
)
from effective.refusals import CompositionRefused
from effective.runread import Location
from effective.telemetry import SpanSource, log_sink
from effective.telemetry import event as log_event
from effective.theme import EFFECTIVE, Theme, script


@dataclass(frozen=True)
class SignedIn:
    """Who a request is: `name`, the identity a verb records in `by`, and the `roles` the host's
    sign-in found them to hold."""

    name: str
    roles: frozenset[str] = frozenset()


type Authenticate = Callable[[Request], SignedIn]
"""Who a request is; it raises `NotSignedIn` for a request that carries no identity it accepts.
The API calls it in a worker thread, so it may wait on the network, as for a key set."""

type Grants = Mapping[str, Collection[str]]
"""The verbs each role may use, by name (`approval approve`)."""


class NotPermitted(PermissionError):
    """A signed-in request to a verb that no role the person holds grants."""

    def __init__(self, signed_in: SignedIn, verb: str) -> None:
        self.signed_in, self.verb = signed_in, verb

    def __str__(self) -> str:
        return f"no role {self.signed_in.name} holds grants {self.verb}"


class GrantUnserved(ValueError):
    """A grant of a verb the API does not offer."""

    def __init__(self, role: str, verb: str) -> None:
        self.role, self.verb = role, verb

    def __str__(self) -> str:
        return f"role {self.role} is granted {self.verb}, which the API does not offer"


class NotSignedIn(PermissionError):
    """A request to a verb that carries no identity the host's sign-in accepts."""

    def __str__(self) -> str:
        return "sign in to use the operating verbs"


type Resume = Callable[[], object]
"""Start a worker on the store, so a run an act made ready moves on."""


class Worker:
    """A `Resume` that works a store's ready runs with `drain` in a thread of its own, one drain
    at a time: called while it works, it works again once it is done, so a run an act made ready
    meanwhile moves on. A drain that fails is logged on `stderr` as a warning naming the error's
    type, and the next call works again; so does the next call after a thread that fails to
    start."""

    def __init__(self, drain: Callable[[], object], *, stderr: TextIO | None = None) -> None:
        self.drain, self.stderr = drain, stderr
        self._lock = Lock()
        self._running = self._again = False
        self._thread: Thread | None = None

    def __call__(self) -> None:
        with self._lock:
            if self._running:
                self._again = True
                return
            self._running = True
            try:
                thread = Thread(target=self._work, name="effective-worker", daemon=True)
                thread.start()
            except BaseException:  # no thread works, so the next call must start one
                self._running = False
                raise
            self._thread = thread

    def join(self, timeout: float | None = None) -> None:
        """Wait for the thread working now, if one is."""
        with self._lock:
            thread = self._thread
        if thread is not None:
            thread.join(timeout)

    def _work(self) -> None:
        try:
            while True:
                try:
                    self.drain()
                except Exception as failed:  # the runs stay ready, for the next call to work
                    error = type(failed).__name__
                    with suppress(Exception):
                        log_event(
                            t"the worker stopped: {error}",
                            sink=log_sink(self.stderr),
                            level="warning",
                        )
                with self._lock:
                    if not self._again:
                        self._running = False
                        return
                    self._again = False
        except BaseException:  # the thread ends, so the next call must start one
            with self._lock:
                self._running = self._again = False
            raise


SET_BY_THE_SERVER = frozenset(
    {*Acting.model_fields, *Measured.model_fields, *WorkerStarted.model_fields}
)
"""The options a request may not name: the store and the queue, the format, who acts, the
spans, and how the host's worker works, each of which the server sets."""

RESUMED_BY_THE_HOST = "worker start"
"""The verb the host's `resume` does."""


class ServerSets(ValueError):
    """A request that names an option the server sets."""

    def __init__(self, named: Sequence[str]) -> None:
        super().__init__(named)
        self.named = tuple(sorted(named))

    def __str__(self) -> str:
        return f"the server sets {', '.join(self.named)}; a request may not name them"


class GivenTwice(ValueError):
    """A request that gives an option holding one value more than once."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name

    def __str__(self) -> str:
        return f"{self.name} holds one value; a request names it once"


class BodyUnread(ValueError):
    """A body the verb cannot take: one that is not UTF-8 text, one beside an input the query
    names, or one sent to a verb that reads no records."""

    def __init__(self, verb: str, why: str) -> None:
        super().__init__(verb, why)
        self.verb, self.why = verb, why

    def __str__(self) -> str:
        return f"{self.verb} cannot take this body: {self.why}"


class NotVerified(PermissionError):
    """A request a webhook cannot verify as its service's."""

    def __init__(self, hook: str) -> None:
        super().__init__(hook)
        self.hook = hook

    def __str__(self) -> str:
        return f"the {self.hook} hook cannot verify this request as its service's"


class RouteTaken(ValueError):
    """Two routes on one path: two webhooks of one name, a webhook and a verb whose noun is
    `hooks`, two pages, or a page under a first segment the API serves itself."""

    def __init__(self, path: str) -> None:
        super().__init__(path)
        self.path = path

    def __str__(self) -> str:
        return f"two routes would take {self.path}"


class HookUnserved(ValueError):
    """A webhook that acts through a verb the API does not offer: `run start` without the
    system's registration, or a verb no webhook acts through."""

    def __init__(self, hook: str, verb: str) -> None:
        super().__init__(hook, verb)
        self.hook, self.verb = hook, verb

    def __str__(self) -> str:
        return f"the {self.hook} hook acts through {self.verb}, which this API does not offer"


class NotAHookName(ValueError):
    """A webhook named other than as a command is, one lowercase word or hyphenated words."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name

    def __str__(self) -> str:
        return f"{self.name!r} names no webhook: name one as a command is named, as `mail`"


class NotAPagePath(ValueError):
    """A system's page at a path no page can have."""

    def __init__(self, path: str) -> None:
        super().__init__(path)
        self.path = path

    def __str__(self) -> str:
        return (
            f"{self.path!r} is no page's path: give `/`, or lowercase segments such as "
            "`/receipts`, the last of which may be a parameter, as in `/receipts/{task_id}`"
        )


class PageNeeds(ValueError):
    """A page that needs a verb the API does not offer, so no one could be granted it."""

    def __init__(self, path: str, verb: str) -> None:
        super().__init__(path, verb)
        self.path, self.verb = path, verb

    def __str__(self) -> str:
        return f"the page {self.path} needs {self.verb}, which this API does not offer"


class NotFound(LookupError):
    """What a page was asked for that it does not hold, such as a run the store lacks: `show`
    raises it with the reason, which the person reads on a page of status 404."""


@dataclass(frozen=True)
class Visit:
    """One request for a system's page: who asks, the store and queue served, the path's
    parameters (`named`), the query's options (`asked`), and whether the server grants the
    person each verb (`granting`), which `may` asks."""

    who: SignedIn
    store: str
    queue: str
    root: str
    named: Mapping[str, str]
    asked: Mapping[str, str]
    granting: Callable[[str], bool]

    def may(self, verb: str) -> bool:
        """Whether the server grants the person `verb`, so a page offers only what they may do;
        the server checks again when they do it."""
        return self.granting(verb)

    def to(self, path: str, **asked: str) -> str:
        """The address of `path`, a page of the system's or `view/run/graph`, under the root the
        API is served at, with the options `asked` as its query."""
        return urlunsplit(("", "", rooted(self.root, path.lstrip("/")), urlencode(asked), ""))


PAGE_PATH = re.compile(r"/|(/[a-z][a-z0-9-]*)+(/\{[a-z_]+\})?")


@dataclass(frozen=True)
class Page:
    """A page of the system's own, served beside the operating pages to a signed-in person whose
    roles grant every verb `needs` names. `show` gives its body, which the pages' shell, styles,
    and navigation surround; it is called in a worker thread, so it may read the store. `style`
    is the CSS it adds. The page at `/` is where a person lands."""

    path: str
    title: str
    show: Callable[[Visit], Template]
    needs: tuple[str, ...]
    style: str = ""

    def __post_init__(self) -> None:
        if not PAGE_PATH.fullmatch(self.path):
            raise NotAPagePath(self.path)

    @property
    def parameterized(self) -> bool:
        """Whether the path has a parameter, so that no link names the page without its value."""
        return "{" in self.path


type Heard = RunRequestRecord | EventRecord
"""What a webhook hears in a request: a run to start, or an event to deliver."""


def _no_handshake(request: Request) -> Response | None:
    return None


HEARD_BY = {"run start": RunRequestRecord, "event send": EventRecord}
"""The verbs a webhook acts through, by the kind of record each takes."""


@dataclass(frozen=True)
class Webhook:
    """An outside service's requests, at `/hooks/{name}`: `heard` reads one, verifying it, as the
    run requests and events it stands for, and raises `NotVerified` for a request it cannot
    verify; `acts` names the verbs those records go through, `run start` and `event send`; and
    `handshake` answers a request the service makes before it sends any, such as a
    subscription's validation, or gives `None`."""

    name: str
    about: str
    heard: Callable[[Request, bytes], Sequence[Heard]]
    acts: tuple[str, ...] = ("run start",)
    handshake: Callable[[Request], Response | None] = _no_handshake

    def __post_init__(self) -> None:
        if not COMMAND_NAME.fullmatch(self.name):
            raise NotAHookName(self.name)
        for verb in self.acts:
            if verb not in HEARD_BY:
                raise HookUnserved(self.name, verb)


@dataclass(frozen=True)
class System:
    """What a system's code declares once, for every surface that mounts it: its own `nouns`,
    beside effective's, and the context it `provides` their verbs; `describe`, which says each run
    and approval in its terms; its `views` of a run's graph; its own `pages`; and its `theme`.
    A mount adds the deployment's facts: the registration, the store, the operators, the spans."""

    nouns: tuple[Noun, ...] = ()
    provides: Provided = field(default_factory=lambda: MappingProxyType({}))
    describe: Describe | None = None
    views: Mapping[str, View] = field(default_factory=lambda: MappingProxyType({}))
    pages: tuple[Page, ...] = ()
    theme: Theme = EFFECTIVE

    def verbs(self, register: Registration | None = None) -> tuple[Verb[Any], ...]:
        """Effective's verbs and the system's, with the system's `register` those that start its
        workflows and work its runs (`nouns.verbs`)."""
        return verbs(register, describe=self.describe, nouns=self.nouns, provides=self.provides)

    def commands(
        self,
        register: Registration | None = None,
        *,
        spans: Callable[[], SpanSource | None] = lambda: None,
    ) -> dict[str, Entry]:
        """Effective's commands and the system's, as a group's entries (`nouns.commands`), each
        `run graph` measured by the deployment's `spans`."""
        return commands(
            register,
            describe=self.describe,
            spans=spans,
            views=self.views,
            nouns=self.nouns,
            provides=self.provides,
        )

    @property
    def roles(self) -> dict[str, tuple[str, ...]]:
        """The roles a deployment of the system starts with, each the verbs, effective's and the
        system's, whose declarations grant it to the role (`nouns.default_roles`)."""
        return default_roles(self.nouns)


EFFECTIVE_ONLY = System()
"""A system with no verbs, views, or pages of its own: effective's alone, in its theme."""


def api(
    store: Location,
    *,
    authenticate: Authenticate,
    queue: str = "default",
    register: Registration | None = None,
    resume: Resume | None = None,
    grants: Grants | None,
    webhooks: Sequence[Webhook] = (),
    layout: Layout | None = None,
    signin: str | None = None,
    spans: SpanSource | None = None,
    system: System = EFFECTIVE_ONLY,
) -> FastAPI:
    """The operating verbs over `store`'s `queue` at HTTP routes, effective's and the `system`'s
    own, with the system's `register` as the command line takes it; `by` from `authenticate`;
    each verb answered when one of the caller's roles grants it under `grants` (`grants=None`
    admits every signed-in identity; an empty mapping admits none); `resume` after each act that
    succeeds, unless its verb leaves no run for a worker (`resumes=False`); the system's
    `webhooks`; and `layout`, the engine that lays out a run's graph on its page
    (`effective.graph.layout.elkjs.layout` where the pinned elkjs runs), or none, which leaves the
    page its records; and `signin`, the path under the API's root where a browser
    signs in, which the pages link to, or none for a sign-in with no page of its own; and `spans`,
    where the deployment keeps its runs' spans, which measure a run's graph, or none, which leaves
    every node unmeasured. The system's views draw a run's graph beside effective's, an act posted
    from one of its pages returns there once it takes effect (`took_effect`), and its theme is
    the pages' look (`effective.theme`). A request names none of these: the server sets them,
    and a request names a view only by its name.

    Raises `ViewNamedTwice` for a view of the system's named as one of effective's."""
    views = system.views
    app = FastAPI(title="effective", summary="the operating verbs")
    where = {"store": str(store), "queue": queue}
    served = Served(
        where,
        authenticate,
        grants,
        resume,
        layout,
        signin,
        spans,
        all_views(views),
        pages=system.pages,
        theme=system.theme,
        choices=_choices(register, all_views(views)),
    )
    declared = {verb.name: verb for verb in system.verbs(register)}
    taken: set[str] = set()
    for role, granted in (grants or {}).items():
        if unserved := [name for name in granted if name not in declared]:
            raise GrantUnserved(role, unserved[0])

    def routed(at: PurePosixPath) -> str:
        if (path := at.as_posix()) in taken:
            raise RouteTaken(path)
        taken.add(path)
        return path

    for verb in declared.values():
        app.add_api_route(
            routed(PurePosixPath("/", verb.noun, verb.verb)),
            _route(verb, served),
            methods=["POST" if verb.acts else "GET"],
            name=verb.name,
            summary=verb.about,
            description=verb.help,
            openapi_extra={"parameters": _parameters(verb)} | _request_body(verb),
        )
    _serve_pages(app, served, declared, routed)
    _serve_own_pages(app, served, declared, routed)
    for hook in webhooks:
        if unserved := [name for name in hook.acts if name not in declared]:
            raise HookUnserved(hook.name, unserved[0])
        app.add_api_route(
            routed(PurePosixPath("/", "hooks", hook.name)),
            _hooked(hook, {name: declared[name] for name in hook.acts}, where, resume),
            methods=["POST"],
            name=hook.name,
            summary=hook.about,
        )
    return app


def _hooked(
    hook: Webhook, served: Mapping[str, Verb[Any]], where: Mapping[str, str], resume: Resume | None
) -> Callable[[Request], Any]:
    async def answer(request: Request) -> Response:
        if (shaken := hook.handshake(request)) is not None:
            return shaken
        body = await request.body()
        try:
            heard = await run_in_threadpool(hook.heard, request, body)
        except NotVerified as refused:
            return JSONResponse(_said([], str(refused)), status_code=401)
        except ValueError as refused:
            return JSONResponse(_said([], str(refused)), status_code=422)
        if not heard:
            return JSONResponse(_said([], None), status_code=202)
        acted, refused, partly = await run_in_threadpool(_acted, hook, served, where, heard)
        if refused is not None:
            status = 503 if partly else 422
            return JSONResponse(_said(acted, refused, False), status_code=status)
        resumed, failed = await _resume(resume)
        # A host that scales to zero starts its worker only here: a worker that did not start
        # asks the service to send again, which the runs' keys make safe.
        return JSONResponse(_said(acted, failed, resumed), status_code=202 if resumed else 503)

    return answer


def _said(records: list[Any], refused: str | None, resumed: bool | None = None) -> dict[str, Any]:
    return {"records": records, "refused": refused, "resumed": resumed}


def _acted(
    hook: Webhook,
    served: Mapping[str, Verb[Any]],
    where: Mapping[str, str],
    heard: Sequence[Heard],
) -> tuple[list[Any], str | None, bool]:
    """What the verbs `served` do with what `hook` heard, as `_answered` gives it: the records,
    the refusal, and whether the verbs acted before it, as a store that failed partway did. The
    run requests go through `run start` as one stream, so the verb reads the whole batch, keys
    included, before it starts any; then each event goes through `event send`."""
    wanted = [one for one in heard if isinstance(one, RunRequestRecord)]
    events = [one for one in heard if isinstance(one, EventRecord)]
    for verb, records in (("run start", wanted), ("event send", events)):
        if records and verb not in served:
            raise HookUnserved(hook.name, verb)
    acted: list[Any] = []
    if wanted:
        starting = served["run start"]
        stream = jsonl(wanted)
        said = starting.does(
            _chosen(starting, {"workflow": ["-"]}, where, None), Surface(lambda: stream)
        )
        acted, refused = _answered(said)
        if refused is not None:
            return acted, refused, isinstance(said, Records)
    for event in events:
        sending = served["event send"]
        given = {"name": [event.name], "payload": [json.dumps(event.payload)]}
        said = sending.does(_chosen(sending, given, where, None), Surface(str))
        sent, refused = _answered(said)
        acted += sent
        if refused is not None:
            return acted, refused, bool(acted) or isinstance(said, Records)
    return acted, None, False


async def _resume(resume: Resume | None) -> tuple[bool, str | None]:
    """Whether the host's `resume` started a worker, and why not when it did not."""
    if resume is None:
        return False, "this host starts no worker"
    try:
        await run_in_threadpool(resume)
    except Exception as failed:  # the act stands, and its answer says the worker did not start
        return False, str(failed)
    return True, None


@dataclass(frozen=True)
class Served:
    """What every verb is served over: the store and its queue, the host's sign-in, the grants
    by role, the host's worker, where the deployment keeps its runs' spans, the system's views of
    a run's graph, its pages, and its theme, and the values of each option that has a known few,
    which a page offers as a menu."""

    where: Mapping[str, str]
    authenticate: Authenticate
    grants: Grants | None
    resume: Resume | None
    layout: Layout | None = None
    signin: str | None = None
    spans: SpanSource | None = None
    views: Mapping[str, View] = field(default_factory=lambda: all_views({}))
    pages: tuple[Page, ...] = ()
    theme: Theme = EFFECTIVE
    choices: Mapping[str, Sequence[str]] = field(default_factory=dict)


UNREAD = (CompositionRefused, ValidationError, ServerSets, GivenTwice, BodyUnread)
"""What a request the verb cannot read raises, which is 422."""

type Given = dict[str, list[str]]
"""A request's options: each name it gives, with the values given for it, in order."""

type Read = Callable[[], Awaitable[tuple[Given, bytes]]]
"""A request's options and its input, read once the request is admitted to the verb."""


async def signed_in(served: Served, request: Request) -> SignedIn:
    """Who `request` is, by the host's sign-in, called in a worker thread so it may wait on the
    network; else `NotSignedIn`."""
    return await run_in_threadpool(served.authenticate, request)


def granted(served: Served, who: SignedIn, verb: str) -> bool:
    """Whether one of `who`'s roles grants `verb`, or there are no grants."""
    return served.grants is None or _granted(served.grants, who, verb)


async def answered(
    served: Served, verb: Verb[Any], request: Request, read: Read
) -> tuple[int, dict[str, Any]]:
    """The status and answer of `verb` to `request`, as `answered_to` gives them once the request
    is signed in."""
    try:
        who = await signed_in(served, request)
    except NotSignedIn as refused:
        return 401, _said([], str(refused))
    return await answered_to(served, verb, who, read)


async def answered_to(
    served: Served, verb: Verb[Any], who: SignedIn, read: Read
) -> tuple[int, dict[str, Any]]:
    """The status and answer of `verb` to `who`, whose options and input `read` reads once a role
    of theirs grants the verb: what every surface over HTTP renders, as JSON or as a page."""
    if not granted(served, who, verb.name):
        return 403, _said([], str(NotPermitted(who, verb.name)))
    by = who.name if "by" in _fields(verb) else None
    try:
        given, raw = await read()
        body = _body(verb, raw, given)
        chosen = _chosen(verb, given, served.where, by)
    except UNREAD as refused:
        return 422, _said([], _unread(refused))
    if verb.name == RESUMED_BY_THE_HOST:
        resumed, failed = await _resume(served.resume)
        return 200 if resumed else 409, _said([], failed, resumed)
    said = await run_in_threadpool(
        verb.does, chosen, Surface(lambda: body, spans=lambda: served.spans, views=served.views)
    )
    records, refused = _answered(said)
    resuming = verb.acts and verb.resumes
    resumed, failed = (None, None) if not resuming else (False, None)
    if resuming and refused is None:
        resumed, failed = await _resume(served.resume)
    return 200 if refused is None else 409, _said(records, refused or failed, resumed)


def _unread(refused: Exception) -> str:
    """Why a request's options were not read: for a model's refusal, each option it refused and
    why, by its name in a request, and none of the values it was given, which hold the server's
    store."""
    if not isinstance(refused, ValidationError):
        return str(refused)
    return _text(Refusal(options_refused(refused.errors(), served=True)))


def _choices(register: Registration | None, views: Mapping[str, View]) -> dict[str, Sequence[str]]:
    """The values of the options whose values the server knows, by the option's name, which means
    the same in every verb."""
    known = {"state": get_args(State.__value__), "view": tuple(views)}
    if register is None:
        return known
    return known | {"workflow": tuple(one.name for one in workflows(register))}


def offered(verb: Verb[Any]) -> list[str]:
    """The options a page offers for `verb`: every one but those the server sets and, for a verb
    that reads records, the input its rows or pasted records supply. A run's id is offered still,
    since a person may open a graph's page with no run chosen."""
    supplied = {verb.positional[0]} if verb.reads is not None and verb.positional else set()
    supplied -= {"task"}
    return [name for name in _fields(verb) if name not in SET_BY_THE_SERVER | supplied]


def _serve_pages(
    app: FastAPI,
    served: Served,
    declared: Mapping[str, Verb[Any]],
    routed: Callable[[PurePosixPath], str],
) -> None:
    """The operating pages (`effective.operating_pages`): the index, and a page for each verb."""
    index = routed(PurePosixPath("/", PAGES, "index"))

    async def listed(request: Request) -> HTMLResponse:
        root = request.scope.get("root_path", "")
        try:
            who = await signed_in(served, request)
        except NotSignedIn as refused:
            return HTMLResponse(
                refused_page(
                    401, _said([], str(refused)), root, served.signin, theme=served.theme
                ),
                401,
            )
        held = [verb for verb in declared.values() if granted(served, who, verb.name)]
        signed = (who.name, sorted(who.roles))
        return HTMLResponse(
            index_page(
                held, root, signed, served.signin, _open_to(served, who), theme=served.theme
            )
        )

    app.add_api_route(index, listed, methods=["GET"], name="pages", include_in_schema=False)
    app.add_api_route(
        routed(PurePosixPath("/", PAGES, SCRIPT)),
        _scripted,
        methods=["GET"],
        include_in_schema=False,
    )
    for verb in declared.values():
        where = routed(PurePosixPath("/", PAGES, verb.noun, verb.verb))
        methods = ["GET", "POST"] if verb.acts else ["GET"]
        shown = _paged(verb, served, declared)
        app.add_api_route(where, shown, methods=methods, include_in_schema=False)


def _scripted() -> Response:
    """The pages' script, for anyone: a page's address for it names its version, so a browser keeps
    it."""
    kept = {"Cache-Control": "public, max-age=31536000, immutable"}
    return Response(script(), media_type="text/javascript", headers=kept)


def _open_to(served: Served, who: SignedIn) -> list[tuple[str, str]]:
    """The path and title of each of the system's pages `who` may open from a link."""
    return [
        (one.path, one.title)
        for one in served.pages
        if not one.parameterized and all(granted(served, who, verb) for verb in one.needs)
    ]


def _serve_own_pages(
    app: FastAPI,
    served: Served,
    declared: Mapping[str, Verb[Any]],
    routed: Callable[[PurePosixPath], str],
) -> None:
    """The system's pages, each address with no parameter ahead of one whose parameter it would
    fill."""
    paths = [route.path for route in app.routes if isinstance(route, Route)]
    paths += ["/hooks", "/signin", "/signout", rooted(served.signin or "")]
    own = {first for path in paths for first in PurePosixPath(path).parts[1:2]}
    for one in served.pages:
        if one.path != "/" and PurePosixPath(one.path).parts[1] in own:
            raise RouteTaken(one.path)
        if unserved := [verb for verb in one.needs if verb not in declared]:
            raise PageNeeds(one.path, unserved[0])
    for one in sorted(served.pages, key=lambda one: one.parameterized):
        routed(PurePosixPath(re.sub(r"\{.*\}", "{}", one.path)))
        app.add_api_route(one.path, _own(one, served), methods=["GET"], include_in_schema=False)


def _own(one: Page, served: Served) -> Callable[[Request], Any]:
    async def shown(request: Request) -> Response:
        root = request.scope.get("root_path", "")
        try:
            who = await signed_in(served, request)
        except NotSignedIn as refused:
            said = _said([], str(refused))
            return HTMLResponse(
                refused_page(401, said, root, served.signin, theme=served.theme), 401
            )
        links = _open_to(served, who)
        if lacking := [verb for verb in one.needs if not granted(served, who, verb)]:
            refused = _said([], str(NotPermitted(who, lacking[0])))
            return HTMLResponse(
                refused_page(403, refused, root, links=links, theme=served.theme), 403
            )
        visit = Visit(
            who,
            served.where["store"],
            served.where["queue"],
            root,
            named=dict(request.path_params),
            asked=dict(request.query_params),
            granting=partial(granted, served, who),
        )
        try:
            body = await run_in_threadpool(one.show, visit)
        except NotFound as missing:
            return HTMLResponse(
                refused_page(404, _said([], str(missing)), root, links=links, theme=served.theme),
                404,
            )
        shown = page(
            one.title,
            body,
            root,
            links=links,
            style=one.style,
            theme=served.theme,
            current=one.path,
        )
        return HTMLResponse(shown)

    return shown


async def _opened(
    served: Served, verb: Verb[Any], who: SignedIn, given: Given
) -> tuple[int, dict[str, Any]]:
    """The status and answer of `verb` to the options `given`. A graph asked for in no view opens
    in the first of the system's own that draws its run, which speaks the system's terms, or op by
    op when each raises `OutsideView`, and `given` then names the view shown. The run is read once,
    and any other failure of a view is the answer, as it is when the person names the view."""
    if verb.name != " ".join(GRAPHED) or "view" in given:
        return await answered_to(served, verb, who, _reading(given))

    def first(graph: RunGraph) -> RunGraph:
        for name in (name for name in served.views if name not in VIEWS):
            given["view"] = [name]
            try:
                return served.views[name](graph)
            except OutsideView:
                continue
        given["view"] = ["unrolled"]
        return served.views["unrolled"](graph)

    asked = _reading({**given, "view": ["unrolled"]})
    opening = replace(served, views={**served.views, "unrolled": first})
    return await answered_to(opening, verb, who, asked)


def _reading(given: Mapping[str, list[str]]) -> Read:
    """`given` as a request's options, with no input."""

    async def read() -> tuple[Given, bytes]:
        return dict(given), b""

    return read


async def _about(
    served: Served,
    declared: Mapping[str, Verb[Any]],
    verb: Verb[Any],
    who: SignedIn,
    given: Mapping[str, list[str]],
) -> str | None:
    """Which run a graph's page draws, as `run show` tells `who` of it: what it is about, or else
    its workflow, and its state. `None` for another page, and for a person who may not read it."""
    if verb.name != " ".join(GRAPHED) or "task" not in given:
        return None
    asked = _reading({"task": given["task"]})
    _status, said = await answered_to(served, declared["run show"], who, asked)
    for run in said["records"]:
        return plain(t"{run['summary'] or run['workflow']} ({run['state']})")
    return None


async def _drawn(served: Served, records: list[Any]) -> tuple[str | None, str | None]:
    """The drawing of the graph `records` hold, or why it could not be drawn; neither for records
    of no graph, or a host with no layout engine."""
    if served.layout is None or (graph := graph_of(records)) is None:
        return None, None
    try:
        return await run_in_threadpool(drawn, graph, served.layout), None
    except (RuntimeError, OSError, ValueError) as failed:
        return None, str(failed) or type(failed).__name__


def _links(verb: Verb[Any]) -> list[tuple[str, tuple[str, str], str]]:
    """The fields of a verb's records whose value opens a page: the field, the page, and the option
    of the page's the value fills. A run's id opens its graph, and a workflow's name its runs."""
    run = ("task_id", GRAPHED, "task")
    return [run, ("name", LISTED, "workflow")] if WorkflowRecord in verb.writes else [run]


def _paged(
    verb: Verb[Any], served: Served, declared: Mapping[str, Verb[Any]]
) -> Callable[[Request], Any]:
    async def shown(request: Request) -> Response:
        root = request.scope.get("root_path", "")
        try:
            who = await signed_in(served, request)
        except NotSignedIn as refused:
            return HTMLResponse(
                refused_page(
                    401, _said([], str(refused)), root, served.signin, theme=served.theme
                ),
                401,
            )
        if request.method == "POST":
            return await _acted_on_page(verb, served, who, request, root)
        links = _open_to(served, who)
        if not granted(served, who, verb.name):
            refused = _said([], str(NotPermitted(who, verb.name)))
            return HTMLResponse(
                refused_page(403, refused, root, links=links, theme=served.theme), 403
            )
        if verb.acts:
            return HTMLResponse(
                form_page(verb, offered(verb), root, links=links, theme=served.theme)
            )
        given = _given(
            (name, value) for name, value in request.query_params.multi_items() if value
        )
        if unnamed := _unnamed(verb, offered(verb), given):  # as the index links to it
            try:
                unmet = _waiting(verb, given, served.where, unnamed)
            except UNREAD as refused:
                unmet, status, said = [], 422, _said([], _unread(refused))
            else:
                status, said = 200, _said([], None)
            if unmet:
                refusal = _text(Refusal(options_refused(unmet, served=True)))
                status, said = 422, _said([], refusal)
        else:
            status, said = await _opened(served, verb, who, given)
        acting = [
            (act, offered(act))
            for act in declared.values()
            if act.acts and act.reads in verb.writes and granted(served, who, act.name)
        ]
        here = str(request.url.replace(scheme="", netloc=""))
        drawing, undrawn = await _drawn(served, said["records"])
        linked = {
            field: (at(root, *opens), option)
            for field, opens, option in _links(verb)
            if " ".join(opens) in declared and granted(served, who, " ".join(opens))
        }
        back = back_to(here, root)
        kept = {  # what the next request may send again: none the server sets or no verb names
            name: values
            for name, values in given.items()
            if name in _fields(verb) and name not in SET_BY_THE_SERVER
        }
        shown = list_page(
            verb,
            said,
            offered(verb),
            kept,
            acting,
            back,
            root,
            about=await _about(served, declared, verb, who, given),
            drawing=drawing,
            undrawn=undrawn,
            linked=linked,
            choices={
                name: values
                for name, values in served.choices.items()
                if name != "workflow" or granted(served, who, "workflow list")
            },
            links=links,
            theme=served.theme,
        )
        return HTMLResponse(shown, status)

    return shown


def _unnamed(verb: Verb[Any], offers: Iterable[str], given: Given) -> list[str]:
    """The required options the verb takes in order that a page leaves unnamed, such as `run
    show`'s task: the page waits for them."""
    fields = verb.model.model_fields
    offered_here = set(offers)
    return [
        name
        for name in verb.positional
        if name in offered_here and name not in given and fields[name].is_required()
    ]


def _waiting(
    verb: Verb[Any], given: Given, where: Mapping[str, str], unnamed: Sequence[str]
) -> list[ErrorDetails]:
    """What the model refuses of the options a waiting page names over the verb's config, its
    defaults, bounds, and validators included, leaving out only that the `unnamed` ones are
    missing."""
    try:
        verb.model.model_validate(bindings(_bound(verb, given, where, None)), strict=True)
    except ValidationError as refused:
        return [
            error
            for error in refused.errors()
            if not (error["type"] == "missing" and tuple(error["loc"]) in {(n,) for n in unnamed})
        ]
    return []


async def _acted_on_page(
    verb: Verb[Any], served: Served, who: SignedIn, request: Request, root: str
) -> Response:
    """A page's selected or pasted records and its named options, as an act's input; an act that
    takes effect from a page of the system's own returns there."""
    sent: dict[str, list[str]] = {}

    async def read() -> tuple[Given, bytes]:
        try:
            sent.update(parse_qs((await request.body()).decode(), errors="strict"))
        except UnicodeDecodeError:
            raise BodyUnread(verb.name, "it is not UTF-8 text") from None
        sent_texts = [*sent.get("record", []), *sent.get("records", [])]
        lines = [line for text in sent_texts for line in text.split("\n") if line.strip()]
        if verb.reads is not None and isinstance(
            refused := records_in(verb.reads, lines), Refusal
        ):
            raise BodyUnread(verb.name, _text(refused))
        named = _given(
            (name, one) for name, values in sent.items() if name in offered(verb) for one in values
        )
        return named, b"".join(line.encode() + b"\n" for line in lines) if verb.reads else b""

    status, said = await answered_to(served, verb, who, read)
    links = _open_to(served, who)
    if status == 403:
        return HTMLResponse(
            refused_page(status, said, root, links=links, theme=served.theme), status
        )
    asked = next(iter(sent.get("back", [])), None)
    if asked is None or not any(_is_at(one, asked, root) for one in served.pages):
        back = back_to(asked, root)
    elif status == 200 and took_effect(said):
        return RedirectResponse(asked, 303)
    else:
        back = asked
    return HTMLResponse(
        result_page(verb, status, said, back, root, links=links, theme=served.theme), status
    )


def _is_at(one: Page, address: str, root: str) -> bool:
    """Whether the router serves `address` with the page `one`, under `root`. A page's path opens
    with a segment of its own, so an address it matches is on this host, whatever its query."""
    served_by, *_ = compile_path(one.path)
    under = rooted(root).removesuffix("/")
    path, _, _ = address.partition("?")
    return path.startswith(under) and served_by.match(path.removeprefix(under)) is not None


def took_effect(said: Mapping[str, Any]) -> bool:
    """Whether an act's answer is all a person needs to know of it: nothing refused, which a
    worker that failed to start is, and each record that says whether it took effect says it
    did. A decision another approver's beat says it did not, and the person sees the result
    page."""
    records = said["records"]
    return said["refused"] is None and all(r.get("took_effect", True) for r in records)


def _route(verb: Verb[Any], served: Served) -> Callable[[Request], Any]:
    async def answer(request: Request) -> JSONResponse:
        async def read() -> tuple[Given, bytes]:
            return _given(request.query_params.multi_items()), await request.body()

        status, said = await answered(served, verb, request, read)
        return JSONResponse(said, status_code=status)

    return answer


def _parameters(verb: Verb[Any]) -> list[dict[str, Any]]:
    """The query parameters of `verb`'s route, for its OpenAPI schema: each option of its model
    a request may set, with its help and its JSON schema, a list's items each a repeated name.
    An option that names a file is left out, since the server opens none, and the option that
    selects a verb's input is optional where the body may give the input instead."""
    shown = verb.model.model_json_schema()
    defined = shown.get("$defs", {})
    selector = _selector(verb)
    return [
        {
            "name": name,
            "in": "query",
            "required": name in shown.get("required", ()) and name != selector,
            "description": held["description"],
            "schema": _queried(
                _inlined({k: v for k, v in held.items() if k != "description"}, defined)
            ),
        }
        for name, held in shown["properties"].items()
        if name not in SET_BY_THE_SERVER and not _opens(verb, name)
    ]


def _request_body(verb: Verb[Any]) -> dict[str, Any]:
    """The body of `verb`'s route, for its OpenAPI schema: what a verb that reads records reads,
    in place of the input its selector names, or of the file it names; nothing for a verb that
    reads none."""
    if (selector := _selector(verb)) is None or verb.reads is None:
        return {}
    shown = verb.reads.model_json_schema()
    schema = _inlined(shown, shown.pop("$defs", {}))
    read = verb.reads.__name__
    if _opens(verb, selector):
        described = plain(t"The {read} the verb reads, as JSON, in place of a file.")
        body = {"required": True, "content": {"application/json": {"schema": schema}}}
    else:
        described = plain(
            t"The {read} records the verb reads, as JSON, one a line, in place of naming them "
            t"with {selector}."
        )
        body = {"required": False, "content": {"application/x-ndjson": {"schema": schema}}}
    return {"requestBody": body | {"description": described}}


def _discriminated(union: dict[str, Any], chosen: Mapping[str, Any], tag: str) -> dict[str, Any]:
    """An inlined union a discriminator selects among: each alternative requires the tag, as the
    model reads it, and the mapping, whose values name definitions, is dropped."""
    alternatives = [
        one | {"required": [*dict.fromkeys([*one.get("required", ()), tag])]}
        for one in union.get("oneOf", ())
    ]
    held = {key: value for key, value in chosen.items() if key != "mapping"}
    return union | {"oneOf": alternatives, "discriminator": held}


def _opens(verb: Verb[Any], name: str) -> bool:
    """Whether `verb`'s option `name` names a file the command line opens."""
    return verb.model.model_fields[name].annotation is FileName


def _selector(verb: Verb[Any]) -> str | None:
    """The option that names the input of a verb that reads records, which a body may give."""
    return verb.positional[0] if verb.reads is not None and verb.positional else None


def _queried(schema: dict[str, Any]) -> dict[str, Any]:
    """An option's schema as a query gives it: a query cannot send a null, so an optional option
    is one a request leaves out."""
    match schema:
        case {"anyOf": [*alternatives], **beside}:
            sent = [one for one in alternatives if one != {"type": "null"}]
            return beside | sent[0] if len(sent) == 1 else beside | {"anyOf": sent}
        case _:
            return schema


def _inlined(schema: Any, defined: Mapping[str, Any], within: tuple[str, ...] = ()) -> Any:
    """`schema` with each reference to one of the model's definitions replaced by the
    definition, with what the reference states beside it, so a schema stands alone. A
    definition that contains itself is left open where it recurs, as any JSON."""
    match schema:
        case {"$ref": str(ref), **beside}:
            name = ref.rpartition("/")[2]
            held = {} if name in within else _inlined(defined[name], defined, (*within, name))
            return held | _inlined(beside, defined, within)
        case {"discriminator": {"mapping": dict(), "propertyName": str(tag)} as chosen, **beside}:
            return _discriminated(_inlined(beside, defined, within), chosen, tag)
        case dict():
            return {key: _inlined(value, defined, within) for key, value in schema.items()}
        case list():
            return [_inlined(value, defined, within) for value in schema]
        case _:
            return schema


def _given(named: Iterable[tuple[str, str]]) -> Given:
    """A request's names and values as its options. A page's form sends each control it holds, so
    a page leaves out the empty values first: a control left empty names nothing."""
    given: Given = {}
    for name, value in named:
        given.setdefault(name, []).append(value)
    return given


def _body(verb: Verb[Any], raw: bytes, given: Given) -> str:
    """The request's body as the verb's input, named `-` in `given`, or empty when it has none.
    A verb that reads a file takes it only as the body, since the server opens none."""
    selector = _selector(verb)
    if selector is not None and _opens(verb, selector) and (selector in given or not raw):
        raise BodyUnread(verb.name, "the server opens no file, so the body is its input")
    if not raw:
        return ""
    if verb.reads is None or not verb.positional:
        raise BodyUnread(verb.name, "it reads no records")
    (selector, *_) = verb.positional
    if selector in given:
        raise BodyUnread(verb.name, "the query names its input")
    try:
        text = raw.decode()
    except UnicodeDecodeError:
        raise BodyUnread(verb.name, "it is not UTF-8 text") from None
    given[selector] = ["-"]
    return text


def _fields(verb: Verb[Any]) -> tuple[str, ...]:
    """The verb's options, in the order its model declares them, which a page's form keeps."""
    return tuple(verb.model.model_fields)


def _chosen(
    verb: Verb[Any], given: Mapping[str, Sequence[str]], where: Mapping[str, str], by: str | None
) -> BaseModel:
    """The verb's model from the request's options, over the server's store and queue, and `by`."""
    return cfg.resolve(_bound(verb, given, where, by), verb.model)


def _bound(
    verb: Verb[Any], given: Mapping[str, Sequence[str]], where: Mapping[str, str], by: str | None
) -> cfg.Config:
    """The verb's config with the request's options bound over it, each read and checked, before
    the model is resolved from it."""
    if named := [name for name in given if name in SET_BY_THE_SERVER]:
        raise ServerSets(named)
    found: dict[str, Any] = {
        name: _read(verb.config, name, values) for name, values in given.items()
    }
    found |= {name: value for name, value in where.items() if name in _fields(verb)}
    if by is not None:
        found["by"] = by
    return over_bindings(verb.config, found, layer="request")


def _read(config: cfg.Config, name: str, values: Sequence[str]) -> Any:
    """An option's values, decoded: a list's each at its items' schema, and any other option's one
    value at its declared schema, or a new family member's at the family's member schema. An
    unknown option's are left as given, for `over_bindings` to refuse.

    Raises `GivenTwice` for an option that holds one value, given more than once."""
    at = path(name)
    if (schema := declared_at(config, at)) is None:
        return list(values)
    listed = schema.inner if isinstance(schema, Optional) else schema
    if isinstance(listed, ListOf):
        return [_sent(at, listed.item, raw) for raw in values]
    if len(values) > 1:
        raise GivenTwice(name)
    (raw,) = values
    return _sent(at, schema, raw)


def _sent(at: Path, schema: Schema, raw: str) -> Any:
    """One value a query sends, decoded at `schema`. A query leaves an option out to give it no
    value, so an explicit null is refused, as the schema the route publishes says."""
    if (value := decoded(at, schema, raw)) is None:
        raise Mistyped(at, schema, raw)
    return value


def _granted(grants: Grants, signed_in: SignedIn, verb: str) -> bool:
    """Whether a role `signed_in` holds grants `verb`."""
    return any(verb in grants.get(role, ()) for role in signed_in.roles)


def _answered(said: Said) -> tuple[list[Any], str | None]:
    """A verb's records as JSON, and its refusal's text, if it refused."""
    match said:
        case Records(found=found, refused=refused):
            listed = [found] if isinstance(found, BaseModel) else list(found)
            records = [one.model_dump(mode="json") for one in listed]
            return records, None if refused is None else _text(refused)
        case Refusal() as refused:
            return [], _text(refused)
        case BaseModel() as found:
            return [found.model_dump(mode="json")], None
        case Report(text=text):
            return [{"kind": "report", "text": str(_rendered(text))}], None
        case int() | None:
            return [], None
        case unreachable:
            assert_never(unreachable)


def _text(refused: Refusal) -> str:
    return str(_rendered(refused.text))


def _rendered(text: Any) -> str:
    return text if isinstance(text, str) else markdown(text)
