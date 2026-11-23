"""The claims firm's authority over money it pays out.

| policy               | gates                 | proceeds when                                 |
|----------------------|-----------------------|-----------------------------------------------|
| `approve-sla-credit` | a credit's revision   | a ruler, within their mandate, approves it    |
| `approve-refund`     | a refund's row        | it cites a covering use within `unasked`, or  |
|                      |                       | as `approve-sla-credit`                       |
| `positive-amount`    | a credit or a refund  | its amount is above zero                      |

The two approvals are `effective.permission.mandate`'s: a ruler other than the row's proposer
approves the digest the ask binds, and a row no ruler's mandate covers is refused unasked.

Two ceilings bound a refund made without asking: the delegation's own limit, which its grantor
sets, and the mandate's `unasked`, which the firm sets for every delegation. A refund within the
first and above the second is asked.

`positive-amount` requires a positive amount, whether a claim or a model's proposal carried it: a
negative credit or refund would restore entitlement, or a delegation's allowance, to the chain it
draws from, and allow payments above the cap.
"""

from collections.abc import Mapping

from effective.govern import Policy
from effective.permission import MandateConfig, PositiveConfig, mandate

from .claim import CREDIT
from .contract import Cents
from .delegation import Committed, cited

APPROVE_CREDIT, APPROVE_REFUND = "approve-sla-credit", "approve-refund"
POSITIVE = "positive-amount"

MOVES_NO_MONEY = "a credit or a refund must be a positive amount"


def _cents(row: Mapping[str, object]) -> int:
    return int(str(row["amount"]))


def credit_mandate(rulers: Mapping[str, Cents]) -> MandateConfig:
    """Every credit is asked of a ruler other than its proposer whose limit, in cents, covers
    it, the ask showing the models' decision beside the credit when the row carries one."""
    return MandateConfig(
        policy=APPROVE_CREDIT,
        row=CREDIT,
        prompt="approve this service credit?",
        measure="amount",
        rulers=dict(rulers),
        terms=("invoice", "period", "amount", "recipient", "revision"),
        evidence=EVIDENCE,
    )


EVIDENCE = ("decided", "cites", "dated", "plan")
"""What a credit's row may carry beside the credit for its approver: the models' decision, and
the date and digest of the plan that posts it."""


def refund_mandate(
    kind: str,
    rulers: Mapping[str, Cents],
    committed: Committed,
    *,
    unasked: Cents,
) -> Policy:
    """A refund of at most `unasked` cents that cites a covering use `committed` reads proceeds
    unasked; any other is asked of a ruler other than its proposer whose limit, in cents,
    covers it."""
    return mandate(
        APPROVE_REFUND,
        kind,
        prompt="approve this refund?",
        measure=_cents,
        rulers=rulers,
        unasked=unasked,
        terms=lambda row: {k: str(row[k]) for k in ("payment", "amount", "recipient")},
        within=lambda row: cited(row, committed),
    )


def positive(kinds: frozenset[str]) -> PositiveConfig:
    """A row of one of `kinds` moves money only toward its recipient: an amount of zero or less is
    refused."""
    return PositiveConfig(policy=POSITIVE, rows=kinds, reason=MOVES_NO_MONEY)
