"""`formal/quint/govern_park.qnt`'s runs, replayed on both engines.

The model's workflow calls one tool twice, each call gated by a `govern` gate with a run-scoped
accumulator (`budget`) and an approval (`permission`); a refusal is caught and reported. Each
model step is taken on the code, and after it the tape and what the engine shows off the tape
are compared with the model's state (`tests/_replay.py`)."""

from typing import Any

import _itf as itf
import _replay
import pytest
from _authority import answering, decided, settling
from _conformance import Fault
from _steps import called, called_step

from effective import permission
from effective.api import call_tool
from effective.checkpoints import is_engine_internal
from effective.cost import marked
from effective.domain import CallTool, DomainOp
from effective.govern import (
    ApprovalRequest,
    GateState,
    Proceed,
    Refused,
    Unbound,
    govern,
    park,
    run_answers_for,
)
from effective.handlers.durable import GOVERNED
from effective.keys import Key
from effective.ops import Step, WorkflowOp
from effective.permission import Escalate

OPS = (0, 1)
NEED = 2
MAX_PASSES = 2
GATE = "spend"
TOOL = "pay"


class Payments:
    """The domain: each call of the gated tool counted."""

    def __init__(self) -> None:
        self.calls = 0

    def run(self, op: DomainOp) -> Any:
        assert isinstance(op, CallTool)
        self.calls += 1
        return self.calls


def gated(op: WorkflowOp) -> bool:
    return isinstance(op, Step) and getattr(op.op, "name", None) == TOOL


def budget(op: WorkflowOp, state: GateState) -> Any:
    """The accumulator: proceeds once the run's grants total `NEED`."""
    if not gated(op) or sum(a["grant"] for a in run_answers_for(state, "budget")) >= NEED:
        return Proceed()
    return park(ApprovalRequest("budget", "grant more?"))


def approval(op: WorkflowOp, state: GateState) -> Any:
    """The settlement: `permission.as_policy` over a tier that always escalates."""
    if not gated(op):
        return Proceed()
    return permission.as_policy([lambda _op: Escalate()])(op, state)


def why(refused: Refused) -> str:
    """The model's word for a refusal: a decision on another effect, a policy's own refusal, or
    `max_passes` reached, which no policy gives."""
    if isinstance(refused, Unbound):
        return "unbound"
    return "reject" if refused.refusals else "passes"


class GovernRun:
    """The adapter for `govern_park.qnt`: its workflow on an engine, stepped as the model steps.

    - `answer(grant, approve, bound)`: a decision is emitted under the name the engine reports the
      task parked on, granting `grant` and approving or rejecting, on the op's effect when `bound`
      and else on another call's. An event is the engine's, not the run's, so the tape gains
      nothing.
    - `claim`: one claim of the task. It appends each op the claim runs, holding the effect's
      value, which counts its runs, and the first claim also its admission record
      (`GOVERNED`), which the model leaves out.

    Off the tape: the name the task is parked on, as the engine's reader of parked tasks reports
    it; how many times the effect ran; and the task's result once it has completed."""

    def __init__(self, backend: Any, clock: Any) -> None:
        self.backend = backend
        token = "t" + __import__("uuid").uuid4().hex[:8]
        self.run_id = f"run-{token}"

        def wf(_run_id: str):
            for k in OPS:
                try:
                    yield from call_tool(TOOL, {}, int)
                except Refused as refused:
                    return {"refused": k, "why": why(refused)}
            return {"done": list(OPS)}

        self.effects = Payments()
        gate = govern(budget, approval, gate=GATE, run_id=self.run_id, max_passes=MAX_PASSES)
        name = f"govern-model-{token}"
        backend.register(name, wf, self.effects, Fault(), (gate,))
        # Spawned as this release spawns a run, holding every feature (`ROUTED_ANSWERS` among
        # them), as the model's gate files an answer only under a policy that asked.
        self.task = backend.spawn(name, self.run_id, params=marked({}))
        self.snap: Any = None
        self.ran: set[int] = set()
        self.admitted = False
        self.op_key = called_step(TOOL)
        self.keys = {0: self.op_key, 1: Key.parse(self.op_key).occurrence(2).stored()}
        """Each op's checkpoint name: the walk places the tool's second call as `#2`."""

    def park_name(self, k: int, p: int) -> str:
        """The name the gate asks op k's pass p under: the op's key, which both calls share,
        and the op's occurrence."""
        return GateState(
            run_id=self.run_id, gate=GATE, op_key=self.op_key, pass_n=p, occurrence=k
        ).park_name.stored()

    def step(self, step: _replay.Step) -> None:
        action, grant, approve, bound = step.action
        match action:
            case "answer":
                [parked] = self.backend.parked(self.task)
                decision = "approve" if approve else "reject"
                on = called(TOOL, {} if bound else {"to": "another payee"})
                resolution = {
                    "budget": answering(on, grant=grant),
                    "permission": settling(on, decision),
                }
                self.backend.emit_event(
                    self.task, Key.parse(parked.wake_event), decided({"answers": resolution})
                )
            case "claim":
                self.backend.engine.work_batch()
                self.snap = self.backend.engine.fetch_task_result(self.task)

    def tape(self) -> dict[str, Any]:
        """The run's checkpoints by name, less the engine's own rows."""
        states = self.backend.checkpoint_states(self.task)
        return {k.stored(): v for k, v in states.items() if not is_engine_internal(k.stored())}

    def segment(self, step: _replay.Step) -> dict[str, Any]:
        """Each op the claim runs, holding its effect's value, which counts its runs; the first
        claim also records its admission."""
        if step.action[0] != "claim":
            return {}
        new = sorted(step.state["record"] - self.ran)
        segment: dict[str, Any] = {self.keys[k]: len(self.ran) + i + 1 for i, k in enumerate(new)}
        if not self.admitted:
            segment[GOVERNED.stored()] = None
            self.admitted = True
        self.ran |= set(new)
        return segment

    def observe(self) -> tuple[Any, ...]:
        parked = [p.wake_event for p in self.backend.parked(self.task)]
        done = self.snap is not None and self.snap.state == "completed"
        return (
            parked[0] if parked else None,
            self.effects.calls,
            self.snap.result if done else None,
        )

    def expect(self, state: _replay.State) -> tuple[Any, ...]:
        match state["phase"]:
            case "done":
                result: Any = {"done": list(OPS)}
            case "refused":
                result = {"refused": state["refusedAt"], "why": state["refusal"]}
            case _:
                result = None
        waiting = state["waitingAs"]
        return (
            self.park_name(waiting["op"], waiting["pass"]) if state["phase"] == "parked" else None,
            len(state["record"]),
            result,
        )


@pytest.mark.parametrize(
    "trace",
    itf.replays(
        "tests/test_govern_replay.py::"
        "test_each_run_of_the_govern_model_runs_as_the_model_on_both_engines"
    ),
    ids=lambda trace: trace.name,
)
def test_each_run_of_the_govern_model_runs_as_the_model_on_both_engines(trace, held_backend):
    """A run of `govern_park.qnt` that ends done or refused (`just formal-traces` writes them
    from the model's witnesses), replayed on an engine step by step: at each step the tape gains
    the ops the model's claim runs, the task is parked on the name the model's gate asks under,
    and the effect has run as often as the model's ops have; once the model's run ends, the task
    has completed with the model's result."""
    run = itf.states(trace.file)
    assert run[-1]["phase"] in ("done", "refused"), "the trace must end"
    _replay.replay_taped(run, GovernRun(*held_backend))
