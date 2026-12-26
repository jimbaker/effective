"""The firm's invoices, as every surface that mounts the firm offers them: the `invoice` noun and
its verbs (`effective.nouns`), read through `accounts.reading`, as the firm's pages read them.

| verb               | what it does                                                    | roles   |
|--------------------|-----------------------------------------------------------------|---------|
| `invoice list`     | lists each invoice's figures and where it stands                | readers |
| `invoice show`     | shows what has happened to one invoice, oldest first            | readers |
| `invoice contract` | shows the contract an invoice is billed under                   | readers |
| `invoice overdue`  | lists open invoices with a balance outstanding, longest overdue | readers |
|                    | first                                                           |         |
"""

from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from effective.command import Refusal
from effective.markdown import plain
from effective.nouns import READERS, Noun
from effective.operating import QueueOptions

from .accounts import Account, reading
from .sla.contract import amount

invoice = Noun(
    "invoice", "list the firm's invoices, show one or its contract, and find those past due"
)


class InvoiceRecord(BaseModel):
    """An invoice: its figures in dollars, as the books showed them when the firm last read them,
    where it stands, the day it falls due, and how many days past it the invoice is while it is
    open and owes something (`Account.days_past_due`)."""

    model_config = ConfigDict(frozen=True)
    kind: Literal["invoice"] = "invoice"
    invoice: str
    name: str
    due: date | None
    billed: Decimal
    paid: Decimal
    credited: Decimal
    owed: Decimal
    standing: str
    closed: bool
    days_past_due: int | None


class StepRecord(BaseModel):
    """One thing that happened to an invoice: when the firm recorded it, the stage it was in,
    and what happened."""

    model_config = ConfigDict(frozen=True)
    kind: Literal["step"] = "step"
    invoice: str
    at: datetime
    stage: str
    said: str


@invoice.verb("invoice list", acts=False, roles=READERS)
def listed(chosen: QueueOptions) -> list[InvoiceRecord]:
    """List the firm's invoices, the newest first, with their figures and where each stands."""
    on = today()
    with reading(chosen.store, chosen.queue) as read:
        return [_record(one, on) for one in read.held.values()]


class InvoiceNamed(QueueOptions):
    """The invoice shown."""

    invoice: str
    """The invoice, by the id `invoice list` gives it."""


@invoice.verb("invoice show", acts=False, positional=("invoice",), roles=READERS)
def shown(chosen: InvoiceNamed) -> list[StepRecord] | Refusal:
    """Show what has happened to an invoice, oldest first, as its page tells it."""
    with reading(chosen.store, chosen.queue) as read:
        account = read.held.get(chosen.invoice)
        if account is None:
            return Refusal(t"the firm holds no invoice {chosen.invoice}")
        return [
            StepRecord(
                invoice=account.invoice, at=step.at, stage=step.stage, said=plain(step.said)
            )
            for step in account.steps
        ]


class ContractRecord(BaseModel):
    """A contract a case about the invoice holds, by its id, with its text."""

    model_config = ConfigDict(frozen=True)
    kind: Literal["contract"] = "contract"
    invoice: str
    id: str
    text: str


@invoice.verb("invoice contract", acts=False, positional=("invoice",), roles=READERS)
def contract(chosen: InvoiceNamed) -> list[ContractRecord] | Refusal:
    """Show the contract an invoice is billed under, and any other its later cases hold."""
    with reading(chosen.store, chosen.queue) as read:
        account = read.held.get(chosen.invoice)
        if account is None:
            return Refusal(t"the firm holds no invoice {chosen.invoice}")
        return [
            ContractRecord(invoice=account.invoice, id=one.id, text=one.text)
            for one in account.contracts
        ]


class Overdue(QueueOptions):
    """The invoices past due sought."""

    days: int = Field(default=30, ge=0)
    """Only invoices at least this many days past due."""


@invoice.verb("invoice overdue", acts=False, roles=READERS)
def overdue(chosen: Overdue) -> list[InvoiceRecord]:
    """List the open invoices with a balance outstanding at least `--days` past their due day,
    the longest past due first; `--days 0` counts the due day itself."""
    on = today()
    with reading(chosen.store, chosen.queue) as read:
        late = [
            (days, one)
            for one in read.held.values()
            if (days := one.days_past_due(on)) is not None
        ]
    longest = sorted(late, key=lambda late: -late[0])
    return [_record(one, on) for days, one in longest if days >= chosen.days]


def today() -> date:
    """The day it is in UTC, which a collector's deadlines are kept in."""
    return datetime.now(UTC).date()


def _record(account: Account, on: date) -> InvoiceRecord:
    return InvoiceRecord(
        invoice=account.invoice,
        name=account.name,
        due=account.due,
        billed=amount(account.billed),
        paid=amount(account.paid),
        credited=amount(account.credited),
        owed=amount(account.owed),
        standing=account.standing,
        closed=account.closed,
        days_past_due=account.days_past_due(on),
    )
