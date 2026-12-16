"""A search under a spend ceiling ends with the state its earlier rounds built, on both engines.

Each round runs one sequential `select` ask, then three branch leaf asks, then a pure join; every
ask costs `COST`. A budget refusal stops the search whether it is raised at the sequential ask or
inside the branches, and whether it arrives at once or as the answer to a park."""

from collections.abc import Sequence
from uuid import uuid4

from _authority import decided
from _conformance import Fault, private
from _shapes import Outcome, governing, no_layers
from _steps import placed_step

from effective import permission
from effective.api import Effect, ask_llm
from effective.budget import Grant, OnExhaust, budget_grant_name
from effective.combinators import Answered, Branch, Level, tree_search
from effective.cost import MeteredInterpreter, Usage
from effective.keys import Key
from effective.permission import Allow, Deny

COST = 0.001
LEAVES = ["a", "b", "c"]
ROUNDS = 3


def join(values: Sequence[int]) -> Effect[int]:
    yield from ()
    return sum(values)


def node(path: str, level: Level):
    if level.depth == 0:
        yield from ask_llm("select", "select", str)
        return Branch(LEAVES, join)
    # Each leaf asks in its own branch, so the branch frame keeps the `leaf` steps apart; the
    # prompt carries the path, which is what a policy below reads to tell one leaf from another.
    yield from ask_llm("leaf", f"leaf-{path}", str)
    return Answered(1)


def search(_run_id: str) -> Effect[int]:
    return (
        yield from tree_search(
            "", lambda _s: node, lambda s, v: s + v, initial=0, iterations=ROUNDS, depth=2
        )
    )


def domain() -> MeteredInterpreter:
    return MeteredInterpreter(
        llm=lambda _op: ("ans", Usage(prompt_tokens=1, completion_tokens=1, cost=COST)),
        tools=lambda _op: 0,
    )


def budgeted(
    backend, program=None, *, limit: float, on_exhaust: OnExhaust = "fail", layers=no_layers
) -> Outcome:
    """`program` (`search` by default) under the handler's measured budget of `limit`, on a
    handler that meters its asks and holds `layers`, run to where it stops."""
    name, run_id, metered = private("governed"), str(uuid4()), domain()
    backend.register(
        name,
        program or search,
        metered,
        Fault(),
        layers(run_id),
        budget_limit=limit,
        on_exhaust=on_exhaust,
    )
    task = backend.spawn(name, run_id, max_attempts=1)
    return Outcome(backend.run_until_result(task), task, run_id, metered)


def test_a_trip_at_the_sequential_ask_keeps_the_rounds_before_it(backend):
    """Round 0 spends past the ceiling; round 1's `select` trips, so the search answers round 0."""
    name, run_id = private("governed"), str(uuid4())
    backend.register(name, search, domain(), Fault(), (), budget_limit=0.0015, on_exhaust="fail")
    task = backend.spawn(name, run_id, max_attempts=1)
    snap = backend.run_until_result(task)
    assert snap.state == "completed", snap
    assert snap.result == len(LEAVES)


def test_a_trip_answered_stop_at_a_park_keeps_the_rounds_before_it(backend):
    name, run_id = private("governed"), str(uuid4())
    backend.register(name, search, domain(), Fault(), (), budget_limit=0.0015, on_exhaust="park")
    task = backend.spawn(name, run_id, max_attempts=1)
    assert backend.run_until_result(task).state != "completed"
    backend.emit_event(task, budget_grant_name(run_id, 0), decided(Grant(stop=True).model_dump()))
    snap = backend.run_until_result(task)
    assert snap.state == "completed", snap
    assert snap.result == len(LEAVES)


def test_a_trip_inside_the_branches_keeps_the_rounds_before_it(backend):
    """`select` has already pushed the spend past the ceiling, so all three leaves of round 0 are
    refused inside their branches and the search answers `initial`."""
    outcome = budgeted(backend, limit=COST / 2)
    assert outcome.snap.state == "completed", outcome.snap
    assert outcome.snap.result == 0
    keys = backend.checkpoint_keys(outcome.task)
    assert any(k.endswith(placed_step("select", "llm")) for k in keys)
    assert not any(k.endswith(placed_step("leaf", "llm")) for k in keys)


def test_a_denial_beside_a_budget_refusal_is_raised_on(backend):
    denies_b = permission.as_policy(
        [permission.rules(lambda op: Deny("no b") if "leaf-b" in str(op) else Allow())]
    )
    snap = budgeted(backend, limit=COST / 2, layers=governing(lambda _run_id: denies_b)).snap
    assert snap.state == "failed", snap
    assert backend.failure_kind(snap) == "Refused"


def test_a_parking_budget_refuses_inside_the_branches_and_keeps_the_rounds_before_them(backend):
    """`select` spends past the ceiling, so each leaf's share is spent before it asks. A branch
    never parks for a grant: the three leaves are refused, nobody is asked, and the search
    answers `initial`."""
    outcome = budgeted(backend, limit=COST / 2, on_exhaust="park")
    assert outcome.snap.state == "completed", outcome.snap
    assert outcome.snap.result == 0
    assert backend.parked(outcome.task) == []


ASKS = ROUNDS * (1 + len(LEAVES))
"""Every ask `search` makes: a `select` and a leaf per branch, each round."""


def granted_search(run_id: str) -> Effect[int]:
    """`search`, parking on its round grant when its rounds run out."""
    return (
        yield from tree_search(
            "",
            lambda _s: node,
            lambda s, v: s + v,
            initial=0,
            iterations=ROUNDS,
            depth=2,
            run_id=run_id,
        )
    )


def test_a_ceiling_reached_on_the_last_permitted_round_keeps_every_round(backend):
    """A ceiling half an ask short of what the rounds spend lets the last round through. The park
    for more rounds is not a model call, so it parks; granted a round, the search is refused that
    round's `select` and answers what all the earlier rounds built."""
    outcome = budgeted(backend, granted_search, limit=COST * (ASKS - 0.5))
    assert outcome.snap.state not in ("completed", "failed"), outcome.snap
    (parked,) = backend.parked(outcome.task)
    backend.emit_event(
        outcome.task, Key.parse(parked.wake_event), decided(Grant(add_rounds=1).model_dump())
    )
    snap = backend.run_until_result(outcome.task)
    assert snap.state == "completed", snap
    assert snap.result == ROUNDS * len(LEAVES)
