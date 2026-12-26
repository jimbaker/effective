"""Screens as programs: a page's reads, in the order it needs them, each answered by one read verb.

    def run_screen(task: str) -> Screen[Page]:
        about, graph = yield from gather(
            observe("run show", task=task), observe("run graph", task=task, view="unrolled")
        )
        if about.refused is None:
            rows = yield from observe("ledger show", run=about.records[0]["run_id"])
        ...

A screen describes what it reads and leaves the reading to whoever runs it, as a workflow does with
its ops, and composes with others by `yield from`. The two languages are apart: a screen records
nothing, is never resumed, and has no op that writes.

| op        | asks for                       | the program is told                             |
|-----------|--------------------------------|-------------------------------------------------|
| `observe` | a read verb's records          | the records, or why the verb refused (`Seen`)   |
| `gather`  | screens, none of which needs   | each one's result, in the order they were named |
|           | another's result               |                                                 |

Whatever answers the observations (`Answers`) decides which verbs a person may read and refuses the
rest, so a page answered by the served verbs holds nothing its reader could not have asked for. A
screen that observes one thing twice is told one answer (`shown`), so its parts agree. Two
observations are two reads of the store, and a run may move on between them.
"""

from collections.abc import Callable, Generator, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, assert_never

from effective.layers import closed_after


@dataclass(frozen=True, slots=True)
class Observation:
    """A read verb and the options asked of it."""

    verb: str
    options: tuple[tuple[str, str], ...]


@dataclass(frozen=True, slots=True)
class Seen:
    """What a verb answered: its `records`, and why it `refused`, when it did."""

    records: Sequence[Mapping[str, Any]] = ()
    refused: str | None = None


@dataclass(frozen=True, slots=True)
class Gather:
    branches: tuple[Screen[Any], ...]


type ScreenOp = Observation | Gather

type Screen[T] = Generator[ScreenOp, Any, T]

type Answers = Callable[[Observation], Seen]
"""What answers a screen's observations: the verbs, as one person may use them."""


def observe(verb: str, **options: str) -> Screen[Seen]:
    """What the read verb `verb` answers to `options`."""
    return (yield Observation(verb, tuple(sorted(options.items()))))


def gather(*branches: Screen[Any]) -> Screen[tuple[Any, ...]]:
    """Each branch's result, in the order given. No branch may need another's."""
    return (yield Gather(branches))


def shown[T](screen: Screen[T], answers: Answers) -> T:
    """`screen`'s result, each thing it observes asked of `answers` once."""
    return _told(screen, answers, {})


def _told[T](screen: Screen[T], answers: Answers, seen: dict[Observation, Seen]) -> T:
    told: Any = None
    op: ScreenOp
    with closed_after(screen):
        while True:
            try:
                op = screen.send(told)
            except StopIteration as done:
                return done.value
            match op:
                case Observation():
                    if op not in seen:
                        seen[op] = answers(op)
                    told = seen[op]
                case Gather(branches):
                    told = tuple([_told(branch, answers, seen) for branch in branches])
                case unreachable:
                    assert_never(unreachable)


__all__ = [
    "Answers",
    "Gather",
    "Observation",
    "Screen",
    "ScreenOp",
    "Seen",
    "gather",
    "observe",
    "shown",
]
