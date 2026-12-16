"""The operating pages: the operating verbs as HTML, for a person in a browser.

A list verb is a table of its records, filtered by a form of the verb's options. An acting verb
whose input is records of the kind a table shows is a button under the table, with its own
options beside it; the rows checked off are its input, as the records `jq` would select from the
list are its input on the command line. An acting verb whose input is no such table's is a form of
its options, its records pasted as JSON lines. The act's records are the result. A refusal of a
page's act most often means the page is stale: another person, or a worker, has moved the records
on since it was rendered, so the result says to reload it.

These are pure functions of a verb and its answer. The routes that serve them answer every verb
through the same admission as the JSON routes (`effective.operating_api.answered_to`), so a page
shows only what the person's roles grant. Text from the store is escaped as text, never spliced
as markup: every value goes through `tdom`'s interpolation.
"""

import json
import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import replace
from pathlib import PurePosixPath
from posixpath import join
from string.templatelib import Template
from typing import Any
from urllib.parse import urlencode, urlsplit, urlunsplit

from pydantic import TypeAdapter
from tdom import Markup, html

from effective.graph.layout import GRAPH_CSS, Geometry, LayoutGraph, prepare, to_svg
from effective.graph.view import Edge, Node, RunGraph
from effective.operating import Verb
from effective.theme import EFFECTIVE, Theme, script_version, stylesheets

PAGES = "view"
"""Where the pages are served, under the API's own root; the index is `view/index`."""

GRAPHED = ("run", "graph")
"""The page a run's task id links to: its graph."""

LISTED = ("run", "list")
"""The page a workflow's name links to: its runs."""

type Layout = Callable[[LayoutGraph], Geometry]
"""Where a page's graph is drawn: the layout engine behind `effective.graph.layout`'s seam, such
as the pinned elkjs (`effective.graph.layout.elkjs.layout`). An engine that cannot lay a graph
out raises a `RuntimeError` (`ElkLayoutError`), an `OSError` (no worker, or one that timed out),
or a `ValueError` (`LayoutError`), and the page shows its records without the drawing."""


def drawn(graph: RunGraph, layout: Layout) -> str:
    """`graph` laid out by `layout` from top to bottom, since a run's ops follow one another and a
    page scrolls down, and drawn as SVG, which escapes the text it holds."""
    laid = prepare(graph, direction="DOWN")
    return to_svg(laid, layout(laid))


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
        "responseHandling": [{"code": "204", "swap": False}, {"code": "...", "swap": True}],
        "scrollIntoViewOnBoost": False,
    }
)
"""htmx's settings: every page answered is shown, a refusal's among them; the page stays where it
was scrolled to; and htmx keeps no page in its history cache."""


def page(
    title: str,
    body: Template,
    root: str,
    *,
    links: Sequence[tuple[str, str]] = (),
    style: str = "",
    theme: Theme = EFFECTIVE,
    current: str | None = None,
) -> str:
    """The shell every page shares: a header in the system's `theme` with a link to each of its own
    pages `links` names by path and title, and to the index; the title and `body`; and the theme's
    footer, with the page's own `style` after the theme's. `current` is the declared path of the
    system's page shown, which the header marks, and which loads the script (`effective.theme`).

    `main` says where a form that carries `hx-boost="true"` shows its answer: in place of the
    page's content, at the same scroll position, one form at a time."""
    paths = [path for path, _ in links]
    listed, how = _marked(current, paths)
    own = [
        _to(rooted(root, path.lstrip("/")), name, how if path == listed else None)
        for path, name in links
    ]
    home = rooted(root) if "/" in paths else at(root, "index")
    footer = t"<footer>{theme.footer}</footer>" if theme.footer else ""
    styles = [
        t"<style>{Markup(css)}</style>" for css in (*stylesheets(), theme.style, style) if css
    ]
    return str(
        html(t"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>{styles}{"" if current is None else _scripted(root)}</head>
<body><header><div><a class="home" href={home}>{theme.logo or ""}{theme.name}</a>
<nav>{own}{_to(at(root, "index"), "Operating", None)}</nav></div></header>
<main tabindex="-1" hx-target="this" hx-select="main" hx-swap="outerHTML" hx-push-url="false"
 hx-sync="this:drop"><h1>{title}</h1>{body}</main>{footer}</body>
</html>""")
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


def index_page(
    offered: Sequence[Verb[Any]],
    root: str,
    who: tuple[str, Sequence[str]] | None = None,
    signin: str | None = None,
    links: Sequence[tuple[str, str]] = (),
    theme: Theme = EFFECTIVE,
) -> str:
    """Every verb the person may use, by noun, each linking to its page, under who they are
    signed in as, when the host names them, and a link to `signin`, the host's sign-in page,
    when it has one."""
    nouns: dict[str, list[Verb[Any]]] = {}
    for verb in offered:
        nouns.setdefault(verb.noun, []).append(verb)
    sections = [
        t"""<h2>{noun}</h2><ul>{
            [t"<li><a href={_at(root, verb)}>{verb.verb}</a>: {verb.about}</li>" for verb in held]
        }</ul>"""
        for noun, held in nouns.items()
    ]
    body = sections or [t'<p class="empty">No role of yours grants any verb.</p>']
    signed_in: Template | str = ""
    if who is not None:
        name, roles = who
        held_roles = [t"<li>{role}</li>" for role in roles]
        again = (
            t"<p><a href={rooted(root, signin)}>Sign in as someone else</a></p>"
            if signin is not None
            else ""
        )
        signed_in = t"""<p>Signed in as {name}, with the roles</p><ul>{held_roles}</ul>{again}"""
    return page("Operating", t"{signed_in}{body}", root, links=links, theme=theme)


def list_page(
    verb: Verb[Any],
    said: Mapping[str, Any],
    filters: Sequence[str],
    given: Mapping[str, Sequence[str]],
    acting: Sequence[tuple[Verb[Any], Sequence[str]]],
    back: str,
    root: str,
    *,
    about: str | None = None,
    drawing: str | None = None,
    undrawn: str | None = None,
    linked: Mapping[str, tuple[str, str]] | None = None,
    choices: Mapping[str, Sequence[str]] | None = None,
    links: Sequence[tuple[str, str]] = (),
    theme: Theme = EFFECTIVE,
) -> str:
    """A list verb's records as a table, with the form of its `filters` that filters it, a menu for
    each filter whose values `choices` holds, and under it a button for each verb in `acting`,
    which reads the rows checked off. A filter has a field for each value `given` gives it, so a
    list keeps each of its values. Acting verbs share one field for each option name, since a
    name means the same in each. The form keeps, as hidden fields, what `given` chose outside
    `filters`, so filtering a run's page keeps its run. `about` says which run the page is of.
    `drawing`, a graph's SVG, goes above the table, which folds under it, or `undrawn`, why it
    could not be drawn. Each field in `linked` maps to a page path and an option name; the cell's
    value supplies that option."""
    records = said["records"]
    menus = choices or {}
    fields = [
        _menu(name, value, menus[name]) if name in menus else _field(name, value)
        for name in filters
        for value in given.get(name) or [""]
    ]
    kept = [  # what the link that opened the page chose and the form does not offer, such as a run
        t'<input type="hidden" name={name} value={value}>'
        for name, values in given.items()
        if name not in filters
        for value in values
    ]
    button = t"<button>{verb.verb}</button>"
    filtered = t"""<form method="get"><fieldset>{kept}{fields}{button}</fieldset></form>"""
    shared = dict.fromkeys(name for _, offered in acting for name in offered)
    buttons = [
        t"""<p><button formaction={_at(root, act)}>{act.verb}</button> {act.about}</p>"""
        for act, _ in acting
    ]
    actions = t"""<fieldset>{[_field(name, "") for name in shared]}{buttons}</fieldset>"""
    selectable = bool(acting) and bool(records)
    table = _table(records, selectable, linked or {})
    if drawing is not None and not selectable:  # the drawing shows them; the table is for detail
        table = t"<details><summary>the records drawn above</summary>{table}</details>"
    figure = (
        t"<style>{Markup(GRAPH_CSS)}</style><figure>{Markup(drawing)}</figure>"
        if drawing is not None
        else t'<p class="note">The graph could not be drawn: {undrawn}</p>'
        if undrawn is not None
        else ""
    )
    of = "" if about is None else t"<p><b>{_broken(about)}</b></p>"
    body = t"""{of}<p>{verb.about}</p>{filtered}{_refusal(said, back, stale=False)}{figure}
    <form method="post"><input type="hidden" name="back" value={back}>{table}
    {actions if selectable else ""}</form>"""
    return page(verb.name, body, root, links=links, theme=theme)


def form_page(
    verb: Verb[Any],
    offered: Sequence[str],
    root: str,
    *,
    links: Sequence[tuple[str, str]] = (),
    theme: Theme = EFFECTIVE,
) -> str:
    """An acting verb as a form of its `offered` options, with its input records pasted as JSON
    lines when it reads records."""
    fields = [_field(name, "") for name in offered]
    pasted = (
        t"""<label>records, one JSON object a line
        <textarea name="records"></textarea></label>"""
        if verb.reads is not None
        else ""
    )
    body = t"""<p>{verb.about}</p><form method="post">
    <input type="hidden" name="back" value={_at(root, verb)}>
    <fieldset>{fields}{pasted}<button>{verb.verb}</button></fieldset></form>"""
    return page(verb.name, body, root, links=links, theme=theme)


def result_page(
    verb: Verb[Any],
    status: int,
    said: Mapping[str, Any],
    back: str,
    root: str,
    *,
    links: Sequence[tuple[str, str]] = (),
    theme: Theme = EFFECTIVE,
) -> str:
    """What an act answered: its records, or its refusal, with a link back to the page it was
    sent from."""
    body = t"""{_refusal(said, back, stale=status == 409)}{_table(said["records"], False, {})}
    <p><a href={back}>back</a></p>"""
    return page(verb.name, body, root, links=links, theme=theme)


def refused_page(
    status: int,
    said: Mapping[str, Any],
    root: str,
    signin: str | None = None,
    *,
    links: Sequence[tuple[str, str]] = (),
    theme: Theme = EFFECTIVE,
) -> str:
    """A request the person may not make: not signed in, with a link to `signin`, the host's
    sign-in page, when it has one; granted no such verb; or asking for what is not there."""
    title = {401: "Sign in", 404: "Not found"}.get(status, "Not permitted")
    signing_in = (
        t"<p><a href={rooted(root, signin)}>Sign in</a></p>"
        if status == 401 and signin is not None
        else ""
    )
    return page(
        title,
        t'<p class="note refused">{said["refused"]}</p>{signing_in}',
        root,
        links=links,
        theme=theme,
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


def _field(name: str, value: str) -> Template:
    return t'<label>{name} <input type="text" name={name} value={value}></label>'


def _menu(name: str, value: str, choices: Sequence[str]) -> Template:
    """A menu of `choices` and of none, with `value` chosen, kept on the menu when it is not among
    them, since the page shown was asked for with it."""
    offered = dict.fromkeys(["", *choices, value])
    options = [t"<option value={one} selected={one == value}>{one}</option>" for one in offered]
    return t"<label>{name} <select name={name}>{options}</select></label>"


def _table(
    records: Sequence[Mapping[str, Any]],
    selectable: bool,
    linked: Mapping[str, tuple[str, str]],
) -> Template:
    """Records as rows, one column per field but `kind` that some record fills, each row checked
    off by a box that carries the record when the rows are an act's input, and a field `linked`
    names a link to the page it names."""
    if not records:
        return t'<p class="empty">Nothing to show.</p>'
    columns = list(
        dict.fromkeys(
            name
            for record in records
            for name, value in record.items()
            if name != "kind" and value is not None
        )
    )
    head = [t"<th>{name}</th>" for name in columns]
    rows = [
        t"""<tr>{
            t'<td><input type="checkbox" name="record" value={json.dumps(record)}></td>'
            if selectable
            else ""
        }{[t"<td>{_cell(record.get(name), linked.get(name))}</td>" for name in columns]}</tr>"""
        for record in records
    ]
    return t"""<div class="rows"><table>
    <thead><tr>{t"<th></th>" if selectable else ""}{head}</tr></thead>
    <tbody>{rows}</tbody></table></div>"""


BRIEF = 40
"""The most characters of a structured value a cell shows before it folds the rest away."""

LINE = 160
"""The most characters of one line of text a cell shows before it folds the rest away."""


def _cell(value: Any, linked: tuple[str, str] | None) -> Template | str:
    """A record's value as a cell, linked to the page `linked` names when it names one. A
    structured value longer than `BRIEF` folds under its opening, and text under its last line
    (`_folded_under`); each opens to the whole of it."""
    if isinstance(value, dict | list) and len(shown := _shown(value)) > BRIEF:
        whole = json.dumps(value, indent=2)
        return t"<details><summary>{shown[:BRIEF]}…</summary><pre>{whole}</pre></details>"
    if linked is None and isinstance(value, str) and (folded := _folded_under(value)) is not None:
        summary, cut = folded
        opening = t"{_broken(summary)}{'…' if cut else ''}"
        return t"<details><summary><span>{opening}</span></summary><pre>{value}</pre></details>"
    if linked is None or value is None:
        return t"{_broken(_shown(value))}"
    path, option = linked
    href = urlunsplit(("", "", path, urlencode({option: _shown(value)}), ""))
    return t"<a href={href}>{_broken(_shown(value))}</a>"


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


def _broken(text: str) -> list[Template | str]:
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
