"""Conformance: the LIVE `govern.combine` vs the Lean model's machine-derived rows.

The third instance of the method (`test_enforce_measured_conformance.py` — the measured trip;
`test_decide_conformance.py` — the permission cascade): formalize the transition once, emit
`decide`-verified rows, run the live Python against them. A fourth gate — a quota, a rate limit —
is enrolled by adding a policy, not by re-proving the verdict.

Beyond the rows, two properties from `Govern.lean` are re-checked against the live function over
every permutation of every row, because they are the ones an implementation gets backwards:
`combine_kind_perm_invariant` (a council has no argument order) and `refuse_dominates`.

`(A-tags)`: the model tags requests and reasons with abstract Nats; Python carries
`ApprovalRequest` objects and reason strings. The mapping is positional and total — tag `n` becomes
`ApprovalRequest("p{n}", ...)` / `"reason-{n}"` — so a row's fused payload ORDER is observable,
which is the half of the fold that is not order-free. A spend `n` becomes `Exceeded(n, 1.0)`.

Each row's expected verdict decodes from the vector file alone, so a `combine` that fused its
payload in the wrong order fails here. The rows are finite: they show the live function agrees
with the model on these inputs, and `just formal-vectors-check` shows they are what the model
emits now. Agreement on inputs outside the rows is the permutation checks' to sample.
"""

import json
from itertools import permutations
from pathlib import Path
from typing import Any

import pytest

from effective.govern import (
    ApprovalRequest,
    BudgetRefused,
    Exceeded,
    Park,
    Proceed,
    Refusal,
    Refuse,
    Refused,
    combine,
    refused,
)
from effective.keys import Key
from effective.ops import AppendLedgerRow, LedgerRow

_VECTORS_PATH = Path(__file__).resolve().parents[1] / "formal" / "govern_vectors.json"
VECTORS: list[dict[str, Any]] = json.loads(_VECTORS_PATH.read_text())


# One model, one law, many arms: the overlap across arms IS the design, so the unit-role
# minimize-overlap rule does not apply here.
pytestmark = pytest.mark.conformance


def _ask(tag: int) -> ApprovalRequest:
    return ApprovalRequest(f"p{tag}", f"ask-{tag}")


def _verdict(spec: dict[str, Any]):
    match spec:
        case {"kind": "proceed"}:
            return Proceed()
        case {"kind": "park", "asks": requests}:
            return Park(tuple(_ask(t) for t in requests))
        case {"kind": "refuse", "reasons": reasons, "spent": spent}:
            refusals = tuple(Refusal(f"p{t}", f"reason-{t}") for t in reasons)
            return Refuse(refusals, None if spent is None else Exceeded(spent, 1.0))
    raise AssertionError(f"unknown verdict in the vector file: {spec}")


def _row_id(row: dict[str, Any]) -> str:
    return "+".join(v["kind"][:3] for v in row["verdicts"]) or "empty"


ROWS = [pytest.param(row, id=_row_id(row)) for row in VECTORS]


@pytest.mark.parametrize("row", ROWS)
def test_the_verdict_matches_the_model(row: dict[str, Any]):
    """Constructor AND fused payload, in argument order."""
    assert combine([_verdict(v) for v in row["verdicts"]]) == _verdict(row["ruling"])


@pytest.mark.parametrize("row", ROWS)
def test_every_permutation_yields_the_same_KIND(row: dict[str, Any]):
    """`combine_kind_perm_invariant`, checked on the live function: a council of peers has no
    argument order. (Contrast `serve`, whose parameter order IS its semantics.)"""
    verdicts = [_verdict(v) for v in row["verdicts"]]
    kinds = {type(combine(list(order))) for order in permutations(verdicts)}
    assert kinds == {type(combine(verdicts))}


@pytest.mark.parametrize("row", ROWS)
def test_every_permutation_fuses_its_payloads_in_its_own_order(row: dict[str, Any]):
    """The payload half of the fold, which is not order-free, over every argument order: the
    refusals of the refusing verdicts, or else the requests of the parking ones, in the order
    given."""
    verdicts = [_verdict(v) for v in row["verdicts"]]
    for order in permutations(verdicts):
        refusals = [r for v in order if isinstance(v, Refuse) for r in v.refusals]
        requests = [a for v in order if isinstance(v, Park) for a in v.requests]
        match combine(list(order)):
            case Refuse(refusals=fused):
                assert list(fused) == refusals
            case Park(requests=fused):
                assert list(fused) == requests
            case Proceed():
                assert (refusals, requests) == ([], [])


OP = AppendLedgerRow(row=LedgerRow(event_id=Key.parse("e1"), kind="commitment"))


@pytest.mark.parametrize("row", ROWS)
def test_every_permutation_raises_the_same_exception(row: dict[str, Any]):
    """`spent_isSome_perm`, and what the gate makes of it: a budget's refusal anywhere in the
    council is raised as `BudgetRefused`, which a loop does not route around."""
    verdicts = [_verdict(v) for v in row["verdicts"]]
    raised = set()
    for order in permutations(verdicts):
        match combine(order):
            case Refuse() as refusal:
                raised.add(type(refused(OP, refusal)))
    match row["ruling"]:
        case {"kind": "refuse", "spent": None}:
            assert raised == {Refused}
        case {"kind": "refuse"}:
            assert raised == {BudgetRefused}
        case _:
            assert raised == set()


@pytest.mark.parametrize("row", ROWS)
def test_refuse_dominates_and_no_objection_is_silently_dropped(row: dict[str, Any]):
    """`refuse_dominates` + `no_silent_proceed` on the live function."""
    verdicts = [_verdict(v) for v in row["verdicts"]]
    decision = combine(verdicts)
    if any(isinstance(v, Refuse) for v in verdicts):
        assert isinstance(decision, Refuse)
    if any(not isinstance(v, Proceed) for v in verdicts):
        assert not isinstance(decision, Proceed)
