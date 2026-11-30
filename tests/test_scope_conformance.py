"""`formal/lean/Effective/Scopes.lean` against the code that stores and reads back a key.

The theorem, `flatten_injective_on`, proves that a stored key determines its frames and its op's
own key, on pairs meeting `WF`. `WF` sits between two rules of the code: a pair the code composes
through `scope_prefix`, over an identity `split_frames` returns whole, meets it; and
`split_frames` reads back every pair that meets it. These tests hold the model to the code, on
the vectors' finite sample:

| test                    | what it holds                                                     |
|-------------------------|-------------------------------------------------------------------|
| the arm set             | the model's arms are `ARM_TAGS` less `FRAME_ARMS`                 |
| each vector             | a pair the code composes is well-formed and stored as the model   |
|                         | stores it; a well-formed pair is split back into itself           |
| each key family         | each family the code stores, sampled once, splits into a pair the |
|                         | model counts well-formed                                          |
"""

import json
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from effective.domain import CallTool
from effective.handlers.base import gated_record, op_key, refusal_record
from effective.handlers.durable import (
    GOVERNED,
    respawn_name,
    wake_race_at_time,
    wake_race_on_event,
)
from effective.keys import Index, Key, compose_key
from effective.keys.frame import ARM_TAGS, FRAME_ARMS, frame_path, split_frames
from effective.keys.processor import gather_prefix, race_choice, race_endings
from effective.ops import (
    AppendLedgerRow,
    AwaitEvent,
    LedgerRow,
    ReadLedgerRow,
    Step,
    StoreArtifact,
)

VECTORS = json.loads(
    (Path(__file__).resolve().parents[1] / "formal" / "scope_vectors.json").read_text()
)


def _composed(frames: list[str], identity: str) -> str | None:
    """The key the code stores `identity` under in `frames`, each frame composed through
    `scope_prefix`, for an identity `split_frames` reads with no frame in front; `None` when
    `scope_prefix` refuses a frame, or the identity is not one the reader returns whole."""
    try:
        path = ""
        for frame in frames:
            path = frame_path(path, Key.parse(frame))
        key = Key.parse(identity)
    except ValueError:
        return None
    return key.prefixed(path).stored() if split_frames(identity)[0] == () else None


def test_the_models_arms_are_the_codes_non_frame_arms():
    assert VECTORS["arms"] == [arm for arm in ARM_TAGS if arm not in FRAME_ARMS]


@pytest.mark.parametrize(
    "row", VECTORS["rows"], ids=lambda r: f"{';'.join(r['frames'])}|{r['identity']}"
)
def test_what_the_code_composes_is_well_formed_and_reads_back(row: dict[str, Any]):
    frames, identity = row["frames"], row["identity"]
    if (stored := _composed(frames, identity)) is not None:
        assert (row["wf"], stored) == (True, row["stored"])
    if row["wf"]:
        assert split_frames(row["stored"]) == (tuple(frames), identity)


def _dop() -> CallTool[str]:
    return CallTool(name="t", result_schema=str)


MINTED = {
    "step": op_key(Step(name="act", op=_dop())),
    "step named by a composed key": op_key(Step(name=compose_key(t"event;q"), op=_dop())),
    "await": op_key(AwaitEvent(name=Key.parse("e"), schema=str)),
    "ledger append": op_key(AppendLedgerRow(row=LedgerRow(event_id=Key.parse("x")))),
    "ledger read": op_key(ReadLedgerRow(event_id=Key.parse("x"))),
    "artifact": op_key(StoreArtifact(value={"k": 1}, content_type="application/json")),
    "sleep": compose_key(t"sleep:{Index(3)}"),
    "a second placement": op_key(Step(name="act", op=_dop())).occurrence(2),
    "a refusal record": refusal_record(op_key(Step(name="act", op=_dop()))),
    "a gated record": gated_record(op_key(Step(name="act", op=_dop()))),
    "a race's choice": race_choice(2),
    "a race's endings": race_endings(2),
    "the run's governance": GOVERNED,
    "a respawn's cut": respawn_name("r1", 2),
    "a record in a branch": refusal_record(op_key(Step(name="act", op=_dop()))).prefixed(
        gather_prefix(0, 1)
    ),
    "a wake race on an event": wake_race_on_event(0, 0, Key.parse("ev:r1")),
    "a wake race on a structured event": wake_race_on_event(0, 1, Key.parse("approve;r1")),
    "a wake race at a time": wake_race_at_time(0, 0, datetime(2026, 1, 1, tzinfo=UTC)),
}
"""One key of each family the code stores: each keyed op, the positional sleep, an occurrence,
a race branch's records and a race's, the run's governance, a respawn's cut, and the wake races
a Postgres run stores as sleeps."""

WELL_FORMED = {(tuple(r["frames"]), r["identity"]) for r in VECTORS["rows"] if r["wf"]}


@pytest.mark.parametrize("minted", MINTED.values(), ids=list(MINTED))
def test_each_stored_key_family_splits_into_a_pair_the_model_counts_well_formed(minted: Key):
    assert split_frames(minted.stored()) in WELL_FORMED
