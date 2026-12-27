"""Posting an admitted credit: a memo against its invoice and its application, in generations.

A credit is admitted once, on its period's chain (`sla.claim`); posting it is a saga of two
compensable legs, the memo and its application to the invoice, each keyed by the credit and a
posting generation:

| the generation's ending on the ledger | `posted`                                |
|---------------------------------------|-----------------------------------------|
| none; this invocation claims it       | runs its saga; records its ending       |
| none; another invocation holds it     | answers `InFlight`, and runs nothing    |
| `completed`                           | answers with its memo, and runs nothing |
| `compensated`                         | opens the next generation               |

A generation is claimed before its saga runs by the token of the invocation posting it, the one
its settlement's attempt was claimed with, so two runs posting one credit never interleave one
generation's application with its reversal, even under one executor's name. An interrupted
posting resumes in its generation under the same keys on the engine's retry of its invocation,
which replays the same token, so the ERP answers each leg with what it did the first time; handing
an open generation to another invocation is a person's decision, and so is an open generation whose
row holds no token, which `Untokened` names. After a compensation the port
confirms, the admission stands and the next call posts in a new generation with new keys; the
earlier generation is fenced, since the port refuses a key naming a reversed memo. A compensation
the port rejects fails its task (`saga.UndoRejected`) with the generation open, its memo standing,
and no ending recorded. The refusal is on the task's record, so no retry of it asks the port again,
and a later invocation answers `InFlight`: the generation is a person's to close. A memo the ERP
refuses has its key retired before the generation is compensated (`ar.posted_memo`), and a key
naming anything but the memo standing leaves the generation open in the same way.

The posting's plan is data (`plan_of`): the memo, dated when the credit is admitted, and its
application, each with the step that undoes it, every argument fixed but the memo's entry and the
key of the application in the generation running it. The credit's row carries the plan's digest
and its date (`admitting`), so the decision that approves the row approves the plan. `posted`
rebuilds the plan from the row's date and refuses, `Replanned`, before any leg when its digest
differs from the row's; a generation is the plan's parameter, so one approved plan covers every
generation, and whichever settlement posts the credit posts it on the date approved.
"""

from collections.abc import Callable, Mapping
from dataclasses import replace
from typing import Any, assert_never

from pydantic import BaseModel

from effective import story
from effective.api import Effect, claim_ledger, read_ledger, scoped
from effective.keys import Index, Key, Name, Subject, compose_key
from effective.ops import LedgerRow, Named

from ..ar import (
    ERP,
    Planned,
    Replanned,
    Sent,
    left_standing,
    legs_of,
    planned,
)
from ..erp.port import PostMemo
from ..saga import (
    Compensated,
    Completed,
    Ended,
    Leg,
    LegKind,
    Outcome,
    Unlanded,
    saga,
)
from ..words import figure
from .claim import Credit, StaleCredit, committed, credit_of
from .contract import Cents, amount, cents_of

POSTED, GENERATION = "sla-posted", "sla-generation"
"""The ledger kinds of how a credit's posting generation ended, and of who executes it."""

MEMO, APPLY = "post-credit", "apply-credit"
"""The legs of a posting: the memo, and its application to the invoice."""

REVERSE, UNAPPLY = "reverse-credit", "unapply-credit"
"""The steps that undo the memo and its application."""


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


class Untokened(RuntimeError):
    """An open posting generation claimed with no invocation's token, as one claimed before
    generations were held by token is: no invocation can be told to be its holder, so it is left
    to a person, as an open generation handed to another invocation is."""

    def __init__(self, credit: str, generation: int, executor: str) -> None:
        super().__init__(credit, generation, executor)
        self.credit, self.generation, self.executor = credit, generation, executor

    def __str__(self) -> str:
        return (
            f"generation {self.generation} of credit {self.credit} is open under {self.executor} "
            "with no invocation's token"
        )


def _token(held: Mapping[str, Any], credit: Credit, generation: int) -> str:
    """The token of the invocation holding an open generation, refused when the row holds none."""
    token = held.get("token")
    if not isinstance(token, str):
        raise Untokened(credit.digest, generation, str(held["executor"]))
    return token


class CreditPosted(BaseModel):
    """The credit's memo, posted and applied in `generation`."""

    memo: str
    generation: int
    unapplied: Cents
    """How much of the memo matched nothing, when the credit is more than its invoice owed; 0 for
    a posting recorded before this was kept."""


class Unposted(BaseModel):
    """A generation the saga compensated: the credit stays admitted, and the next posting opens
    another generation."""

    generation: int
    rejected: str
    reason: str


def plan_of(credit: Credit, day: str) -> list[Planned]:
    """The plan that posts `credit` dated `day`: the memo, reversed if its application is
    rejected, then its application. The saga requires the application's undo, the unapply under
    the key the generation applied it with, and never reaches it, since no leg follows."""
    memo = PostMemo(
        invoice=credit.invoice, amount=amount(credit.amount), date=day, reason="service credit"
    )
    post = Planned(
        name=MEMO,
        kind=LegKind.COMPENSABLE,
        act=Sent(step=MEMO, tool=ERP, args=memo.model_dump(mode="json")),
        undo=Sent(
            step=REVERSE,
            tool=ERP,
            args={"op": "reverse", "reason": "the credit's application was rejected"},
            filled={"entry": MEMO},
        ),
    )
    apply = Planned(
        name=APPLY,
        kind=LegKind.COMPENSABLE,
        act=Sent(
            step=APPLY,
            tool=ERP,
            args={"op": "apply", "invoice": credit.invoice},
            filled={"entry": MEMO},
        ),
        undo=Sent(
            step=UNAPPLY,
            tool=ERP,
            args={"op": "unapply", "invoice": credit.invoice},
            filled={"entry": MEMO},
            keyed={"undoes": APPLY},
        ),
    )
    return [post, apply]


def _recorded(answer: Credit | StaleCredit, credit: Credit) -> story.Outcome:
    match answer:
        case Credit():
            said = t"{figure(credit.amount)} for {credit.customer} is on the firm's record"
            return story.Outcome(said, standing="confirmed")
        case StaleCredit():
            said = t"Another credit was recorded first, so this one is worked out again"
            return story.Outcome(said, standing="refused")
        case unreachable:
            assert_never(unreachable)


def admitting(
    day: str, evidence: Mapping[str, str] | None = None
) -> Callable[[Credit], Effect[Credit | StaleCredit]]:
    """The commit that claims a credit's revision with `evidence` and the plan that posts it dated
    `day`, for whoever approves it."""

    @story.step(
        "Get the credit approved and on record",
        reason="The firm gives up money only on the word of someone with the authority",
        outcome=_recorded,
    )
    def commit(credit: Credit) -> Effect[Credit | StaleCredit]:
        plan = {"plan": str(planned(plan_of(credit, day))), "dated": day}
        return committed(credit, {**(evidence or {}), **plan})

    return commit


class Unadmitted(ValueError):
    """A credit to post, by its digest, that its revision's row does not hold."""

    def __init__(self, credit: str) -> None:
        super().__init__(credit)
        self.credit = credit

    def __str__(self) -> str:
        return f"no row admits credit {self.credit}"


def _admission(credit: Credit) -> Effect[dict[str, Any]]:
    """The row that admits `credit`: its revision's row, holding this credit."""
    row = yield from read_ledger(
        credit_of(credit.customer, credit.service, credit.period, credit.revision)
    )
    if row is None or row.get("digest") != credit.digest:
        raise Unadmitted(credit.digest)
    return row


def _approved(row: dict[str, Any], credit: Credit) -> list[Planned]:
    """The plan that posts `credit`, rebuilt from its admission `row`'s date, refused before any
    leg when its digest is not the one the row carries."""
    plan = plan_of(credit, str(row.get("dated")))
    if (approved := row.get("plan")) != (digest := str(planned(plan))):
        raise Replanned("the credit's approval", approved, digest)
    return plan


def _legs(plan: list[Planned], credit: Credit, generation: int) -> list[Leg]:
    """The legs that send what `plan` says, each step keyed by `credit` and `generation`."""

    legs = legs_of(plan, lambda step, *_: fact_of(credit, generation, step))
    return [_standing(leg, credit) if leg.name == APPLY else leg for leg in legs]


def _standing(apply: Leg, credit: Credit) -> Leg:
    """`apply`, its memo left standing when the customer paid in full while the credit waited."""

    def act(attempt: int, landed: Mapping[str, Any]) -> Effect[Outcome]:
        outcome: Outcome = yield from apply.act(attempt, landed)
        return (yield from left_standing(outcome, credit.invoice, amount(credit.amount)))

    return replace(apply, act=act)


def _answer(generation: int, ending: dict[str, Any]) -> CreditPosted | Unposted | None:
    match ending:
        case {"ending": "completed", "memo": str(memo)}:
            left = ending.get("unapplied", 0)
            return CreditPosted(memo=memo, generation=generation, unapplied=left)
        case {"ending": "compensated", "rejected": str(rejected), "reason": str(reason)}:
            return Unposted(generation=generation, rejected=rejected, reason=reason)
        case _:
            return None


class InFlight(BaseModel):
    """A generation another invocation holds and has not ended: this call posts nothing. It names
    the executor that invocation runs under."""

    generation: int
    executor: str


def standing(credit: Credit) -> Effect[tuple[int, CreditPosted | None]]:
    """Where `credit`'s posting stands: the first generation with no ending, or the one that
    completed and its memo."""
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


def holder(credit: Credit, token: str) -> Effect[InFlight | None]:
    """Another invocation's hold on `credit`'s open generation, read without claiming it: `None`
    when the posting completed, when no generation is open and claimed, or when the invocation
    `token` names holds it."""
    generation, done = yield from standing(credit)
    if done is not None:
        return None
    held = yield from read_ledger(generation_of(credit, generation))
    if held is None or _token(held, credit, generation) == token:
        return None
    return InFlight(generation=generation, executor=str(held["executor"]))


def _landed(
    answer: CreditPosted | Unposted | InFlight, credit: Credit, *, executor: str, token: str
) -> story.Outcome:
    match answer:
        case CreditPosted(memo=memo):
            said = (
                t"{figure(credit.amount)} posted as entry {memo} and applied to {credit.invoice}"
            )
            return story.Outcome(said, standing="confirmed")
        case Unposted(reason=reason):
            return story.Outcome(t"The books refused it: {reason}", standing="refused")
        case InFlight():
            return story.Outcome(t"Another run is posting it, so this one posts nothing")
        case unreachable:
            assert_never(unreachable)


@story.step(
    "Post the credit to the books",
    reason="The customer has the credit only once the books show it",
    outcome=_landed,
)
def posted(
    credit: Credit, *, executor: str, token: str
) -> Effect[CreditPosted | Unposted | InFlight]:
    """Post `credit` as the invocation `token` names, under `executor`, by the plan its row
    approved: the memo of the generation that completed, a new generation's saga after the last
    one compensated, or `InFlight` while another invocation holds the open generation. The
    invocation claims a generation before its saga runs, so no two invocations run one
    generation's legs, and the engine's retry of the one that claimed it resumes it under its
    keys."""
    row = yield from _admission(credit)
    generation, done = yield from standing(credit)
    if done is not None:
        return done
    plan = _approved(row, credit)
    held = yield from claim_ledger(
        LedgerRow(
            event_id=generation_of(credit, generation),
            kind=GENERATION,
            credit=credit.digest,
            generation=generation,
            executor=executor,
            token=token,
        )
    )
    if _token(held, credit, generation) != token:
        holder = str(held["executor"])
        ending = yield from read_ledger(ended_of(credit, generation))
        answered = None if ending is None else _answer(generation, ending)
        return InFlight(generation=generation, executor=holder) if answered is None else answered
    run = saga(_legs(plan, credit, generation))
    outcome: Ended = yield from scoped(
        compose_key(t"credit-posting:gen={Index(generation):default=0}"), run
    )
    match outcome:
        case Completed(landed=landed):
            left = cents_of(credit.invoice, landed[APPLY])
            row = {"ending": "completed", "memo": str(landed[MEMO]), "unapplied": left}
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
    "REVERSE",
    "UNAPPLY",
    "CreditPosted",
    "InFlight",
    "Unadmitted",
    "Unposted",
    "UnreadablePosting",
    "Untokened",
    "admitting",
    "ended_of",
    "fact_of",
    "generation_of",
    "holder",
    "plan_of",
    "posted",
]
