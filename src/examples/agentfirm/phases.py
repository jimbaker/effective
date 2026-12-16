"""The SLA settlement's phases: a run of `resolve` that credits a missed service level, read as
the eight stages a person names, from opening the case to replacing the collector and ending the
settlement.

A phase opens at the first op whose key starts with its opener, and the phases open in order: an
op that matches an earlier phase's opener stays in the current phase, so a row a later step
writes again never reopens one. An op before the first opener belongs to the first phase. A run
parked before a phase opens has no node for it. The view draws only a run whose ops follow the
table: one that opens the first phase and skips none on its way. A collector's run opens none,
and a settlement with no credit to approve, a clean one or a discount, takes another order; each
is refused, since its ops would land in phases they do not belong to.
"""

from effective.graph import view
from effective.graph.view import Node, RunGraph
from effective.operating import OutsideView

PHASES = (
    ("step;tool;knowledge:main", "open the case"),
    ("step;tool:apply-cash", "apply cash"),
    ("step;tool:claimant#2", "start the collector"),
    ("gather:0,0;repair:explain", "propose and review a credit"),
    ("ledger;claim:", "approve"),
    ("ledger;sla-generation:", "post"),
    ("step;tool:statement#3", "record what is owed"),
    ("step;tool:task-state", "close the case, replace the collector"),
)
"""Each phase's opener, a prefix of the key of the op that opens it, and its name, in the order
a run reaches them."""


def phases(nodes: tuple[Node, ...]) -> dict[str, str]:
    """Each node's phase, by key: the phase the last opener at or before it opened."""
    at, held = 0, {}
    for node in nodes:
        later = [i for i in range(at + 1, len(PHASES)) if node.key.startswith(PHASES[i][0])]
        at = later[0] if later else at
        held[node.key] = PHASES[at][1]
    return held


def phased(graph: RunGraph) -> RunGraph:
    """A settlement's graph in its phases (`effective.graph.view.phased`), each reached once, in
    order. Raises `OutsideView` for a run whose ops do not follow the phases."""
    of = phases(graph.nodes)
    drawn = view.phased(graph, of.__getitem__)
    names = [name for _opener, name in PHASES]
    reached = [node.key for node in drawn.nodes]
    opened = any(key.startswith(PHASES[0][0]) for key in of)
    if not opened or reached != names[: len(reached)]:
        raise OutsideView(
            "the run's ops do not follow the SLA settlement's phases: draw a run of resolve "
            "that credits a missed service level"
        )
    return drawn


VIEWS = {"phases": phased}
"""The firm's views of a run's graph, which `firm run graph --view` and the served pages draw
beside effective's."""


__all__ = ["PHASES", "VIEWS", "phased", "phases"]
