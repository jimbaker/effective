"""Conformance: the LIVE edge decision vs the Lean model's rows.

The decision a task fails of, given a raised error and the attempt that raised it, is formalized
in `formal/lean/Effective/Retry.lean` as `failingLeaf`, and emitted to `formal/retry_vectors.json`
by `lake exe retry_vectors` (`just formal-vectors`). Each row is an attempt and a failure of one or
two leaves; this test builds the failure as an exception tree and runs the live `failing_leaf`.

| a leaf's property | built as                                           |
|-------------------|----------------------------------------------------|
| typed             | a subclass of `Unretryable`                        |
| rederived         | marked by `mark_rederived`                         |
| refusal           | a `Refused`                                        |
| undecided         | held inside a `RaceUndecided` group                |
"""

import json
from pathlib import Path
from typing import Any, get_args, get_type_hints

import pytest

from effective.domain import CallTool
from effective.govern import Refused
from effective.handlers.base import Attempt, failing_leaf
from effective.handlers.transitions import TRANSITIONS, World
from effective.ops import RaceUndecided, Step, Unretryable, mark_rederived

FORMAL = Path(__file__).resolve().parents[1] / "formal"
VECTORS: list[dict[str, Any]] = json.loads((FORMAL / "retry_vectors.json").read_text())
LABELS: dict[str, bool] = {
    row["kept_by"]: row["silent"]
    for row in json.loads((FORMAL / "retry_label_vectors.json").read_text())
}
"""`Retry.lean`'s reasons a `world` read stays sound, by their names in the code, each with whether
`edgeSilent` leaves a run's counts at zero across a read kept by it."""

pytestmark = pytest.mark.conformance


class _Raised(Exception):
    pass


class _Typed(_Raised, Unretryable):
    pass


class _TypedRefusal(Refused, Unretryable):
    pass


KINDS: dict[tuple[bool, bool], type[Exception]] = {
    (False, False): _Raised,
    (True, False): _Typed,
    (False, True): Refused,
    (True, True): _TypedRefusal,
}


OP = Step("t", CallTool(name="t", result_schema=dict))


def _leaf(spec: dict[str, bool], nested: bool) -> tuple[Exception, Exception]:
    """The leaf a spec describes, and what holds it in the failure: itself, or a plain group one
    level below, as a gather inside a race branch raises."""
    kind = KINDS[spec["typed"], spec["refusal"]]
    leaf = kind(OP, "refused") if issubclass(kind, Refused) else kind("raised")
    mark_rederived(leaf, spec["rederived"])
    inner: Exception = ExceptionGroup("a gather", [leaf]) if nested else leaf
    held = RaceUndecided("a race no branch can win", [inner]) if spec["undecided"] else inner
    return leaf, held


def _decided(row: dict[str, Any], nested: bool) -> int | None:
    built = [_leaf(spec, nested) for spec in row["leaves"]]
    leaves = [leaf for leaf, _ in built]
    held = [holder for _, holder in built]
    raised = held[0] if len(held) == 1 else ExceptionGroup("a failure", held)
    attempt = Attempt(number=3 if row["final"] else 1, limit=3, delayed=row["delayed"])
    fails_of = failing_leaf(raised, attempt)
    return (
        None if fails_of is None else next(i for i, leaf in enumerate(leaves) if leaf is fails_of)
    )


@pytest.mark.parametrize("nested", [False, True], ids=["a leaf", "a leaf in a group"])
def test_the_live_edge_decides_every_row_as_the_model_does(nested):
    disagree = [row for row in VECTORS if _decided(row, nested) != row["fails_of"]]
    assert disagree == []


def test_the_rows_reach_every_answer():
    """Each answer is in the table, so no row agrees by never asking."""
    assert {row["fails_of"] for row in VECTORS} == {None, 0, 1}


def test_the_models_reasons_are_the_tables():
    """`Retry.lean`'s `Kept` names each reason `World.kept_by` can give, and no other."""
    assert set(LABELS) == set(get_args(get_type_hints(World)["kept_by"]))


def test_the_models_silent_reasons_are_the_tables_with_no_counting_site():
    """`edgeSilent` answers true for exactly the reasons whose labels in the table name no
    counting site. A `settled` read names one and counts there only where nothing is saved, so
    the model's `false` for it is the conservative reading: an attempt may cross one with its
    counts at zero. This holds the two tables' metadata to each other; it runs no counting site."""
    worlds = {label for label in TRANSITIONS.values() if isinstance(label, World)}
    assert {(label.kept_by, label.counted_at is None) for label in worlds} <= set(LABELS.items())
