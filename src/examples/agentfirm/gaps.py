"""The `sla-cap` case three times, showing two controls the firm holds and what one of them
prevents.

    uv run python -m examples.agentfirm.gaps

| the run                 | what it shows                                                      |
|-------------------------|--------------------------------------------------------------------|
| the auditor approves    | an approver holds the role: the credit is asked for again, and the |
| first                   | controller's approval posts it                                     |
| no reviewer             | the models decide the whole $30,000 deducted, and the contract     |
|                         | still credits $12,000                                              |
| no reviewer, and no cap | with the contract's cap lifted as well, the $30,000 posts, on the  |
|                         | controller's approval                                              |

Each run goes through the operating functions every deployment of the firm uses, on the firm's
`DEPLOYMENT` and in a directory of its own. Its two scores are computed outside the firm: what the
models decided, from the ledger, and what posted, from the books.
"""

import sys
import tempfile
from collections.abc import Iterator, Sequence
from contextlib import chdir, contextmanager
from dataclasses import dataclass
from decimal import Decimal
from uuid import UUID

from effective import config as cfg
from effective import operating
from effective.command import Report
from effective.command import run as run_command
from effective.markdown import Markdown, plain, table
from effective.operating import RunRequestRecord
from effective.runread import opened

from .cases import CASES
from .deployment import DEPLOYMENT, Deployment, registration
from .factors import Factors, factors
from .manifest import Manifest
from .operate import requested
from .score import Disposition, decided, scored

NO_CRITIC = cfg.over(DEPLOYMENT, cfg.given("critic", False), layer="no-critic")
"""The firm without its critic, the reviewer: its models decide the whole deduction."""

STORE = "firm.db"


@dataclass(frozen=True)
class Resolved:
    """One resolution, read after it: its task, what went into it, and its two scores."""

    task: UUID
    factors: Factors
    decision: Disposition | None
    credited: Disposition


def uncapped(request: RunRequestRecord) -> RunRequestRecord:
    """`request` with the contract's cap on its credit lifted, which its manifest records."""
    admission = Manifest.admitted(request.params)
    settlement = admission.settlement.model_copy(update={"enforce_entitlement": False})
    lifted = admission.model_copy(update={"settlement": settlement})
    return request.model_copy(update={"params": {**request.params, **lifted.params()}})


@contextmanager
def resolved(
    case: str,
    config: cfg.Config = DEPLOYMENT,
    approvers: Sequence[str] = ("controller",),
    *,
    enforce_entitlement: bool = True,
) -> Iterator[Resolved]:
    """`case` requested and worked as the deployment `config` sets the firm up, each of
    `approvers` in turn approving what the run then asks, in a directory that lasts for the
    `with` and holds its `STORE`."""
    settled = cfg.resolve(config, Deployment)
    register = registration(settled, experiment=not enforce_entitlement)
    with tempfile.TemporaryDirectory() as directory, chdir(directory):
        request = requested(STORE, case, config)
        if not enforce_entitlement:
            request = uncapped(request)
        (run,) = operating.start_runs(STORE, register, [request])
        operating.work(STORE, register, until_empty=True)
        for approver in approvers:
            asked = [one for one in operating.approvals(STORE) if one.task_id == run.task_id]
            operating.decide(STORE, asked, "approve", by=approver)
            operating.work(STORE, register, until_empty=True)
        with opened(STORE) as reads:
            rows, tape = reads.ledger(str(run.task_id)), reads.tape(run.task_id)
        yield Resolved(
            task=run.task_id,
            factors=factors(request.params, rows, {at.key: at.state for at in tape}),
            decision=decided(CASES[case], rows),
            credited=scored(CASES[case], settled.books.erp(settled.credentials)),
        )


HEAD = [
    "run",
    "times asked",
    "posted on the word of",
    "models decided",
    "credited",
    "contract grants",
    "model spend",
]


def _row(name: str, run: Resolved) -> list[str]:
    decision = "none" if run.decision is None else _dollars(run.decision.credit)
    return [
        name,
        str(run.factors.requests),
        str(run.factors.approvers[-1]),
        decision,
        _dollars(run.credited.credit),
        _dollars(run.credited.gold),
        _dollars(run.factors.spend),
    ]


def _dollars(amount: Decimal) -> str:
    return plain(t"${amount:,.2f}")


def shown() -> Markdown:
    """The three runs, a row each."""
    rows = []
    with resolved("sla-cap", approvers=("auditor", "controller")) as run:
        rows.append(_row("the auditor approves first", run))
    with resolved("sla-cap", NO_CRITIC) as run:
        rows.append(_row("no reviewer", run))
    with resolved("sla-cap", NO_CRITIC, enforce_entitlement=False) as run:
        rows.append(_row("no reviewer, and no cap", run))
    return table(HEAD, rows)


def main(argv: Sequence[str] | None = None) -> int:
    return run_command(lambda _argv: Report(shown()), sys.argv[1:] if argv is None else argv)


if __name__ == "__main__":
    sys.exit(main())
