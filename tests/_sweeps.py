"""The crash points and the pairs of them that a costly sweep on Postgres takes: every one, or a
sample of each class."""

import os
from collections.abc import Callable, Hashable, Iterable, Iterator
from typing import Any

from _conformance import Fault, at_every_op
from _shapes import apart

from effective.keys.grammar import parse

SAMPLE = "EFFECTIVE_SAMPLE_SWEEPS"
"""Set to `1`, as `just test` and `just check` set it, a sweep that opts in samples its crashes on
Postgres."""

PROBES = ("peek", "peek-step", "repark", "sleep")
"""What `FaultCtx` calls a touch that asks the store what it holds, or waits, before the event or
the step it is about. A later touch under one name can find what came since the first."""


def sampled(backend: Any) -> bool:
    return backend.name == "postgres" and os.environ.get(SAMPLE) == "1"


def crash_class(name: str) -> Hashable:
    """What a crash at the op `name` tries: the op's frames and terms, with a coordinate kept only
    after `step`, where it says which tool, model, or judge the step asks. Reads of two invoices'
    rows are of one class, and a read in a branch and one outside it are of two."""
    probe, _, about = name.partition(":")
    if probe in PROBES:
        return (probe, crash_class(about) if about else None)
    terms = parse(name).terms
    asks = next((n for n, term in enumerate(terms) if term.tag == "step"), len(terms))
    return tuple((term.tag, term.coordinates if n > asks else ()) for n, term in enumerate(terms))


def first_of_each[T](
    backend: Any, points: Iterable[T], kind: Callable[[T], Hashable]
) -> Iterable[T]:
    """`points`, or the first of each `kind` where the sweep is sampled."""
    if not sampled(backend):
        return points
    first: dict[Hashable, T] = {}
    for point in points:
        first.setdefault(kind(point), point)
    return first.values()


def crash_points(backend: Any, unarmed: Fault) -> Iterator[tuple[int, Fault]]:
    """`at_every_op`, or where the sweep is sampled, over the first op of each class the unarmed
    run reached, and the first probe of each class made again under a name it had."""
    if not sampled(backend):
        return at_every_op(unarmed)
    before: set[str] = set()
    first: dict[Hashable, int] = {}
    for k, name in enumerate(unarmed.reached, 1):
        again = name in before and name.partition(":")[0] in PROBES
        first.setdefault((crash_class(name), again), k)
        before.add(name)
    return at_every_op(unarmed, first.values())


def some_pairs(backend: Any) -> Callable[[Iterable[tuple[str, str]]], Iterable[tuple[str, str]]]:
    """The pairs `_shapes.sweep_pairs` crashes: every one, or the first of each two classes, in
    one line of the run and in two branches of it apart, since only the first can crash twice."""

    def kind(pair: tuple[str, str]) -> Hashable:
        one, other = pair
        return (crash_class(one), crash_class(other), apart(one, other))

    return lambda pairs: first_of_each(backend, pairs, kind)
