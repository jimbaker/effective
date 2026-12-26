"""A person's selection of a run's steps: held as the steps themselves, and shown in any view.

A view folds a run's steps into nodes, each standing for its `steps`. A selection made in one view
is a set of steps, so every other view can show it, and drawing it again selects nothing:

| the question                                | is answered by                               |
|---------------------------------------------|----------------------------------------------|
| which steps does this node stand for        | its `steps` (`effective.graph.view.Node`)    |
| how much of this node is chosen             | `marked`: some of its steps, all, or none    |
| which chosen steps does this view leave out | `outside`                                    |
| which steps has the person chosen           | `chosen`, from the gestures a link holds     |

A link holds the gestures and not the steps, so a link to a loop or a phase takes in the steps the
run adds to it later. That needs a group that keeps its name and its steps as the run goes on, as a
loop of `fold_cycles` does and a system's view must (`effective.operating.View`). `project` reads
its groups off the tape, and a later step can split one, so a link to one of its nodes holds the
node's steps by name (`gestured`).
"""

from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass
from itertools import dropwhile
from typing import Literal

from pydantic import TypeAdapter, ValidationError

from effective.graph.view import Node, RunGraph
from effective.markdown import plain

type Does = Literal["add", "remove"]

STEP_BY_STEP = "unrolled"
"""The view that draws each step as a node of its own, under the step's key."""

DISCOVERED = frozenset({"projected"})
"""The views whose groups are read off the tape, so that a later step can split one."""

MOST_NAMED = 20
"""The most steps a link names one by one, which keeps an address within what browsers and proxies
carry."""


@dataclass(frozen=True, slots=True)
class Gesture:
    """A person's choice of one node, by its key in `view`, to `add` its steps to the selection or
    `remove` them."""

    does: Does
    view: str
    key: str

    @property
    def text(self) -> str:
        """The gesture as a link carries it, which `parsed` reads back."""
        return _AS_TEXT.dump_json((self.does, self.view, self.key)).decode()


_AS_TEXT = TypeAdapter(tuple[Does, str, str])


def parsed(text: str) -> Gesture | None:
    """The gesture `text` holds, or `None` when it holds none."""
    try:
        return Gesture(*_AS_TEXT.validate_json(text))
    except ValidationError:
        return None


@dataclass(frozen=True, slots=True)
class Chosen:
    """The steps a person has chosen, and the gestures that name nothing the run holds."""

    steps: frozenset[str]
    lost: tuple[Gesture, ...] = ()


def chosen(gestures: Iterable[Gesture], views: Mapping[str, RunGraph]) -> Chosen:
    """What `gestures` choose, taken in order, of the run `views` draws."""
    steps: set[str] = set()
    lost: list[Gesture] = []
    for gesture in gestures:
        nodes = views[gesture.view].nodes if gesture.view in views else ()
        if (node := next((node for node in nodes if node.key == gesture.key), None)) is None:
            lost.append(gesture)
        elif gesture.does == "add":
            steps.update(node.steps)
        else:
            steps.difference_update(node.steps)
    return Chosen(frozenset(steps), tuple(lost))


def beside(gestures: Iterable[Gesture], added: Iterable[Gesture]) -> tuple[Gesture, ...]:
    """`gestures` and then `added`, less those that choose nothing: one of a node a later one
    chooses again, since the later one decides its steps, and a removal with nothing before it. The
    rest choose the same steps now and as the run goes on, so an address grows with the nodes a
    person chose and not with their clicks."""
    last: dict[tuple[str, str], Gesture] = {}
    for one in (*gestures, *added):
        last.pop((one.view, one.key), None)  # so that it is kept where it was made last
        last[one.view, one.key] = one
    return tuple(dropwhile(lambda one: one.does == "remove", last.values()))


def gestured(does: Does, view: str, node: Node) -> tuple[Gesture, ...] | None:
    """The gestures a link to `node` of `view` holds: the node by its name, or, in a view of
    `DISCOVERED`, each of its steps; `None` when those are more than `MOST_NAMED`."""
    if view not in DISCOVERED:
        return (Gesture(does, view, node.key),)
    steps = node.steps
    if len(steps) > MOST_NAMED:
        return None
    return tuple(Gesture(does, STEP_BY_STEP, step) for step in steps)


@dataclass(frozen=True, slots=True)
class Mark:
    """How many of a node's steps are chosen, `of` how many it stands for."""

    chosen: int
    of: int

    def __str__(self) -> str:
        return plain(t"{self.chosen} of {self.of}")

    @property
    def whole(self) -> bool:
        return self.chosen == self.of

    @property
    def partial(self) -> bool:
        return 0 < self.chosen < self.of


def marked(node: Node, steps: Collection[str]) -> Mark:
    held = node.steps
    return Mark(sum(step in steps for step in held), len(held))


def outside(graph: RunGraph, steps: Collection[str]) -> Sequence[str]:
    """The `steps` no node of `graph` stands for, which its view hides."""
    drawn = {step for node in graph.nodes for step in node.steps}
    return [step for step in steps if step not in drawn]


__all__ = [
    "DISCOVERED",
    "MOST_NAMED",
    "STEP_BY_STEP",
    "Chosen",
    "Does",
    "Gesture",
    "Mark",
    "beside",
    "chosen",
    "gestured",
    "marked",
    "outside",
    "parsed",
]
