"""The firm's knowledge: a snapshot of its rules, read at a recorded step and advanced by a
recorded adoption.

A run reads the snapshot its manifest pins, and the step's recorded result is the snapshot's
contents, so a replay reads the rules the first attempt read whatever the store has gained since.
Adoptions are ledger rows by height in the firm's books: the first adopter to claim a height
holds it, and the head is the last height claimed.
"""

from collections.abc import Mapping
from typing import Any

from pydantic import BaseModel, ConfigDict

from effective import story
from effective.api import Effect, claim_ledger, read_ledger, step
from effective.domain import CallTool
from effective.handlers.base import content_digest
from effective.keys import Index, Key, Name, compose_key
from effective.ops import LedgerRow, Unretryable

from .cases import Id
from .words import listed

ADOPTED = "knowledge-adopted"
"""The ledger kind of an adoption."""


class Rule(BaseModel):
    model_config = ConfigDict(frozen=True)

    id: Id
    text: str


class Knowledge(BaseModel):
    """The firm's rules, which every brief carries and a critique may cite."""

    model_config = ConfigDict(frozen=True)

    rules: tuple[Rule, ...] = ()

    @property
    def digest(self) -> str:
        return content_digest(self.model_dump(mode="json"))

    def held(self, id: str) -> bool:
        return any(rule.id == id for rule in self.rules)


SLA_CAP_RULE = Rule(
    id="POL-SLA-1",
    text="An SLA service credit is what the contract's service-level clauses grant, computed on "
    "the fee they cover: credit no more than that, whatever the customer deducted.",
)

NO_RULES = Knowledge()
"""The snapshot at the firm's founding: no rules beyond its contracts. Every chain of adoptions
starts from its digest, so a change to it unlinks every chain at height 1."""

WITH_SLA_RULE = Knowledge(rules=(SLA_CAP_RULE,))
"""`NO_RULES` with the SLA rule adopted."""


class Pinned(BaseModel):
    """A snapshot by its height in the books' chain of adoptions, and its digest. A run checks
    the digest against what it loads; the height is the driver's word for where it folded."""

    model_config = ConfigDict(frozen=True)

    height: int
    digest: str


class Mismatched(Unretryable):
    """A snapshot whose contents do not hash to the digest the run was admitted with."""


def knowledge_key(books: str, pinned: Pinned) -> Key:
    """The name of the step that loads the snapshot `pinned` names."""
    return compose_key(t"knowledge:{Name(books)},height={Index(pinned.height):default=0}")


def _loaded(knowledge: Knowledge, books: str, pinned: Pinned) -> story.Outcome:
    if not knowledge.rules:
        return story.Outcome(t"The firm had adopted no rule", standing="checked")
    names = listed([rule.id for rule in knowledge.rules])
    return story.Outcome(t"The rules in force: {names}", standing="checked")


@story.step(
    "Read the firm's rules",
    reason="A run keeps to the rules it was admitted under, whatever is adopted after",
    outcome=_loaded,
)
def load_knowledge(books: str, pinned: Pinned) -> Effect[Knowledge]:
    """The snapshot `pinned` names, as a recorded step, refused when its contents do not match."""
    call = CallTool(name="knowledge", args={"digest": pinned.digest}, result_schema=Knowledge)
    loaded = Knowledge.model_validate((yield from step(knowledge_key(books, pinned), call)))
    if loaded.digest != pinned.digest:
        raise Mismatched(f"the snapshot read as {loaded.digest}, admitted as {pinned.digest}")
    return loaded


def adoption_of(books: str, height: int) -> Key:
    return compose_key(t"knowledge-adopted:{Name(books)},{Index(height)}")


class Adopted(BaseModel):
    height: int
    child: str


class Outrun(BaseModel):
    """An adoption whose height another adopter claimed first, with another child."""

    height: int
    held: str


class Unlinked(BaseModel):
    """An adoption whose parent is not the snapshot its books hold at the parent's height."""

    height: int
    parent: str


type Adoption = Adopted | Outrun | Unlinked


class Adopting(BaseModel):
    """What an adoption is admitted with: the books, the head it adopts from, and the child, which
    the driver also keeps in the store of snapshots."""

    model_config = ConfigDict(frozen=True)

    books: str
    parent: Pinned
    child: Knowledge

    def params(self) -> dict[str, Any]:
        return {ADOPTING: self.model_dump(mode="json")}

    @classmethod
    def admitted(cls, params: Mapping[str, Any]) -> Adopting:
        return cls.model_validate(params[ADOPTING])


ADOPTING = "adopting"
"""The spawn param an adoption's admission rides under."""


def _held_at(books: str, height: int) -> Effect[str | None]:
    """The digest of the snapshot `books` hold at `height`: the founding at 0."""
    if height == 0:
        return NO_RULES.digest
    row = yield from read_ledger(adoption_of(books, height))
    return None if row is None else row["child"]


def adopted(adopting: Adopting, adopter: str) -> Effect[Adoption]:
    """Claim the height after the parent for the child, as `adopter`, once the books hold the
    parent at its height: the first adopter to claim a height holds it, and a later one with
    another child is outrun."""
    books, parent, child = adopting.books, adopting.parent, adopting.child
    height = parent.height + 1
    if (yield from _held_at(books, parent.height)) != parent.digest:
        return Unlinked(height=height, parent=parent.digest)
    row = LedgerRow(
        event_id=adoption_of(books, height),
        kind=ADOPTED,
        parent=parent.digest,
        child=child.digest,
        adopter=adopter,
    )
    held = yield from claim_ledger(row)
    if held["child"] != child.digest or held["parent"] != parent.digest:
        return Outrun(height=height, held=held["child"])
    return Adopted(height=height, child=child.digest)
