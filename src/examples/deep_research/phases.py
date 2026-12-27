"""A research run read as its steps: in each, the leads it acted on, then the new leads it scored.

Every op a run records is keyed by the step it ran in (`d:0`), the lead it acted for, and the op,
so a key names its phase by itself. After the last step a run that reconciles groups the spellings
of the values still contested, each under its cell (`cell:launch`). The engine's `governed` record,
which a run under a policy writes first, belongs to the first phase. The view draws only a run
whose every other op is the research's.
"""

from effective.graph import view
from effective.graph.view import RunGraph
from effective.handlers.durable import GOVERNED
from effective.keys import Key
from effective.markdown import plain
from effective.operating import OutsideView

OPS = {
    ("tool", "search"): "search",
    ("tool", "fetch"): "fetch",
    ("tool", "ask_source"): "ask",
    ("llm", "read"): "read",
    ("llm", "judge"): "judge",
    ("llm", "group"): "group",
    ("judge", "worth"): "score",
}
"""Each op the research records, by its kind and its name on the tape, as a drawing names it."""

KINDS = {kind for kind, _ in OPS}

GROUPING = "after the steps: group spellings"
"""The phase that groups the spellings of a contested cell's values."""


def coordinates(key: str) -> dict[str, list[str]]:
    """Each term of `key` by its tag, as its coordinates' atoms: the last term of a tag wins."""
    return {
        term.tag: [atom.text for c in term.coordinates for atom in c.atoms]
        for term in Key.parse(key).terms()
    }


def placed(key: str) -> tuple[int | None, str] | None:
    """The step a key ran in, from 0, or `None` after the steps, and its op as `OPS` names it; or
    `None` for a key the research does not write."""
    match coordinates(key):
        case {"cell": [_], "llm": ["group"]}:
            return None, "group"
        case {"d": [str(step)], **terms} if step.isdecimal():
            named = [OPS.get((tag, *atoms)) for tag, atoms in terms.items() if tag in KINDS]
            return (int(step), named[0]) if len(named) == 1 and named[0] else None
        case _:
            return None


def op(key: str) -> str | None:
    """The op a key records, as `OPS` names it, or `None` for a key the research does not write."""
    return None if (at := placed(key)) is None else at[1]


def phase(key: str) -> str:
    """The step a key ran in and whether it acted on a lead or scored the leads found, or
    `GROUPING`. Raises `OutsideView` for a key the research does not write."""
    if key == GOVERNED.display():
        return "step 1: act"
    if (at := placed(key)) is None:
        raise OutsideView("the run's ops are not a research run's: draw a run of research")
    step, ran = at
    if step is None:
        return GROUPING
    did = "score the new leads" if ran == "score" else "act"
    return plain(t"step {step + 1}: {did}")


def phased(graph: RunGraph) -> RunGraph:
    """A research run's graph in its steps (`effective.graph.view.phased`). Raises `OutsideView`
    for another workflow's run, and for a run that has recorded no op of the research's."""
    if not any(op(node.key) for node in graph.nodes):
        raise OutsideView("the run has recorded no op of the research's")
    return view.phased(graph, phase)


VIEWS = {"phases": phased}
"""The views of a run's graph that `run graph --view` and the served pages draw beside
effective's."""

__all__ = ["OPS", "VIEWS", "coordinates", "op", "phase", "phased", "placed"]
