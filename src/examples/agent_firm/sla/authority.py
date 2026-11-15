"""The claims firm's authority over money it pays out.

| policy            | gates                        | proceeds when  | otherwise          |
|-------------------|------------------------------|----------------|--------------------|
| `positive-amount` | a credit's or a refund's row | its amount > 0 | refused, unasked   |

The policy requires a positive amount, whether a claim or a model's proposal carried it: a
negative credit or refund would restore entitlement, or a delegation's allowance, to the chain it
draws from, and allow payments above the cap.
"""

from effective.govern import GateState, Policy, Proceed, refuse
from effective.govern import Verdict as Gating
from effective.ops import AppendLedgerRow, WorkflowOp

POSITIVE = "positive-amount"

MOVES_NO_MONEY = "a credit or a refund must be a positive amount"


def positive(kinds: frozenset[str]) -> Policy:
    """A row of one of `kinds` moves money only toward its recipient: an amount of zero or less is
    refused."""

    def decide(op: WorkflowOp, state: GateState) -> Gating:
        match op:
            case AppendLedgerRow(row=row) if row.kind in kinds and int(row.get("amount", 0)) <= 0:
                return refuse(MOVES_NO_MONEY, policy=POSITIVE)
            case _:
                return Proceed()

    return decide
