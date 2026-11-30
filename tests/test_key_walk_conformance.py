"""`formal/lean/Effective/Keys.lean`'s walk against the walks the code runs.

`walk_nodup` proves that the keys one walk places are pairwise distinct, for every workflow tree,
when the walk numbers ops as `walk` does: occurrences per full key; gather, race and sleep ordinals
per thread of control; a fresh thread per branch; a scope sharing its thread's numbering. These
tests hold the code to that numbering on the vectors' fixture trees:

| test          | what it holds                                                              |
|---------------|----------------------------------------------------------------------------|
| the recorder  | `RecordingHandler` places distinct keys, each one the walk places, and     |
|               | every key every run places; `ReplayHandler` replays the trace, so its walk |
|               | places the same keys                                                       |
| the engines   | a durable run on each engine completes, and its checkpoints, the engine's  |
|               | sleeps included, are distinct keys the walk places and include every key   |
|               | every run places, less an expired sleep in a branch, which writes none     |

The keys every run places are the vectors' `required`: the walk of the tree with each contested
race's branches cut, since the code stops a race's losers at their next admission.
"""

import json
from collections.abc import Callable, Generator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from _conformance import CountingDomain, Fault

from effective.api import call_tool, gather, race, scoped, sleep_until
from effective.engines import TaskState
from effective.handlers.durable import GOVERNED
from effective.handlers.recording import RecordingHandler
from effective.handlers.replay import ReplayHandler
from effective.keys import Key

VECTORS = json.loads(
    (Path(__file__).resolve().parents[1] / "formal" / "key_vectors.json").read_text()
)

TOOL = "step;tool:"


def _thread(ops: list[Any]) -> Callable[[], Generator[Any, Any]]:
    """A workflow that meets `ops` in order, as the walk does."""

    def body() -> Generator[Any, Any]:
        for op in ops:
            match op:
                case "sleep":
                    yield from sleep_until(datetime(2026, 1, 1, tzinfo=UTC))
                case {"step": ident}:
                    assert ident.startswith(TOOL)
                    yield from call_tool(ident.removeprefix(TOOL), {}, int)
                case {"gather": branches}:
                    yield from gather([_thread(b) for b in branches])
                case {"race": branches}:
                    yield from race([_thread(b) for b in branches])
                case {"scoped": [atom, inner]}:
                    yield from scoped(Key.parse(atom), _thread(inner))

    return body


def _tools(ops: list[Any]) -> set[str]:
    found: set[str] = set()
    for op in ops:
        match op:
            case {"step": ident}:
                found.add(ident.removeprefix("step;"))
            case {"gather": branches} | {"race": branches}:
                found.update(*(_tools(b) for b in branches))
            case {"scoped": [_, inner]}:
                found |= _tools(inner)
    return found


def _branch_sleep(key: str) -> bool:
    """A sleep under a gather branch, which an engine writes no checkpoint for once its time has
    passed (`DurableHandler._branch_sleep`)."""
    return "gather:" in key and "sleep:" in key.rsplit(";", 1)[-1]


@pytest.mark.parametrize("fixture", VECTORS, ids=[f["name"] for f in VECTORS])
def test_the_recorder_places_the_keys_the_walk_places(fixture: dict[str, Any]):
    workflow = _thread(fixture["tree"])
    handler = RecordingHandler(responses=dict.fromkeys(_tools(fixture["tree"]), 1))
    handler.run(workflow)
    placed = [entry.key.stored() for entry in handler.trace]
    assert len(set(placed)) == len(placed)
    assert set(fixture["required"]) <= set(placed) <= set(fixture["keys"])
    ReplayHandler(handler.trace).run(workflow)


@pytest.mark.parametrize("fixture", VECTORS, ids=[f["name"] for f in VECTORS])
def test_the_engines_checkpoint_the_keys_the_walk_places(backend, fixture):
    run_id = f"r-{uuid4().hex[:8]}"
    body = _thread(fixture["tree"])
    backend.register(run_id, lambda run_id="": body(), CountingDomain(), Fault(None), ())
    task_id = backend.spawn(run_id, run_id)
    assert backend.run_until_result(task_id).state is TaskState.COMPLETED
    stored = [
        key for key in backend.checkpoint_keys(task_id, exclude=()) if key != GOVERNED.stored()
    ]
    assert len(set(stored)) == len(stored)
    required = {key for key in fixture["required"] if not _branch_sleep(key)}
    assert required <= set(stored) <= set(fixture["keys"])
