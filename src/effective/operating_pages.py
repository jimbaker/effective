"""The operating pages: the operating verbs as HTML, for a person in a browser.

A list verb is a table of its records, filtered by a form of the verb's options. An acting verb
whose input is records of the kind a table shows is a button under the table, with its own
options beside it; the rows checked off are its input, as the records `jq` would select from the
list are its input on the command line. An acting verb whose input is no such table's is a form of
its options, its records pasted as JSON lines. The act's records are the result. When
an act on a page's records is refused, most often another person, or a worker, has moved them on
since the page was rendered, so the result says to reload it.

These are pure functions of a verb and its answer. The routes that serve them answer every verb
through the same admission as the JSON routes (`effective.operating_api.answered_to`), so a page
shows only what the person's roles grant. Text from the store is escaped as text, never spliced
as markup: every value goes through `tdom`'s interpolation.
"""

import json
import re
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import PurePosixPath
from posixpath import join
from string.templatelib import Template
from typing import Any, get_origin
from urllib.parse import urlencode, urlsplit, urlunsplit

from pydantic import TypeAdapter
from tdom import Markup, html

from effective import navigation
from effective.display import Display
from effective.graph.layout import Geometry, LayoutGraph, prepare, to_svg
from effective.graph.selection import Mark
from effective.graph.view import Edge, Node, RunGraph
from effective.markdown import plain
from effective.navigation import (
    INDEX,
    App,
    Heading,
    Place,
    Record,
    Section,
    bar,
    in_bar,
    label,
    links,
    opened,
    sections,
    sentence,
    trail,
)
from effective.operating import Verb
from effective.theme import EFFECTIVE, Theme, compact, script_version, stylesheets

PAGES = "view"
"""Where the pages are served, under the API's own root; the index is `view/index`."""

GRAPHED = "run graph"
"""The verb whose answer a run's page draws."""

type Layout = Callable[[LayoutGraph], Geometry]
"""Where a page's graph is drawn: the layout engine behind `effective.graph.layout`'s seam, such
as the pinned elkjs (`effective.graph.layout.elkjs.layout`). An engine that cannot lay a graph
out raises a `RuntimeError` (`ElkLayoutError`), an `OSError` (no worker, or one that timed out),
or a `ValueError` (`LayoutError`), and the page shows its records without the drawing."""


def drawn(
    graph: RunGraph,
    layout: Layout,
    marks: Mapping[str, Mark],
    links: Mapping[str, Mapping[str, str]],
) -> str:
    """`graph` laid out by `layout` from top to bottom, since a run's ops follow one another and a
    page scrolls down, and drawn as SVG with its `marks` and `links`
    (`effective.graph.layout.to_svg`), which escapes the text it holds."""
    laid = prepare(graph, direction="DOWN")
    return to_svg(laid, layout(laid), marks=marks, links=links)


def graph_of(records: Sequence[Mapping[str, Any]]) -> RunGraph | None:
    """The graph a graph verb's records describe: its graph record's fields with the nodes and
    edges of its node and edge records, or `None` for records that hold no graph."""
    graphs = [_GRAPH.validate_python(r["graph"]) for r in records if r.get("kind") == "graph"]
    if len(graphs) != 1:
        return None
    nodes = tuple(_NODE.validate_python(r["node"]) for r in records if r.get("kind") == "node")
    edges = tuple(_EDGE.validate_python(r["edge"]) for r in records if r.get("kind") == "edge")
    return replace(graphs[0], nodes=nodes, edges=edges)


_GRAPH = TypeAdapter(RunGraph)
_NODE = TypeAdapter(Node)
_EDGE = TypeAdapter(Edge)

SCRIPT = "pages.js"
"""Where the pages' script is served, beside them."""

HTMX_CONFIG = json.dumps(
    {
        "allowEval": False,
        "historyCacheSize": 0,
        "includeIndicatorStyles": False,
        "refreshOnHistoryMiss": True,
        "responseHandling": [{"code": "204", "swap": False}, {"code": "...", "swap": True}],
        "scrollIntoViewOnBoost": False,
    }
)
"""htmx's settings: every page answered is shown, a refusal's among them; the page stays where it
was scrolled to; and htmx keeps no page in its history cache, so going back reads one again."""


@dataclass(frozen=True)
class Shared:
    """The server an app shares with others, as one person sees it: the `root` it is served under,
    its `theme`, the `apps` they may open, and the path and the name of the app whose page this is
    (`here` and `name`, both empty for a page of the server's own)."""

    root: str
    theme: Theme
    apps: Sequence[App]
    here: str = ""
    name: str = ""


@dataclass(frozen=True)
class Shell:
    """What surrounds the pages one request is answered with: the `root` they are served under, the
    system's `theme`, and, for a person who is logged in, the path and title of each of the
    system's own pages they may open (`links`), their name (`who`), the path that logs them out
    (`logout`, on a host that serves one), and the verbs they are `granted`, from which
    `effective.navigation` says where else they can go. `display` is how their browser has the
    pages drawn. `shared` is the server the app shares with others, which then serves the
    logout."""

    root: str = ""
    theme: Theme = EFFECTIVE
    links: Sequence[tuple[str, str]] = ()
    who: str | None = None
    logout: str | None = None
    granted: Sequence[Verb[Any]] = ()
    display: Display = field(default_factory=Display)
    shared: Shared | None = None


def page(
    title: str,
    body: Template,
    shell: Shell,
    *,
    style: str = "",
    current: str | None = None,
    scripted: bool = False,
    heading: Heading | None = None,
    told: str | None = None,
) -> str:
    """A page in its `shell`: a header with the places every page leads to, the title and `body`,
    and the `theme`'s footer, in the theme's style and then the page's own. `heading` gives the
    places above and beside the title, and the names that the browser's title for the page puts
    before the app's (`effective.navigation.trail`). `current` is the path of the system's page
    shown; such a page, and one that is `scripted`, loads the script (`effective.theme`). `told` is
    what became of the act that led here, said above the body.

    `main` says where a form that carries `hx-boost="true"` shows its answer: in place of the
    page's content, at the same scroll position, one form at a time."""
    root, theme = shell.root, shell.theme
    footer = t"<footer>{theme.footer}</footer>" if theme.footer else ""
    note = "" if told is None else t'<p class="note done" data-told>{told}</p>'
    display = shell.display
    close = (
        theme.compact and current is None
        if display.density is None
        else display.density == "compact"
    )
    scheme = (
        ""
        if display.scheme is None
        else plain(t":root, body {{ color-scheme: {display.scheme} !important; }}")
    )
    styles = [
        t"<style>{Markup(css)}</style>"
        for css in (*stylesheets(), compact() if close else "", theme.style, style, scheme)
        if css
    ]
    return str(
        html(t"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_told_apart(title, shell, heading)}</title>
{styles}{_scripted(root) if scripted or current is not None else ""}</head>
<body><header>{_header(shell, current, heading)}</header>
<main tabindex="-1" hx-target="this" hx-select="main" hx-swap="outerHTML" hx-push-url="false"
 hx-sync="this:drop">{_above(root, heading)}<h1>{title}</h1>{_beside(root, heading)}
{note}{body}</main>
{footer}</body>
</html>""")
    )


def _told_apart(title: str, shell: Shell, heading: Heading | None) -> str:
    """What a browser calls the page: its title and the places above it. Two pages of one list,
    filtered in two ways, are called the same."""
    names = (title,) if heading is None else trail(heading)
    app = "" if shell.shared is None else shell.shared.name
    return ", ".join(dict.fromkeys((*names, app or shell.theme.name)))


def _header(shell: Shell, current: str | None, heading: Heading | None) -> Template:
    """What stands over every page: the system's name, which leads to its first page, the places
    every page leads to, and who is logged in. For a person who may open several apps of a shared
    server, that server's name and the apps are in a row above the places."""
    root, theme, shared = shell.root, shell.theme, shell.shared
    places = _bar(shell, current, heading)
    if shared is None or len(shared.apps) < 2:
        home = rooted(root) if "/" in {path for path, _ in shell.links} else at(root, INDEX)
        return t"<div>{_home(home, theme)}{places}{_who(shell)}</div>"
    apps = [
        _to(
            rooted(rooted(shared.root, one.path)),
            one.name,
            "true" if one.path == shared.here else None,
        )
        for one in shared.apps
    ]
    return t"""<div>{_home(rooted(shared.root), shared.theme)}
<nav aria-label="Apps">{apps}</nav>{_who(shell)}</div>{t"<div>{places}</div>" if places else ""}"""


def _home(to: str, theme: Theme) -> Template:
    return t'<a class="home" href={to}>{theme.logo or ""}{theme.name}</a>'


def _bar(shell: Shell, current: str | None, heading: Heading | None) -> Template | str:
    places = _places(shell, current, heading)
    return t'<nav aria-label="Main">{places}</nav>' if places else ""


def _places(shell: Shell, current: str | None, heading: Heading | None) -> list[Template]:
    """The places every page leads to: the system's own pages, then those of
    `effective.navigation.bar`."""
    listed, how = _marked(current, [path for path, _ in shell.links])
    own = [
        _to(rooted(shell.root, path.lstrip("/")), name, how if path == listed else None)
        for path, name in shell.links
    ]
    places = bar(shell.granted)
    under = None if heading is None else in_bar(places, heading.noun)
    rest = [
        _to(address(shell.root, one), one.name, "true" if one == under else None) for one in places
    ]
    return [*own, *rest]


def _above(root: str, heading: Heading | None) -> Template | str:
    if heading is None or heading.above is None:
        return ""
    return t'<p class="above"><a href={address(root, heading.above)}>{heading.above.name}</a></p>'


def _beside(root: str, heading: Heading | None) -> Template | str:
    """The places beside a page, when there are two or more, with the page's own marked."""
    if heading is None or len(heading.beside) < 2:
        return ""
    links = [
        t"""<a href={address(root, one)} class={"act" if one.acts else None}
        aria-current={"page" if one.verb == heading.verb else None}>{one.name}</a> """
        for one in heading.beside
    ]
    return t'<nav class="beside" aria-label={heading.title}>{links}</nav>'


def address(root: str, place: Place) -> str:
    """The address of a place, under the API's `root`."""
    return urlunsplit(("", "", at(root, *place.verb.split()), urlencode(place.asked), ""))


def _who(shell: Shell) -> Template | str:
    """A link to how the pages are drawn and, once someone has logged in, their name, beside a
    button that logs them out on a host that serves a logout."""
    drawn_how = t"<a href={at(shell.root, DISPLAY)}>Display</a>"
    if shell.who is None:
        return t'<div class="who">{drawn_how}</div>'
    button = t"<button>Logout</button>"
    root = shell.root if shell.shared is None else shell.shared.root
    out = (
        ""
        if shell.logout is None
        else t'<form method="post" action={rooted(root, shell.logout)}>{button}</form>'
    )
    return t'<div class="who">{drawn_how}<span>{shell.who}</span>{out}</div>'


DISPLAY = "display"
"""Where a person says how the pages are drawn, beside them."""

SETTINGS: Mapping[str, tuple[str, Mapping[str, str]]] = {
    "first": ("A run's graph", {"drawing": "Drawing first", "table": "Table first"}),
    "updates": (
        "While work goes on",
        {"itself": "Update the page by itself", "asked": "Update when I ask"},
    ),
    "density": (
        "Spacing",
        {"": "As each page is set", "comfortable": "Comfortable", "compact": "Compact"},
    ),
    "scheme": ("Colors", {"": "As my browser is set", "light": "Light", "dark": "Dark"}),
}
"""How the page of settings words each one (`effective.display`): what it is about, and its
choices, the first of which stands until a person chooses."""


def display_page(shell: Shell, *, kept: bool = False) -> str:
    """The settings of `effective.display` as a form, with what this browser holds chosen; `kept`
    says that they have just been saved."""
    groups = [
        t"<fieldset><legend>{about}</legend>{_setting(name, offered, shell.display)}</fieldset>"
        for name, (about, offered) in SETTINGS.items()
    ]
    said = t'<p class="note" role="status" data-saved>Saved in this browser.</p>' if kept else ""
    return page(
        "Display",
        t"""{said}<form method="post" class="display">{groups}<p><button>Save</button></p></form>
        <p class="empty">This browser keeps these settings after you log out.</p>""",
        shell,
        scripted=kept,
    )


def _setting(name: str, offered: Mapping[str, str], display: Display) -> list[Template]:
    held = getattr(display, name) or next(iter(offered))
    return [
        t"""<label><input type="radio" name={name} value={value} checked={value == held}>
        {words}</label>"""
        for value, words in offered.items()
    ]


def login_page(people: Mapping[str, Sequence[str]], action: str, shell: Shell) -> str:
    """The login of a server that asks for no password: each of `people`, with their roles, as a
    button that posts their name to `action`."""
    choices = [
        t"""<button name="name" value={name}><b>{name}</b>
        <span>{[t"<span>{role}</span> " for role in roles]}</span></button>"""
        for name, roles in people.items()
    ]
    return page(
        "Login",
        t"""<form method="post" action={action} class="people">{choices}</form>
        <p class="empty">No password is needed: only this computer can open these pages.</p>""",
        shell,
    )


def logout_page(shell: Shell, login: str) -> str:
    """A Logout button for a person who is logged in, and otherwise a link to `login`."""
    if shell.who is None or shell.logout is None:
        button = t'<p><a class="button" href={login}>Login</a></p>'
        return page("Logged out", button, shell)
    return page(
        "Logout",
        t"""<form method="post" action={rooted(shell.root, shell.logout)}>
        <p>You are logged in as {shell.who}.</p><p><button>Logout</button></p></form>""",
        shell,
    )


def _scripted(root: str) -> Template:
    source = urlunsplit(("", "", at(root, SCRIPT), urlencode({"v": script_version()}), ""))
    return t"""<meta name="htmx-config" content={HTMX_CONFIG}>
<script defer src={source}></script>"""


def _to(href: str, name: str, marked: str | None) -> Template:
    return t"<a href={href} aria-current={marked}>{name}</a> "


def _marked(current: str | None, paths: Sequence[str]) -> tuple[str | None, str]:
    """The path in the header to mark for the page `current`, and how: as that page, or as the
    page it is listed on (`/receipts` for `/receipts/{id}`)."""
    if current is None or current in paths:
        return current, "page"
    return PurePosixPath(current).parent.as_posix(), "true"


def _section(root: str, one: Section) -> Template:
    """A section of Admin: its name, what its first place holds, and a link to each place. The name
    is itself the link to a first place that shares it."""
    first, *more = one.places
    rest = more if first.name == one.name else one.places
    name = one.name if rest is one.places else t"<a href={address(root, first)}>{one.name}</a>"
    others = [t"<a href={address(root, place)}>{place.name}</a> " for place in rest]
    return t"<li><h2>{name}</h2><p>{one.about}</p>{others}</li>"


def index_page(shell: Shell) -> str:
    """Admin: a section for each noun the person's roles open, or a line saying they open none."""
    held = [_section(shell.root, one) for one in sections(shell.granted)]
    body = (
        t'<ul class="sections">{held}</ul>'
        if held
        else t'<p class="empty">Your roles do not open anything here.</p>'
    )
    return page("Admin", body, shell, heading=Heading("Admin"))


def apps_page(apps: Sequence[tuple[App, Shell]], shell: Shell) -> str:
    """The first page of a server that several apps share: each app a person may open, with the
    places its own bar leads them to, as the `Shell` of its pages has them."""
    held = [
        t"""<li><h2><a href={rooted(within.root)}>{app.name}</a></h2>
        {t"<p>{app.about}</p>" if app.about else ""}{_places(within, None, None)}</li>"""
        for app, within in apps
    ]
    body = (
        t'<ul class="sections">{held}</ul>'
        if held
        else t'<p class="empty">Your roles do not open anything here.</p>'
    )
    return page("Apps", body, shell)


def list_page(
    verb: Verb[Any],
    said: Mapping[str, Any],
    filters: Sequence[str],
    given: Mapping[str, Sequence[str]],
    acting: Sequence[tuple[Verb[Any], Sequence[str]]],
    back: str,
    shell: Shell,
    *,
    heading: Heading,
    choices: Mapping[str, Sequence[str]] | None = None,
) -> str:
    """What a reading verb answered, under a form of its `filters`:

    | the page                                | it shows                                      |
    |-----------------------------------------|-----------------------------------------------|
    | about one thing, still to be named      | the form, which asks for the id               |
    | of records that the verbs in `acting`   | a table with a box on each row, over a button |
    | read                                    | for each act                                  |
    | about one thing, which one record tells | the record, a row for each field              |
    | any other                               | a table, or that there is nothing to show     |

    `choices` holds the values of a filter that has a menu. The form keeps, as hidden fields, what
    `given` holds beside the filters, among them the id of the thing the page is about."""
    records = said["records"]
    ids = {one.option for one in opened(shell.granted, verb.noun) if one.verb == verb.name}
    known = bool(ids & set(given)) and said.get("refused") is None
    asking = [name for name in filters if not (known and name in ids)]
    fields = _fields(verb, asking, given, choices or {})
    kept = [
        t'<input type="hidden" name={name} value={value}>'
        for name, values in given.items()
        if name not in asking
        for value in values
    ]
    unnamed = bool(ids & set(asking))
    button = "Open" if unnamed else "Filter" if verb.verb == "list" else "Show"
    form = t"""<form method="get"><fieldset>{kept}{fields}
    <button>{button}</button></fieldset></form>"""
    selectable = bool(acting) and bool(records)
    if known and len(records) == 1 and not selectable:
        table = _facts(records[0])
    elif not records and unnamed:
        table = t""
    else:
        table = _table(records, selectable, verb, shell)
    body = t"""{form if asking else ""}{_refusal(said, back, stale=False)}
    <form method="post"><input type="hidden" name="back" value={back}>{table}
    {_actions(acting, shell) if selectable else ""}</form>"""
    return page(heading.title, body, shell, heading=heading)


def _fields(
    verb: Verb[Any],
    names: Sequence[str],
    given: Mapping[str, Sequence[str]],
    choices: Mapping[str, Sequence[str]],
) -> list[Template]:
    """The controls of each option, a menu where `choices` holds its values and a field otherwise:
    one for each value `given` gives it, and an empty one for an option that has none yet or takes
    several."""
    several = {
        name
        for name, option in verb.model.model_fields.items()
        if get_origin(option.annotation) in (list, tuple)
    }
    return [
        _menu(name, value, choices[name]) if name in choices else _field(name, value)
        for name in names
        for value in (
            *given.get(name, ()),
            *([""] if name in several or not given.get(name) else []),
        )
    ]


CHOOSING = "data-choosing"
"""The name a form sends when it offers rows to act on, so that one sent with none is told apart
from a form that was left empty. No option of a verb can have it, since it is no Python name."""


def _actions(acting: Sequence[tuple[Verb[Any], Sequence[str]]], shell: Shell) -> Template:
    """The options the acts take, over a button for each act on the rows checked off."""
    shared = dict.fromkeys(name for _, options in acting for name in options)
    buttons = [
        t"""<p><button formaction={_at(shell.root, act)}>{act.verb.capitalize()}</button>
        {_sentence(act.about)}</p>"""
        for act, _ in acting
    ]
    return t"""<input type="hidden" name={CHOOSING} value="1">
    <fieldset>{[_field(name, "") for name in shared]}{buttons}</fieldset>"""


def _sentence(about: str) -> str:
    return plain(t"{sentence(about)}.")


def form_page(
    verb: Verb[Any],
    offered: Sequence[str],
    given: Mapping[str, Sequence[str]],
    shell: Shell,
    *,
    heading: Heading,
    choices: Mapping[str, Sequence[str]] | None = None,
) -> str:
    """An acting verb as a form: a field for each of its `offered` options, and, for a verb that
    reads records, a box to paste them in, folded when the form has fields. An option `given` holds
    is shown and cannot be changed, so that the form acts on what the page was opened for."""
    lines = t"""<label>Records, one JSON object a line
    <textarea name="records"></textarea></label>"""
    pasted = t"" if verb.reads is None else lines
    if verb.reads is not None and offered:
        pasted = t"<details><summary>Or paste records</summary>{lines}</details>"
    fixed = [_field(name, value, fixed=True) for name in offered for value in given.get(name, ())]
    asking = [name for name in offered if name not in given]
    body = t"""<p>{_sentence(verb.about)}</p><form method="post">
    <input type="hidden" name="back" value={_at(shell.root, verb)}>
    <fieldset>{fixed}{_fields(verb, asking, {}, choices or {})}{pasted}
    <button>{label(verb)}</button></fieldset></form>"""
    return page(heading.title, body, shell, heading=heading)


def result_page(
    verb: Verb[Any],
    status: int,
    said: Mapping[str, Any],
    back: str,
    shell: Shell,
    *,
    acting: Sequence[tuple[Verb[Any], Sequence[str]]] = (),
) -> str:
    """What an act answered: its records and its refusal, whichever it has, a button for each verb
    in `acting` that reads those records, which start checked, and a link back to where the act was
    sent from."""
    records = said["records"]
    going_on = bool(acting) and bool(records)
    table = _table(records, going_on, verb, shell, checked=True)
    stale = status == 409 and back != _at(shell.root, verb)  # the verb's own form shows no records
    body = t"""{_refusal(said, back, stale=stale)}
    <form method="post">{table}{_actions(acting, shell) if going_on else ""}</form>
    <p><a href={back} data-cancel>Back</a></p>"""
    heading = replace(navigation.heading(shell.granted, verb, None), title=label(verb), beside=())
    return page(heading.title, body, shell, heading=heading)


CONFIRMED = "data-confirmed"
"""The name a decision is sent with once a person confirms it, with their own as its value, since
someone else may have logged in to the browser meanwhile. No verb's option can have it."""


def confirm_page(
    verb: Verb[Any],
    act: str,
    on: str,
    requests: Sequence[str],
    options: Mapping[str, Sequence[str]],
    sent: Mapping[str, Sequence[str]],
    back: str,
    shell: Shell,
) -> str:
    """What an act will do, before it is done: the `act` and what it is `on`, in words, each of the
    `requests` it answers, and the `options` the person gave it. Its button sends all they `sent`
    again, confirmed. The pages' script shows it over the page it was asked from, and a browser
    without scripts as a page."""
    several = plain(t"these {navigation.plural(on).lower()}")
    title = plain(t"{act} {several if len(requests) > 1 else plain(t'this {on}')}?")
    given = [
        plain(t"{_words(name)}: {value}")
        for name, values in options.items()
        for value in values
        if value
    ]
    held = [(name, one) for name, values in sent.items() if name != CONFIRMED for one in values]
    listed = t"<ul>{[t'<li>{one}</li>' for one in requests]}</ul>" if requests else ""
    body = t"""{listed}
    {[t"<p>{one}</p>" for one in given]}<p>You are {shell.who}. Nothing is decided yet.</p>
    <form method="post" action={_at(shell.root, verb)} data-confirm>
    {[t'<input type="hidden" name={name} value={value}>' for name, value in held]}
    <input type="hidden" name={CONFIRMED} value={shell.who}>
    <button>{act}</button> <a class="button" href={back} data-cancel>Go back</a></form>"""
    heading = replace(navigation.heading(shell.granted, verb, None), title=title, beside=())
    return page(title, body, shell, heading=heading)


def refused_page(
    status: int,
    said: Mapping[str, Any],
    shell: Shell,
    signin: str | None = None,
) -> str:
    """Why a request was refused, titled by its `status`: Login for a 401, with a link to `signin`
    where the host serves a login, Not found for a 404, and Not permitted for any other."""
    title = {401: "Login", 404: "Not found"}.get(status, "Not permitted")
    signing_in = (
        t'<p><a class="button" href={signin}>Login</a></p>'
        if status == 401 and signin is not None
        else ""
    )
    return page(
        title,
        t'<p class="note refused">{said["refused"]}</p>{signing_in}',
        shell,
    )


def back_to(asked: str | None, root: str) -> str:
    """Where a result links back to: the page `asked` names, when it is one of these pages, else
    the index. A path with an escape (`%`), a backslash, or a `..` segment is refused, since a
    browser resolves each of them to a path the check did not see."""
    home = at(root, "index")
    if asked is None:
        return home
    try:
        split = urlsplit(asked)
    except ValueError:
        return home
    path = PurePosixPath(split.path)
    pages = PurePosixPath("/", root.lstrip("/"), PAGES)
    escapes = "\\" in asked or "%" in split.path or ".." in path.parts
    if split.scheme or split.netloc or escapes or not path.is_relative_to(pages):
        return home
    return asked


def rooted(root: str, *names: str) -> str:
    """The path `names` name under the API's `root`, such as its sign-in's; with no name, the root
    itself, which ends in `/`, since an application mounted at `/office` is at `/office/`."""
    named = PurePosixPath("/", root.lstrip("/"), *names).as_posix()
    return named if any(names) else join(named, "")


def at(root: str, *names: str) -> str:
    """The path of the page `names` names, under the API's `root`."""
    return PurePosixPath("/", root.lstrip("/"), PAGES, *names).as_posix()


def _at(root: str, verb: Verb[Any]) -> str:
    return at(root, verb.noun, verb.verb)


def _words(name: str) -> str:
    """An option's or a field's name as a person reads it: `waiting_on` is Waiting on."""
    return name.replace("_", " ").capitalize()


def _field(name: str, value: str, *, fixed: bool = False) -> Template:
    return t"""<label>{_words(name)}
    <input type="text" name={name} value={value} readonly={fixed}></label>"""


def _menu(name: str, value: str, choices: Sequence[str]) -> Template:
    """A menu of `choices` and of none, with `value` chosen, kept on the menu when it is not among
    them, since the page shown was asked for with it."""
    offered = dict.fromkeys(["", *choices, value])
    options = [t"<option value={one} selected={one == value}>{one}</option>" for one in offered]
    return t"<label>{_words(name)} <select name={name}>{options}</select></label>"


def _table(
    records: Sequence[Record],
    selectable: bool,
    verb: Verb[Any],
    shell: Shell,
    *,
    checked: bool = False,
) -> Template:
    """The records `verb` answered, a row each, in the columns `_columns` gives. A field with a
    place in `effective.navigation.links` is a link (`_opened`). A `selectable` row carries its
    record in a box, which starts `checked` or not."""
    if not records:
        return t'<p class="empty">Nothing to show.</p>'
    columns = _columns(records)
    head = [t"<th>{_words(name)}</th>" for name in columns]
    rows = []
    for record, name in zip(records, _called(records), strict=True):
        places = links(shell.granted, verb, record)
        cells = [
            t"<td>{_opened(record[name], places.get(name), shell.root)}</td>"
            if name in record
            else t"<td></td>"
            for name in columns
        ]
        rows.append(t"<tr>{_box(record, name, checked) if selectable else ''}{cells}</tr>")
    choose = t'<th><span class="unseen">Choose</span></th>'
    return t"""<div class="rows"><table>
    <thead><tr>{choose if selectable else ""}{head}</tr></thead>
    <tbody>{rows}</tbody></table></div>"""


def _box(record: Record, name: str, checked: bool) -> Template:
    box = {
        "type": "checkbox",
        "name": "record",
        "value": json.dumps(record),
        "checked": checked,
        "aria-label": name,
    }
    return t"<td><input {box}></td>"


def _called(records: Sequence[Record]) -> list[str]:
    """What each row of a table goes by, so that no two go by the same. Its name is its record's
    summary, or its id where it has no summary. By the first of these that holds, it goes by:

    | the row's name                                   | what it goes by                      |
    |--------------------------------------------------|--------------------------------------|
    | is no other row's                                | the name                             |
    | with its id after it, is what no other goes by   | that                                 |
    | is empty, or is any other                        | what it has, then the row's number   |"""
    ids = [
        _first_said(record, ("task_id", "run_id", "id", "name", "workflow")) for record in records
    ]
    summaries = [_first_said(record, ("summary",)) for record in records]
    names = [summary or held for summary, held in zip(summaries, ids, strict=True)]
    alike = Counter(names)
    names = [
        plain(t"{name}, {held}") if alike[name] > 1 and held not in ("", name) else name
        for name, held in zip(names, ids, strict=True)
    ]
    alike = Counter(names)
    return [
        name if name and alike[name] == 1 else plain(t"{name}, row {at}").removeprefix(", ")
        for at, name in enumerate(names, 1)
    ]


def _first_said(record: Record, fields: Sequence[str]) -> str:
    """The first of a record's `fields` that says anything, or an empty string."""
    said = (_shown(record[field]).strip() for field in fields if record.get(field))
    return next(filter(None, said), "")


def _facts(record: Record) -> Template:
    """One record, a row for each field `_columns` gives."""
    rows = [
        t"<tr><th>{_words(name)}</th><td>{cell(record[name])}</td></tr>"
        for name in _columns([record])
    ]
    return t'<div class="rows"><table class="about"><tbody>{rows}</tbody></table></div>'


def _columns(records: Sequence[Record]) -> list[str]:
    """The fields a table shows, `summary` first and the rest in the records' order. By the first
    of these that holds:

    | the field                 | shown                                              |
    |---------------------------|----------------------------------------------------|
    | one that no record fills  | never                                              |
    | `kind`                    | where the records are of several kinds             |
    | `run_id`                  | where some record's differs from its `task_id`     |
    | any other                 | always                                             |"""
    filled = dict.fromkeys(
        name for record in records for name, value in record.items() if value is not None
    )
    kinds = {record.get("kind") for record in records}
    same_ids = all(record.get("run_id") == record.get("task_id") for record in records)
    silent = {"kind": len(kinds) == 1, "run_id": same_ids}
    told = [name for name in filled if not silent.get(name, False)]
    return sorted(told, key=lambda name: name != "summary")


def _opened(value: Any, place: Place | None, root: str) -> Template | str:
    """A value as a cell: a link when it has a `place` and fits a line, and otherwise as `cell`
    draws it."""
    folds = isinstance(value, str) and _folded_under(value) is not None
    if place is None or value is None or folds:
        return cell(value)
    return t"<a href={address(root, place)}>{broken(_shown(value))}</a>"


BRIEF = 40
"""The most characters of a structured value a cell shows before it folds the rest away."""

LINE = 160
"""The most characters of one line of text a cell shows before it folds the rest away."""


def cell(value: Any) -> Template | str:
    """A record's value as a cell:

    | the value                                 | the cell                                |
    |-------------------------------------------|-----------------------------------------|
    | structured, and longer than `BRIEF`       | its opening, which unfolds to the whole |
    | text of several lines that are not blank, | the last of them, cut at `LINE`, which  |
    | or of one longer than `LINE`              | unfolds to the whole                    |
    | any other                                 | the whole                               |
    """
    if isinstance(value, dict | list) and len(shown := _shown(value)) > BRIEF:
        whole = json.dumps(value, indent=2)
        return t"<details><summary>{shown[:BRIEF]}…</summary><pre>{whole}</pre></details>"
    if isinstance(value, str) and (folded := _folded_under(value)) is not None:
        summary, cut = folded
        opening = t"{broken(summary)}{'…' if cut else ''}"
        return t"<details><summary><span>{opening}</span></summary><pre>{value}</pre></details>"
    return t"{broken(_shown(value))}"


def _folded_under(text: str) -> tuple[str, bool] | None:
    """What a cell shows of `text` while it is folded, its last line that is not blank, and
    whether that line is cut short at `LINE`; None when that line is all of it and fits."""
    lines = [stripped for line in text.splitlines() if (stripped := line.strip())]
    if not lines:
        return None
    last, cut = lines[-1][:LINE], len(lines[-1]) > LINE
    return (last, cut) if cut or len(lines) > 1 else None


TOKEN = 16
"""The most characters a word in a cell holds before the page may break it anywhere, so a long id
or event fits its column while the words around it stay whole."""


def broken(text: str) -> list[Template | str]:
    """`text`, each word in it longer than `TOKEN` marked as a token the page may break
    anywhere, and the rest left as it is."""
    return [
        t'<span class="token">{part}</span>' if len(part) > TOKEN else part
        for part in re.split(r"(\s+)", text)
    ]


def _shown(value: Any) -> str:
    match value:
        case None:
            return ""
        case bool():
            return "true" if value else "false"
        case str():
            return value
        case _:
            return json.dumps(value)


def _refusal(said: Mapping[str, Any], back: str, *, stale: bool) -> Template | str:
    if (refused := said.get("refused")) is None:
        return ""
    if stale:
        return t"""<div class="note refused">{refused}. This page has moved on since it was
        shown: <a href={back}>reload it</a> and choose again.</div>"""
    return t'<div class="note refused">{refused}</div>'
