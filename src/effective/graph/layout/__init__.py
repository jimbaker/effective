"""The layout seam: `RunGraph` in, geometry out, with every Effective question answered in Python.

    RunGraph ──prepare──▶ LayoutGraph ──to_elk──▶ ELK JSON ──engine──▶ Geometry ──to_svg──▶ SVG
              (semantics)               (wire)              (elkjs)              (render)

**Python decides what the graph means; the engine decides where to draw it.** Python owns the
facts a generic layout engine cannot recover from a node-and-edge list: which edge is the loop a
fold recovered, which two nodes are adjacent only by commit order inside a gather, which node the
run is parked on. `prepare.classify` resolves each of those into a `LayoutEdge.kind` before
serialization, and `validate.forward_is_acyclic` is the check that fails if it did not.

The substrate layers the same way on its other axes:

| axis    | the description          | the interpreter      |
|---------|--------------------------|----------------------|
| control | ops as data              | a swappable handler  |
| data    | typed channels           | a processor          |
| layout  | a `LayoutGraph`          | a layout engine      |

`elkjs` is one layout engine. The seam is a `LayoutGraph` in and a `Geometry` out, so graphviz
or a restricted native layout replaces `elkjs` behind it and leaves `prepare` and `to_svg` as
they are.

`prepare`, `to_elk`, `from_elk`, `to_svg` and the checks in `validate` are pure functions of their
arguments; the database, the engines and the clock stay outside them. `prepare` reads a
`RunGraph`, which is a pure function of recorded op keys, so the read path down to SVG is testable
from a list of strings. Geometry is recomputed on every read: the engine places every
coordinate, and none is stored.
"""

from effective.graph.layout.elk import DEFAULT_OPTIONS, canonical_json, envelope, from_elk, to_elk
from effective.graph.layout.model import (
    EdgeGeometry,
    EdgeKind,
    EdgeSection,
    Geometry,
    LayoutEdge,
    LayoutGraph,
    LayoutNode,
    NodeGeometry,
    Point,
    Rect,
    Size,
)
from effective.graph.layout.prepare import classify, elide, node_size, prepare
from effective.graph.layout.svg import GRAPH_CSS, to_svg
from effective.graph.layout.validate import (
    LayoutError,
    check_geometry,
    check_graph,
    forward_is_acyclic,
    overlaps,
)

__all__ = [
    "DEFAULT_OPTIONS",
    "GRAPH_CSS",
    "EdgeGeometry",
    "EdgeKind",
    "EdgeSection",
    "Geometry",
    "LayoutEdge",
    "LayoutError",
    "LayoutGraph",
    "LayoutNode",
    "NodeGeometry",
    "Point",
    "Rect",
    "Size",
    "canonical_json",
    "check_geometry",
    "check_graph",
    "classify",
    "elide",
    "envelope",
    "forward_is_acyclic",
    "from_elk",
    "node_size",
    "overlaps",
    "prepare",
    "to_elk",
    "to_svg",
]
