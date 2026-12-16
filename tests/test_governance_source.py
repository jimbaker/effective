"""No task body can drop the gate its run is governed by.

Where a run's governance comes from is `durable._governance_of`'s table. The pin is read from the
params the store holds, so a registration that hands its handler no `params=`, or a body that
changes the dict it was handed, still runs under its pin; a branch spawns under its parent's
record; and a respawn's successor keeps of the substrate's params only what the store holds and
what the record pins. These are the handler's logic, so they run once, on SQLite in memory.
"""

from uuid import uuid4

import pytest
from _conformance import Fault, SqliteBackend

from effective.api import append_ledger, gather, respawn_generation
from effective.cost import MeteredInterpreter, Usage
from effective.domain import SPAWN_TOOL
from effective.engines.sqlite import SqliteLedger
from effective.handlers.durable import DurableHandler
from effective.interpreters.tools import make_tool_runner, spawn_tool
from effective.keys import Name, compose_key
from effective.ops import DONE_EVENT_PARAM, GOVERNANCE_PARAM, LedgerRow
from effective.permission import ApprovalPolicy, Governance, PositiveConfig
from effective.spawning import spawn_child

WRITE_OFF = ApprovalPolicy(
    policy="approve-write-off",
    row="write-off",
    prompt="approve this write-off?",
    measure="amount",
    approvers={"controller": 1000},
    terms=("amount",),
)
OFFICE = Governance(gate="office", policies=(WRITE_OFF,))
LAX = Governance(
    gate="office",
    policies=(PositiveConfig(policy="lax", rows=frozenset({"memo"}), reason="moves no money"),),
)


@pytest.fixture
def in_process():
    store = SqliteBackend()
    yield store
    store.close()


def _spawning(backend) -> MeteredInterpreter:
    return MeteredInterpreter(
        llm=lambda _op: ("", Usage()),
        tools=make_tool_runner({}, agents={SPAWN_TOOL: spawn_tool(backend.spawner)}),
    )


def _writes_off():
    row = LedgerRow(
        event_id=compose_key(t"write-off-row:{Name('w0')}"),
        kind="write-off",
        amount=500,
        proposed_by="office",
    )
    yield from append_ledger(row)
    return "written off"


def _spawns_one(child: str):
    yield from spawn_child(child, "c0", {})
    return "spawned"


def _spawns_one_in_a_branch(child: str):
    yield from gather([lambda: _spawns_one(child)])
    return "spawned"


def _child_parks(in_process, parent_program, child_body) -> bool:
    token = uuid4().hex[:8]
    child, parent, run = f"writer-{token}", f"office-{token}", f"run-{token}"
    in_process.register_body(child, child_body(run))
    in_process.register(
        parent,
        lambda _rid: parent_program(child),
        _spawning(in_process),
        Fault(),
        (),
        governance=OFFICE,
    )
    assert in_process.run_until_result(in_process.spawn(parent, run)).state == "completed"
    ((child_id, _),) = in_process.enqueued(child)
    in_process.run_until_result(child_id)
    return bool(in_process.parked(child_id))


def _given_no_params(in_process):
    def body(run: str):
        def task(_params, ctx):
            ledger = SqliteLedger(in_process.app.conn, run, in_process.app.write_lock)
            return DurableHandler(ctx, _spawning(in_process), ledger=ledger).run(_writes_off)

        return task

    return body


def _given_its_params(in_process):
    def body(run: str):
        def task(params, ctx):
            ledger = SqliteLedger(in_process.app.conn, run, in_process.app.write_lock)
            handler = DurableHandler(ctx, _spawning(in_process), ledger=ledger)
            return handler.run(_writes_off)

        return task

    return body


@pytest.mark.parametrize(
    ("parent", "registered"),
    [
        (_spawns_one, _given_no_params),
        (_spawns_one_in_a_branch, _given_its_params),
    ],
    ids=["registered without its params", "spawned from a branch"],
)
def test_a_child_is_governed_by_its_spawners_pin(in_process, parent, registered):
    assert _child_parks(in_process, parent, registered(in_process))


@pytest.mark.parametrize(
    ("governance", "spawned"),
    [(OFFICE, {DONE_EVENT_PARAM: "spawn-done:parent"}), (None, {})],
    ids=["governed, answering a parent", "ungoverned, answering none"],
)
def test_a_successor_keeps_what_the_store_holds_of_its_predecessor(
    in_process, governance, spawned
):
    token = uuid4().hex[:8]
    chain, run = f"chain-{token}", f"run-{token}"
    written = {
        GOVERNANCE_PARAM: LAX.model_dump(mode="json"),
        DONE_EVENT_PARAM: "spawn-done:elsewhere",
    }

    def program(_rid: str):
        yield from respawn_generation(
            task=chain, generation=1, state=None, params=written, run_id=run
        )

    in_process.register(chain, program, _spawning(in_process), Fault(), (), governance=governance)
    in_process.run_until_result(in_process.spawn(chain, run, params=spawned))
    (_, successor) = in_process.enqueued(chain)[1]
    pinned = {GOVERNANCE_PARAM: None if governance is None else governance.model_dump(mode="json")}
    held = {k: successor[k] for k in (GOVERNANCE_PARAM, DONE_EVENT_PARAM) if k in successor}
    assert held == {**pinned, **spawned}
