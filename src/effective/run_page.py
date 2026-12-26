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
(`effective.graph.selection`), so a page can be reloaded, sent, or gone back to. Each phase, node,
and step is a link, so the page works with no script; the script shows a link's page in place,
keeps the graph where it was scrolled to, and reads the run again while it is unfinished.

The run is read once, and every view is drawn from that one reading. What the steps recorded is a
second reading, of the run's history, shown to a person who may read it.
"""

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from string.templatelib import Template
from typing import Any
from urllib.parse import urlencode, urlunsplit

from tdom import Markup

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
    figure = _figure(shown, layout)
    steps = _every_step(shown, named)
    if figure is not None:
        steps = t"<details><summary>Every step of the run</summary>{steps}</details>"
    refresh = read_again(shown.asked.to()) if run.get("state") in UNFINISHED else ""
    refusals = [t'<p class="note refused">{why}.</p>' for why in shown.refused]
    body = t"""<style>{Markup(GRAPH_CSS)}</style>
    <div class="run" data-in-place hx-push-url="true" hx-sync="closest main:replace">
    {_standing(shown)}{refusals}{_view_links(shown)}
    <div class="run-graph">{_phases(shown)}<div>{figure or ""}</div>{_panel(shown, named)}</div>
    {steps}{_unmeasured(shown)}</div>{refresh}"""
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
    return t"""<p class="facts"><span><b class={run["state"]}>{run["state"]}</b>{on}</span>
    {workflow}<span>{task}</span></p>{failed}"""


def _awaited(shown: RunShown, waiting: str) -> Template:
    """What the run waits on, linked to the step that waits."""
    parked = [node for node in shown.whole.nodes if node.state == PARKED]
    if not parked:
        return t"{broken(waiting)}"
    link = shown.asked.to(picks=gestured("add", STEP_BY_STEP, parked[0]))
    return t'<a id="awaited" href={link}>{broken(waiting)}</a>'


def _choosing(
    shown: RunShown, view: str, node: Node, name: str, *, phase: bool = False
) -> dict[str, str] | None:
    """The attributes of the link that chooses `node` of `view`, in the graph or as a `phase`:
    alone, or, when it is what is chosen already, nothing; and, for the script, beside what is
    chosen, or taken out of it. `None` for a node whose link would name too many steps."""
    asked = shown.asked
    mark = marked(node, shown.chosen.steps)
    alone = gestured("add", view, node)
    more = gestured("remove" if mark.whole else "add", view, node)
    if alone is None or more is None:
        return None
    states = "" if node.state == COMMITTED else plain(t", {state_said(node.state)}")
    much = "" if not mark.chosen else ", chosen" if mark.whole else plain(t", {mark} chosen")
    size = "" if mark.of == 1 else plain(t", {_steps(mark.of)}")
    return {
        "id": urlencode([("in", "phases" if phase else "graph"), (view, node.key)]),
        "href": asked.to(picks=() if asked.picks == alone else alone),
        "data-beside": asked.to(picks=beside(asked.picks, more)),
        "aria-label": plain(t"{name}{size}{states}{much}"),
    } | ({"aria-current": "true"} if mark.whole else {})


def _steps(count: int) -> str:
    return "1 step" if count == 1 else plain(t"{count} steps")


def _phases(shown: RunShown) -> Template | str:
    """The phases in a row above the graph, each joined to the next where the run went there."""
    if (view := shown.phases) is None:
        return ""
    graph = shown.views[view]
    went = {(edge.src, edge.dst) for edge in graph.edges}
    following = [*[node.key for node in graph.nodes[1:]], None]
    return t'<ol class="run-phases" aria-label={view}>{
        [
            _phase(
                shown,
                view,
                node,
                leads=(node.key, after) in went,
                also=[to for at, to in sorted(went) if at == node.key and to != after],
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
    count = plain(t"{mark}") if mark.partial else plain(t"{mark.of}")
    others = [t"<small>also to {name}</small>" for name in also]
    said = t"<span>{node.key}</span><span>{count}</span>{_standing_of(node)}{others}"
    spoken = plain(t"{node.key}{[t', also to {name}' for name in also]}")
    link = _choosing(shown, view, node, spoken, phase=True)
    body = said if link is None else t"<a {link}>{said}</a>"
    return t"<li class={held, 'next' if leads else ''}>{body}</li>"


def _standing_of(node: Node) -> Template | str:
    """The state of a step that is anything but done."""
    said = state_said(node.state)
    return "" if node.state == COMMITTED else t"<b class={said}>{said}</b>"


def _view_links(shown: RunShown) -> Template:
    drawn_in = [
        t"""<a id={urlencode([("view", name)])} href={shown.asked.to(view=name)}
        aria-current={here}>{WORDS.get(name, name.capitalize())}</a> """
        for name in shown.views
        for here in ("page" if name == shown.detail else None,)
    ]
    return t'<nav class="views" aria-label="How the graph is drawn">{drawn_in}</nav>'


def _figure(shown: RunShown, layout: Layout | None) -> Template | None:
    """The graph in its view: drawn, or its nodes as a table where it cannot be; `None` when the
    view does not hold the run."""
    asked, steps = shown.asked, shown.chosen.steps
    graph = shown.views.get(shown.detail)
    if graph is None:
        return None
    if asked.only and steps:
        graph = restrict(graph, lambda node: bool(marked(node, steps).chosen))
    if not graph.nodes:
        none = (
            "This view shows none of the chosen steps." if steps else "The run has no steps yet."
        )
        return t'<p class="empty">{none}</p>'
    marks = {node.key: marked(node, steps) for node in graph.nodes}
    named = labels(graph.nodes)
    links = {
        node.key: link
        for node in graph.nodes
        if (link := _choosing(shown, shown.detail, node, named[node.key])) is not None
    }
    listed = _nodes(graph, marks, named, links)
    if layout is None:
        return listed
    try:
        svg = drawn(graph, layout, marks, links)
    except (RuntimeError, OSError, ValueError) as failed:
        why = str(failed) or type(failed).__name__
        return t'<p class="note">The graph could not be drawn: {why}</p>{listed}'
    return t"<figure data-view={shown.detail}>{Markup(svg)}</figure>"


def _nodes(
    graph: RunGraph,
    marks: Mapping[str, Mark],
    named: Mapping[str, str],
    links: Mapping[str, Mapping[str, str]],
) -> Template:
    """A view's nodes in order, each a link where one can choose it."""
    rows = [
        t"""<tr class={"whole" if mark.whole else None}>
        <td>{t"<a {link}>{name}</a>" if (link := links.get(node.key)) else name}</td>
        <td>{plain(t"{mark}") if mark.partial else mark.of}</td>{_how(node)}</tr>"""
        for node in graph.nodes
        for name, mark in ((named[node.key], marks[node.key]),)
    ]
    return t"""<div class="rows"><table class="steps"><thead><tr><th>node</th><th>steps</th>
    <th>state</th><th>time</th><th>cost</th></tr></thead><tbody>{rows}</tbody></table></div>"""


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
        hint = plain(t"Choose {what} to see what it did. Shift-click adds to what is chosen.")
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
    rows = [_row(shown, node, named) for node in shown.whole.nodes]
    return t"""<div class="rows"><table class="steps"><thead><tr><th>step</th><th>state</th>
    <th>time</th><th>cost</th><th></th></tr></thead><tbody>{rows}</tbody></table></div>"""


def _row(shown: RunShown, node: Node, named: Mapping[str, str]) -> Template:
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
    <td><a {link}>{word}</a></td></tr>"""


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
