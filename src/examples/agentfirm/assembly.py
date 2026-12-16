"""The firm as an application: the tasks a deployment registers, each run under one gate that holds
every policy the firm's acts need, so no task reaches an act its policy is missing for.

| task      | what it runs                                      | the acts its gate decides       |
|-----------|---------------------------------------------------|---------------------------------|
| `resolve` | a case `Manifest` admits, through `settle_cash`   | the credit, by its approval     |
|           |                                                   | policy                          |
| `collect` | the obligation a settlement left owed, supervised | a write-off, by its approval    |
|           |                                                   | policy                          |

A settlement spawns its obligation's `collect` child through the world's spawn tool, which
`operations` wires to the app; the child runs under the same gate as its parent, so passing the
credit's policy grants it nothing. A policy governs only rows of its own kind, so one gate
holds them all: the credit's policy, the positive-amount policy on credits, and the
write-off's policy. Each task's registration declares that gate, so the engine pins it in
each run as it is spawned, whichever process spawns it, and `workflow show` names it. With `spans`,
each claim of a task traces its ops to the deployment's sink under the task's id.
"""

from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from effective.api import Effect
from effective.budget import MeasuredBudget
from effective.config.telemetry import Spans, claim_traced
from effective.domain import SPAWN_TOOL, CallTool
from effective.engines import Engine
from effective.handlers.durable import DurableHandler, LedgerWriter
from effective.interpreters.tools import spawn_tool
from effective.permission import Governance

from .knowledge import load_knowledge
from .manifest import Manifest
from .qtc.collect import WRITE_OFF, WRITE_OFF_KIND, Supervision, collect, write_off_policy
from .resolve import resolve
from .settle import TASK_STATE, Result
from .sla.authority import credit_policy, positive
from .sla.claim import CREDIT
from .sla.contract import Cents
from .world import World

GATE = "firm"
"""The gate every task of the firm runs under."""


@dataclass(frozen=True)
class Policies:
    """Whom the firm's acts are asked of, and up to how much, in cents: a credit's approvers and a
    write-off's approvers, each other than the office proposing it."""

    credit: Mapping[str, Cents]
    write_off: Mapping[str, Cents]


def governance(policies: Policies) -> Governance:
    """The firm's gate as data: every policy its acts need, pinned in each task it spawns."""
    return Governance(
        gate=GATE,
        policies=(
            credit_policy(dict(policies.credit)),
            positive(frozenset({CREDIT})),
            write_off_policy(dict(policies.write_off)),
        ),
    )


def gate(policies: Policies, run: str) -> Any:
    """The firm's gate for `run`."""
    return governance(policies).layer(run)


def task_state(engine: Engine) -> Callable[[CallTool[Any]], dict[str, Any]]:
    """The tool that reads where a task is on `engine`, and its result once it completed."""

    def read(op: CallTool[Any]) -> dict[str, Any]:
        held = engine.fetch_task_result(UUID(str(op.args["task"])))
        if held is None:
            return {"state": None, "result": None}
        return {"state": str(held.state), "result": held.result}

    return read


def operations(engine: Engine) -> dict[str, Any]:
    """The world's tools on `engine`: the spawn, enqueuing a child task, a supervisor say, and
    the read of where a spawned task is."""

    def spawner(
        task_name: str,
        params: dict,
        idempotency_key: str,
        queue: str,
        *,
        max_attempts: int | None = None,
    ) -> str:
        return str(engine.spawn(task_name, params, idempotency_key=idempotency_key))

    return {SPAWN_TOOL: spawn_tool(spawner), TASK_STATE: task_state(engine)}


class CapLifted(ValueError):
    """A run whose settlement the contract does not cap, at a worker that runs no experiments."""

    def __init__(self, executor: str) -> None:
        super().__init__(executor)
        self.executor = executor

    def __str__(self) -> str:
        return f"the run {self.executor} lifts the contract's cap, which only an experiment may"


def resolution(admission: Manifest) -> Callable[[], Effect[Result]]:
    """The program that settles what `admission` admits: the snapshot of the firm's knowledge it
    pins, then its case through `settle_cash` under its settlement's settings."""
    settlement = admission.settlement

    def program() -> Effect[Result]:
        knowledge = yield from load_knowledge(admission.books, admission.knowledge)
        resolved = resolve(
            admission.case, critic=admission.critic, settlement=settlement, knowledge=knowledge
        )
        return (yield from resolved())

    return program


def register(
    engine: Engine,
    ledger: Callable[[str], AbstractContextManager[LedgerWriter]],
    world: World,
    policies: Policies,
    layers: Sequence[Any] = (),
    *,
    spans: Spans | None = None,
    experiment: bool = False,
) -> Callable[[str], Any]:
    """Register the firm's tasks on `engine`, either engine, reaching `world`, under
    `gate(policies, ...)` and then `layers`; the gate for a run, as the tasks build it. Each
    execution of a task writes the ledger `ledger` opens for its task id, held open for that
    execution alone: a Postgres writer is closed when the execution completes, parks or raises.
    A run that resolves a case reaches `world` as it faces that case (`World.facing`). A run whose
    contract does not cap its credit fails before any effect, unless this is an `experiment`.
    """
    pinned = governance(policies)

    def governed(
        ctx: Any, run: str, reached: World, program: Callable[[], Any], **kwargs: Any
    ) -> Any:
        task = str(ctx.task_id)
        with claim_traced(spans, task) as traces, ledger(task) as writer:
            handler = DurableHandler(
                ctx,
                reached.domain(traces),
                ledger=writer,
                op_layers=layers,
                governance=pinned,
                gate_run=run,
                **kwargs,
            )
            return handler.run(program)

    @engine.register_task("resolve", governance=pinned)
    def resolving(params: dict[str, Any], ctx: Any) -> Any:
        admission = Manifest.admitted(params)
        settlement = admission.settlement
        if not (settlement.enforce_entitlement or experiment):
            raise CapLifted(settlement.executor)
        budget = None
        if admission.budget is not None:
            budget = MeasuredBudget(overall=float(admission.budget), run_id=settlement.executor)
        facing = world.facing(admission.case)
        return governed(ctx, settlement.executor, facing, resolution(admission), budget=budget)

    @engine.register_task("collect", governance=pinned)
    def supervisor(params: dict[str, Any], ctx: Any) -> Any:
        terms = Supervision.model_validate(params["supervision"])
        watched = params["obligation"], params["invoice"], params["remitted"]
        number = params.get("number", 0)
        return governed(
            ctx,
            str(ctx.task_id),
            world,
            lambda: collect(*watched, terms, params["episode"], number),
            requires={WRITE_OFF: WRITE_OFF_KIND},
        )

    return lambda run: gate(policies, run)
