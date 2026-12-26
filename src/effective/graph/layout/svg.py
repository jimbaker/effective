"""`Geometry` + `LayoutGraph` → SVG, composed as PEP 750 `Template`s over tdom.

| use                         | what it gives                                                  |
|-----------------------------|----------------------------------------------------------------|
| the **static export**       | a run graph in a report, a snapshot test, a FastAPI page with  |
|                             | no JavaScript: it shows where a run is with no bundler, Web    |
|                             | Worker or npm asset in the request path                        |
| the **browser's contract**  | the shape the browser renderer produces too, so the classes    |
|                             | here are the contract                                          |

A node is a `<g>` carrying `data-node-id`, the *semantic* id: a click reports it, and it survives
a live update. Downstream code keys on `data-node-id`, since position changes with every layout.

**Markup is the fourth t-string grammar**, after SQL (`effective.sql`), prompts
(`effective.channels`) and keys (`compose_key`). The same rule holds in all four: the static spans
are the *delimiters* and the interpolations are *data*, and a processor that can still see which
is which escapes each value for where it sits. An `escape(...)` spelled at each call site is
correct by convention, and one omission is an injection. `svg(t"…")` is correct by construction,
because it reads the structure an f-string has already flattened by the time a hand-rolled
`escape` runs:

| the processor knows | so                                                                   |
|---------------------|----------------------------------------------------------------------|
| **position**        | a value in `class="{…}"` is attribute data and the same value in     |
|                     | `<text>{…}</text>` is text data, each with its own escape; the       |
|                     | static span around the value says which, where `escape(value)` has   |
|                     | to be told by a human every time                                     |
| **content model**   | `<style>` is a raw-text element, so CSS passes through unescaped and |
|                     | a `>` in a selector survives                                         |
| **composition**     | a list of *`Template`s* splices and a list of *strings* is escaped   |
|                     | as text, so markup built by concatenating strings (the Bobby Tables  |
|                     | shape in a third grammar) comes out escaped, as text                 |

Every markup fragment below returns a `Template`, or `""` where the fragment is absent, so the
composition guarantee reaches the whole document.

Measured cost of the seam: ~25 µs per node versus ~0.8 µs for the f-string it replaces, so a
40-node folded run renders in ~1 ms, three orders below the layout round trip that precedes it.
The cost would show on the unrolled 10,000-node stress case, which is drawn folded.

Following `effective.cards.render_html`: the fragment carries semantic classes and the host page
owns the CSS (`GRAPH_CSS` is a default a host page may replace).
"""

from collections.abc import Mapping
from itertools import pairwise
from math import hypot
from string.templatelib import Template

from tdom import Markup
from tdom import svg as render_svg

from effective.graph.layout.model import (
    EdgeSection,
    Geometry,
    LayoutGraph,
    LayoutNode,
    Point,
    Rect,
)
from effective.graph.selection import Mark
from effective.graph.view import COMMITTED, PARKED, format_cost, format_duration
from effective.markdown import plain

GRAPH_CSS = """
.ev-g:root { color-scheme: light dark; }
.ev-g {
  --ev-ink: light-dark(#1e2a2e, #b9c6c2);
  --ev-ink-muted: light-dark(#4b5a5f, #9fb0b2);
  --ev-ink-badge: light-dark(#3d4c51, #aebdbd);
  --ev-line: light-dark(#7e9095, #5d7075);
  --ev-fill: light-dark(#f7f9f9, #1e2a2e);
  --ev-fill-sunken: light-dark(#e9eeee, #182226);
  --ev-green: light-dark(#5f8a44, #94b56e);
  --ev-parked: light-dark(#c07408, #bf8a22);
  --ev-failed: light-dark(#96261c, #d95a6e);
  --ev-chosen: light-dark(#2f62b5, #6f9be8);
  font-family: ui-sans-serif, system-ui, sans-serif;
}
@media (forced-colors: active) {
  .ev-g {
    --ev-ink: CanvasText; --ev-ink-muted: CanvasText; --ev-ink-badge: CanvasText;
    --ev-line: CanvasText; --ev-fill: Canvas; --ev-fill-sunken: Canvas;
    --ev-parked: CanvasText; --ev-failed: CanvasText; --ev-chosen: Highlight;
  }
}
.ev-g-node rect, .ev-g-node polygon, .ev-g-node path, .ev-g-node ellipse {
  fill: var(--ev-fill); stroke: var(--ev-line); stroke-width: 1.5;
}
.ev-g-node text { fill: var(--ev-ink); font-size: 13px; }
.ev-g-node .ev-g-detail { fill: var(--ev-ink-muted); font-size: 11px; }
.ev-g-node .ev-g-badge { fill: var(--ev-ink-badge); font-size: 11px; font-weight: 600; }
.ev-g-node .ev-g-reach { fill: none; stroke: none; pointer-events: all; }
.ev-g-node--ledger rect { fill: var(--ev-fill-sunken); stroke: var(--ev-ink-muted); }
.ev-g-node--sleep rect { stroke-dasharray: 3 3; }
.ev-g-node--parked :is(rect, polygon, path) { stroke: var(--ev-parked); stroke-width: 3; }
.ev-g-node--parked text { fill: var(--ev-ink); }
.ev-g-node--failed :is(rect, polygon, path) { stroke: var(--ev-failed); stroke-width: 3; }
.ev-g-node--refused :is(rect, polygon, path) {
  stroke: var(--ev-failed); stroke-width: 3; stroke-dasharray: 4 3;
}
.ev-g-node--hypothetical :is(rect, polygon, path) { stroke-dasharray: 5 4; opacity: 0.75; }
.ev-g-edge path { fill: none; stroke: var(--ev-line); stroke-width: 1.5; }
.ev-g-edge--feedback path { stroke: var(--ev-ink-muted); stroke-dasharray: 6 4; }
.ev-g-edge--commit-order path { stroke-dasharray: 2 4; }
.ev-g-edge text { fill: var(--ev-ink-muted); font-size: 11px; }
.ev-g-node .ev-g-mark {
  fill: color-mix(in srgb, var(--ev-chosen), transparent 82%); stroke: var(--ev-chosen);
  stroke-width: 2.5; stroke-dasharray: none; opacity: 1;
}
.ev-g-node .ev-g-mark--some { fill: none; stroke-dasharray: 7 4; }
.ev-g-node .ev-g-chosen { fill: var(--ev-ink); font-size: 11px; font-weight: 600; }
.ev-g a { cursor: pointer; text-decoration: none; }
.ev-g a:focus-visible { outline: 3px solid var(--ev-chosen); outline-offset: 6px; }
.ev-g-arrowhead { fill: var(--ev-line); stroke: none; }
.ev-g-arrowhead--feedback { fill: var(--ev-ink-muted); }
""".strip()
"""The default palette: **graphite carries structure, and hue marks state.**

Tokens come from the Effective mark itself: the cool charcoal `#24333a`/`#1e2a2e` and the muted
green `#5f8a44` (`#94b56e` on dark). The palette lives here and imports no other brand's values.

**Green is chrome**: it belongs to the page frame and the run-level status chip, so `--ev-green`
is declared and no rule below uses it. The constraint is measured: the brand green against a
parked amber scores OKLab ΔE 4.3 under deuteranopia and 12.7 under *normal* vision (dataviz
`validate_palette.js`), two marks a full-color reader already struggles to separate. A green
"committed" node would also paint ~90% of any Effective graph, since retry, budget, permission
and refusal are handler interpretations and draw no node of their own, and an accent covering the
whole drawing stops marking anything.

The state pair that DOES co-occur was chosen against the validator: `#c07408` parked vs `#96261c`
failed clears ΔE 18.4 deutan / 20.1 normal on light, and `#bf8a22` vs `#d95a6e` clears 8.5 / 16.2
on dark. The dark values are *selected* against the dark surface; they are a ramp of their own.
Every ink step also clears WCAG for its size: the 11px detail line is small text, so it is held to
4.5:1.

**State shows in color and in at least one other signal.** `_detail` writes the state word on the
detail line of every node whose state is other than `committed`, and red/amber is the pair that
collapses for the commonest color-vision deficiency, so the word is the signal every reader gets.
The kind's stroke is `--ev-line`, and `--ev-ink-muted` for a `ledger`:

| state          | stroke hue    | stroke weight | dash, opacity | detail line starts with |
|----------------|---------------|---------------|---------------|-------------------------|
| `committed`    | the kind's    | 1.5           | the kind's    | the cost or duration,   |
|                |               |               |               | whichever is measured   |
| `parked`       | `--ev-parked` | 3             | solid         | `waiting`               |
| `failed`       | `--ev-failed` | 3             | solid         | `failed`                |
| `refused`      | `--ev-failed` | 3             | `4 3`         | `refused`               |
| `hypothetical` | the kind's    | 1.5           | `5 4`, 0.75   | `hypothetical`          |

**A person's selection is drawn around a node**, so the node keeps its kind and its state. Its blue
(`#2f62b5`, and `#6f9be8` on dark) passes the same validator beside parked and failed, and its line
says what the hue does: solid and filled around a node chosen whole, dashed around one chosen in
part, with how many of its steps are.

Dark mode changes **values, and keeps the rules**: each property is a `light-dark()` pair on
`.ev-g`, which follows the `color-scheme` of the page that holds the drawing; a file of its own
follows the reader's browser. In forced colors the properties are the reader's own colors, and the
weight and dash of a node's line and the word on it tell its state. A host page can rebrand the
same rendered SVG by setting those properties. The palette is a default: every decision stays
reachable through `ev-g-*`."""

HEXAGONAL = frozenset({"await"})
"""Kinds drawn as a hexagon, the shape `effective.graph.view.to_mermaid` gives them too. A hexagon
means *the run can stop here*, the node a viewer looks for to find where a run waits."""

ARROWS: tuple[tuple[str, str], ...] = (
    ("ev-g-arrow", "ev-g-arrowhead"),
    ("ev-g-arrow-fb", "ev-g-arrowhead ev-g-arrowhead--feedback"),
)
"""`(marker id, class)`, one arrowhead per edge color. An SVG marker is its own painting context
and inherits nothing from the path's stroke, so an edge color is restated for its head. Each
marker carries a CLASS, so the palette owns its fill: a presentation attribute reads no custom
property (`fill="var(--ev-line)"` is invalid SVG), and a literal fill here would be the one color
a host page could not restyle."""


def state_said(state: str) -> str:
    """A node's state in the word an operator reads of a run: one that is `parked` is waiting."""
    return "waiting" if state == PARKED else state


def _detail(node: LayoutNode) -> str:
    """The node's second line: the state when it is other than `committed`, then cost and
    duration."""
    parts = [state_said(node.state)] if node.state != COMMITTED else []
    # `is not None`: a measured-and-free `0.0` renders as `$0.0000`; an unmeasured `None`
    # renders nothing. `to_mermaid` carries the argument and draws the same way.
    if node.cost is not None:
        parts.append(format_cost(node.cost))
    if node.duration_ns is not None:
        parts.append(format_duration(node.duration_ns))
    return " · ".join(parts)


def _hexagon(box: Rect) -> str:
    """A polygon's `points` attribute: a number list, so an f-string formats it.

    The rule this file follows is a LAYERING rule. The templates below decide what is delimiter
    and what is data, and once that is decided, formatting numbers is what an f-string is for.
    This value reaches the document through an interpolation, so it is escaped as attribute data
    like any other."""
    notch = min(12.0, box.height / 4)
    points = (
        (box.x + notch, box.y),
        (box.x + box.width - notch, box.y),
        (box.x + box.width, box.y + box.height / 2),
        (box.x + box.width - notch, box.y + box.height),
        (box.x + notch, box.y + box.height),
        (box.x, box.y + box.height / 2),
    )
    return " ".join(f"{x:g},{y:g}" for x, y in points)


TURN = 20.0
"""The most pixels a corner's curve takes of each segment beside it."""


def _path(section: EdgeSection) -> str:
    """An SVG path `d` along the route, each corner rounded by a curve. The curve takes the same
    length of both segments beside the corner: `TURN`, or half the shorter one if that is less. So
    curves never overlap, and the last segment ends straight, at its arrowhead."""
    first, *corners, last = section.points
    turns = []
    for before, corner, after in zip(section.points, corners, section.points[2:], strict=False):
        reach = min(TURN, _between(before, corner) / 2, _between(corner, after) / 2)
        leaves, joins = _toward(corner, before, reach), _toward(corner, after, reach)
        turns.append(
            t" L {leaves.x:g} {leaves.y:g} Q {corner.x:g} {corner.y:g} {joins.x:g} {joins.y:g}"
        )
    return plain(t"M {first.x:g} {first.y:g}{turns} L {last.x:g} {last.y:g}")


def _between(start: Point, end: Point) -> float:
    return hypot(end.x - start.x, end.y - start.y)


def _toward(start: Point, end: Point, reach: float) -> Point:
    """The point `reach` from `start` toward `end`, or `start` where the two are one point."""
    ratio = reach / span if (span := _between(start, end)) else 0.0
    return Point(start.x + (end.x - start.x) * ratio, start.y + (end.y - start.y) * ratio)


def _midpoint(section: EdgeSection) -> tuple[float, float]:
    """Halfway along the route, measured by length before its corners are curved.

    An orthogonal route's vertices are unevenly spaced, so the middle vertex `points[len // 2]`
    can land on the arrowhead, where the traversal count would cover it."""
    segments = list(pairwise(section.points))
    spans = [hypot(end.x - start.x, end.y - start.y) for start, end in segments]
    target = sum(spans) / 2
    for (start, end), span in zip(segments, spans, strict=True):
        if span >= target:
            ratio = target / span if span else 0.0
            return start.x + (end.x - start.x) * ratio, start.y + (end.y - start.y) * ratio
        target -= span
    return section.points[-1].x, section.points[-1].y


def _parallelogram(box: Rect) -> str:
    """An artifact's `points`: `to_mermaid`'s `[/ /]`, drawn. A number list, so an f-string
    formats it (see `_hexagon`)."""
    slant = min(14.0, box.width / 6)
    points = (
        (box.x + slant, box.y),
        (box.x + box.width, box.y),
        (box.x + box.width - slant, box.y + box.height),
        (box.x, box.y + box.height),
    )
    return " ".join(f"{x:g},{y:g}" for x, y in points)


def _shape(node: LayoutNode, box: Rect) -> Template:
    """The node's outline, keyed by KIND, so color is left to state.

    Shape is the kind axis and hue is the state axis, kept disjoint so the whole color budget
    goes to the state an operator acts on (`GRAPH_CSS`). Beside
    `effective.graph.view.to_mermaid`'s `_SHAPES`:

    | kind       | here                                  | `to_mermaid`                |
    |------------|---------------------------------------|-----------------------------|
    | `await`    | hexagon (`HEXAGONAL`): the run can    | hexagon `{{ }}`             |
    |            | stop here                             |                             |
    | `artifact` | parallelogram                         | parallelogram `[/ /]`       |
    | `sleep`    | stadium, dashed (`GRAPH_CSS`)         | rounded box `( )`           |
    | `ledger`   | rect, graphite tint                   | cylinder `[( )]`            |
    |            | (`--ev-fill-sunken`)                  |                             |
    | `read`     | rect                                  | stadium `([ ])`             |
    | `step`     | rect                                  | rect `[ ]`                  |

    The ledger's tint is graphite, so the kind and state axes stay disjoint for it too."""
    match node.kind:
        case kind if kind in HEXAGONAL:
            return t'<polygon points="{_hexagon(box)}"></polygon>'
        case "artifact":
            return t'<polygon points="{_parallelogram(box)}"></polygon>'
        case "sleep":
            radius = box.height / 2
            return (
                t'<rect x="{box.x:g}" y="{box.y:g}" width="{box.width:g}" '
                t'height="{box.height:g}" rx="{radius:g}"></rect>'
            )
        case _:
            return (
                t'<rect x="{box.x:g}" y="{box.y:g}" width="{box.width:g}" '
                t'height="{box.height:g}" rx="6"></rect>'
            )


def _detail_line(node: LayoutNode, box: Rect) -> Template | str:
    """The state / cost / duration line, or nothing.

    An empty `str` is "no element here": it interpolates as empty text, where `None` would render
    as the word None. Every optional fragment in this file returns one."""
    if not (detail := _detail(node)):
        return ""
    baseline = box.y + box.height / 2 + 14
    return t'<text class="ev-g-detail" x="{box.x + 14:g}" y="{baseline:g}">{detail}</text>'


def _badge(node: LayoutNode, box: Rect) -> Template | str:
    if node.count <= 1:
        return ""
    baseline = box.y + box.height / 2 + 4
    return (
        t'<text class="ev-g-badge" text-anchor="end" '
        t'x="{box.x + box.width - 12:g}" y="{baseline:g}">x{node.count}</text>'
    )


MARK_GAP = 5.0
"""How far outside a node's box the mark of a selection is drawn."""


def _chosen(mark: Mark | None, box: Rect) -> Template | str:
    """How many of the node's steps are chosen, where only some are."""
    if mark is None or not mark.partial:
        return ""
    return (
        t'<text class="ev-g-chosen" text-anchor="end" x="{box.x + box.width:g}" '
        t'y="{box.y + box.height + MARK_GAP + 12:g}">{str(mark)}</text>'
    )


def _reach(mark: Mark | None, box: Rect) -> Template | str:
    """An unseen box behind the count of a node's chosen steps, which a press on the count lands
    on: the count is drawn below the node, where nothing else belongs to its link."""
    if mark is None or not mark.partial:
        return ""
    return (
        t'<rect class="ev-g-reach" x="{box.x:g}" y="{box.y + box.height:g}" '
        t'width="{box.width:g}" height="{MARK_GAP + 16:g}"></rect>'
    )


def _marked(mark: Mark | None, box: Rect) -> Template | str:
    if mark is None or not mark.chosen:
        return ""
    some = " ev-g-mark--some" if mark.partial else ""
    return (
        t'<rect class="ev-g-mark{some}" x="{box.x - MARK_GAP:g}" y="{box.y - MARK_GAP:g}" '
        t'width="{box.width + 2 * MARK_GAP:g}" height="{box.height + 2 * MARK_GAP:g}" rx="10">'
        t"</rect>"
    )


def _node(
    node: LayoutNode,
    box: Rect,
    mark: Mark | None = None,
    link: Mapping[str, str] | None = None,
) -> Template:
    """One box, as a `Template`.

    The counts of a node with a `link` are drawn outside the link and hidden from a screen reader,
    since the link's name says them in words. A press on one still reaches the node.

    A `str` interpolated into a `Template` is escaped as text (the splice rule), so a `_node`
    returning `str` would render as literal `<g …>` text, and a caller could assemble the
    document only by concatenation, outside the processor."""
    classes = f"ev-g-node ev-g-node--{node.kind} ev-g-node--{node.state}"
    label_y = box.y + box.height / 2 + (-2 if _detail(node) else 5)
    drawn = t"""{_marked(mark, box)}{_shape(node, box)}
      <text x="{box.x + 14:g}" y="{label_y:g}">{node.label}</text>
      {_detail_line(node, box)}"""
    counts = t"{_badge(node, box)}{_chosen(mark, box)}"
    return t"""<g class="{classes}" data-node-id="{node.id}">
      {t"<title>{node.id}</title>"}
      {drawn if link is None else t"<a {link}>{_reach(mark, box)}{drawn}</a>"}
      {counts if link is None else t'<g aria-hidden="true" pointer-events="none">{counts}</g>'}
    </g>"""


def _count_label(sections: tuple[EdgeSection, ...], count: int) -> Template | str:
    if count <= 1 or not sections:
        return ""
    # Offset in BOTH axes from the midpoint: a centered label sits on a vertical edge's own line,
    # and most edges are vertical once the direction is DOWN.
    x, y = _midpoint(sections[0])
    return t'<text x="{x + 6:g}" y="{y - 4:g}">x{count}</text>'


def _edge(kind: str, edge_id: str, sections: tuple[EdgeSection, ...], count: int) -> Template:
    marker = "ev-g-arrow-fb" if kind == "feedback" else "ev-g-arrow"
    paths = [
        t'<path d="{_path(section)}" marker-end="url(#{marker})"></path>' for section in sections
    ]
    return t"""<g class="ev-g-edge ev-g-edge--{kind}" data-edge-id="{edge_id}">
      {paths}{_count_label(sections, count)}
    </g>"""


def _defs() -> Template:
    markers = [
        t'<marker id="{name}" viewBox="0 0 10 10" refX="9" refY="5" markerWidth="6" '
        t'markerHeight="6" orient="auto-start-reverse">'
        t'<path class="{css_class}" d="M 0 0 L 10 5 L 0 10 z"></path></marker>'
        for name, css_class in ARROWS
    ]
    return t"<defs>{markers}</defs>"


def to_svg(
    graph: LayoutGraph,
    geometry: Geometry,
    *,
    inline_css: bool = False,
    title: str | None = None,
    marks: Mapping[str, Mark] | None = None,
    links: Mapping[str, Mapping[str, str]] | None = None,
) -> str:
    """Render a laid-out graph. `marks` says how much of each node, by id, a person has chosen, and
    `links` makes a node a link of the attributes it gives.

    `inline_css=True` produces a standalone file (a report, a snapshot); the default emits a bare
    fragment for a page that already carries `GRAPH_CSS`.

    The CSS rides through `Markup`, the one place this file asserts "these bytes are already
    markup". The assertion is safe for a module constant and unsafe for anything a caller
    supplied, so it is spelled once, here, where a reader sees what it covers."""
    placed = {node.id: node.bounds for node in geometry.nodes}
    routes = {edge.id: edge.sections for edge in geometry.edges}
    frame = geometry.bounds
    width = max(frame.width, 1)
    height = max(frame.height, 1)
    # In a page, a pixel of the drawing is a sixteenth of the root's text size, so the drawing and
    # the words in it grow together when a person sets larger text, and never shrink.
    pixels, unit = (1, "") if inline_css else (16, "rem")
    least = None if inline_css else plain(t"min-width: {width:g}px; min-height: {height:g}px")

    edges = [
        _edge(edge.kind, edge.id, routes[edge.id], edge.count)
        for edge in graph.edges
        if edge.id in routes
    ]
    nodes = [
        _node(node, placed[node.id], (marks or {}).get(node.id), (links or {}).get(node.id))
        for node in graph.nodes
        if node.id in placed
    ]

    return render_svg(t"""<svg class="ev-g" xmlns="http://www.w3.org/2000/svg"
      viewBox="{frame.x:g} {frame.y:g} {width:g} {height:g}"
      width="{width / pixels:g}{unit}" height="{height / pixels:g}{unit}" style={least}
      data-graph-id="{graph.id}">
      {t"<title>{title}</title>" if title else ""}
      {t"<style>{Markup(GRAPH_CSS)}</style>" if inline_css else ""}
      {_defs()}
      <g class="ev-g-edges">{edges}</g>
      <g class="ev-g-nodes">{nodes}</g>
    </svg>""")


__all__ = ["ARROWS", "GRAPH_CSS", "HEXAGONAL", "state_said", "to_svg"]
