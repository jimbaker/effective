"""The claims firm's authority over money it pays out.

| policy               | gates                | proceeds when                                |
|----------------------|----------------------|----------------------------------------------|
| `approve-sla-credit` | a credit's revision  | an approver within their limit               |
|                      |                      | approves it                                  |
| `approve-refund`     | a refund's row       | it is under the threshold and cites a        |
|                      |                      | covering use, or as `approve-sla-credit`     |
| `positive-amount`    | a credit or a refund | its amount is above zero                     |

The two approvals are `effective.permission.approval_policy`'s: an approver other than the row's
proposer approves the digest the request binds, and a row no approver's limit covers is refused
without a request.

Two amounts bound a refund made without asking: the delegation's own limit, which its grantor
sets, and the policy's threshold, which the firm sets for every delegation. A refund
within the first and at or above the second needs approval.

`positive-amount` requires a positive amount, whether a claim or a model's proposal carried it: a
negative credit or refund would restore entitlement, or a delegation's allowance, to the chain it
draws from, and allow payments above the cap.
"""

from collections.abc import Mapping

from effective.govern import Policy
from effective.permission import ApprovalPolicy, PositiveConfig, approval_policy

from .claim import CREDIT
from .contract import Cents
from .delegation import Committed, cited

APPROVE_CREDIT, APPROVE_REFUND = "approve-sla-credit", "approve-refund"
POSITIVE = "positive-amount"

MOVES_NO_MONEY = "a credit or a refund must be a positive amount"


def _cents(row: Mapping[str, object]) -> int:
    return int(str(row["amount"]))


def credit_policy(approvers: Mapping[str, Cents]) -> ApprovalPolicy:
    """Every credit of a cent or more is asked of an approver other than its proposer whose limit,
    in cents, covers it, the request showing the models' decision beside the credit when the row
    carries one. A credit of nothing is left to `positive-amount`, which alone refuses it."""
    return ApprovalPolicy(
        policy=APPROVE_CREDIT,
        row=CREDIT,
        prompt="approve this service credit?",
        measure="amount",
        approvers=dict(approvers),
        threshold=1,
        terms=("invoice", "period", "amount", "recipient", "revision"),
        evidence=EVIDENCE,
    )


EVIDENCE = ("decided", "cites", "reviewed", "dated", "plan")
"""What a credit's row may carry beside the credit for its approver: the models' decision, the
reason the reviewing model gave, and the date and digest of the plan that posts it."""


def refund_policy(
    kind: str,
    approvers: Mapping[str, Cents],
    committed: Committed,
    *,
    threshold: Cents,
) -> Policy:
    """A refund under `threshold` cents proceeds without a request when it cites a covering use,
    read by `committed`. Any other is asked of an approver other than its proposer whose limit, in
    cents, covers it, and refused when no limit does."""
    return approval_policy(
        APPROVE_REFUND,
        kind,
        prompt="approve this refund?",
        measure=_cents,
        approvers=approvers,
        threshold=threshold,
        terms=lambda row: {k: str(row[k]) for k in ("payment", "amount", "recipient")},
        within=lambda row: cited(row, committed),
    )


def positive(kinds: frozenset[str]) -> PositiveConfig:
    """A row of one of `kinds` moves money only toward its recipient: an amount of zero or less is
    refused."""
    return PositiveConfig(policy=POSITIVE, rows=kinds, reason=MOVES_NO_MONEY)
