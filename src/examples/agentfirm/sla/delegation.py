"""A delegation: a grantor lets a holder refund up to a limit without asking, until it lapses.

A delegation is a chain of revisions on the ledger, and each use of it is a revision too:

| transition | from   | to      | who may make it | refused when                                  |
|------------|--------|---------|-----------------|-----------------------------------------------|
| `issued`   |        | active  | the grantor     | another delegation holds the id               |
| `used`     | active | active  | the holder      | it is revoked, the day is its expiry or       |
|            |        |         |                 | later, or the amount is above its limit       |
| `revoked`  | active | revoked | the grantor     | it is already revoked                         |

Because a use claims the chain's next revision, a use and a revocation from one revision cannot
both land: whichever claims first is ordered first, and the other reads the chain again. A use
ordered before the revocation stands; none after it does. Expiry is read against the day the
caller passes, which a refund task records, so a replay reads the day the first attempt read.

A refund's row cites the use it drew by its delegation, its revision and its digest, and `cited`
reads that revision and the grant through `committed`, the host's reader of the chain. It admits
the row only when the revision is a use whose digest is the row's `delegated`, drawn under the
grant's terms by the row's proposer, for the row's payment and amount, within the grant's limit. A
revision, once claimed, never changes, so a replay reads what the first attempt read; and a use
committed before the revocation still covers its refund.

A transition that loses the chain to others as many times as its `draws` allow is
`ContendedDelegation`: it lands nothing, and the refund asks.
"""

from collections.abc import Callable, Mapping
from datetime import date
from enum import StrEnum
from typing import Annotated, Any, assert_never

from pydantic import BaseModel, ConfigDict, Field

from effective.api import Effect, claim_ledger, read_ledger
from effective.handlers.base import content_digest
from effective.keys import Index, Key, Subject, compose_key
from effective.ops import LedgerRow

from .contract import Cents

DELEGATION = "delegation"
"""The ledger kind of a delegation's revision."""

USED = "a refund under the delegation"
"""The note a use records."""


class Standing(StrEnum):
    ACTIVE = "active"
    REVOKED = "revoked"


class Lapse(StrEnum):
    """Why a transition could not be made."""

    MISSING = "no such delegation"
    REVOKED = "the delegation is revoked"
    EXPIRED = "the delegation has expired"
    NOT_THE_HOLDER = "only its holder may use the delegation"
    ABOVE_THE_LIMIT = "the amount is above the delegation's limit"
    NOT_THE_GRANTOR = "only its grantor may revoke the delegation"


class Lapsed(BaseModel):
    """A transition refused: the delegation, and why."""

    id: str
    why: Lapse


class ContendedDelegation(BaseModel):
    """A transition that lost the chain to others `attempts` times and landed nothing."""

    id: str
    attempts: int


class Delegation(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: str
    holder: str
    grantor: str
    limit: Annotated[Cents, Field(ge=0)]
    """The most one refund under it may be, in cents."""
    expires: date
    """The first day it no longer covers."""
    state: Standing = Standing.ACTIVE
    revision: int = 0
    used_for: str | None = None
    """The payment the latest use refunded."""
    used_amount: Cents | None = None
    """What the latest use refunded, in cents."""
    by: str
    note: str

    @property
    def digest(self) -> str:
        return content_digest(self.model_dump(mode="json"))

    def _next(self, by: str, note: str, **changes: Any) -> Delegation:
        return self.model_copy(
            update={"revision": self.revision + 1, "by": by, "note": note} | changes
        )

    def lapsed(self, by: str, amount: Cents, on: date) -> Lapse | None:
        """Why `by` may not refund `amount` under this delegation on `on`, or `None`."""
        if self.state is not Standing.ACTIVE:
            return Lapse.REVOKED
        if on >= self.expires:
            return Lapse.EXPIRED
        if by != self.holder:
            return Lapse.NOT_THE_HOLDER
        if amount > self.limit:
            return Lapse.ABOVE_THE_LIMIT
        return None

    def used(self, by: str, payment: str, amount: Cents, on: date) -> Delegation | Lapsed:
        if (why := self.lapsed(by, amount, on)) is not None:
            return Lapsed(id=self.id, why=why)
        return self._next(by, USED, used_for=payment, used_amount=amount)

    def revoked(self, by: str, note: str) -> Delegation | Lapsed:
        if by != self.grantor:
            return Lapsed(id=self.id, why=Lapse.NOT_THE_GRANTOR)
        if self.state is not Standing.ACTIVE:
            return Lapsed(id=self.id, why=Lapse.REVOKED)
        return self._next(by, note, state=Standing.REVOKED)


def revision_of(id: str, revision: int) -> Key:
    return compose_key(t"delegation:{Subject(id)},rev={Index(revision):default=0}")


def _loaded(row: dict[str, Any]) -> Delegation:
    fields = Delegation.model_fields
    return Delegation.model_validate({k: v for k, v in row.items() if k in fields})


class StaleDelegation(BaseModel):
    """A revision another transition claimed first: it landed nothing."""

    tried: Delegation
    held: Delegation


type Write = Callable[[Delegation], Effect[Delegation | StaleDelegation]]


def written(delegation: Delegation) -> Effect[Delegation | StaleDelegation]:
    """Claim `delegation`'s revision: it lands, or another transition holds it."""
    held = yield from claim_ledger(
        LedgerRow(
            event_id=revision_of(delegation.id, delegation.revision),
            kind=DELEGATION,
            digest=delegation.digest,
            **delegation.model_dump(mode="json"),
        )
    )
    if held.get("digest") == delegation.digest:
        return delegation
    return StaleDelegation(tried=delegation, held=_loaded(held))


def issued(
    id: str, holder: str, grantor: str, limit: Cents, expires: date, note: str
) -> Effect[Delegation | StaleDelegation]:
    """The grantor's delegation to `holder`, as its chain's first revision: it lands, or another
    delegation already holds `id`."""
    grant = Delegation(
        id=id, holder=holder, grantor=grantor, limit=limit, expires=expires, by=grantor, note=note
    )
    return (yield from written(grant))


def head(id: str) -> Effect[Delegation | None]:
    latest: Delegation | None = None
    while (
        row := (
            yield from read_ledger(revision_of(id, 0 if latest is None else latest.revision + 1))
        )
    ) is not None:
        latest = _loaded(row)
    return latest


def moved(
    id: str,
    transition: Callable[[Delegation], Delegation | Lapsed],
    *,
    draws: int,
    write: Write = written,
) -> Effect[Delegation | Lapsed | ContendedDelegation]:
    """Apply `transition` to the head of `id`'s chain and claim the result with `write`, reading
    the chain again whenever another transition lands first, at most `draws` times."""
    for _ in range(draws):
        match (yield from head(id)):
            case None:
                return Lapsed(id=id, why=Lapse.MISSING)
            case Delegation() as latest:
                pass
            case unreachable:
                assert_never(unreachable)
        match transition(latest):
            case Lapsed() as lapsed:
                return lapsed
            case Delegation() as revised:
                pass
            case unreachable:
                assert_never(unreachable)
        attempt: Delegation | StaleDelegation = yield from write(revised)
        match attempt:
            case Delegation() as landed:
                return landed
            case StaleDelegation():
                continue
            case unreachable:
                assert_never(unreachable)
    return ContendedDelegation(id=id, attempts=draws)


def drawn(
    id: str,
    by: str,
    payment: str,
    amount: Cents,
    on: date,
    *,
    draws: int,
    write: Write = written,
) -> Effect[Delegation | Lapsed | ContendedDelegation]:
    """Use `id` for a refund of `amount` for `payment` on `on`: the use that landed, or why none
    could."""
    return (
        yield from moved(
            id,
            lambda latest: latest.used(by, payment, amount, on),
            draws=draws,
            write=write,
        )
    )


def revoke(
    id: str, by: str, note: str, *, draws: int
) -> Effect[Delegation | Lapsed | ContendedDelegation]:
    """`by`'s revocation of `id`: the revision that landed, or why none could."""
    return (yield from moved(id, lambda latest: latest.revoked(by, note), draws=draws))


TERMS = ("id", "holder", "grantor", "limit", "expires")
"""What a use must share with the grant it was drawn from."""

type Committed = Callable[[str, int], Delegation | None]
"""The host's reader of a delegation's chain: the revision committed at an id and a revision."""


def cited(row: Mapping[str, object], committed: Committed) -> bool:
    """Whether `row` cites a committed use of a delegation, drawn by its proposer for its payment
    and amount within the grant's limit."""
    match row.get("delegation"), row.get("drew"):
        case str(id), int(revision) if revision > 0:
            pass
        case _:
            return False
    use, grant = committed(id, revision), committed(id, 0)
    return (
        use is not None
        and grant is not None
        and row.get("delegated") == use.digest
        and use.state is Standing.ACTIVE
        and all(getattr(use, k) == getattr(grant, k) for k in TERMS)
        and use.holder == row.get("proposed_by")
        and use.used_for is not None
        and use.used_for == row.get("payment")
        and use.used_amount is not None
        and use.used_amount == row.get("amount")
        and use.used_amount <= grant.limit
    )
