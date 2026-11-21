"""What the world sends the quote to cash, by the names the world knows: a remittance against an
invoice, and an office's answer to an obligation offered to it. The deal and the obligation's
supervisor both wait on them.

| event                                  | sent by                  | payload       |
|----------------------------------------|--------------------------|---------------|
| `remit:{invoice},{nth}`                | the bank, numbering them | `Remittance`  |
| `accept-obligation:{obligation},{rev}` | the office it offers to  | `OfferAnswer` |

A world event is named absolutely: a relative name would be framed by where the await is placed,
which a bank or an office cannot know. A deadline is the first instant of a day, in UTC.
"""

from datetime import UTC, date, datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from effective.api import Effect, await_event, await_until
from effective.handlers.base import content_digest
from effective.keys import Index, Key, Subject, compose_key
from effective.ops import Addressing, WaitOutcome

from ..erp.port import Statement
from ..sla.contract import Cents


def midnight(day: date) -> datetime:
    """The first instant of `day`, in UTC: the deadline of anything due by the day before."""
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


def remit_event(invoice: str, nth: int) -> Key:
    """The `nth` remittance against `invoice`, as the bank numbers them from 0."""
    return compose_key(t"remit:{Subject(invoice)},{Index(nth)}")


def offer_event(obligation: str, revision: int) -> Key:
    """The answer to the offer made at `revision` of `obligation`, by the office it names."""
    return compose_key(t"accept-obligation:{Subject(obligation)},{Index(revision)}")


class Remittance(BaseModel):
    """A payment the bank received and the ERP holds, with the customer's remittance advice."""

    model_config = ConfigDict(frozen=True)

    payment: str
    amount: Annotated[Cents, Field(gt=0)]
    received: date
    advice: str


class OfferAnswer(BaseModel):
    """The office that answers an offer: the one offered to accepts, any other is refused."""

    office: str


def world_event[T](name: Key, schema: type[T]) -> Effect[T]:
    """Wait for an event the world sends by the name it knows."""
    return (yield from await_event(name, schema, addressing=Addressing.ABSOLUTE))


def world_event_until[T](name: Key, schema: type[T], deadline: datetime) -> Effect[WaitOutcome[T]]:
    """Wait for an event the world sends by the name it knows, until `deadline`."""
    return (
        yield from await_until(name, schema, deadline=deadline, addressing=Addressing.ABSOLUTE)
    )


def statement_evidence(read: Statement) -> dict[str, str]:
    """What an observation of a statement rests on: the source and the digest of what it read."""
    return {"source": "erp-statement", "digest": content_digest(read.model_dump(mode="json"))}
