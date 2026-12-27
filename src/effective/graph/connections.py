"""What the lines of a graph's drawing show, as data, for a reader who does not see them.

| a drawing shows                      | `connected` gives                                      |
|--------------------------------------|--------------------------------------------------------|
| how large it is                      | `nodes`                                                |
| where the run stands                 | `standing`: the nodes in each state but committed      |
| a node with several lines out, or in | `branches`, `joins`                                    |
| a node's lines, and what each says   | `after`, and `before` for the lines that lead to it    |
| a loop's line back to its own node   | a line among both, whose `key` is the node's own       |
| branches that ran side by side       | `besides`: a node, and those it ran beside             |

The nodes come in the order the run reached them, so a list of them already says what most lines
do. `departs` and `arrives` hold those that say more, and leave the lines between branches that
ran side by side to `besides`:

| the lines                                  | from a node: `departs` | to a node: `arrives` |
|--------------------------------------------|------------------------|----------------------|
| one, gone along once, to the next node     | leaves it out          |                      |
| one, gone along once, from the node before |                        | leaves it out        |
| none, at the last node                     | leaves it out          | leaves it out        |
| none, at any other                         | gives no lines         | leaves it out        |
| any others                                 | gives them all         | gives them all       |
"""

from collections import defaultdict
from collections.abc import Mapping
from dataclasses import dataclass
from functools import cached_property
from itertools import pairwise

from effective.graph.layout.prepare import classify
from effective.graph.view import COMMITTED, RunGraph


@dataclass(frozen=True)
class Line:
    """A line at a node: the `key` of the node at its other end, the `count` of times the run went
    along it, and whether the two only ran side by side (`beside`), in branches whose order says
    which was recorded first and not that one led to the other."""

    key: str
    count: int = 1
    beside: bool = False


type Lines = Mapping[str, tuple[Line, ...]]
"""The lines at each node, by its key, in the order of the nodes at their other ends."""


@dataclass(frozen=True)
class Connections:
    """A graph's nodes and lines, by key."""

    nodes: tuple[str, ...]
    standing: Mapping[str, tuple[str, ...]]
    before: Lines
    after: Lines

    @cached_property
    def branches(self) -> tuple[str, ...]:
        """The nodes that lead to several others."""
        return tuple(key for key in self.nodes if len(_others(key, self.after)) > 1)

    @cached_property
    def joins(self) -> tuple[str, ...]:
        """The nodes that several others lead to."""
        return tuple(key for key in self.nodes if len(_others(key, self.before)) > 1)

    @cached_property
    def departs(self) -> Lines:
        """The lines from each node that the order of the nodes does not already say."""
        following = dict(pairwise(self.nodes))
        return {
            key: lines
            for key in self.nodes
            for lines in (_led(self.after[key]),)
            if lines != ((Line(following[key]),) if key in following else ())
        }

    @cached_property
    def arrives(self) -> Lines:
        """The lines to each node that the order of the nodes does not already say."""
        earlier = {later: before for before, later in pairwise(self.nodes)}
        return {
            key: lines
            for key in self.nodes
            for lines in (_led(self.before[key]),)
            if lines and lines != ((Line(earlier[key]),) if key in earlier else ())
        }

    @cached_property
    def besides(self) -> Lines:
        """The lines at each node to those that only ran beside it, in other branches."""
        return {
            key: beside
            for key in self.nodes
            for beside in (
                tuple(line for line in (*self.before[key], *self.after[key]) if line.beside),
            )
            if beside
        }


def _led(lines: tuple[Line, ...]) -> tuple[Line, ...]:
    return tuple(line for line in lines if not line.beside)


def _others(key: str, lines: Lines) -> list[Line]:
    return [line for line in _led(lines[key]) if line.key != key]


def connected(graph: RunGraph) -> Connections:
    """What `graph` connects. A line to a node the graph does not hold is left out, as it is in the
    drawing."""
    nodes = {node.key: node for node in graph.nodes}
    order = {key: at for at, key in enumerate(nodes)}
    before = {key: list[Line]() for key in nodes}
    after = {key: list[Line]() for key in nodes}
    drawn = [edge for edge in graph.edges if edge.src in nodes and edge.dst in nodes]
    for edge in sorted(drawn, key=lambda edge: (order[edge.src], order[edge.dst])):
        beside = classify(nodes[edge.src], nodes[edge.dst], order=order) == "commit-order"
        after[edge.src].append(Line(edge.dst, edge.count, beside))
        before[edge.dst].append(Line(edge.src, edge.count, beside))
    standing = defaultdict[str, list[str]](list)
    for node in graph.nodes:
        if node.state != COMMITTED:
            standing[node.state].append(node.key)
    return Connections(
        tuple(nodes),
        {state: tuple(keys) for state, keys in standing.items()},
        {key: tuple(lines) for key, lines in before.items()},
        {key: tuple(lines) for key, lines in after.items()},
    )


__all__ = ["Connections", "Line", "Lines", "connected"]
