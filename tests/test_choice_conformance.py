"""Conformance: a race's choice, live, against the Lean model's vectors.

`formal/lean/Effective/Choice.lean` models `choice.decide` and the batch loop of
`Racing.read`, and proves their laws: the rows in order, every earlier success kept, a batch's
lowest successes chosen first, the input's order forgotten, and over batches the `want` least
successes by batch, then index. `lake exe choice_vectors` prints the model evaluated on every
small input to `formal/choice_vectors.json` (`just formal-vectors`), each list in descending
order. This test runs the live code on each row:

- **a call**: `decide` on the row's inputs, with its earlier and successful branches in every
  order, which the model answers alike;
- **a reading**: `Racing.before_any_branch` on its first batch, which is empty, then
  `Racing.read` on each later batch in turn, as a race's batch loop calls them, with a held clock
  at the deadline for a batch the deadline has reached.

Every success in a reading lands before the deadline and every loss is a refusal, so a success's
completion time and a branch's error are outside these vectors.
"""

import json
import threading
from itertools import permutations
from pathlib import Path
from typing import Any

import pytest

from effective.choice import Choice, decide
from effective.govern import Refused
from effective.handlers import base
from effective.handlers.base import BranchRaised, Racing
from effective.keys import Key
from effective.ops import AppendLedgerRow, LedgerRow

_VECTORS = json.loads(
    (Path(__file__).resolve().parents[1] / "formal" / "choice_vectors.json").read_text()
)

pytestmark = pytest.mark.conformance

_DEADLINE = 10.0
_OP = AppendLedgerRow(row=LedgerRow(event_id=Key.parse("e1"), kind="commitment"))


def _choice(raw: dict[str, Any] | None) -> Choice | None:
    return None if raw is None else Choice.from_stored(raw)


@pytest.mark.parametrize("row", _VECTORS["calls"])
def test_decide_chooses_as_the_model(row: dict[str, Any]) -> None:
    expected = _choice(row["choice"])
    for earlier in permutations(row["earlier"]):
        for succeeded in permutations(row["succeeded"]):
            choice = decide(
                row["want"], earlier, succeeded, row["failed"], row["running"], row["expired"]
            )
            assert choice == expected, (earlier, succeeded)


@pytest.mark.parametrize("row", _VECTORS["readings"])
def test_the_batch_loop_chooses_as_the_model(
    row: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    now = [0.0]
    monkeypatch.setattr(base, "race_time", lambda: now[0])
    chosen: list[Choice] = []
    racing = Racing(
        want=row["want"],
        branches=row["branches"],
        run=lambda i: pytest.fail("the read loop runs no branch"),
        choose=chosen.append,
        decided=lambda: bool(chosen),
        enclosed=lambda: False,
        tree=threading.Lock(),
        deadline=_DEADLINE,
    )
    slots: list[Any] = [None] * row["branches"]
    for batch in row["batches"]:
        for i in batch["succeeded"]:
            slots[i] = f"value {i}"
        for i in batch["failed"]:
            slots[i] = BranchRaised(Refused(_OP, f"refused {i}"))
    ended_at = [0.0] * row["branches"]
    start, *batches = row["batches"]
    assert start["succeeded"] == start["failed"] == []
    assert start["running"] == row["branches"]
    now[0] = _DEADLINE if start["expired"] else 0.0
    racing.before_any_branch(slots, ended_at)
    earlier: list[int] = []
    for batch in batches:
        now[0] = _DEADLINE if batch["expired"] else 0.0
        indices = [*batch["succeeded"], *batch["failed"]]
        assert not racing.read(indices, slots, ended_at, earlier, batch["running"], False)
    assert chosen == ([] if row["choice"] is None else [_choice(row["choice"])])
