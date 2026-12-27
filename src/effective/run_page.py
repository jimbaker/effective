"""One run's page: its phases, its graph in a view, and what the steps a person chose recorded.

| the part      | shows                                                                          |
|---------------|--------------------------------------------------------------------------------|
| the phases    | each node of the first of the system's own views that draws the run, in order, |
|               | with an arrow to the next where the run went there                             |
| the graph     | the run in the view the address names, or with its loops folded                |
| the panel     | the steps chosen: their state, time, and cost, and what each recorded          |
| every step    | the run's steps in order, each with a link that adds it to what is chosen, or  |
|               | takes it out                                                                   |

The address holds what a person asked for: the run, the view, and what they chose
(`effective.graph.selection`), so a page can be reloaded, sent, or gone back to. Each phase and
step, and each node that a link can name (`gestured`), is a link, so the page works with no
script; the script shows a link's page in place, keeps the graph where it was scrolled to, and
reads the run again while it is unfinished.

The run is read once, and every view is drawn from that one reading. What the steps recorded is a
second reading, of the run's history, shown to a person who may read it.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from string.templatelib import Template
from typing import Any
from urllib.parse import urlencode, urlunsplit

from tdom import Markup

from effective.graph.connections import Connections, Line, connected
from effective.graph.layout import GRAPH_CSS
from effective.graph.layout.prepare import labels
from effective.graph.layout.svg import state_said
from effective.graph.selection import (
    STEP_BY_STEP,
    Chosen,
    Gesture,
    Mark,
    beside,
    chosen,
    gestured,
    marked,
    outside,
    parsed,
)
from effective.graph.view import (
    COMMITTED,
    PARKED,
    Node,
    RunGraph,
    format_cost,
    format_duration,
    restrict,
)
from effective.keys.registry import MapUnbuilt
from effective.markdown import plain
from effective.navigation import Heading
from effective.operating import UNFINISHED, VIEWS, OutsideView, View
from effective.operating_pages import Layout, Shell, broken, cell, drawn, graph_of, page
from effective.page_parts import read_again
from effective.screens import Screen, Seen, observe

FOLDED = "cycles"
"""The view a run opens in: each loop drawn once, with how many times it ran. It needs the key map,
which a host may lack (`effective.keys.registry.MapUnbuilt`)."""

WORDS: Mapping[str, str] = {
    "unrolled": "Every step",
    "cycles": "Loops folded",
    "projected": "Like steps merged",
}
"""What a person reads for each of Effective's own views; a system's view goes by its name."""

MOST_SHOWN = 20
"""The most chosen steps the panel shows."""

MOST_BRANCHES = 3
"""The most nodes named in one sentence about the graph, or in the name of one node's link."""


@dataclass(frozen=True)
class Asked:
    """What a page's address asks for: a run, a view of it, what is chosen, and whether to draw
    `only` that; `unread` is how many choices it holds that no page wrote."""

    task: str
    view: str | None = None
    picks: tuple[Gesture, ...] = ()
    only: bool = False
    unread: int = 0

    def to(self, **changed: Any) -> str:
        """The address of this page with `changed` in place."""
        new = replace(self, **changed)
        named = [("task", new.task)]
        named += [("view", new.view)] if new.view else []
        named += [("pick", gesture.text) for gesture in new.picks]
        named += [("only", "1")] if new.only and new.picks else []
        return urlunsplit(("", "", "", urlencode(named), ""))


def asked_of(given: Mapping[str, Sequence[str]]) -> Asked | None:
    """What a request's options `given` ask of a run's page, or `None` when they name no one run or
    something this page does not take."""
    if not given.keys() <= {"task", "view", "pick", "only"} or "task" not in given:
        return None
    task, *more = given["task"]
    view, *others = given.get("view") or [None]
    if more or others or task == "-":
        return None
    picks = [parsed(text) for text in given.get("pick", ())]
    read = tuple(pick for pick in picks if pick is not None)
    return Asked(task, view, read, "only" in given, len(picks) - len(read))


@dataclass(frozen=True)
class RunShown:
    """What one run's page shows. `run` is `None` for a person who may not read it, and `recorded`,
    what the run's steps recorded, is empty for one who may not read that. `undrawn` says why each
    view that does not draw the run does not, and `failed` names the system's own that broke."""

    asked: Asked
    run: Mapping[str, Any] | None
    whole: RunGraph
    views: Mapping[str, RunGraph]
    undrawn: Mapping[str, str]
    failed: tuple[str, ...]
    chosen: Chosen
    recorded: Mapping[str, Any] = field(default_factory=dict)
    diagnostics: Sequence[Mapping[str, Any]] = field(default=())

    @property
    def detail(self) -> str:
        """The view the graph is drawn in: the one asked for, else `FOLDED`, or step by step on a
        host that cannot fold."""
        return self.asked.view or (FOLDED if FOLDED in self.views else STEP_BY_STEP)

    @property
    def phases(self) -> str | None:
        """The first of the system's own views that draws any of the run."""
        own = (name for name in self.views if name not in VIEWS)
        return next((name for name in own if self.views[name].nodes), None)

    @property
    def refused(self) -> Sequence[str]:
        """Why the page is not the one asked for."""
        asked = [self.detail] if self.detail in self.undrawn else []
        return [self.undrawn[name] for name in dict.fromkeys((*asked, *self.failed))]


def run_screen(asked: Asked, views: Mapping[str, View]) -> Screen[RunShown | Seen]:
    """The run `asked` names in each of `views`, or what `run graph` answered when it refused."""
    # The state first: a run that ends between the two is read once more, and one said to have
    # ended is drawn whole.
    about = yield from observe("run show", task=asked.task)
    read = yield from observe("run graph", task=asked.task, view=STEP_BY_STEP)
    whole = graph_of(read.records)
    if whole is None:
        return read
    drawings: dict[str, RunGraph] = {}
    undrawn: dict[str, str] = {}
    failed: list[str] = []
    for name, view in views.items():
        try:
            drawings[name] = view(whole)
        except OutsideView as outside_it:
            undrawn[name] = str(outside_it)
        except MapUnbuilt as unbuilt:
            undrawn[name] = str(unbuilt)
            failed += [name] if name not in VIEWS else []  # Effective's own is one of several
    if asked.view is not None and asked.view not in views:
        undrawn[asked.view] = plain(t"there is no view {asked.view}")
    held = chosen(asked.picks, drawings)
    recorded = {}
    if held.steps:
        history = yield from observe("run history", task=asked.task)
        recorded = {record["key"]: record["state"] for record in history.records}
    return RunShown(
        asked,
        next(iter(about.records), None),
        whole,
        drawings,
        undrawn,
        tuple(failed),
        held,
        recorded,
        [record for record in read.records if record["kind"] == "diagnostic"],
    )


def run_page(
    shown: RunShown,
    layout: Layout | None,
    shell: Shell,
    heading: Heading | None = None,
) -> str:
    """`shown` as a page, titled Run where it has no `heading`. With a `layout` engine it draws the
    graph, and without one it lists the steps."""
    run = shown.run or {}
    named = labels(shown.whole.nodes)
    figure, table = _figure(shown, layout, table_first=shell.display.first == "table")
    steps = _every_step(shown, named)
    if figure is not None:
        steps = t"<details><summary>Every step of the run</summary>{steps}</details>"
    refresh = read_again(shown.asked.to()) if run.get("state") in UNFINISHED else ""
    refusals = [t'<p class="note refused">{why}.</p>' for why in shown.refused]
    body = t"""<style>{Markup(GRAPH_CSS)}</style>
    {refresh}<div class="run" data-in-place hx-push-url="true" hx-sync="closest main:replace">
    {_standing(shown)}{refusals}{_view_links(shown)}
    <div class="run-graph">{_phases(shown)}<div>{figure or ""}</div>{_panel(shown, named)}</div>
    {table}{steps}{_unmeasured(shown)}</div>"""
    heading = heading or Heading("Run")
    return page(heading.title, body, shell, scripted=True, heading=heading)


def _standing(shown: RunShown) -> Template:
    """The run's state, what it waits on or failed of, its workflow, and its id."""
    task = t'<span class="token">{shown.asked.task}</span>'
    if (run := shown.run) is None:
        return t'<p class="facts"><span>{task}</span></p>'
    waiting = run.get("waiting_on")
    on = t" on {_awaited(shown, waiting)}" if waiting else ""
    workflow = t"<span>{run['workflow']}</span>" if run.get("summary") else ""
    failure = run.get("failure")
    failed = t'<div class="note refused">{cell(failure)}</div>' if failure else ""
    return t"""<p class="facts" data-standing={_stands(run)}>
    <span><b class={run["state"]}>{run["state"]}</b>{on}</span>
    {workflow}<span>{task}</span></p>{failed}"""


def _stands(run: Mapping[str, Any]) -> str:
    """What a person is told when the page finds the run here, and nothing while it goes on."""
    match run["state"]:
        case "waiting":
            return plain(t"The run is waiting on {run.get('waiting_on') or 'someone'}")
        case "completed" | "failed" | "cancelled" as ended:
            return plain(t"The run has {'been ' if ended == 'cancelled' else ''}{ended}")
        case _:
            return ""


def _awaited(shown: RunShown, waiting: str) -> Template:
    """What the run waits on, linked to the step that waits."""
    parked = [node for node in shown.whole.nodes if node.state == PARKED]
    if not parked:
        return t"{broken(waiting)}"
    link = shown.asked.to(picks=gestured("add", STEP_BY_STEP, parked[0]))
    return t'<a id="awaited" href={link}>{broken(waiting)}</a>'


def _choosing(
    shown: RunShown, view: str, node: Node, name: str, *, lines: str = "", phase: bool = False
) -> dict[str, str] | None:
    """The attributes of the link that chooses `node` of `view`, in the graph or as a `phase`:
    alone, or, when it is what is chosen already, nothing; and, for the script, beside what is
    chosen, or taken out of it. The link's name says what a drawing shows of the node, beginning
    with the words drawn in it, in their order, since a person who speaks to the page says those.
    `None` for a node whose link would name too many steps."""
    asked = shown.asked
    mark = marked(node, shown.chosen.steps)
    alone = gestured("add", view, node)
    more = gestured("remove" if mark.whole else "add", view, node)
    if alone is None or more is None:
        return None
    states = "" if node.state == COMMITTED else plain(t", {state_said(node.state)}")
    much = "" if not mark.chosen else ", chosen" if mark.whole else ", chosen in part"
    size = "" if mark.of == 1 and not phase else plain(t", {_size(mark)}")
    took = [t", {said}" for said in _took(node)]
    return {
        "id": urlencode([("in", "phases" if phase else "graph"), (view, node.key)]),
        "href": asked.to(picks=() if asked.picks == alone else alone),
        "data-beside": asked.to(picks=beside(asked.picks, more)),
        "aria-label": plain(
            t"{name}{size}{states}{lines}{took}{much}"
            if phase
            else t"{name}{states}{took}{size}{lines}{much}"
        ),
    }


def _took(node: Node) -> list[str]:
    """What a node took and cost, where they were measured."""
    cost = [] if node.cost is None else [format_cost(node.cost)]
    return cost + ([] if node.duration_ns is None else [format_duration(node.duration_ns)])


def _either(names: Sequence[str], word: str) -> str:
    """`names` as a person lists them, with `word` before the last."""
    *first, last = names
    if not first:
        return last
    comma = "," if len(first) > 1 else ""
    return plain(t"{', '.join(first)}{comma} {word} {last}")


def _lines(key: str, held: Connections, named: Mapping[str, str]) -> str:
    """Where a node's lines come from and lead to, unless they join it to its neighbors alone. Of
    many lines it tells the first few, and the table tells them all."""
    came = [line for line in held.arrives.get(key, ()) if line.key != key]
    goes = held.departs.get(key)
    after = plain(t", after {_either(_few(key, came, named), 'and')}") if came else ""
    beside = [named[line.key] for line in held.besides.get(key, ())]
    along = plain(t", side by side with {_either(_first(beside), 'and')}") if beside else ""
    match goes:
        case None:
            return after + along
        case ():
            return plain(t"{after}{along}, then nothing")
        case _:
            return after + along + plain(t", then {_either(_few(key, goes, named), 'or')}")


def _few(key: str, lines: Sequence[Line], named: Mapping[str, str]) -> list[str]:
    """The nodes at the other ends of `lines`, or the first few and how many others."""
    return _first([_line(key, line, named) for line in lines])


def _first(told: list[str]) -> list[str]:
    """All of `told`, or the first few and how many others."""
    if len(told) <= MOST_BRANCHES:
        return told
    return [*told[: MOST_BRANCHES - 1], plain(t"{len(told) - MOST_BRANCHES + 1} others")]


def _line(key: str, line: Line, named: Mapping[str, str]) -> str:
    """The node at the other end of a `line` of the node `key`, and what the drawing says beside or
    by the line."""
    name = "itself" if line.key == key else named[line.key]
    times = "" if line.count == 1 else plain(t" ({line.count} times)")
    return name + times + (" (side by side)" if line.beside else "")


def _told(held: Connections, named: Mapping[str, str]) -> str:
    """What a drawing shows at a glance: its size, where the run branches, and where it stands."""
    size = "1 node" if len(held.nodes) == 1 else plain(t"{len(held.nodes)} nodes")
    split = [named[key] for key in held.branches]
    if len(split) > MOST_BRANCHES:
        split = [plain(t"{len(split)} of them")]
    told = [plain(t"{size}, in the order the run reached them.")]
    told += [plain(t"The run branches after {_either(split, 'and')}.")] if split else []
    told += [
        plain(t"{state_said(state).capitalize()}: {_either([named[key] for key in keys], 'and')}.")
        for state, keys in held.standing.items()
    ]
    return " ".join(told)


def _size(mark: Mark) -> str:
    """How many steps a node holds, and how many of them are chosen where only some are."""
    return plain(t"{mark} steps") if mark.partial else _steps(mark.of)


def _steps(count: int) -> str:
    return "1 step" if count == 1 else plain(t"{count} steps")


def _phases(shown: RunShown) -> Template | str:
    """The phases in a row above the graph, each joined to the next where the run went there."""
    if (view := shown.phases) is None:
        return ""
    graph = shown.views[view]
    held = connected(graph)
    went = {key: [line.key for line in held.after[key] if not line.beside] for key in held.nodes}
    following = [*[node.key for node in graph.nodes[1:]], None]
    return t'<ol class="run-phases" aria-label={view}>{
        [
            _phase(
                shown,
                view,
                node,
                leads=after in went[node.key],
                also=[to for to in went[node.key] if to != after],
            )
            for node, after in zip(graph.nodes, following, strict=True)
        ]
    }</ol>'


def _phase(
    shown: RunShown, view: str, node: Node, *, leads: bool, also: Sequence[str]
) -> Template:
    """One phase: its name and how many steps it holds, whether it `leads` to the one after it, and
    which others the run went to from it (`also`)."""
    mark = marked(node, shown.chosen.steps)
    held = "whole" if mark.whole else "some" if mark.partial else ""
    others = [t"<small>also to {name}</small>" for name in also]
    said = t"<span>{node.key}</span> <span>{_size(mark)}</span> {_standing_of(node)} {others}"
    lines = plain(t"{[t', also to {name}' for name in also]}")
    link = _choosing(shown, view, node, node.key, lines=lines, phase=True)
    body = said if link is None else t"<a {link}>{said}</a>"
    return t"<li class={held, 'next' if leads else ''}>{body}</li>"


def _standing_of(node: Node) -> Template | str:
    """The state of a step that is anything but done."""
    said = state_said(node.state)
    return "" if node.state == COMMITTED else t"<b class={said}>{said}</b>"


def _view_links(shown: RunShown) -> Template:
    drawn_in = [
        t"""<a id={urlencode([("view", name)])} href={shown.asked.to(view=name)}
        aria-current={here}>{_view_name(name)}</a> """
        for name in shown.views
        for here in ("page" if name == shown.detail else None,)
    ]
    return t'<nav class="views" aria-label="How the graph is drawn">{drawn_in}</nav>'


def _figure(
    shown: RunShown, layout: Layout | None, *, table_first: bool = False
) -> tuple[Template | None, Template | None]:
    """The graph in its view, and what is folded under it: its nodes as a table. For a person who
    wants the `table_first`, and where the graph cannot be drawn, the table is in the graph's
    place. There is neither when the view does not hold the run."""
    asked, steps = shown.asked, shown.chosen.steps
    graph = shown.views.get(shown.detail)
    if graph is None:
        return None, None
    if asked.only and steps:
        graph = restrict(graph, lambda node: bool(marked(node, steps).chosen))
    if not graph.nodes:
        none = (
            "This view shows none of the chosen steps." if steps else "The run has no steps yet."
        )
        return t'<p class="empty">{none}</p>', None
    marks = {node.key: marked(node, steps) for node in graph.nodes}
    named, held = labels(graph.nodes), connected(graph)
    links = {
        node.key: link
        for node in graph.nodes
        for lines in (_lines(node.key, held, named),)
        if (link := _choosing(shown, shown.detail, node, named[node.key], lines=lines)) is not None
    }

    told = _told(held, named)
    table = _nodes(shown.detail, graph, marks, named, links, held)
    if layout is None:
        return t"<p>{told}</p>{table}", None
    try:
        svg = drawn(graph, layout, marks, links)
    except (RuntimeError, OSError, ValueError) as failed:
        why = str(failed) or type(failed).__name__
        return t'<p class="note">The graph could not be drawn: {why}</p><p>{told}</p>{table}', None
    called = plain(t"Graph of the run, {_view_name(shown.detail).lower()}")
    figure = t"<figure data-view={shown.detail} aria-label={called}>{Markup(svg)}</figure>"
    if table_first:
        drawing = t"<details><summary>The drawing</summary>{figure}</details>"
        return t"<p>{told}</p>{table}{drawing}", None
    under = t"<details><summary>The graph as a table</summary>{table}</details>"
    return t'<p class="unseen">{told}</p>{figure}', under


def _view_name(view: str) -> str:
    return WORDS.get(view, view.capitalize())


def _nodes(
    view: str,
    graph: RunGraph,
    marks: Mapping[str, Mark],
    named: Mapping[str, str],
    links: Mapping[str, Mapping[str, str]],
    held: Connections,
) -> Template:
    """A `view`'s nodes in order, each a link where one can choose it, with an id apart from the
    drawing's link to the same node."""
    placed = {
        key: {**link, "id": urlencode([("in", "table"), (view, key)])}
        for key, link in links.items()
    }
    rows = [
        t"""<tr class={"whole" if mark.whole else None}>
        <td>{t"<a {link}>{name}</a>" if (link := placed.get(node.key)) else name}</td>
        <td>{plain(t"{mark}") if mark.partial else mark.of}</td>{_how(node)}
        {_next(node, held, named)}</tr>"""
        for node in graph.nodes
        for name, mark in ((named[node.key], marks[node.key]),)
    ]
    return t"""<div class="rows"><table class="steps"><thead><tr><th>node</th><th>steps</th>
    <th>state</th><th>time</th><th>cost</th><th>leads to</th></tr></thead>
    <tbody>{rows}</tbody></table></div>"""


def _next(node: Node, held: Connections, named: Mapping[str, str]) -> Template:
    """The cell of the nodes a node leads to."""
    lines = held.after[node.key]
    return t"<td>{', '.join(_line(node.key, line, named) for line in lines)}</td>"


def _how(node: Node) -> Template:
    """The cells of a node's state, time, and cost."""
    time = "" if node.duration_ns is None else format_duration(node.duration_ns)
    cost = "" if node.cost is None else format_cost(node.cost)
    return t"<td>{state_said(node.state)}</td><td>{time}</td><td>{cost}</td>"


def _panel(shown: RunShown, named: Mapping[str, str]) -> Template:
    """What is chosen, and how to let it go."""
    asked, held = shown.asked, shown.chosen
    lost = [
        t'<p class="note">Nothing this run has recorded is called {broken(gesture.key)}.</p>'
        for gesture in held.lost
    ]
    if asked.unread:
        lost.append(t'<p class="note">Part of this link could not be read.</p>')
    clear = t"<a href={asked.to(picks=(), only=False)}>Clear</a>"
    if not held.steps:
        let_go = t"<p>{clear}</p>" if asked.picks or asked.unread else ""
        what = "a step" if shown.phases is None else "a phase or a step"
        hint = (
            t"Choose {what} to see what it did. Shift-click adds to what is chosen, "
            t"and so does the Add link of each step."
        )
        return t"""<aside aria-label="Chosen steps" data-said="Nothing chosen">{lost}{let_go}
        <p class="empty">{hint}</p></aside>"""
    steps = [node for node in shown.whole.nodes if node.key in held.steps]
    graph = shown.views.get(shown.detail)
    away = [] if graph is None else outside(graph, held.steps)
    hidden = t"<p>This view leaves out {len(away)} of them.</p>" if away else ""
    only = (
        t'<a id="only" href={asked.to(only=False)}>Show the whole graph</a>'
        if asked.only
        else t'<a id="only" href={asked.to(only=True)}>Show only these</a>'
    )
    more = len(steps) - MOST_SHOWN
    rest = t"<p>{more} more are listed under every step.</p>" if more > 0 else ""
    said = plain(t"{_steps(len(steps))} chosen")
    return t"""<aside aria-label="Chosen steps" data-said={said}><header><b>{said}</b>
    <span class="facts">{_measures(steps)}</span>
    <span>{only} {clear}</span></header>
    {lost}{hidden}<ol>{[_recorded(shown, node, named) for node in steps[:MOST_SHOWN]]}</ol>
    {rest}</aside>"""


def _measures(nodes: Iterable[Node]) -> list[Template]:
    """What the steps took and cost together, over those that were measured."""
    held = list(nodes)
    times = [node.duration_ns for node in held if node.duration_ns is not None]
    costs = [node.cost for node in held if node.cost is not None]
    unmeasured = len(held) - len(times)
    return [
        *([t"<span>{format_duration(sum(times))}</span>"] if times else []),
        *([t"<span>{format_cost(sum(costs))}</span>"] if costs else []),
        *([t"<span>{unmeasured} not timed</span>"] if times and unmeasured else []),
    ]


def _recorded(shown: RunShown, node: Node, named: Mapping[str, str]) -> Template:
    """One chosen step: its name and key, how it went, and what it recorded."""
    kept = shown.recorded
    value = t"<div>{cell(kept[node.key])}</div>" if node.key in kept else ""
    return t"""<li data-step={node.key}><b>{named[node.key]}</b> {_standing_of(node)}
    <span class="facts">{_measures([node])}</span>{_whole_key(node, named)}{value}</li>"""


def _whole_key(node: Node, named: Mapping[str, str]) -> Template | str:
    """The step's key, where its name leaves some of it out."""
    if named[node.key] == node.key:
        return ""
    return t'<small class="token">{node.key}</small>'


def _every_step(shown: RunShown, named: Mapping[str, str]) -> Template:
    held = connected(shown.whole)
    rows = [_row(shown, node, named, held) for node in shown.whole.nodes]
    return t"""<div class="rows"><table class="steps"><thead><tr><th>step</th><th>state</th>
    <th>time</th><th>cost</th><th>leads to</th><th><span class="unseen">Choose</span></th></tr>
    </thead><tbody>{rows}</tbody></table></div>"""


def _row(
    shown: RunShown, node: Node, named: Mapping[str, str], connections: Connections
) -> Template:
    held = node.key in shown.chosen.steps
    choice = Gesture("remove" if held else "add", STEP_BY_STEP, node.key)
    word = "Remove" if held else "Add"
    link = {
        "id": urlencode([("in", "steps"), (STEP_BY_STEP, node.key)]),
        "href": shown.asked.to(picks=beside(shown.asked.picks, (choice,))),
        "aria-label": plain(t"{word} {named[node.key]}"),
    }
    return t"""<tr class={"whole" if held else None}>
    <td>{named[node.key]}{_whole_key(node, named)}</td>{_how(node)}
    {_next(node, connections, named)}<td><a {link}>{word}</a></td></tr>"""


def _unmeasured(shown: RunShown) -> Template | str:
    """What the run's spans could not say."""
    if not shown.diagnostics:
        return ""
    said = [
        t"<li>{one['finding']}: {broken(plain(t'{one["where"]}'))}, {one['why']}</li>"
        for one in shown.diagnostics
    ]
    return t"<details><summary>What was not measured</summary><ul>{said}</ul></details>"


__all__ = ["FOLDED", "MOST_SHOWN", "Asked", "RunShown", "asked_of", "run_page", "run_screen"]
