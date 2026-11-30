"""`formal/lean/Effective/Step.lean`'s append rules against both engines' ledgers.

`appendStep` is the store's decision on an append, as the rules `land`, `held` and `refuse` take
it (`appendStep_steps`); `Ledger.lean`'s theorems along a run with crashes rest on it: a retry of
the window between the write and the checkpoint answers the row it wrote, and, from a ledger
whose rows this task wrote are its own plain appends', a program whose plain appends write each
id at one placement is never refused. These tests hold each store to the table, on
`LedgerVectors.lean`'s vectors:

| test          | what it holds                                                              |
|---------------|----------------------------------------------------------------------------|
| each sequence | appends under one id, each by a task at a placement, plain or a claim, are |
|               | answered as the table answers them, carrying the ledger from one to the    |
|               | next, or refused with `PlacedWriterCollision` where it refuses; the ledger |
|               | then holds the payload the table holds                                     |

A claim reaches the store with no writer, as `DurableHandler._handle` passes it, so a later
append meets a row whose writer the store does not know.
"""

import json
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from effective.keys import Index, Key, compose_key
from effective.ops import PlacedWriterCollision, Writer

VECTORS = json.loads(
    (Path(__file__).resolve().parents[1] / "formal" / "ledger_vectors.json").read_text()
)


def _writer(append: dict[str, Any]) -> Writer | None:
    if append["claim"]:
        return None
    place = append["place"]
    return Writer(task=f"t{append['task']}", placement=compose_key(t"ledger;x:{Index(place)}"))


@pytest.mark.parametrize("case", VECTORS, ids=[c["name"] for c in VECTORS])
def test_the_store_answers_appends_as_the_table_does(backend, case: dict[str, Any]):
    run_id = f"r-{uuid4().hex[:8]}"
    event_id = f"{run_id}:e"
    for i, (append, answer) in enumerate(zip(case["appends"], case["answers"], strict=True)):
        if answer == "refused":
            with pytest.raises(PlacedWriterCollision):
                backend.ledger_append(run_id, event_id, str(i), writer=_writer(append))
        else:
            held = backend.ledger_append(run_id, event_id, str(i), writer=_writer(append))
            assert held["kind"] == answer
    assert (backend.ledger_read(Key.parse(event_id)) or {"kind": "none"})["kind"] == case["holds"]
