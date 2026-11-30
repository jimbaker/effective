"""`formal/quint/budget_confluence.qnt`'s runs, replayed on both engines.

The model's run asks once before a gather, gathers two branches under a measured ceiling of $14,
and asks once after it. Each branch has its share of what the run had left when the gather began,
$5 after the first ask's $4. Branch 0 asks twice, catches the refusal of its second ask, and
calls a tool; branch 1 asks twice and does not catch its refusal, so the round raises, and the
run catches that and makes its last ask. The model's schedule of the branches' ops is forced on
the code by a turnstile (`tests/_schedules.py`), the whole run is taken at once, and the tape and
what the run shows are compared with the model's at every step (`tests/_replay.py`'s
`replay_scheduled`)."""

from collections.abc import Sequence
from contextlib import suppress
from typing import Any

import _itf as itf
import _replay
import _shapes
import pytest
from _schedules import Turnstile, step_name
from _steps import called_step, placed_step

from effective.api import Effect, ask_llm, call_tool, direct_tool_key, gather
from effective.checkpoints import is_engine_internal
from effective.cost import MeteredInterpreter, Usage
from effective.govern import BudgetRefused
from effective.handlers.durable import GOVERNED

CEILING = 14.0
COST = {"first": 4.0, "a10": 6.0, "a11": 6.0, "b20": 6.0, "b21": 6.0, "last": 6.0}
"""Each ask's cost in dollars, by its name: the model's costs."""

LABEL = {10: "a10", 11: "a11", 12: direct_tool_key("t12").stored(), 20: "b20", 21: "b21"}
"""The turnstile's label for each of the branches' ops, by the model's op id."""

BRANCH = {10: 0, 11: 0, 12: 0, 20: 1, 21: 1}


def key(op: int) -> str:
    """Where the code stores the model's branch op `op`, under its branch's frame."""
    frames = f"gather:0,{BRANCH[op]};"
    return called_step("t12", frames) if op == 12 else placed_step(LABEL[op], "llm", frames)


def asking(name: str) -> Effect[str]:
    return ask_llm(name, name, str)


def branch_zero() -> Effect[None]:
    for name in ("a10", "a11"):
        with suppress(BudgetRefused):
            yield from asking(name)
    yield from call_tool("t12", {}, int)


def branch_one() -> Effect[None]:
    yield from asking("b20")
    yield from asking("b21")


def program(_run_id: str) -> Effect[str]:
    yield from asking("first")
    with suppress(BudgetRefused):  # the round's refusals, in a group
        yield from gather([branch_zero, branch_one])
    try:
        yield from asking("last")
    except BudgetRefused:
        return "refused"
    return "ran"


def domain() -> MeteredInterpreter:
    return MeteredInterpreter(
        llm=lambda op: (
            "ans",
            Usage(prompt_tokens=1, completion_tokens=1, cost=COST[op.messages]),
        ),
        tools=lambda _op: 0,
    )


class BudgetRun:
    """The adapter for `budget_confluence.qnt`: its run on an engine, its branches' ops in the
    model's order.

    - `first`: the ask before the gather runs.
    - `branch`: the next op of a branch, in the order a turnstile holds the branches to: it runs,
      or its share refuses it.
    - `barrier`: the round ends, which writes nothing.
    - `last`: the ask after the gather runs, or the run's ceiling refuses it.

    What the run shows after a step is the branches' ops so far, each run or refused, as the
    turnstile saw them end, and the last ask's outcome once the run has returned. The tape is
    compared by name: a step's segment is the checkpoint of the op it ran."""

    def __init__(self, backend: Any) -> None:
        self.backend = backend
        self.observed: list[tuple[Any, ...]] = []
        self.taped: list[dict[str, Any]] = []

    def run(self, taken: Sequence[_replay.Step]) -> list[tuple[Any, ...]]:
        branch_ops = [s.state["events"][-1]["id"] for s in taken if s.action[0] == "branch"]
        turnstile = Turnstile([LABEL[op] for op in branch_ops], step_name)
        outcome = _shapes.run(
            self.backend,
            program,
            domain(),
            layers=lambda _run_id: (turnstile.layer(),),
            budget=CEILING,
            max_attempts=1,
        )
        turnstile.check()
        assert outcome.snap.state == "completed", outcome.snap
        ended = dict(turnstile.outcomes)
        tape = {
            name: None
            for name in self.backend.checkpoint_keys(outcome.task)
            if not is_engine_internal(name)
        }
        events: list[tuple[int, int, bool]] = []
        kept: dict[str, Any] = {}
        self.taped = [dict(kept)]
        for step in taken:
            match step.action[0]:
                case "first":
                    names = [GOVERNED.stored(), placed_step("first", "llm")]
                case "branch":
                    op = step.state["events"][-1]["id"]
                    events.append((BRANCH[op], op, ended[LABEL[op]] == "committed"))
                    names = [key(op)]
                case "last":
                    names = [placed_step("last", "llm")]
                case _:
                    names = []
            kept |= {name: None for name in names if name in tape}
            last = outcome.snap.result if step.action[0] == "last" else ""
            self.observed.append((tuple(events), last))
            self.taped.append(dict(kept))
        # Any checkpoint no step accounts for lands in the last segment, where the model has none.
        self.taped[-1] = self.taped[-1] | tape
        return self.observed

    def tapes(self) -> list[dict[str, Any]]:
        return self.taped

    def segment(self, step: _replay.Step) -> dict[str, Any]:
        state = step.state
        match step.action[0]:
            case "first":
                return {GOVERNED.stored(): None, placed_step("first", "llm"): None}
            case "branch" if state["events"][-1]["ran"]:
                return {key(state["events"][-1]["id"]): None}
            case "last" if state["lastRan"] == "ran":
                return {placed_step("last", "llm"): None}
            case _:
                return {}

    def expect(self, state: _replay.State) -> tuple[Any, ...]:
        events = tuple((e["branch"], e["id"], e["ran"]) for e in state["events"])
        return (events, state["lastRan"])


@pytest.mark.parametrize(
    "trace",
    itf.replays(
        "tests/test_budget_replay.py::"
        "test_each_run_of_the_budget_model_decides_as_the_model_on_both_engines"
    ),
    ids=lambda trace: trace.name,
)
def test_each_run_of_the_budget_model_decides_as_the_model_on_both_engines(trace, backend):
    """A schedule of the budget model's round (`just formal-traces` writes them from the model's
    witnesses), replayed on an engine: each branch's op runs or is refused as the model's does
    under that schedule, the tape gains the checkpoint of each op that ran and nothing else, and
    the run's last ask is refused, as the round's spend folded at the barrier reached the
    ceiling."""
    _replay.replay_scheduled(itf.states(trace.file), BudgetRun(backend))
