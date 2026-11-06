"""The ELK wire format: one canonical encoding in, one normalized `Geometry` out.

ELK's option names appear in this module and in no other. Everything upstream (`RunGraph`,
`LayoutGraph`) is engine-neutral, so a second engine (graphviz, a restricted native layout, a
hand-rolled linear placer) replaces this module and leaves the upstream types as they are. The
substrate's control axis has the same shape: ops are data, and the handler is the part replaced.

**Semantics travel beside the graph** (`envelope`). The wire format has two halves, joined by node
and edge id:

| half       | consumed by  | carries                                                         |
|------------|--------------|-----------------------------------------------------------------|
| `graph`    | ELK          | ids, sizes, endpoints, layout options (`to_elk`)                |
| `metadata` | the renderer | `direction`, `cyclic`; per node label, kind, state, order,      |
|            |              | count, member count, cost, duration; per edge kind, count, and  |
|            |              | endpoints                                                       |

A renderer reads a node's kind from `metadata`, so it depends on ELK only for coordinates; carrying
`effective.*` keys through ELK's pipeline would make it depend on which fields the engine
preserves. ELK never sees `metadata`, so it cannot drop a field of it; the renderer never reads
`graph`, so a layout option cannot leak into it.

**Model order decides the drawing's reading order and its cycle break.** Children are serialized
in tape order and `considerModelOrder` tells ELK to honor it, so the drawing reads in the order
the run happened. `cycleBreaking.strategy=MODEL_ORDER` then reverses exactly the edges that run
backwards in that order, which is the set `prepare.classify` marked `feedback`: the semantic
classification and the engine's cycle break both read the one tape order, so they agree.
"""

import json
from collections.abc import Mapping
from typing import Any

from effective.graph.layout.model import (
    EdgeGeometry,
    EdgeSection,
    Geometry,
    LayoutGraph,
    NodeGeometry,
    Point,
    Rect,
)

SCHEMA_VERSION = 1

DEFAULT_OPTIONS: Mapping[str, str] = {
    "elk.algorithm": "layered",
    "elk.edgeRouting": "ORTHOGONAL",
    "elk.randomSeed": "1",
    "elk.layered.considerModelOrder.strategy": "NODES_AND_EDGES",
    "elk.layered.cycleBreaking.strategy": "MODEL_ORDER",
    "elk.spacing.nodeNode": "24",
    "elk.layered.spacing.nodeNodeBetweenLayers": "48",
    "elk.padding": "[top=16,left=16,bottom=16,right=16]",
}
"""A narrow, versioned option set. Changing it changes every drawing, so treat an edit as a visual
regression requiring snapshot review."""


def to_elk(graph: LayoutGraph, *, options: Mapping[str, str] | None = None) -> dict[str, Any]:
    """`LayoutGraph` → the ELK JSON an engine consumes. Geometry input only; no semantics."""
    return {
        "id": graph.id,
        "layoutOptions": {
            **DEFAULT_OPTIONS,
            "elk.direction": graph.direction,
            **(options or {}),
        },
        "children": [
            {"id": node.id, "width": node.size.width, "height": node.size.height}
            for node in graph.nodes
        ],
        "edges": [
            {"id": edge.id, "sources": [edge.source], "targets": [edge.target]}
            for edge in graph.edges
        ],
    }


def envelope(graph: LayoutGraph, *, options: Mapping[str, str] | None = None) -> dict[str, Any]:
    """The full wire payload: the ELK graph, plus the semantics keyed by the same ids.

    This is what crosses to a browser. The node metadata carries `member_count` in place of
    `members`: a folded node standing for a hundred executions ships its *count*, and the hundred
    keys stay server-side behind a drill-down query."""
    return {
        "schema_version": SCHEMA_VERSION,
        "graph": to_elk(graph, options=options),
        "metadata": {
            "direction": graph.direction,
            "cyclic": graph.cyclic,
            "nodes": {
                node.id: {
                    "label": node.label,
                    "kind": node.kind,
                    "state": node.state,
                    "order": node.order,
                    "count": node.count,
                    "member_count": len(node.members),
                    "cost": node.cost,
                    "duration_ns": node.duration_ns,
                }
                for node in graph.nodes
            },
            "edges": {
                edge.id: {
                    "kind": edge.kind,
                    "count": edge.count,
                    "source": edge.source,
                    "target": edge.target,
                }
                for edge in graph.edges
            },
        },
    }


def canonical_json(value: Any) -> bytes:
    """Byte-stable serialization, for cache keys, fixture identity, and golden tests."""
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    ).encode("utf-8")


def _point(raw: Mapping[str, Any]) -> Point:
    return Point(x=float(raw["x"]), y=float(raw["y"]))


def _section(raw: Mapping[str, Any]) -> EdgeSection:
    return EdgeSection(
        start=_point(raw["startPoint"]),
        bends=tuple(_point(bend) for bend in raw.get("bendPoints", ())),
        end=_point(raw["endPoint"]),
    )


def from_elk(
    result: Mapping[str, Any],
    *,
    engine: str = "elkjs",
    engine_version: str | None = None,
) -> Geometry:
    """An ELK response → `Geometry`, normalized once so nothing downstream reads ELK's shape.

    ELK returns the input graph *decorated*: the same children and edges with coordinates added,
    plus GWT bookkeeping (`$H`) outside the format. This reads the fields the contract names
    (`id`, `x`, `y`, `width`, `height`, `children`, `edges`, and each section's `startPoint`,
    `bendPoints` and `endPoint`) and drops the rest, so the GWT fields stop here and the renderer
    sees only `Geometry`."""
    children = result.get("children", ())
    return Geometry(
        graph_id=str(result["id"]),
        bounds=Rect(
            x=float(result.get("x", 0.0)),
            y=float(result.get("y", 0.0)),
            width=float(result.get("width", 0.0)),
            height=float(result.get("height", 0.0)),
        ),
        nodes=tuple(
            NodeGeometry(
                id=str(child["id"]),
                bounds=Rect(
                    x=float(child.get("x", 0.0)),
                    y=float(child.get("y", 0.0)),
                    width=float(child.get("width", 0.0)),
                    height=float(child.get("height", 0.0)),
                ),
            )
            for child in children
        ),
        edges=tuple(
            EdgeGeometry(
                id=str(edge["id"]),
                sections=tuple(_section(section) for section in edge.get("sections", ())),
            )
            for edge in result.get("edges", ())
        ),
        engine=engine,
        engine_version=engine_version,
    )


__all__ = [
    "DEFAULT_OPTIONS",
    "SCHEMA_VERSION",
    "canonical_json",
    "envelope",
    "from_elk",
    "to_elk",
]
