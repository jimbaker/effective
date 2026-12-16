"""The ERP port: what the firm asks of a general ledger, whatever product keeps it.

| op         | what it asks                                                   | answered by |
|------------|----------------------------------------------------------------|-------------|
| `Issue`    | post an invoice, named by its document id, to a customer       | `Posted`    |
| `Receive`  | post a customer's payment, named by its document id            | `Posted`    |
| `PostMemo` | post a credit memo to the invoice's customer                   | `Posted`    |
| `Reverse`  | post the entry that reverses an entry, matched against it      | `Posted`    |
| `Apply`    | match a payment or a memo against an invoice                   | `Applied`   |
| `Unapply`  | release that match, removing it when no other apply holds it   | `Unapplied` |
| `Retire`   | the entry a post's key landed, or the key held void            | `Retired`   |
| `Read`     | what the invoice owes, and the entries on its customer's account | `Statement` |

An issue, a post or a reversal lands once per idempotency key: the key names the one entry it made,
and a replay answers that entry with `found` set to `EXISTING`. An apply lands once per key and an
unapply once per apply it `undoes`: each claims the apply's key, committed with the match it makes
or removes, and an op that finds its claim answers from it and moves nothing. An apply refused
because the entry has nothing left or the invoice owes nothing claims the key as refused, so it is
refused again whatever moved since. An apply whose undo's claim is held is `Refused`, so an apply
an expired attempt sent lands nothing after the compensation that undid it. An apply that finds the
entry already matched to the invoice claims its key and holds that match without making it. An undo
releases its apply's holds and removes each match no other apply holds, so an undo naming one key
leaves a match another key holds, and the last undo removes the match whoever made it. An op whose
key names an entry it does not describe, or one since reversed, is `Refused`: two resolutions of
one case may disagree on what the key names, and the first resolution may have been undone. A key
the ERP holds for a record that is no entry raises `Diverged`. An adapter answers only what it
read, and raises `Unknown` when it could not read whether a call landed. A refusal is an answer,
`Refused`, and the books are as they were.

A retire answers the entry its key's post landed, and whether it stands unreversed. A key that has
landed nothing is held void by the retire, and an op sent under it later is `Refused`, so a post an
expired attempt sent lands nothing once its key is retired. The retire and the post claim the key
the same way, so of the two overlapping on one key, either the post lands and the retire answers
it, or the retire holds the key and the post is refused. A retire may expect a memo, and is then
refused an entry that reads as another.

An entry is named by the id its adapter gives it, or by the id of a document the books hold, such
as an invoice or a payment. An issued invoice is held by its document id from then on: the document
is claimed before the key, so of two keys issuing one document one lands and the other is
`Refused`, and a key reused for another document is `Refused` as a key naming another entry. An
issue's customer is one the books already hold: issuing an invoice creates no customer.
"""

from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal, Protocol

from pydantic import BaseModel, Field, TypeAdapter


class Kind(StrEnum):
    INVOICE = "invoice"
    PAYMENT = "payment"
    CREDIT_MEMO = "credit-memo"
    REVERSAL = "reversal"
    OTHER = "other"
    """A move the port neither posts nor holds as a document, such as a vendor bill."""


class Entry(BaseModel):
    """A posted entry on a customer's account. A reversal names the entry it reverses, and a credit
    memo the invoice it was posted for, whether or not it is applied to it."""

    id: str
    kind: Kind
    amount: Decimal
    period: str
    reason: str
    reverses: str | None = None
    invoice: str | None = Field(default=None, exclude_if=lambda invoice: invoice is None)
    """Left out when there is none, so a statement recorded before entries had it keeps its
    digest."""


class Found(StrEnum):
    CREATED = "created"
    EXISTING = "existing"


class Issue(BaseModel):
    op: Literal["issue"] = "issue"
    document: str
    """The invoice's id, as the books will hold it."""
    customer: str
    amount: Decimal
    date: str
    due: str
    """The day the invoice falls due, as the contract's payment terms set it."""
    reason: str
    """The invoice line's description."""


class Receive(BaseModel):
    """A payment received from a customer, held from then on by its document id. Like an issue,
    it is claimed by its document before its key."""

    op: Literal["receive"] = "receive"
    document: str
    customer: str
    amount: Decimal
    date: str


class PostMemo(BaseModel):
    op: Literal["post-memo"] = "post-memo"
    invoice: str
    amount: Decimal
    date: str
    reason: str


class Reverse(BaseModel):
    op: Literal["reverse"] = "reverse"
    entry: str
    reason: str


class Apply(BaseModel):
    op: Literal["apply"] = "apply"
    entry: str
    invoice: str


class Unapply(BaseModel):
    op: Literal["unapply"] = "unapply"
    entry: str
    invoice: str
    undoes: str
    """The key of the apply whose holds this releases."""


class Retire(BaseModel):
    """Retire the key of a post, an issue or a reversal: the key it is asked under names
    nothing."""

    op: Literal["retire"] = "retire"
    retires: str
    expects: PostMemo | None = None
    """The memo the key's post asked for, compared as a replay of that post compares it. An entry
    that reads as another is `Refused`, and a draft of it is left a draft. The comparison and the
    post of a draft are two calls, as a post's are, so a draft edited between them is posted and
    then refused."""


class Read(BaseModel):
    """A read lands nothing, so the key it is asked under names nothing."""

    op: Literal["read"] = "read"
    invoice: str


type ErpOp = Annotated[
    Issue | Receive | PostMemo | Reverse | Apply | Unapply | Retire | Read,
    Field(discriminator="op"),
]


class Posted(BaseModel):
    result: Literal["posted"] = "posted"
    entry: str
    amount: Decimal
    period: str
    found: Found


class Applied(BaseModel):
    """`residual` is what the entry has left to match, after this one."""

    result: Literal["applied"] = "applied"
    residual: Decimal
    found: Found


class Unapplied(BaseModel):
    """`removed` is whether the undo removed the match, which it does when the apply it names
    held the last claim on it; otherwise the match stands for the keys still holding it."""

    result: Literal["unapplied"] = "unapplied"
    residual: Decimal
    found: Found
    removed: bool


class Retired(BaseModel):
    """What a retired key names: the entry its post landed, and whether that entry stands
    unreversed, or `None` when it landed nothing. `found` is `CREATED` when this retire held the
    key void."""

    result: Literal["retired"] = "retired"
    entry: str | None
    standing: bool
    found: Found


NOTHING_TO_MATCH = "the entry had nothing left to apply, or the invoice owed nothing"
"""Why an application is refused that the books would otherwise take."""


class Refused(BaseModel):
    """Why the op cannot land, and the values that sentence is about, by role."""

    result: Literal["refused"] = "refused"
    reason: str
    about: dict[str, str] = {}


class Statement(BaseModel):
    """What the invoice owes across its installments, and the posted entries on its customer's
    account, oldest first."""

    result: Literal["statement"] = "statement"
    owed: Decimal
    entries: list[Entry]


type ErpResult = Annotated[
    Posted | Applied | Unapplied | Retired | Statement | Refused, Field(discriminator="result")
]

OPS: TypeAdapter[ErpOp] = TypeAdapter(ErpOp)
RESULTS: TypeAdapter[ErpResult] = TypeAdapter(ErpResult)


class Unknown(Exception):
    """A call whose outcome could not be read: it may have landed."""


class Diverged(Exception):
    """The ERP holds a key for a record that is no entry."""


class Erp(Protocol):
    def perform(self, op: ErpOp, key: str) -> ErpResult: ...

    def entries(self, invoice: str) -> list[Entry]:
        """The posted entries on the account of the invoice's customer, oldest first."""
        ...

    def residual(self, document: str) -> Decimal:
        """What the invoice still owes across its installments, or what the payment or memo has
        left to match."""
        ...

    def keyed(self, invoice: str) -> int:
        """How many idempotency keys name a post or a reversal on the account of the invoice's
        customer."""
        ...
