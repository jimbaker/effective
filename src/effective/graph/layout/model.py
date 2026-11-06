"""The layout IR: what a layout engine needs to place a graph, and the placement it returns.

Frozen value types in the shape of `effective.cards.spec`: a `LayoutGraph` goes *in* and a
`Geometry` comes *out*. They define the seam:

    RunGraph  ──prepare──▶  LayoutGraph  ──engine──▶  Geometry  ──render──▶  SVG

**Python decides what the graph means; the engine decides where to draw it.** Every fact that
requires knowing Effective is resolved into a `LayoutGraph` field *before* any engine sees the
graph:

| the fact                                                 | the field it becomes             |
|----------------------------------------------------------|----------------------------------|
| an edge loops back to the top of the ReAct cycle         | `LayoutEdge.kind = feedback`     |
| two nodes look sequential because they raced in a gather | `LayoutEdge.kind = commit-order` |
| the run is parked on this node                           | `LayoutNode.state = parked`      |

A cycle check over the bare graph finds a cycle and none of these reasons, so ELK receives them
as fields.

**Each vocabulary is typed by the module that owns it:**

| field              | owner                                                 | type here       |
|--------------------|-------------------------------------------------------|-----------------|
| `LayoutNode.kind`  | the key grammar, through `effective.graph.view.KINDS` | `str`           |
| `LayoutNode.state` | the reader that produced the node (the park reader    | `str`           |
|                    | adds `parked`)                                        |                 |
| `LayoutEdge.kind`  | this module: no upstream module has edge kinds        | `EdgeKind`, a   |
|                    |                                                       | closed `Literal`|

A closed `Literal` for a node's kind or state would make this layer a second authority over a
vocabulary another module extends, and a reader naming a new state would then fail here.

Geometry is a disposable function of a `LayoutGraph`. The ledger is the record (two
bookkeepers), and a coordinate stays in the `Geometry` that computed it.
"""

from dataclasses import dataclass
from typing import Literal

type EdgeKind = Literal["forward", "feedback", "gather", "join", "commit-order"]
"""Why an edge exists: the semantics a generic layout engine cannot recover.

| kind           | the edge                                                                    |
|----------------|-----------------------------------------------------------------------------|
| `forward`      | program order within one scope; the ordinary case                           |
| `feedback`     | a back edge, whose target appeared earlier in tape order. Only a *folded*   |
|                | view makes one (a cycle in the program is a chain in the trace, so the      |
|                | unrolled DAG has none), and it is the loop the fold recovered               |
| `gather`       | into a deeper branch coordinate: the tape entering a gather region          |
| `join`         | out of one: the tape leaving it                                             |
| `commit-order` | between two *different* branches at the same depth. Concurrent branches     |
|                | commit in a race, so the edge means "these committed in this order in this  |
|                | run", and a renderer draws it as an ordering (dotted `2 4` in               |
|                | `svg.GRAPH_CSS`), with no claim of cause                                    |
"""


@dataclass(frozen=True)
class Size:
    width: float
    height: float


@dataclass(frozen=True)
class LayoutNode:
    """One box. `id` is the semantic key (an Effective op key, or a folded class of them), and
    it is the one identity that crosses to the browser and back."""

    id: str
    label: str
    size: Size
    kind: str
    """`effective.graph.view.kind_of`'s vocabulary: `step`, `ledger`, `read`, `artifact`,
    `sleep`, `await`. Typed `str` because `effective.graph.view.KINDS` owns it (see the module
    docstring)."""

    state: str = "committed"
    """Whatever the projector recorded. `parked` marks the node a viewer answers to resume the
    run."""

    order: int = 0
    """Position in tape order: the first occurrence, for a folded node. Handed to ELK as model
    order, so the drawing reads in the order the run happened."""

    count: int = 1
    """Executions this node stands for: 1 in an unrolled view, 1 or more in a folded one."""

    members: tuple[str, ...] = ()
    """The unrolled keys behind a folded node: the drill-down. Layout reads none of them, since
    a hundred members are one box, and `elk.envelope` ships only their count (`member_count`)
    while the keys stay server-side."""

    cost: float | None = None
    duration_ns: int | None = None
    """`None` is UNMEASURED and `0.0` is measured and free, carried through from
    `effective.graph.view.Node`, where the distinction is explained.

    | reader         | `None`                     | a number, `0.0` included           |
    |----------------|----------------------------|------------------------------------|
    | `elk.envelope` | passed through as `null`   | passed through                     |
    | `svg._detail`  | left off the detail line   | rendered by `format_cost`, or `ms` |
    """


@dataclass(frozen=True)
class LayoutEdge:
    id: str
    source: str
    target: str
    kind: EdgeKind = "forward"
    count: int = 1
    order: int = 0


@dataclass(frozen=True)
class LayoutGraph:
    id: str
    nodes: tuple[LayoutNode, ...] = ()
    edges: tuple[LayoutEdge, ...] = ()
    direction: Literal["RIGHT", "DOWN", "LEFT", "UP"] = "RIGHT"
    cyclic: bool = False

    def node(self, node_id: str) -> LayoutNode:
        """The node with this id, or `KeyError`. An id absent from the graph is a bug in whatever
        produced it: the `KeyError` names the id at the call that asked, where a `None` would
        surface as a missing box three layers later."""
        for node in self.nodes:
            if node.id == node_id:
                return node
        raise KeyError(node_id)


# --- geometry: what comes back ------------------------------------------------------------


@dataclass(frozen=True)
class Point:
    x: float
    y: float


@dataclass(frozen=True)
class Rect:
    x: float
    y: float
    width: float
    height: float


@dataclass(frozen=True)
class EdgeSection:
    """One routed run of an edge: start, orthogonal bends, end."""

    start: Point
    bends: tuple[Point, ...]
    end: Point

    @property
    def points(self) -> tuple[Point, ...]:
        return (self.start, *self.bends, self.end)


@dataclass(frozen=True)
class NodeGeometry:
    id: str
    bounds: Rect


@dataclass(frozen=True)
class EdgeGeometry:
    id: str
    sections: tuple[EdgeSection, ...]


@dataclass(frozen=True)
class Geometry:
    """A layout result, normalized away from any one engine's response shape.

    `engine`/`engine_version` are diagnostics, outside the result's identity: two engines may
    place the same graph differently and both be correct. The acceptance test is the invariants
    in `effective.graph.layout.validate`, which any correct engine's placement satisfies."""

    graph_id: str
    bounds: Rect
    nodes: tuple[NodeGeometry, ...] = ()
    edges: tuple[EdgeGeometry, ...] = ()
    engine: str = "elkjs"
    engine_version: str | None = None

    def node(self, node_id: str) -> NodeGeometry:
        """This node's placement, or `KeyError` (see `LayoutGraph.node`)."""
        for node in self.nodes:
            if node.id == node_id:
                return node
        raise KeyError(node_id)


__all__ = [
    "EdgeGeometry",
    "EdgeKind",
    "EdgeSection",
    "Geometry",
    "LayoutEdge",
    "LayoutGraph",
    "LayoutNode",
    "NodeGeometry",
    "Point",
    "Rect",
    "Size",
]
