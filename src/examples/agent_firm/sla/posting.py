"""Posting an admitted credit: a memo against its invoice and its application, in generations.

A credit is admitted once, on its period's chain (`sla.claim`); posting it is a saga of two
compensable legs, the memo and its application to the invoice, each keyed by the credit and a
posting generation:

| the generation's ending on the ledger | `posted`                                |
|---------------------------------------|-----------------------------------------|
| none; this executor claims it         | runs its saga; records its ending       |
| none; another executor holds it       | answers `InFlight`, and runs nothing    |
| `completed`                           | answers with its memo, and runs nothing |
| `compensated`                         | opens the next generation               |

A generation's executor claims it before its saga runs, so two runs posting one credit never
interleave one generation's application with its reversal. An interrupted posting resumes in its
generation under the same keys when its executor calls again, so the ERP answers each leg with
what it did the first time; handing an open generation to another executor is a person's ruling.
After a compensation the port confirms, the admission stands and the next call posts in a new
generation with new keys; the earlier generation is fenced, since the port refuses a key naming a
reversed memo. A compensation the port rejects fails the run with the generation open and no
ending recorded, so its executor's next call resumes it under its keys.
"""

from functools import partial
from typing import Any, assert_never

from pydantic import BaseModel

from effective.api import Effect, claim_ledger, read_ledger, scoped
from effective.keys import Index, Key, Name, Subject, compose_key
from effective.ops import LedgerRow, Named

from ..ar import key_of, performed
from ..erp.port import Apply, PostMemo, Reverse, Unapply
from ..saga import Compensated, Completed, Ended, Leg, LegKind, Outcome, Unlanded, saga
from .claim import Credit
from .contract import amount

POSTED, GENERATION = "sla-posted", "sla-generation"
"""The ledger kinds of how a credit's posting generation ended, and of who executes it."""

MEMO, APPLY = "post-credit", "apply-credit"
"""The legs of a posting: the memo, and its application to the invoice."""


def ended_of(credit: Credit, generation: int) -> Key:
    """Where the ledger holds how `credit`'s posting in `generation` ended."""
    who, service = Subject(credit.customer), Subject(credit.service)
    period, revision, again = Subject(credit.period), Index(credit.revision), Index(generation)
    return compose_key(
        t"sla-posted:{who},{service},{period},rev={revision:default=0},gen={again:default=0}"
    )


def generation_of(credit: Credit, generation: int) -> Key:
    """Where the ledger holds who executes `credit`'s posting in `generation`."""
    who, service = Subject(credit.customer), Subject(credit.service)
    period, revision, again = Subject(credit.period), Index(credit.revision), Index(generation)
    return compose_key(
        t"sla-generation:{who},{service},{period},rev={revision:default=0},gen={again:default=0}"
    )


def fact_of(credit: Credit, generation: int, leg: str) -> Named:
    """What a posting's leg is about: the credit, its generation, and the leg."""
    who, service = Subject(credit.customer), Subject(credit.service)
    period, revision, again = Subject(credit.period), Index(credit.revision), Index(generation)
    return Named(
        compose_key(
            t"sla-memo:{Name(leg)},{who},{service},{period},rev={revision:default=0},"
            t"gen={again:default=0}"
        )
    )


class UnreadablePosting(ValueError):
    """A posting generation whose ending the ledger holds in a shape `posted` does not write, or
    a saga ending a posting has no legs to reach."""

    def __init__(self, credit: str, generation: int, ending: object) -> None:
        super().__init__(credit, generation, ending)
        self.credit, self.generation, self.ending = credit, generation, ending

    def __str__(self) -> str:
        return f"generation {self.generation} of credit {self.credit} ended as {self.ending!r}"


class CreditPosted(BaseModel):
    """The credit's memo, posted and applied in `generation`."""

    memo: str
    generation: int


class Unposted(BaseModel):
    """A generation the saga compensated: the credit stays admitted, and the next posting opens
    another generation."""

    generation: int
    rejected: str
    reason: str


def _legs(credit: Credit, generation: int, day: str) -> list[Leg]:
    fact = partial(fact_of, credit, generation)
    memo = PostMemo(
        invoice=credit.invoice, amount=amount(credit.amount), date=day, reason="service credit"
    )

    def post(attempt: int, landed: Any) -> Effect[Outcome]:
        return performed(MEMO, memo, fact(MEMO))

    def reverse(landed: Any) -> Effect[Outcome]:
        undo = Reverse(entry=str(landed[MEMO]), reason="the credit's application was rejected")
        return performed("reverse-credit", undo, fact("reverse-credit"))

    def apply(attempt: int, landed: Any) -> Effect[Outcome]:
        applied = Apply(entry=str(landed[MEMO]), invoice=credit.invoice)
        return performed(APPLY, applied, fact(APPLY))

    def unapply(landed: Any) -> Effect[Outcome]:
        undo = Unapply(
            entry=str(landed[MEMO]),
            invoice=credit.invoice,
            undoes=key_of(fact(APPLY)),
        )
        return performed("unapply-credit", undo, fact("unapply-credit"))

    return [
        Leg(MEMO, LegKind.COMPENSABLE, post, reverse),
        Leg(APPLY, LegKind.COMPENSABLE, apply, unapply),
    ]


def _answer(generation: int, ending: dict[str, Any]) -> CreditPosted | Unposted | None:
    match ending:
        case {"ending": "completed", "memo": str(memo)}:
            return CreditPosted(memo=memo, generation=generation)
        case {"ending": "compensated", "rejected": str(rejected), "reason": str(reason)}:
            return Unposted(generation=generation, rejected=rejected, reason=reason)
        case _:
            return None


class InFlight(BaseModel):
    """A generation another executor holds and has not ended: this call posts nothing."""

    generation: int
    executor: str


def _earliest_open(credit: Credit) -> Effect[tuple[int, CreditPosted | None]]:
    """The first generation with no ending, or the memo of the one that completed."""
    generation = 0
    while (ending := (yield from read_ledger(ended_of(credit, generation)))) is not None:
        earlier: CreditPosted | Unposted | None = _answer(generation, ending)
        match earlier:
            case CreditPosted() as done:
                return generation, done
            case Unposted():
                generation += 1
            case None:
                raise UnreadablePosting(credit.digest, generation, ending)
            case unreachable:
                assert_never(unreachable)
    return generation, None


def holder(credit: Credit, executor: str) -> Effect[InFlight | None]:
    """Another executor's hold on `credit`'s open generation, read without claiming it: `None`
    when the posting completed, when no generation is open and claimed, or when `executor` holds
    it."""
    generation, done = yield from _earliest_open(credit)
    if done is not None:
        return None
    held = yield from read_ledger(generation_of(credit, generation))
    if held is None or str(held["executor"]) == executor:
        return None
    return InFlight(generation=generation, executor=str(held["executor"]))


def posted(
    credit: Credit, day: str, *, executor: str
) -> Effect[CreditPosted | Unposted | InFlight]:
    """Post `credit` dated `day` as `executor`: the memo of the generation that completed, a new
    generation's saga after the last one compensated, or `InFlight` while another executor holds
    the open generation. A generation's executor claims it before its saga runs, so no two
    executors run one generation's legs, and the one that claimed it resumes it under its keys."""
    generation, done = yield from _earliest_open(credit)
    if done is not None:
        return done
    held = yield from claim_ledger(
        LedgerRow(
            event_id=generation_of(credit, generation),
            kind=GENERATION,
            credit=credit.digest,
            generation=generation,
            executor=executor,
        )
    )
    if (holder := str(held["executor"])) != executor:
        ending = yield from read_ledger(ended_of(credit, generation))
        answered = None if ending is None else _answer(generation, ending)
        return InFlight(generation=generation, executor=holder) if answered is None else answered
    run = saga(_legs(credit, generation, day))
    outcome: Ended = yield from scoped(
        compose_key(t"credit-posting:gen={Index(generation):default=0}"), run
    )
    match outcome:
        case Completed(landed=landed):
            row = {"ending": "completed", "memo": str(landed[MEMO])}
        case Compensated(rejected=rejected, reason=reason):
            row = {"ending": "compensated", "rejected": rejected, "reason": reason}
        case Unlanded():
            raise UnreadablePosting(credit.digest, generation, outcome)
        case unreachable:
            assert_never(unreachable)
    ended = yield from claim_ledger(
        LedgerRow(
            event_id=ended_of(credit, generation),
            kind=POSTED,
            credit=credit.digest,
            generation=generation,
            **row,
        )
    )
    answered = _answer(generation, ended)
    if answered is None:
        raise UnreadablePosting(credit.digest, generation, ended)
    return answered


__all__ = [
    "APPLY",
    "GENERATION",
    "MEMO",
    "POSTED",
    "CreditPosted",
    "InFlight",
    "Unposted",
    "UnreadablePosting",
    "ended_of",
    "fact_of",
    "generation_of",
    "holder",
    "posted",
]
