"""`RunGraph` → `LayoutGraph`: resolve every semantic question before an engine sees the graph.

Each field below is decided here, in Python, so ELK places a graph whose meaning is already
settled:

| field              | decided from                                       | by          |
|--------------------|----------------------------------------------------|-------------|
| `LayoutNode.order` | the node's index in `RunGraph.nodes`, which        | `prepare`   |
|                    | `effective.graph.view` emits in tape order (first  |             |
|                    | occurrence, for a folded node); ELK reads it as    |             |
|                    | model order                                        |             |
| `LayoutEdge.kind`  | position in tape order, and the branch coordinate  | `classify`  |
| `LayoutNode.size`  | the label, the kind, and whether `count > 1`       | `node_size` |
| `LayoutNode.label` | the key, middle-elided to fit the box              | `elide`     |

Size is computed in Python so the Node facade and a browser lay out the same graph identically;
measuring text in the browser would make server geometry a second implementation. The label is
the key alone, and the execution count goes in a fixed-width badge, so a count growing from `x99`
to `x100` leaves every box its size and the drawing in place.

`prepare` is a pure function of a `RunGraph`, which is itself a pure function of recorded keys,
so the read path down to geometry is testable with a list of strings.
"""

from effective.graph.layout.model import EdgeKind, LayoutEdge, LayoutGraph, LayoutNode, Size
from effective.graph.view import Node, RunGraph

CHAR_WIDTH = 7.0
"""Conservative advance width for the label font (13px system sans). It errs wide: a box slightly
too wide leaves a margin nobody sees, and a box too narrow clips its text."""

MAX_TEXT_WIDTH = 300.0
MIN_TEXT_WIDTH = 96.0
ICON_WIDTH = 24.0  # the kind glyph
BADGE_WIDTH = 44.0  # the execution-count badge: a CONSTANT, whatever the count
PADDING = 32.0
NODE_HEIGHT = 56.0  # two lines: the key, then state / cost / duration

MAX_LABEL_CHARS = int(MAX_TEXT_WIDTH / CHAR_WIDTH)  # 42


def elide(key: str, limit: int = MAX_LABEL_CHARS) -> str:
    """Shorten a key to fit its box by dropping the MIDDLE.

    The ends of an op key carry its meaning: the head is the namespace that says what kind of
    thing this is (`gather:0,1;ledger;`) and the tail is the author's own text, which the key
    grammar keeps readable (`…:ticket_processed:m1`). The head keeps two fifths of the budget and
    the tail the rest; truncating from the right would drop the author's text, the half a human
    reads for. The full key stays on `LayoutNode.id`, and the label is display only."""
    if len(key) <= limit:
        return key
    head = (limit - 1) * 2 // 5
    tail = limit - 1 - head
    return f"{key[:head]}…{key[-tail:]}"


def node_size(node: Node, label: str) -> Size:
    """A node's box, from its label and kind alone.

    `count` enters only as `count > 1`, which adds the fixed-width badge, so a run whose loop
    ticks from 99 to 100 iterations re-renders with *identical* geometry. Layout stability then
    needs no diffing and no position hints: the size function reads only what stays fixed as the
    run grows.

    | input              | width it adds                                    |
    |--------------------|--------------------------------------------------|
    | the label          | `len(label) * CHAR_WIDTH`, clamped between       |
    |                    | `MIN_TEXT_WIDTH` and `MAX_TEXT_WIDTH`            |
    | `kind == "step"`   | nothing; every other kind adds `ICON_WIDTH`      |
    | `count > 1`        | `BADGE_WIDTH`                                    |
    | always             | `PADDING`                                        |

    Height is `NODE_HEIGHT` for every node."""
    text = min(MAX_TEXT_WIDTH, max(MIN_TEXT_WIDTH, len(label) * CHAR_WIDTH))
    icon = 0.0 if node.kind == "step" else ICON_WIDTH
    badge = BADGE_WIDTH if node.count > 1 else 0.0
    return Size(width=round(text + icon + badge + PADDING, 1), height=NODE_HEIGHT)


def classify(source: Node, target: Node, *, order: dict[str, int]) -> EdgeKind:
    """Why this edge exists, from tape position and the branch coordinate alone.

    The tests run in order and the first match decides:

    | test, in order                                  | kind           |
    |-------------------------------------------------|----------------|
    | target at or before source in tape order        | `feedback`     |
    | target under more branch frames than source     | `gather`       |
    | target under fewer branch frames than source    | `join`         |
    | same depth, different branch path               | `commit-order` |
    | same branch path                                | `forward`      |

    The back-edge test compares positions in ONE total order (first occurrence in the tape),
    where a DFS would depend on its start node. So the result is deterministic with no start-node
    convention, and removing every `feedback` edge leaves an acyclic graph, because each
    remaining edge strictly increases the index (`validate.forward_is_acyclic` checks it). A
    layered engine then draws the loop as a loop, where a cycle break of its own would cut the
    cycle wherever it happened to enter.

    `commit-order` is the row a renderer most needs. Two nodes in *different* gather branches are
    adjacent in the tape only because they committed in that order, and concurrent branches
    commit in a race. A plain arrow would assert a causation the record lacks."""
    if order[target.key] <= order[source.key]:
        return "feedback"
    if len(target.path) > len(source.path):
        return "gather"
    if len(target.path) < len(source.path):
        return "join"
    if target.path != source.path:
        return "commit-order"
    return "forward"


def prepare(
    graph: RunGraph,
    *,
    direction: str = "RIGHT",
) -> LayoutGraph:
    """Project a run graph onto its layout IR.

    `direction` is the reading axis: `RIGHT` for a run (time runs left to right, the shape a
    linear trace wants), `DOWN` for a folded program graph.

    An edge is kept when both its endpoints are in `graph.nodes`, and dropped otherwise, since an
    engine treats a dangling endpoint as a hard error and the drawing loses only that edge."""
    order = {node.key: index for index, node in enumerate(graph.nodes)}
    nodes = tuple(
        LayoutNode(
            id=node.key,
            label=elide(node.key),
            size=node_size(node, elide(node.key)),
            kind=node.kind,
            state=node.state,
            order=order[node.key],
            count=node.count,
            members=node.members,
            cost=node.cost,
            duration_ns=node.duration_ns,
        )
        for node in graph.nodes
    )
    by_key = {node.key: node for node in graph.nodes}
    edges = tuple(
        # The id is composed from the two ORDINALS. Joining two keys with a separator is the
        # adjacent-interpolation injectivity hole: keys carry author text and can contain any
        # delimiter you pick. Integers contain no `-`, so this composition is injective, and it
        # is prefix-stable for an append-only run because a node's ordinal stays fixed as the
        # tape grows.
        LayoutEdge(
            id=f"e{order[edge.src]}-{order[edge.dst]}",
            source=edge.src,
            target=edge.dst,
            kind=classify(by_key[edge.src], by_key[edge.dst], order=order),
            count=edge.count,
            order=index,
        )
        for index, edge in enumerate(graph.edges)
        if edge.src in order and edge.dst in order
    )
    return LayoutGraph(
        id=graph.run_id,
        nodes=nodes,
        edges=edges,
        direction=direction,  # ty: ignore[invalid-argument-type]
        cyclic=graph.cyclic,
    )


__all__ = ["CHAR_WIDTH", "NODE_HEIGHT", "classify", "elide", "node_size", "prepare"]
