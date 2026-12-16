"""The firm's settlements through `settle_cash` driven on either engine, for the suites that read
what a settlement asked, who decided and what it posted: fresh cases, a settlement's settings, the
firm's gate as the assembly builds it, and a driver answering each park as the next approver."""

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from types import MappingProxyType
from typing import Any
from uuid import UUID, uuid4

from _conformance import Fault
from _turns import Turns

from effective import Usage
from effective.api import Effect
from effective.cost import MeteredInterpreter
from effective.domain import SPAWN_TOOL
from effective.govern import GateState, Policy, Proceed, Verdict, approvers_for, govern
from effective.handlers.durable import GOVERNED, DurableHandler
from effective.interpreters.tools import spawn_tool
from effective.keys import Segment
from effective.keys.frame import split_frames
from effective.ops import AppendLedgerRow
from effective.parked import answer
from effective.permission import DECIDED, REQUESTED, announced, bindings, decided
from effective.viewing import ViewingCtx
from examples.agentfirm.assembly import GATE, Policies, resolution, task_state
from examples.agentfirm.assembly import gate as firm_gate
from examples.agentfirm.cases import Case
from examples.agentfirm.deployment import PROPOSER
from examples.agentfirm.engage import CritiqueWire, Proposal
from examples.agentfirm.erp.port import Apply, Entry, ErpOp, ErpResult, Refused
from examples.agentfirm.erp.scripted import ScriptedOdoo
from examples.agentfirm.knowledge import Pinned
from examples.agentfirm.manifest import Manifest
from examples.agentfirm.paper import AS_CLAIMED
from examples.agentfirm.qtc.collect import Supervision, write_off_policy
from examples.agentfirm.settle import TASK_STATE, Settlement
from examples.agentfirm.sla.authority import APPROVE_CREDIT, credit_policy, positive
from examples.agentfirm.sla.claim import CREDIT
from examples.agentfirm.world import World

SUPERVISION = Supervision(
    ladder=("collections", "collections-lead"), grace_days=14, offer_days=3, watches=8
)
CONTROLLER = Segment("controller")
POLICIES = Policies(credit={str(CONTROLLER): 5_000_000}, write_off={str(CONTROLLER): 5_000_000})
"""The controller's limit: a credit or a write-off up to $50,000."""
CAPPED = {"verdict": "revise", "credit": "12000", "cites": ["MSA-BOB"], "reason": "5.1, 5.2"}
"""The critic's reading of the paper's contract: 25% and 5% of the covered fee."""
REVIEWER = Segment("reviewer")
"""An approver outside every policy."""


def fresh(case: Case, tag: str | None = None) -> Case:
    """`case` under invoice, payment and customer ids no other scenario uses, its contract's
    customer with them."""
    tag = tag or uuid4().hex[:8]
    terms = case.terms
    if terms is not None and terms.sla is not None:
        sla = terms.sla
        contract = sla.contract.model_copy(update={"customer": f"{sla.contract.customer}-{tag}"})
        terms = terms.model_copy(update={"sla": sla.model_copy(update={"contract": contract})})
    customer = f"{case.invoice.customer}-{tag}"
    invoice = case.invoice.model_copy(
        update={"id": f"{case.invoice.id}-{tag}", "customer": customer}
    )
    payment = case.payment.model_copy(
        update={"id": f"{case.payment.id}-{tag}", "customer": customer}
    )
    return case.model_copy(update={"invoice": invoice, "payment": payment, "terms": terms})


def settlement(executor: str, bound: int = 3, attempts: int = 4) -> Settlement:
    """The firm's settlement settings for `executor`, proposed by the clerk, with `bound`
    attempts."""
    return Settlement(
        executor=executor,
        proposer=str(PROPOSER),
        attempts=attempts,
        settlement_attempts=bound,
        supervision=SUPERVISION,
        remitted=1,
    )


def gate(
    run_id: str,
    passed: list[tuple[Segment | None, ...]] | None = None,
    beside: Sequence[Policy] = (),
) -> Any:
    """The firm's gate for `run_id`, as the assembly builds it, under the controller's
    limit; with `passed`, the credit's policy records into it who had decided each time
    it let a credit through, and `beside` are policies the gate holds after the firm's."""
    if passed is None and not beside:
        return firm_gate(POLICIES, run_id)
    credit = credit_policy(dict(POLICIES.credit))
    return govern(
        credit if passed is None else watched(credit, passed),
        positive(frozenset({CREDIT})),
        write_off_policy(dict(POLICIES.write_off)),
        *beside,
        gate=GATE,
        run_id=run_id,
        announce=announced,
        decided=decided,
    )


def watched(policy: Policy, passed: list[tuple[Segment | None, ...]]) -> Policy:
    """`policy`, recording who had decided the credit each time it lets a credit row through."""

    def watching(op: Any, state: GateState) -> Verdict:
        match verdict := policy(op, state):
            case Proceed() if isinstance(op, AppendLedgerRow) and op.row.kind == CREDIT:
                passed.append(tuple(approvers_for(state, APPROVE_CREDIT)))
        return verdict

    return watching


@dataclass
class RefusingApply:
    """The scripted Odoo, refusing the application of `refused` memos whose key names the credit's
    posting."""

    inner: Any
    refused: int = 1
    times: list[str] = field(default_factory=list)

    def perform(self, op: ErpOp, key: str) -> ErpResult:
        match op:
            case Apply() if "sla-memo:apply-credit" in key and len(self.times) < self.refused:
                self.times.append(key)
                return Refused(reason="the invoice is closed for the period")
            case _:
                return self.inner.perform(op, key)

    def entries(self, invoice: str) -> list[Entry]:
        return self.inner.entries(invoice)

    def residual(self, document: str) -> Decimal:
        return self.inner.residual(document)

    def keyed(self, invoice: str) -> int:
        return self.inner.keyed(invoice)


def proposed(*stopping: Proposal, then: Proposal = AS_CLAIMED) -> Callable[[Any], Proposal]:
    """The firm's model: `then`, asked first with each of `stopping` in turn."""
    queued = iter(stopping)
    return lambda op: next(queued, then)


def world(
    backend,
    cases: Sequence[Case],
    proposer: Callable[[Any], Proposal] | None = None,
    refused: int = 0,
    odoo: ScriptedOdoo | None = None,
    critiques: Sequence[Mapping[str, Any]] = (),
) -> World:
    """`cases`' books on the scripted Odoo, the firm's model and its critic, which answers with
    each of `critiques` in turn and then `CAPPED`, and the engine's spawn for an obligation's
    supervisor."""
    queued = iter(critiques)
    erp = (odoo or ScriptedOdoo.seeded(cases)).erp()
    return World(
        erp=erp if refused == 0 else RefusingApply(erp, refused),
        llm=proposer or proposed(),
        critic=lambda op: (CritiqueWire.model_validate(next(queued, CAPPED)), Usage()),
        critiques=frozenset({CritiqueWire}),
        operations={
            SPAWN_TOOL: spawn_tool(backend.spawner),
            TASK_STATE: task_state(backend.engine),
        },
    )


@dataclass(frozen=True)
class Run:
    task_id: UUID
    run_id: str
    snapshot: Any
    params: dict[str, Any]
    parks: int
    """How many parks were answered."""

    @property
    def result(self) -> Any:
        return self.snapshot.result


def driven(
    backend,
    world: World,
    program: Callable[[str], Effect[Any]],
    decision: str = "approve",
    *,
    approvers: Sequence[Segment] | None = None,
    fault: Fault | None = None,
    turns: Turns | None = None,
    inner: tuple[Any, ...] = (),
    finished: bool = True,
    passed: list[tuple[Segment | None, ...]] | None = None,
    beside: Sequence[Policy] = (),
    gates: Callable[[str], tuple[Any, ...]] = lambda run_id: (),
    answers: Mapping[str, Any] = MappingProxyType({}),
    hypothetical: bool = False,
    params: Callable[[str], Mapping[str, Any]] = lambda run_id: {},
) -> Run:
    """Run `program` of the run's id, spawned with its `params`, under the firm's gate and `inner`
    within it, answering each park with `decision` as the next of `approvers`, the controller
    every time by default. With `finished`, the run must complete; otherwise it stops when
    `approvers` run out. `passed`
    records who had decided each time the credit's policy let a credit through. `beside`
    are policies the firm's gate holds after its own, `gates` the run's gates inside it, and
    `answers` what each other policy a park asks is told; a park asking one it does not cover
    fails the run. With `hypothetical`, the run writes a hypothetical ledger, which every canonical
    reader fences off."""
    run_id, domain = f"f-{uuid4().hex[:8]}", world.domain()
    gated = (gate(run_id, passed, beside), *gates(run_id), *inner)
    layers = gated if turns is None else (turns.layer(), *gated)
    claiming = None if turns is None else turns.claiming(domain)
    backend.register(
        run_id,
        lambda _: program(run_id),
        domain,
        fault or Fault(None),
        layers,
        fresh=claiming,
        hypothetical=hypothetical,
    )
    task_id = backend.spawn(run_id, run_id, params=params(run_id))
    snapshot = backend.run_until_result(task_id)
    waiting = None if approvers is None else list(approvers)
    parks = 0
    while (parked := backend.parked(task_id)) and (waiting is None or waiting):
        for park in parked:
            if waiting is not None and not waiting:
                break
            by = CONTROLLER if waiting is None else waiting.pop(0)
            rows = (backend.hypothetical_payloads if hypothetical else backend.ledger_payloads)(
                run_id
            )
            bound = bindings(rows, park.wake_event)
            decided_on: dict[str, Any] = {}
            for policy in asked_at(rows, park.wake_event):
                if policy == APPROVE_CREDIT:
                    decided_on[policy] = {"decision": decision, "effect": bound[policy]}
                else:
                    assert policy in answers, f"the park asks {policy}, which no answer covers"
                    decided_on[policy] = {**answers[policy], "effect": bound[policy]}
            resolution = {"answers": decided_on}
            answer(backend.engine, park, resolution, by=by)
            parks += 1
        snapshot = backend.run_until_result(task_id)
    if finished:
        assert snapshot.state == "completed", snapshot
    ((_, params),) = backend.enqueued(run_id)
    return Run(task_id, run_id, snapshot, params, parks)


def admitted(backend, world: World, admit: Callable[[str], Manifest], **driving: Any) -> Run:
    """`driven` on what `admit` admits for the run: its manifest rides in the run's params, as the
    firm's tasks are spawned with it, and its program is the one those tasks run."""
    return driven(
        backend,
        world,
        lambda run_id: resolution(admit(run_id))(),
        params=lambda run_id: admit(run_id).params(),
        **driving,
    )


def asked_at(rows: Sequence[Mapping[str, Any]], wake_event: str) -> list[str]:
    """The policies the park registered as `wake_event` asks, from its latest request row."""
    parked = split_frames(wake_event)

    def here(row: Mapping[str, Any]) -> bool:
        frames, identity = split_frames(row["park"])
        return parked == ((*row["frames"], *frames), identity)

    (*_, row) = [row for row in rows if row["kind"] == REQUESTED and here(row)]
    return re.findall(r"\[([^\]]+)\]", row["request"])


def asked(backend, run_id: str) -> list[dict[str, Any]]:
    """The approval requests `run_id` announced, oldest first."""
    return [row for row in backend.ledger_payloads(run_id) if row["kind"] == REQUESTED]


def approvers(backend, run_id: str) -> list[str]:
    """Who decided each of `run_id`'s parks, oldest first, whether or not it counted."""
    return [row["approver"] for row in backend.ledger_payloads(run_id) if row["kind"] == DECIDED]


def _unasked(op: Any) -> Any:
    raise AssertionError(f"a replay called the world: {op!r}")


def replayed(
    backend,
    run: Run,
    program: Callable[[], Effect[Any]],
    walked: list[tuple[Segment | None, ...]] | None = None,
    *,
    gated: Callable[[str], Any] = gate,
) -> Any:
    """`run` replayed from `program`, the program it ran, under the gate `gated` gives its id, the
    firm's unless a suite ran it under another, with an interpreter that refuses every call: it
    answers from what the run recorded alone. `walked` records who had decided each time the
    firm's policy let a credit through."""
    raw = backend.unclaimed_ctx(run.task_id)
    try:
        ctx = raw
        if backend.name == "postgres":
            from effective.engines.absurd import ConcurrentAbsurdCtx

            ctx = ConcurrentAbsurdCtx(raw)
        states = backend.checkpoint_states(run.task_id)
        viewer = ViewingCtx(ctx, states)
        unasked = MeteredInterpreter(llm=_unasked, tools=_unasked, judge=_unasked)
        # A run that recorded its gate replays under the record; one that recorded none takes the
        # firm's gate here, where `walked` can watch it.
        recorded = states.get(GOVERNED) is not None
        assert not (recorded and walked is not None), "a recorded gate cannot be watched"
        held = gated(run.run_id) if walked is None else gate(run.run_id, walked)
        layers = () if recorded else (held,)
        handler = DurableHandler(viewer, unasked, ledger=None, op_layers=layers)
        return handler.run(program)
    finally:
        if backend.name == "postgres":
            raw._conn.close()


@dataclass
class Briefed:
    """A scripted world, and the brief each of its models was asked with."""

    world: World
    proposals: list[str] = field(default_factory=list)
    critiques: list[str] = field(default_factory=list)


def briefed(
    backend, cases: Sequence[Case], critique: Mapping[str, Any] = CAPPED, **more: Any
) -> Briefed:
    """`world` over `cases`, recording each brief its proposer and critic are asked with; `more`
    is passed to `World`, the snapshots its knowledge tool answers say."""

    def proposer(op: Any) -> Any:
        scripted.proposals.append(str(op.messages))
        return AS_CLAIMED

    def critic(op: Any) -> tuple[Any, Usage]:
        scripted.critiques.append(str(op.messages))
        return CritiqueWire.model_validate(critique), Usage()

    scripted = Briefed(
        World(
            erp=ScriptedOdoo.seeded(cases).erp(),
            llm=proposer,
            critic=critic,
            critiques=frozenset({CritiqueWire}),
            operations={
                SPAWN_TOOL: spawn_tool(backend.spawner),
                TASK_STATE: task_state(backend.engine),
            },
            **more,
        )
    )
    return scripted


def admission(
    case: Case, books: str, pinned: Pinned, run_id: str, *, critic: bool = True
) -> Manifest:
    """What a resolution of `case` admits: the books, the knowledge it pins, its settlement by
    `run_id`."""
    return Manifest(
        case=case,
        books=books,
        critic=critic,
        knowledge=pinned,
        code="tests",
        models={"proposer": "scripted", "critic": "scripted"},
        settlement=settlement(run_id),
    )
