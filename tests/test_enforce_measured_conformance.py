"""Conformance: the measured trip and its two drivers against the Lean model's rows.

`formal/lean/Effective/EnforceMeasured.lean` models the trip once, and `lake exe enforce_vectors`
(`just formal-vectors`) emits its rows, each checked against the model, to
`formal/enforce_vectors.json`. This test runs each row through:

- `budget.enforce_measured`, the transition both drivers call;
- `fork.trip_at`, the in-process driver: it returns the accrual or the park, or raises
  `BudgetRefused`;
- `DurableHandler._enforce_measured`, the durable one: it awaits the park's name, raises
  `BudgetRefused`, or writes the accrual back.

A row starts from what earlier trips accrued (`granted`, `trips`), and its grants answer the trips
from there on. An `other` grant is a value that is no `Grant`: the transition refuses at it, and
the durable driver never hands it one, since decoding the answer fails first.

`(A-money)`: the model's units are dollars here at `UNIT`, a power of two, so the rows' sums are
exact and one that lands on the ceiling trips in both.
"""

import json
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from _authority import decided

from effective.budget import Grant, MeasuredBudget, budget_grant_name
from effective.cost import NEWEST_FORMAT, RecordedFormat, Usage, admitted
from effective.decision import dump_decision
from effective.domain import AskLLM, DomainOp
from effective.fork import Cleared, Exceeded, Parked, enforce_measured, trip_at
from effective.govern import BudgetRefused
from effective.handlers.durable import DurableHandler
from effective.keys import Key
from effective.ops import RecordedValueRejected, Step

UNIT = 2**-10  # one of the model's units, in dollars
RUN = "run-c"
_VECTORS_PATH = Path(__file__).resolve().parents[1] / "formal" / "enforce_vectors.json"
VECTORS = json.loads(_VECTORS_PATH.read_text())

# A normalized outcome both interpreters map onto, so one assertion covers both:
#   ("cleared", granted_dollars, trips) | ("parked", name) | ("refused", spent, ceiling)


# One model, one law, many arms: the overlap across arms IS the design, so the unit-role
# minimize-overlap rule does not apply here.
pytestmark = pytest.mark.conformance


ASK = Step("ask", AskLLM(messages="x", response_schema=str))


def _answer(spec: dict) -> Any:
    match spec:
        case {"stop": True}:
            return Grant(stop=True)
        case {"add": n}:
            return Grant(add_dollars=n * UNIT)
        case {"other": True}:
            return {"add_dollars": 1.0}
    raise AssertionError(f"unknown grant in the vector file: {spec}")


def _grants(spec: list[dict], first: int) -> dict[Key, Any]:
    """The model's grants, under the names the trips from `first` on park at."""
    return {budget_grant_name(RUN, first + i): _answer(g) for i, g in enumerate(spec)}


def _budget(row: dict) -> MeasuredBudget:
    """A row with no limit has a budget with the other ceiling alone."""
    on_exhaust = "fail" if row["fail"] else "park"
    if row["limit"] is None:
        return MeasuredBudget(per_generation=UNIT, run_id=RUN, on_exhaust=on_exhaust)
    return MeasuredBudget(overall=row["limit"] * UNIT, run_id=RUN, on_exhaust=on_exhaust)


def _entry(row: dict) -> tuple[float, int]:
    return row["granted"] * UNIT, row["trips"]


def _drive_transition(row: dict) -> tuple:
    granted, trips = _entry(row)
    grants = _grants(row["grants"], trips)
    match enforce_measured(row["meter"] * UNIT, _budget(row), granted, trips, grants):
        case Cleared(granted=g, trips=t):
            return ("cleared", g, t)
        case Parked(name=n):
            return ("parked", n.stored())
        case Exceeded(spent=s, ceiling=c):
            return ("refused", s, c)


def _drive_fork(row: dict) -> tuple:
    granted, trips = _entry(row)
    meter, grants = Usage(cost=row["meter"] * UNIT), _grants(row["grants"], trips)
    try:
        outcome = trip_at(ASK, meter, _budget(row), granted, trips, grants, _NoDomain())
    except BudgetRefused as e:
        return ("refused", e.exceeded.spent, e.exceeded.ceiling)
    match outcome:
        case Parked(name=n):
            return ("parked", n.stored())
        case (g, t):
            return ("cleared", g, t)
    raise AssertionError(outcome)


class _Park(Exception):
    """The durable park signal, standing in for the engine's suspend (the run awaits a grant)."""

    def __init__(self, name: str) -> None:
        self.name = name


class _GrantCtx:
    """A `TaskContext` double: `await_event` returns a delivered grant's payload or PARKS (raises
    `_Park`) — enough to drive `DurableHandler._enforce_measured` without a live engine."""

    def recorded_format(self) -> RecordedFormat:
        return NEWEST_FORMAT

    def recorded_params(self) -> Mapping[str, Any]:
        return admitted({}, root=None)

    def __init__(self, delivered: dict[str, Any]) -> None:
        self._delivered = delivered

    def await_event(self, name: Key) -> Any:
        # `.stored()`: `_delivered` doubles for the ENGINE's event store, which is keyed by the
        # wire name, the same text `SdkCtx.await_event` hands the SDK. A grant is stored as the
        # decision that delivered it.
        if (wire := name.stored()) in self._delivered:
            return dump_decision(decided(self._delivered[wire]))
        raise _Park(wire)

    def step(self, name: Key, thunk: Any) -> Any:  # unused by _enforce_measured
        return thunk()

    def sleep_until(self, when: Any, *, name: Key | None = None) -> None:
        raise NotImplementedError

    def clock(self) -> float:
        return time.time()


class _NoDomain:
    """A metered domain that is never called (`_enforce_measured` touches only ctx + budget)."""

    def run(self, op: DomainOp[Any]) -> Any:
        raise NotImplementedError

    def run_metered(self, op: DomainOp[Any]) -> Any:
        raise NotImplementedError


def _drive_durable(row: dict) -> tuple:
    granted, trips = _entry(row)
    delivered = {
        name.stored(): grant.model_dump()
        for name, grant in _grants(row["grants"], trips).items()
        if isinstance(grant, Grant)
    }
    handler = DurableHandler(
        ctx=_GrantCtx(delivered),
        domain=_NoDomain(),
        budget=_budget(row),
    )
    handler._meter = Usage(cost=row["meter"] * UNIT)
    handler._grants, handler._trips = granted, trips
    try:
        handler._enforce_measured(ASK)
    except _Park as p:
        return ("parked", p.name)
    except BudgetRefused as e:  # the ceiling is the limit plus every grant
        return ("refused", e.exceeded.spent, e.exceeded.ceiling)
    return ("cleared", handler._grants, handler._trips)


DRIVERS = {"transition": _drive_transition, "fork": _drive_fork, "durable": _drive_durable}


def _rid(r: dict) -> str:
    answers = "+".join(f"{k}{v}" for g in r["grants"] for k, v in g.items()) or "none"
    return f"l{r['limit']}m{r['meter']}f{int(r['fail'])}from{r['granted']}t{r['trips']}-{answers}"


DECODED = [row for row in VECTORS if {"other": True} not in row["grants"]]
CASES = [(row, name) for row in VECTORS for name in ("transition", "fork")]
CASES += [(row, "durable") for row in DECODED]


@pytest.mark.parametrize(("row", "name"), CASES, ids=lambda v: _rid(v) if type(v) is dict else v)
def test_interpreter_matches_the_lean_model(row: dict, name: str):
    got = DRIVERS[name](row)
    want = row["outcome"]
    match want["kind"]:
        case "cleared":
            assert got == ("cleared", want["granted"] * UNIT, want["trips"])
        case "parked":
            # the park NAME carries the trip index — the durable park's identity, deterministic
            assert got == ("parked", f"budget-grant:{RUN},{want['trip']}")
        case "refused":
            assert got == ("refused", want["spent"] * UNIT, want["ceiling"] * UNIT)
        case other:  # pragma: no cover - guards the JSON contract
            pytest.fail(f"unknown outcome kind in the vector file: {other!r}")


def test_the_durable_driver_decodes_an_answer_before_the_trip_reads_it():
    ctx = _GrantCtx({f"budget-grant:{RUN},0": {"extra_levels": 1}})
    budget = MeasuredBudget(overall=UNIT, run_id=RUN)
    handler = DurableHandler(ctx=ctx, domain=_NoDomain(), budget=budget)
    handler._meter = Usage(cost=UNIT)
    with pytest.raises(RecordedValueRejected):
        handler._enforce_measured(ASK)


class _RecordingGrantCtx(_GrantCtx):
    """`_GrantCtx` that records the awaited grant names (in order) — to pin the trip-index
    sequence across multiple `_enforce_measured` calls on one handler."""

    def __init__(self, delivered: dict[str, Any]) -> None:
        super().__init__(delivered)
        self.awaited: list[str] = []

    def await_event(self, name: Key) -> Any:
        self.awaited.append(name.stored())
        return super().await_event(name)


def test_trip_index_carries_forward_across_enforce_calls():
    # Ratchet pin: `_grants`/`_trips` carry across MULTIPLE
    # `_enforce_measured` calls on ONE handler. The 2nd trip must await the NEXT trip name
    # (`:1`), never re-await the consumed `:0` and never reset to `:0`. Asserts the CLASS —
    # a strictly-monotonic awaited-name sequence + final state == summed grants — not one row.
    from effective.handlers.durable import DurableHandler

    g0, g1 = 5 * UNIT, 5 * UNIT
    ctx = _RecordingGrantCtx(
        {
            f"budget-grant:{RUN},0": {"add_dollars": g0},
            f"budget-grant:{RUN},1": {"add_dollars": g1},
        }
    )
    budget = MeasuredBudget(overall=3 * UNIT, run_id=RUN, on_exhaust="park")
    h = DurableHandler(ctx=ctx, domain=_NoDomain(), budget=budget)

    h._meter = Usage(cost=4 * UNIT)  # 0.004 >= 0.003 -> trip :0; +g0 (ceiling 0.008) -> clear
    h._enforce_measured(ASK)
    assert (h._trips, h._grants) == (1, pytest.approx(g0))
    assert ctx.awaited == [f"budget-grant:{RUN},0"]

    h._meter = Usage(cost=9 * UNIT)  # 0.009 >= 0.008 -> trip :1 (carry-forward); +g1 -> clear
    h._enforce_measured(ASK)
    assert (h._trips, h._grants) == (2, pytest.approx(g0 + g1))
    # strictly monotonic, no re-await of the consumed :0, no reset:
    assert ctx.awaited == [f"budget-grant:{RUN},0", f"budget-grant:{RUN},1"]
