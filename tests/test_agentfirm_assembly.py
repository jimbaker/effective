"""The firm as an application, on either engine: every task the assembly registers runs under the
gate that holds each act's policy, so the collector a resolution spawns asks its write-off of the
write-off's policy, and no write-off posts until Alice approves it."""

from datetime import date
from typing import Any
from uuid import uuid4

from _cash import CONTROLLER, Run, fresh, replayed, settlement
from _cash import POLICIES as CONTROLLERS
from _month import ALICE, BOB, POLICIES, SUPERVISION, settled_as

from effective import Usage
from effective.keys import Segment
from effective.parked import answer
from effective.permission import REQUESTED, bindings
from examples.agentfirm import cases
from examples.agentfirm.assembly import operations, register, resolution
from examples.agentfirm.cases import SLA_CAP, Case
from examples.agentfirm.engage import CritiqueWire
from examples.agentfirm.erp.port import Read, Statement
from examples.agentfirm.erp.scripted import ScriptedOdoo
from examples.agentfirm.knowledge import NO_RULES, Pinned
from examples.agentfirm.manifest import Manifest
from examples.agentfirm.paper import AS_CLAIMED
from examples.agentfirm.qtc.collect import WRITE_OFF, Collected
from examples.agentfirm.settle import Settled
from examples.agentfirm.sla.authority import APPROVE_CREDIT
from examples.agentfirm.world import World

CAPPED = {"verdict": "revise", "credit": "12000", "cites": ["MSA-BOB"], "reason": "5.1, 5.2"}
"""The critic's reading of the paper's contract: 25% and 5% of the covered fee."""
ON_THE_DUE_DATE = SUPERVISION.model_copy(update={"ladder": ()})
"""Supervision with no office to offer an overdue debt to: on the due date, a write-off."""


def approved(backend: Any, task: Any, policy: str) -> None:
    """Answer `task`'s one park as Alice, approving the effect `policy` asks about."""
    (park,) = backend.parked(task)
    effect = bindings(backend.ledger_payloads(str(task)), park.wake_event)[policy]
    decision = {"answers": {policy: {"decision": "approve", "effect": effect}}}
    answer(backend.engine, park, decision, by=Segment(ALICE))
    backend.run_until_result(task)


def test_a_resolutions_collector_asks_its_write_off_of_the_policy(backend):
    """The engine's clock is past Bob's due date, so the collector the settlement spawns finds
    the $18,000 overdue at once and, with nobody to offer it to, proposes writing it off."""
    assert date.today() > BOB.due, "the engine's clock reads past the paper's due date"
    case = fresh(SLA_CAP)
    erp = ScriptedOdoo.seeded([case]).erp()
    world = World(
        erp=erp,
        llm=lambda op: AS_CLAIMED,
        critic=lambda op: (CritiqueWire.model_validate(CAPPED), Usage()),
        critiques=frozenset({CritiqueWire}),
        operations=operations(backend.engine),
    )
    register(backend.engine, backend.ledger, world, POLICIES)
    manifest = Manifest(
        case=case,
        books="paper",
        critic=True,
        knowledge=Pinned(height=0, digest=NO_RULES.digest),
        code="tests",
        models={},
        settlement=settled_as(f"run-{uuid4().hex[:8]}", supervision=ON_THE_DUE_DATE),
    )
    task = backend.engine.spawn("resolve", manifest.params())
    backend.run_until_result(task)
    approved(backend, task, APPROVE_CREDIT)
    done = backend.engine.fetch_task_result(task)
    assert done is not None
    settled = Settled.model_validate(done.result)
    assert settled.collector is not None
    collector = type(task)(settled.collector)

    backend.run_until_result(collector)
    (asked,) = [row for row in backend.ledger_payloads(str(collector)) if row["kind"] == REQUESTED]
    assert f"[{WRITE_OFF}]" in asked["request"]
    read = erp.perform(Read(invoice=case.invoice.id), "read")
    assert isinstance(read, Statement)
    assert read.owed == 18000

    approved(backend, collector, WRITE_OFF)
    done = backend.engine.fetch_task_result(collector)
    assert done is not None
    assert Collected.model_validate(done.result).cause == "written-off"


COVERED_AT_20K = SLA_CAP.documents[0].model_copy(
    update={"text": SLA_CAP.documents[0].text.replace("$40,000 is the fee", "$20,000 is the fee")}
)
"""The `sla-cap` contract covering $20,000 of the fee, which no module case holds."""


def admitted(backend: Any, case: Case, briefs: list[str]) -> tuple[Any, str]:
    """`case` admitted in a manifest and resolved by the firm's tasks under the controller's
    approval policy, recording each brief the critic was asked with; the task and its executor."""
    executor = f"run-{uuid4().hex[:8]}"

    def critic(op: Any) -> tuple[CritiqueWire, Usage]:
        briefs.append(str(op.messages))
        return CritiqueWire.model_validate(CAPPED), Usage()

    world = World(
        erp=ScriptedOdoo.seeded([case]).erp(),
        llm=lambda op: AS_CLAIMED,
        critic=critic,
        critiques=frozenset({CritiqueWire}),
        operations=operations(backend.engine),
    )
    register(backend.engine, backend.ledger, world, CONTROLLERS)
    backend.register_body("collect", lambda params, ctx: None)
    manifest = Manifest(
        case=case,
        books="paper",
        critic=True,
        knowledge=Pinned(height=0, digest=NO_RULES.digest),
        code="tests",
        models={},
        settlement=settlement(executor),
    )
    task = backend.engine.spawn("resolve", manifest.params())
    backend.run_until_result(task)
    (park,) = backend.parked(task)
    effect = bindings(backend.ledger_payloads(str(task)), park.wake_event)[APPROVE_CREDIT]
    decision = {"answers": {APPROVE_CREDIT: {"decision": "approve", "effect": effect}}}
    answer(backend.engine, park, decision, by=CONTROLLER)
    backend.run_until_result(task)
    return task, executor


def spawned(backend: Any, task: Any) -> dict[str, Any]:
    """The params `task` was spawned with."""
    (params,) = [params for id, params in backend.enqueued("resolve") if id == task]
    return params


def test_a_run_reads_the_case_its_manifest_admitted(backend):
    """The task's params hold the admitted case, and the critic is briefed on its contract,
    which no module case holds."""
    case = fresh(SLA_CAP).model_copy(
        update={"documents": (COVERED_AT_20K, *SLA_CAP.documents[1:])}
    )
    briefs: list[str] = []
    task, _ = admitted(backend, case, briefs)
    done = backend.engine.fetch_task_result(task)
    assert done is not None
    assert Manifest.admitted(spawned(backend, task)).case == case
    (brief,) = briefs
    assert ("$20,000 is the fee" in brief, "$40,000 is the fee" in brief) == (True, False)


def test_a_replay_reads_the_admitted_case_after_the_module_changed(backend, monkeypatch):
    """The replay is rebuilt from the task's params, with every interpreter raising if called."""
    task, executor = admitted(backend, fresh(SLA_CAP), [])
    done = backend.engine.fetch_task_result(task)
    assert done is not None
    params = spawned(backend, task)
    documents = (COVERED_AT_20K, *SLA_CAP.documents[1:])
    changed = SLA_CAP.model_copy(update={"documents": documents})
    monkeypatch.setattr(cases, "SLA_CAP", changed)
    monkeypatch.setitem(cases.CASES, SLA_CAP.name, changed)
    admission = Manifest.admitted(params)
    assert "$40,000 is the fee" in admission.case.documents[0].text
    run = Run(task, executor, done, params, 0)
    assert replayed(backend, run, resolution(admission)) == done.result
