"""Disputes on an invoice: credits a customer claims whose settlements have not ended.

A collector watching an obligation reads the disputes on its invoice before a write-off is asked
and again before it posts, and posts none when either read finds one unresolved, so a pending
credit is not written off with the rest of the debt; a dispute opened after the second read is
not seen:

| ledger row               | kind               | holds                                      |
|--------------------------|--------------------|--------------------------------------------|
| `dispute:{invoice},{n}`  | `invoice-dispute`  | the key the dispute's resolution lands at  |
| that key                 | `dispute-resolved` | nothing more: its presence resolves it     |

Whoever files the credit opens its dispute before the filing can wait on a decision, and resolves
it once the filing's settlement ends: its credit posted, refused, or left unposted for good. A
settlement that never ends, its attempt failed, holds every write-off on its invoice until a
person resolves its dispute.
"""

from effective import story
from effective.api import Effect, claim_ledger, read_ledger
from effective.keys import Index, Key, Subject, compose_key
from effective.ops import LedgerRow

DISPUTE, RESOLVED = "invoice-dispute", "dispute-resolved"
"""The ledger kinds of a dispute and of its resolution."""


def dispute_of(invoice: str, n: int) -> Key:
    """Where the ledger holds the `n`th dispute on `invoice`."""
    return compose_key(t"dispute:{Subject(invoice)},{Index(n)}")


@story.step(
    "Hold collection while the claim is decided",
    reason="A customer is not chased for money in dispute",
)
def opened(invoice: str, resolution: Key) -> Effect[None]:
    """Open a dispute on `invoice` resolved at `resolution`, in the first free place; a dispute
    already open with that resolution is not opened again."""
    n = 0
    while True:
        held = yield from claim_ledger(
            LedgerRow(
                event_id=dispute_of(invoice, n),
                kind=DISPUTE,
                invoice=invoice,
                resolution=resolution.stored(),
            )
        )
        if held["resolution"] == resolution.stored():
            return
        n += 1


@story.step("Let collection go on", reason="The claim is decided, so the rest is owed")
def resolved(resolution: Key) -> Effect[None]:
    """Resolve the dispute whose resolution lands at `resolution`."""
    yield from claim_ledger(LedgerRow(event_id=resolution, kind=RESOLVED))


def unresolved(invoice: str) -> Effect[bool]:
    """Whether any dispute on `invoice` waits on its resolution."""
    n = 0
    while (row := (yield from read_ledger(dispute_of(invoice, n)))) is not None:
        if (yield from read_ledger(Key.parse(str(row["resolution"])))) is None:
            return True
        n += 1
    return False


__all__ = ["DISPUTE", "RESOLVED", "dispute_of", "opened", "resolved", "unresolved"]
