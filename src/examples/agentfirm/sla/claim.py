"""Claim admission: one entitlement per customer, service and period, and credits drawn from it.

A customer may claim the same breach more than once and by more than one channel: by deducting
it from a payment, and again by email. Each claim is admitted against one shared entitlement:

| ledger row                                   | kind              | holds                       |
|----------------------------------------------|-------------------|-----------------------------|
| `claim:{customer},{service},{period}`        | `sla-entitlement` | the entitlement; first wins |
| `credit:{customer},{service},{period},rev=n` | `sla-credit`      | the nth credit, the total   |

A claim states the customer's total owed for its customer, service and period; a later claim
restates that total and does not add to it. A credit is what the stated total, capped at the
entitlement, exceeds what was granted, and it claims the next revision of the credit chain:

| the chain                       | the claim                       | admitted as                 |
|---------------------------------|---------------------------------|-----------------------------|
| the entitlement granted in full |                                 | `Exhausted`                 |
| entitlement left                | of zero or less                 | that credit; gate refuses   |
| entitlement left                | its total, capped, granted      | `AlreadyGranted`            |
| entitlement left                | its total, capped, above it     | a credit of the difference  |

A credit names its claimant, the run that proposed it, so of two credits proposed from one revision
exactly one lands; the other reads the chain again and is admitted against what it finds. A claim
that loses the chain as many times as its `attempts` allow is `Contended`, and credits nothing.
"""

from collections.abc import Callable, Mapping
from typing import Any, assert_never

from pydantic import BaseModel, ConfigDict

from effective.api import Effect, claim_ledger, read_ledger
from effective.handlers.base import content_digest
from effective.keys import Index, Key, Subject, compose_key
from effective.ops import LedgerRow

from .contract import Cents, Entitlement

ENTITLEMENT, CREDIT = "sla-entitlement", "sla-credit"
"""The ledger kinds of an entitlement and of a credit drawn from it."""


class Claim(BaseModel):
    """A customer's claim of a service credit, as an assertion: what it says it is owed."""

    model_config = ConfigDict(frozen=True)

    customer: str
    service: str
    period: str
    invoice: str
    channel: str
    """How the claim arrived, such as `deduction` or `email`."""
    claimed: Cents


def entitlement_of(customer: str, service: str, period: str) -> Key:
    return compose_key(t"claim:{Subject(customer)},{Subject(service)},{Subject(period)}")


def credit_of(customer: str, service: str, period: str, revision: int) -> Key:
    held = Index(revision)
    return compose_key(
        t"credit:{Subject(customer)},{Subject(service)},{Subject(period)},rev={held:default=0}"
    )


class Credit(BaseModel):
    """The `revision`th credit drawn from one entitlement: its `amount`, and the total `granted`
    once it lands."""

    model_config = ConfigDict(frozen=True)

    customer: str
    service: str
    period: str
    invoice: str
    channel: str
    revision: int
    amount: Cents
    granted: Cents
    entitled: Cents
    contract: str
    """The digest of the contract version the entitlement rests on."""
    recipient: str
    """The account the credit is paid to."""
    proposed_by: str
    claimant: str
    """The run that proposed this credit."""

    @property
    def digest(self) -> str:
        return content_digest(self.model_dump(mode="json"))

    def row(self, evidence: Mapping[str, str] | None = None) -> LedgerRow:
        """The credit's ledger row, with `evidence` for whoever approves it: what the models
        decided, which the credit's digest leaves out, since the contract decides the credit."""
        return LedgerRow(
            event_id=credit_of(self.customer, self.service, self.period, self.revision),
            kind=CREDIT,
            digest=self.digest,
            **(evidence or {}),
            **self.model_dump(mode="json"),
        )


class Exhausted(BaseModel):
    """A claim the entitlement has nothing left for: a duplicate, or a claim after full credit."""

    claim: Claim
    entitled: Cents
    granted: Cents


class AlreadyGranted(BaseModel):
    """A claim whose stated total, capped at the entitlement, the chain has already granted."""

    claim: Claim
    stated: Cents
    granted: Cents


class Contended(BaseModel):
    """A claim that lost the credit chain `attempts` times and credited nothing."""

    claim: Claim
    attempts: int


class StaleCredit(BaseModel):
    """A credit proposed from a revision another credit has since claimed: it landed nothing."""

    tried: Credit
    held: Credit


def _loaded(row: dict[str, Any]) -> Credit:
    return Credit.model_validate({k: v for k, v in row.items() if k in Credit.model_fields})


def entitled(claim: Claim, found: Entitlement) -> Effect[Cents]:
    """The entitlement on record for `claim`'s customer, service and period: `found`, unless
    another claim recorded one first."""
    held = yield from claim_ledger(
        LedgerRow(
            event_id=entitlement_of(claim.customer, claim.service, claim.period),
            kind=ENTITLEMENT,
            customer=claim.customer,
            service=claim.service,
            period=claim.period,
            cents=found.cents,
            contract=found.contract,
            telemetry=found.telemetry,
        )
    )
    return int(held["cents"])


def latest(claim: Claim) -> Effect[Credit | None]:
    """The latest credit drawn from `claim`'s entitlement, read upward from the first."""
    head: Credit | None = None
    while (
        row := (
            yield from read_ledger(
                credit_of(
                    claim.customer,
                    claim.service,
                    claim.period,
                    1 if head is None else head.revision + 1,
                )
            )
        )
    ) is not None:
        head = _loaded(row)
    return head


def proposed(
    claim: Claim, found: Entitlement, cents: Cents, recipient: str, proposed_by: str, claimant: str
) -> Effect[Credit | Exhausted | AlreadyGranted]:
    """The next credit for `claim` against `found`, recorded as `cents`: what its stated total,
    capped at `cents`, exceeds what was granted, paid to `recipient`."""
    head = yield from latest(claim)
    granted = 0 if head is None else head.granted
    if cents - granted <= 0:
        return Exhausted(claim=claim, entitled=cents, granted=granted)
    if claim.claimed <= 0:
        amount = claim.claimed
    elif (amount := (stated := min(claim.claimed, cents)) - granted) <= 0:
        return AlreadyGranted(claim=claim, stated=stated, granted=granted)
    return Credit(
        customer=claim.customer,
        service=claim.service,
        period=claim.period,
        invoice=claim.invoice,
        channel=claim.channel,
        revision=1 if head is None else head.revision + 1,
        amount=amount,
        granted=granted + amount,
        entitled=cents,
        contract=found.contract,
        recipient=recipient,
        proposed_by=proposed_by,
        claimant=claimant,
    )


def committed(
    credit: Credit, evidence: Mapping[str, str] | None = None
) -> Effect[Credit | StaleCredit]:
    """Claim `credit`'s revision, its row carrying `evidence`: it lands, or another credit holds
    it."""
    held = yield from claim_ledger(credit.row(evidence))
    if held.get("digest") == credit.digest:
        return credit
    return StaleCredit(tried=credit, held=_loaded(held))


def admitted(
    claim: Claim,
    found: Entitlement,
    recipient: str,
    proposed_by: str,
    claimant: str,
    *,
    attempts: int,
    commit: Callable[[Credit], Effect[Credit | StaleCredit]] = committed,
) -> Effect[Credit | Exhausted | AlreadyGranted | Contended]:
    """Admit `claim` against its period's one entitlement: the credit that landed, or what the
    entitlement had left when nothing could. `attempts` is how many credit revisions it proposes
    before it stops reading the chain; `commit` claims a proposed revision."""
    cents = yield from entitled(claim, found)
    for _ in range(attempts):
        match (yield from proposed(claim, found, cents, recipient, proposed_by, claimant)):
            case Exhausted() | AlreadyGranted() as nothing:
                return nothing
            case Credit() as credit:
                pass
            case unreachable:
                assert_never(unreachable)
        attempt: Credit | StaleCredit = yield from commit(credit)
        match attempt:
            case Credit() as landed:
                return landed
            case StaleCredit():
                continue
            case unreachable:
                assert_never(unreachable)
    return Contended(claim=claim, attempts=attempts)
