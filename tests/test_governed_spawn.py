"""A spawned child's ops pass the gate its parent was governed by, on both engines.

The parent's handler pins its `Governance` in each child's spawn params, and the child's handler
builds the same gate from them, so a child registered with no gate of its own is governed as its
parent is. A child whose kind requires a policy its gate lacks is refused before it runs.
"""

from collections.abc import Mapping
from types import MappingProxyType
from typing import Any
from uuid import uuid4

import pytest
from _conformance import Fault

from effective.api import append_ledger
from effective.cost import MeteredInterpreter, Usage
from effective.domain import SPAWN_TOOL
from effective.interpreters.tools import make_tool_runner, spawn_tool
from effective.keys import Name, Segment, compose_key
from effective.ops import LedgerRow
from effective.parked import answer
from effective.permission import ApprovalPolicy, Governance, PositiveConfig, bindings
from effective.spawning import ChildFailed, ChildRefused, join_answer, spawn_child

POSITIVE = PositiveConfig(policy="positive", rows=frozenset({"payout"}), reason="moves no money")
GOVERNED = Governance(gate="firm", policies=(POSITIVE,))


def _spawning(backend) -> MeteredInterpreter:
    return MeteredInterpreter(
        llm=lambda _op: ("", Usage()),
        tools=make_tool_runner({}, agents={SPAWN_TOOL: spawn_tool(backend.spawner)}),
    )


def _pays_nothing(_params: Any):
    row = LedgerRow(event_id=compose_key(t"payout-row:{Name('p0')}"), kind="payout", amount=0)
    yield from append_ledger(row)
    return "paid"


def _run(
    backend, governance: Governance | None, requires: Mapping[str, str] = MappingProxyType({})
):
    token = uuid4().hex[:8]
    child, parent = f"payer-{token}", f"parent-{token}"
    backend.register_child(
        child, f"run-{token}", _pays_nothing, _spawning(backend), Fault(), requires=requires
    )

    def program(_run_id: str):
        spawned = yield from spawn_child(child, "c0", {})
        try:
            return (yield from join_answer(spawned))
        except ChildRefused as refused:
            return f"refused: {refused}"
        except ChildFailed as failed:
            return f"failed: {failed}"

    backend.register(parent, program, _spawning(backend), Fault(), (), governance=governance)
    task_id = backend.spawn(parent, f"run-{token}")
    return backend.run_until_result(task_id)


def test_a_child_is_governed_by_the_gate_its_parent_pinned(backend):
    snap = _run(backend, GOVERNED)
    assert snap.state == "completed", snap
    assert snap.result.startswith("refused:")
    assert "moves no money" in snap.result


def test_a_child_of_an_ungoverned_parent_runs_ungoverned(backend):
    snap = _run(backend, None)
    assert (snap.state, snap.result) == ("completed", "paid")


def test_a_child_whose_kind_requires_a_policy_its_gate_lacks_is_refused(backend):
    snap = _run(backend, None, requires={"positive": "payout"})
    assert snap.state == "completed", snap
    assert snap.result.startswith("failed:")
    assert "Ungoverned" in snap.result


WRITE_OFF = ApprovalPolicy(
    policy="approve-write-off",
    row="write-off",
    prompt="approve this write-off?",
    measure="amount",
    approvers={"controller": 1000},
    terms=("amount",),
)


def _writes_off(_params: Any):
    row = LedgerRow(
        event_id=compose_key(t"write-off-row:{Name('w0')}"),
        kind="write-off",
        amount=500,
        proposed_by="office",
    )
    yield from append_ledger(row)
    return "written off"


@pytest.mark.parametrize(
    ("decision", "heard"),
    [("approve", "written off"), ("reject", "refused: Refused: not approved")],
)
def test_a_child_asks_its_write_off_of_the_policy_its_parent_pinned(backend, decision, heard):
    token = uuid4().hex[:8]
    child, parent = f"writer-{token}", f"office-{token}"
    backend.register_child(child, f"run-{token}", _writes_off, _spawning(backend), Fault())

    def program(_run_id: str):
        spawned = yield from spawn_child(child, "c0", {})
        try:
            return (yield from join_answer(spawned))
        except ChildRefused as refused:
            return f"refused: {refused}"

    governed = Governance(gate="office", policies=(WRITE_OFF,))
    backend.register(parent, program, _spawning(backend), Fault(), (), governance=governed)
    task_id = backend.spawn(parent, f"run-{token}")
    backend.run_until_result(task_id)
    ((child_id, _),) = backend.enqueued(child)
    backend.run_until_result(child_id)
    (parked,) = backend.parked(child_id)
    effect = bindings(backend.ledger_payloads(f"run-{token}"), parked.wake_event)[
        "approve-write-off"
    ]
    resolution = {"answers": {"approve-write-off": {"decision": decision, "effect": effect}}}
    answer(backend.engine, parked, resolution, by=Segment("controller"))
    backend.run_until_result(child_id)
    assert backend.run_until_result(task_id).result.startswith(heard)
