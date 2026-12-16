"""A run's measured budget is driven by its handler, from the task's replay-derived meter: it
refuses or parks before a model call past the ceiling, and a branch spends an equal share of what
the run has left."""

from collections.abc import Callable
from contextlib import suppress
from typing import Any
from uuid import uuid4

import pytest
from _authority import decided
from _steps import placed_step

from effective.api import Effect, ask_llm, call_tool, gather, race
from effective.budget import MeasuredBudget, OnExhaust
from effective.choice import Chosen
from effective.cost import FORMAT_PARAM, NEWEST_FORMAT, MeteredInterpreter, Usage, admitted
from effective.domain import DomainOp
from effective.engines import absurd as absurd_engine
from effective.engines import sqlite as sqlite_engine
from effective.govern import BudgetRefused
from effective.handlers.base import walk_run
from effective.handlers.durable import DurableHandler
from effective.keys import Key, Run, compose_key
from effective.ops import FEATURES_PARAM

DOLLAR = 1.0


def metered() -> MeteredInterpreter:
    return MeteredInterpreter(
        llm=lambda _op: ("ans", Usage(prompt_tokens=1, completion_tokens=1, cost=DOLLAR)),
        tools=lambda _op: 0,
    )


class Unmetered:
    """A domain that answers an ask and reports no usage."""

    def run(self, op: DomainOp[Any]) -> Any:
        return "ans"


def asked(name: str) -> str:
    """The stored key of `ask_llm(name)` at the task root."""
    return placed_step(name, "llm")


def asks(*names: str) -> Callable[[str], Effect[list[str]]]:
    def program(_run_id: str) -> Effect[list[str]]:
        answers = []
        for name in names:
            answers.append((yield from ask_llm(name, name, str)))
        return answers

    return program


def handler_budget(
    backend,
    program,
    dollars: float,
    on_exhaust: OnExhaust = "fail",
    *,
    domain: Callable[[], Any] = metered,
    max_attempts: int = 3,
):
    """`program` under the handler's own `MeasuredBudget` of `dollars`, run to where it stops."""
    name = compose_key(t"gate-meter:{Run(str(uuid4()))}").stored()

    def body(params: Any, ctx: Any) -> Any:
        budget = MeasuredBudget(overall=dollars, run_id=params["run_id"], on_exhaust=on_exhaust)
        return DurableHandler(ctx, domain(), budget=budget).run(lambda: program(params["run_id"]))

    backend.register_body(name, body)
    task = backend.spawn(name, str(uuid4()), max_attempts=max_attempts)
    return task, backend.run_until_result(task)


def granted(dollars: float) -> dict:
    """The answer to a `budget-grant` park that grants `dollars` more."""
    return {"add_dollars": dollars}


def test_a_metered_run_refuses_the_ask_after_the_spend_crosses_the_ceiling(backend):
    task, snap = handler_budget(backend, asks("first", "second"), DOLLAR / 2)
    assert snap.state == "failed", snap
    assert backend.failure_kind(snap) == "BudgetRefused", snap.failure
    assert backend.checkpoint_keys(task) == ["governed", asked("first")], (
        "the second ask was refused"
    )


@pytest.mark.parametrize("grants", [[1.0], [0.25, 1.0]], ids=["enough", "short then enough"])
def test_a_grant_resumes_on_the_spend_the_replay_derives(backend, grants):
    """$1 asks under $1.50: the third parks at $2 spent. A resume replays the $2, and a grant
    short of it parks again under a fresh name."""
    task, snap = handler_budget(backend, asks("a", "b", "c"), 1.5, "park", max_attempts=5)
    names = []
    for dollars in grants:
        assert snap.state not in ("completed", "failed"), snap
        assert backend.checkpoint_keys(task) == ["governed", asked("a"), asked("b")]
        (parked,) = backend.parked(task)
        names.append(parked.wake_event)
        backend.emit_event(task, Key.parse(parked.wake_event), decided(granted(dollars)))
        snap = backend.run_until_result(task)
    assert snap.state == "completed", snap
    assert backend.checkpoint_keys(task) == ["governed", *(asked(name) for name in "abc")]
    assert len(set(names)) == len(grants), "each park has its own name"


def spending(asks: int) -> Callable[[], Effect[int]]:
    """A branch that asks up to `asks` times at $1 each and answers how many asks ran before its
    share refused one."""

    def program() -> Effect[int]:
        for k in range(asks):
            try:
                yield from ask_llm("ask", "p", str)
            except BudgetRefused:
                return k
        return asks

    return program


def split(before: int, *branches: int) -> Callable[[str], Effect[list[int]]]:
    """`before` sequential asks, then a gather of branches asking `branches[i]` times each."""

    def program(_run_id: str) -> Effect[list[int]]:
        for _ in range(before):
            yield from ask_llm("before", "p", str)
        return (yield from gather([spending(n) for n in branches]))

    return program


def nested_split(_run_id: str) -> Effect[list[list[int]]]:
    """$1, then two branches that each spend $1 and gather two leaves asking up to three times."""
    yield from ask_llm("before", "p", str)

    def inner() -> Effect[list[int]]:
        yield from ask_llm("before", "p", str)
        return (yield from gather([spending(3), spending(3)]))

    return (yield from gather([inner, inner]))


def raced(_run_id: str) -> Effect[int]:
    """$1, then a race of two branches asking up to three times: the winner's ask count."""
    yield from ask_llm("before", "p", str)
    match (yield from race([spending(3), spending(3)])):
        case Chosen(winners=(won,)):
            return won.value
        case other:
            raise AssertionError(other)


SHARES = {
    # $2.50 left for two branches: each may spend $1.25, so each runs an ask at $0 and at $1 and
    # is refused at $2, one call past its share.
    "two branches split what is left": (3.5, split(1, 3, 3), [2, 2]),
    # The first branch spends $1 of its $1.25; the second still stops at its own share.
    "a share left unspent stays with its branch": (3.5, split(1, 1, 3), [1, 2]),
    # $6 left: $3 for each outer branch, which spends $1 and splits its $2 between two leaves.
    "a nested gather splits what its branch has left": (7.0, nested_split, [[1, 1], [1, 1]]),
    "a race's branches split it too": (3.5, raced, 2),
    # Spent past the ceiling before the gather: every branch is refused its first ask.
    "nothing left": (1.5, split(2, 2, 2), [0, 0]),
}
"""A ceiling, a program, and the asks each branch ran before its share refused one."""


@pytest.mark.parametrize("case", SHARES)
def test_each_branch_spends_an_equal_share_of_what_the_run_has_left(backend, case):
    dollars, program, ran = SHARES[case]
    _task, snap = handler_budget(backend, program, dollars)
    assert snap.state == "completed", snap
    assert snap.result == ran


def test_a_share_counts_a_grant_made_before_its_gather(backend):
    """$1.50, parking: the third ask parks at $2 and a $3 grant lifts the ceiling to $4.50. The
    gather begins at $3, so each of its two branches has $0.75 and runs one ask."""

    def program(_run_id: str) -> Effect[list[int]]:
        yield from asks("a", "b", "c")(_run_id)
        return (yield from gather([spending(3), spending(3)]))

    task, snap = handler_budget(backend, program, 1.5, "park", max_attempts=5)
    (parked,) = backend.parked(task)
    backend.emit_event(task, Key.parse(parked.wake_event), decided(granted(3.0)))
    snap = backend.run_until_result(task)
    assert snap.state == "completed", snap
    assert snap.result == [1, 1]


@pytest.fixture
def spawned_before_shares(monkeypatch):
    """Spawn as a release before branch shares did: the params mark the format and no features."""
    for engine in (sqlite_engine, absurd_engine):
        monkeypatch.setattr(
            engine, "admitted", lambda params, root: {**params, FORMAT_PARAM: NEWEST_FORMAT.value}
        )


@pytest.mark.usefixtures("spawned_before_shares")
def test_a_run_spawned_before_shares_runs_its_branches_as_it_was_written(backend):
    """Each branch is checked against the $1 spent before the gather, as the run was recorded."""
    _task, snap = handler_budget(backend, split(1, 3, 3), 3.5)
    assert snap.state == "completed", snap
    assert snap.result == [3, 3]


def one() -> Effect[str]:
    return (yield from ask_llm("ask", "p", str))


def two() -> Effect[str]:
    yield from one()
    return (yield from one())


def test_a_gather_whose_refusals_are_caught_counts_what_its_branches_spent(backend):
    """$1, two branches: each asks at $0 of its $0.50, and the second branch's next ask is refused.
    The $2 spent counts, so the gathers after it ask nothing."""

    def program(_run_id: str) -> Effect[str]:
        for _ in range(3):
            with suppress(BudgetRefused):
                yield from gather([two, one])
        return "done"

    task, snap = handler_budget(backend, program, 1.0)
    assert snap.state == "completed", snap
    assert sorted(backend.checkpoint_keys(task)) == [
        "gather:0,0;step;llm:ask",
        "gather:0,1;step;llm:ask",
        "governed",
    ]


def test_a_race_counts_what_its_branches_spent(backend):
    """The race's one branch spends the $1, so the ask after it is refused."""

    def program(_run_id: str) -> Effect[str]:
        yield from race([spending(1)])
        try:
            yield from one()
        except BudgetRefused:
            return "refused"
        return "asked"

    _task, snap = handler_budget(backend, program, 1.0)
    assert snap.state == "completed", snap
    assert snap.result == "refused"


def test_a_branch_past_its_share_still_calls_a_free_tool(backend):
    """$1.50, two branches: each spends $1 of its $0.75, and its tool call costs nothing."""

    def branch() -> Effect[int]:
        yield from one()
        return (yield from call_tool("free", {}, int))

    _task, snap = handler_budget(backend, lambda _run_id: gather([branch, branch]), 1.5)
    assert snap.state == "completed", snap
    assert snap.result == [0, 0]


def test_a_measured_budget_refuses_to_compose_over_a_run_that_does_not_meter(backend):
    """Without the refusal both asks go through: the unmetered handler's spend stays zero."""
    task, snap = handler_budget(backend, asks("first", "second"), DOLLAR / 2, domain=Unmetered)
    assert snap.state == "failed", snap
    assert backend.failure_kind(snap) == "CompositionRefused", snap.failure
    assert "reports none" in str(snap.failure)
    assert backend.checkpoint_keys(task) == []
    assert backend.task_attempts(task) == 1, "a composition refusal is not retried"


def test_the_public_walk_entry_publishes_no_spend():
    """A layer that wraps `yield op` in a walk entry cannot hand the gates below it a meter: `ty`
    refuses the call, and so does the run."""
    with pytest.raises(TypeError):
        # the call under test is the one `ty` refuses
        walk_run(lambda: Usage(cost=DOLLAR))  # ty: ignore[too-many-positional-arguments]


def test_a_handlers_domain_is_fixed_when_it_is_built(backend):
    """Whether a run meters is decided from its domain when the run starts, so the domain stays."""
    name = compose_key(t"gate-meter:{Run(str(uuid4()))}").stored()

    def body(params: Any, ctx: Any) -> str:
        handler = DurableHandler(ctx, metered())
        try:
            # the assignment under test is the one `ty` refuses
            handler.domain = Unmetered()  # ty: ignore[invalid-assignment]
        except AttributeError:
            return "fixed"
        return "replaced"

    backend.register_body(name, body)
    snap = backend.run_until_result(backend.spawn(name, str(uuid4())))
    assert snap.result == "fixed", snap


class _SharesForgotten:
    """A task ctx whose stored params lose `budget.shares` after the handler first reads them, as
    a cached record a task body changed would."""

    def __init__(self, ctx: Any) -> None:
        self._ctx = ctx
        self.reads = 0

    def recorded_params(self) -> Any:
        self.reads += 1
        params = self._ctx.recorded_params()
        if self.reads == 1:
            return params
        return {**params, FEATURES_PARAM: {}}

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._ctx, attr)


def test_a_branch_runs_under_the_features_its_task_was_admitted_with(sqlite_app):
    """$1, a gather of one branch holding a gather of two: each inner branch has $0.50, so the
    second ask of `two` is refused. A branch that read its features again would find no shares,
    and its inner branches would spend as they liked."""
    app = sqlite_app(":memory:")

    def nested() -> Effect[Any]:
        return (yield from gather([lambda: gather([two, one])]))

    @app.register_task("nested")
    def body(params: Any, ctx: Any) -> Any:
        budget = MeasuredBudget(overall=1.0, run_id=params["run_id"], on_exhaust="fail")
        forgetting: Any = _SharesForgotten(ctx)
        return DurableHandler(forgetting, metered(), budget=budget).run(nested)

    snap = app.run_until_result(app.spawn("nested", admitted({"run_id": "r1"}, root=None)))
    assert "BudgetRefused" in str(snap.failure), snap
