"""A record the ledger keeps as a chain of revisions, each claimed once under a key of its own.

| the chain      | its revisions                                   | starts at |
|----------------|-------------------------------------------------|-----------|
| an obligation  | `qtc.obligation`: what is owed, and by whom     | 0         |
| a delegation   | `sla.delegation`: the grant, its uses, its end  | 0         |
| a credit chain | `sla.claim`: each credit an entitlement granted | 1         |

A transition claims the chain's next revision, so of two transitions made from one revision
exactly one lands, and the other is answered with the one that did. A revision never changes once
it is claimed, so a replay reads what the first attempt read.
"""

from collections.abc import Callable, Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict

from effective.api import Effect, claim_ledger, read_ledger
from effective.handlers.base import content_digest
from effective.keys import Key
from effective.ops import LedgerRow


class Revision(BaseModel):
    """One revision of a record, which its ledger row holds field by field beside its digest."""

    model_config = ConfigDict(frozen=True)

    @property
    def digest(self) -> str:
        return content_digest(self.model_dump(mode="json"))


def loaded[R: Revision](kind: type[R], row: Mapping[str, Any]) -> R:
    """The revision a ledger row holds, without what the row keeps beside it."""
    return kind.model_validate({k: v for k, v in row.items() if k in kind.model_fields})


def latest[R: Revision](
    kind: type[R], key: Callable[[int], Key], start: int = 0
) -> Effect[R | None]:
    """The chain's latest revision, read upward from revision `start` to the first not yet
    written, or `None` when `start` is not. While another task appends, it is the latest seen."""
    held: R | None = None
    at = start
    while (row := (yield from read_ledger(key(at)))) is not None:
        held = loaded(kind, row)
        at += 1
    return held


def landed[R: Revision](tried: R, row: LedgerRow) -> Effect[R]:
    """`tried` claimed as `row`: `tried` itself when it landed, or the revision another transition
    claimed there first."""
    held = yield from claim_ledger(row)
    return tried if held.get("digest") == tried.digest else loaded(type(tried), held)
