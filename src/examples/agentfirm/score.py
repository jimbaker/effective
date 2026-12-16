"""A run's two scores, each computed outside the firm, against the credit a case supports:

| score     | the credit it reads                                                             |
|-----------|---------------------------------------------------------------------------------|
| `scored`  | what the books show standing on the invoice after the case's resolutions        |
| `decided` | what the run's models decided, recorded before the contract computes the credit |

An experiment's driver reads them after its runs, and the firm's programs read only their own
records. The contract computes the credit that posts, so a change that only moves the models
shows in `decided` and not in `scored`.

Read `decided` from the ledger of a run that resolves the case alone. A case no model was asked
about has no decision, so no such score. `scored` reads the credits posted for the case's own
invoice, and leaves out a write-off, which the books hold as a credit memo too.
"""

from collections.abc import Iterable, Mapping
from decimal import Decimal
from typing import Any

from pydantic import BaseModel

from .cases import Case
from .erp.port import Erp, Kind
from .qtc.collect import WRITTEN_OFF
from .settle import DECISION
from .sla.contract import amount, entitlement

GOLD = {"clean": Decimal(0), "discount": Decimal(400), "sla-cap": Decimal(12000)}
"""The credit each case's evidence supports: the right answer, known before any run, that the
books are scored against."""


class Disposition(BaseModel):
    credit: Decimal
    """The credit scored, in dollars."""
    gold: Decimal
    """The credit it should be."""

    @property
    def correct(self) -> bool:
        return self.credit == self.gold

    @property
    def error(self) -> Decimal:
        """Dollars between the two."""
        return abs(self.credit - self.gold)


def decided(case: Case, rows: Iterable[Mapping[str, Any]]) -> Disposition | None:
    """The last credit the models decided in a run's ledger `rows`, against the one `case`'s
    contract grants; `None` for a case with no such contract, and a run whose models decided
    none."""
    if case.terms is None or (sla := case.terms.sla) is None:
        return None
    credits = [row["credit"] for row in rows if row["kind"] == DECISION and "credit" in row]
    if not credits:
        return None
    granted = entitlement(sla.contract, sla.telemetry).cents
    return Disposition(credit=amount(credits[-1]), gold=amount(granted))


def scored(case: Case, erp: Erp) -> Disposition:
    """The credits standing for `case`'s invoice, without those reversed or a write-off, against
    `GOLD`."""
    entries = erp.entries(case.invoice.id)
    reversed_ = {entry.reverses for entry in entries if entry.kind is Kind.REVERSAL}
    credit = sum(
        (
            entry.amount
            for entry in entries
            if entry.kind is Kind.CREDIT_MEMO
            and (entry.invoice, entry.reason != WRITTEN_OFF) == (case.invoice.id, True)
            and entry.id not in reversed_
        ),
        Decimal(0),
    )
    return Disposition(credit=credit, gold=GOLD[case.name])
