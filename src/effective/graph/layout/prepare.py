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
| `LayoutNode.label` | the op the key names, and what tells it from the   | `labels`    |
|                    | graph's other nodes of that name                   |             |

Size is computed in Python so the Node facade and a browser lay out the same graph identically;
measuring text in the browser would make server geometry a second implementation. The label is
read from the keys alone, and the execution count goes in a fixed-width badge, so a count growing
from `x99` to `x100` leaves every box its size and the drawing in place.

`prepare` is a pure function of a `RunGraph`, which is itself a pure function of recorded keys,
so the read path down to geometry is testable with a list of strings.
"""

import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Iterator
from itertools import count

from effective.graph.layout.model import EdgeKind, LayoutEdge, LayoutGraph, LayoutNode, Size
from effective.graph.view import Node, RunGraph
from effective.keys.frame import split_frames
from effective.keys.grammar import TERM_SEPARATOR, Kind, kind_of
from effective.markdown import plain

CHAR_WIDTH = 7.0
"""Conservative advance width for the label font (13px system sans). It errs wide: a box slightly
too wide leaves a margin nobody sees, and a box too narrow clips its text."""

CAPITAL_WIDTH = 10.0
WIDEST_WIDTH = 13.0
"""Advance widths of a capital, and of the characters of `WIDEST`."""

WIDEST = frozenset("mwMW@%…")

MAX_TEXT_WIDTH = 300.0  # of a label in lower case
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


VERBS = {"ledger": "record ", "read": "read ", "await": "await "}
"""How a label says what a node's op does, by the node's kind. A step's own name says it."""

ARMS = ("step;", "ledger;", "ledger-read;", "event;")
"""The arms a label leaves out, since `VERBS` says them."""

ENGINE_AWAIT = "$awaitEvent:"
"""What an engine's record of a delivered await puts before the event's name."""

SEPARATOR = " · "

MIN_SHOWN = 5
"""The fewest characters of an op's coordinates worth showing beside its name."""

SCOPE_CHARS = 12
"""What a label keeps for the frames that tell its op from another, before the op's own name."""

DIGEST_CHARS = 7
"""A digest in a label: its first characters, and the mark of the rest."""

_ATOM = re.compile(r"[^;:,=#\s]+")
_SPACES = re.compile(r"\s+")


def labels(nodes: Iterable[Node]) -> dict[str, str]:
    """What each of a graph's nodes is called in the drawing, by key; no two are called alike.

    A key opens with the frames its op ran in (loops, branches, scopes) and the op comes last, so
    a drawing of whole keys repeats one prefix in every box and leaves the op no room.

    | the node                                    | its label                                   |
    |---------------------------------------------|---------------------------------------------|
    | the only one of its op                      | what it does and the op, without its frames |
    | one of several of its op                    | that, then the frames the others lack       |
    | one the rows above call the same as another | that, then its place among them             |

    A digest is cut to its first characters. In a label too long for its box, the op's name is the
    last part to be elided, after its coordinates and its frames."""
    named = {node.key: _named(node) for node in nodes}
    namesakes = defaultdict[str, list[frozenset[str]]](list)
    for frames, name in named.values():
        namesakes[name].append(frozenset(frames))
    shared = {name: frozenset.intersection(*each) for name, each in namesakes.items()}
    parts = dict[str, tuple[str, str]]()
    for key, (frames, name) in named.items():
        apart = [t" {frame}" for frame in frames if frame not in shared[name]]
        parts[key] = name, _shown(plain(t"{apart}"))
    drawn = {key: _fitted(*each, MAX_LABEL_CHARS) for key, each in parts.items()}
    alike = Counter(drawn.values())
    taken = {label for label, times in alike.items() if times == 1}
    places = defaultdict[str, Iterator[int]](lambda: count(1))
    for key, label in drawn.items():
        if alike[label] > 1:
            while drawn[key] in taken or drawn[key] == label:
                mark = plain(t" ({next(places[label])})")
                drawn[key] = _fitted(*parts[key], MAX_LABEL_CHARS - len(mark)) + mark
            taken.add(drawn[key])
    return drawn


def _named(node: Node) -> tuple[tuple[str, ...], str]:
    """The frames of `node`'s key, and what its op does and is called. A phase has no frames, and
    is called by its system's name for it. An engine's record of a delivered await wraps the
    event's whole name, which is the await's own."""
    if node.kind == "phase":
        return (), node.key
    before, awaits, event = node.key.partition(ENGINE_AWAIT)
    if awaits and node.kind == "await":
        frames, op = tuple(before.split(TERM_SEPARATOR)[:-1]), event
    else:
        frames, op = split_frames(node.key)
        op = next((op.removeprefix(arm) for arm in ARMS if op.startswith(arm)), op)
    if not (shown := _shown(op)):
        return (), node.key
    return frames, VERBS.get(node.kind, "") + shown


def _fitted(name: str, scope: str, limit: int) -> str:
    """`name` and `scope` within `limit` characters."""
    if scope:
        kept = min(len(scope), SCOPE_CHARS)
        first = _fitted(name, "", limit - len(SEPARATOR) - kept)
        return first + SEPARATOR + elide(scope, limit - len(first) - len(SEPARATOR))
    head, colon, coordinates = name.partition(":")
    room = limit - len(head + colon)
    return head + colon + elide(coordinates, room) if room >= MIN_SHOWN else elide(name, limit)


def _shown(text: str) -> str:
    """`text` as a drawing shows it: its digests cut, and each run of whitespace one space."""

    def cut(atom: re.Match[str]) -> str:
        if kind_of(atom[0]) is not Kind.DIGEST:
            return atom[0]
        value = atom[0].partition("-")[2]
        return value if len(value) <= DIGEST_CHARS else plain(t"{value[: DIGEST_CHARS - 1]}…")

    return _SPACES.sub(" ", _ATOM.sub(cut, text)).strip()


def _advance(label: str) -> float:
    """The width of `label` in the drawing's font, erring wide."""
    return sum(
        WIDEST_WIDTH if c in WIDEST else CAPITAL_WIDTH if c.isupper() else CHAR_WIDTH
        for c in label
    )


def node_size(node: Node, label: str) -> Size:
    """A node's box, from its label and kind alone.

    `count` enters only as `count > 1`, which adds the fixed-width badge, so a run whose loop
    ticks from 99 to 100 iterations re-renders with *identical* geometry. Layout stability then
    needs no diffing and no position hints: the size function reads only what stays fixed as the
    run grows.

    | input              | width it adds                                    |
    |--------------------|--------------------------------------------------|
    | the label          | the sum of its characters', at least             |
    |                    | `MIN_TEXT_WIDTH`                                 |
    | `kind == "step"`   | nothing; every other kind adds `ICON_WIDTH`      |
    | `count > 1`        | `BADGE_WIDTH`                                    |
    | always             | `PADDING`                                        |

    Height is `NODE_HEIGHT` for every node."""
    text = max(MIN_TEXT_WIDTH, _advance(label))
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
    named = labels(graph.nodes)
    nodes = tuple(
        LayoutNode(
            id=node.key,
            label=named[node.key],
            size=node_size(node, named[node.key]),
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


__all__ = ["CHAR_WIDTH", "NODE_HEIGHT", "classify", "elide", "labels", "node_size", "prepare"]
