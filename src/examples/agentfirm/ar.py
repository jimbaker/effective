"""The AR firm's effects as keyed steps through the ERP port, and the saga that settles one
payment against its invoice.

| step            | ERP op or tool | reversed by                                    |
|-----------------|----------------|------------------------------------------------|
| `credit-memo`   | `PostMemo`     | `reverse-credit-memo`, a `Reverse` of the memo |
| `apply-payment` | `Apply`        | `unapply-payment`, an `Unapply`                |
| `apply-memo`    | `Apply`        | `unapply-memo`, an `Unapply`                   |
| `notify`        | `notify`       | nothing: it is the saga's pivot                |
| `remind`        | `remind`       | nothing: retried until it lands                |

The world already holds the payment; applying it matches it against the invoice, and applying the
memo matches the credit, so the invoice owes the gap less the credit. Compensation runs latest
first, so a memo is unapplied before it is reversed, which a matched entry requires. A settlement
reads, then claims, its round on the ledger, so one settlement owns the round and a second
performs nothing. Each step names the fact its effect is about: the case's settlement in its
round, the leg and the attempt, so a step resumed after a crash reaches the ERP or the customer
under the key it was first sent with. A settlement appends how it ended once its saga does, and a
round after the first starts only once the round before it has ended.
"""

from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from decimal import Context, Decimal, Inexact
from functools import partial
from typing import Any, assert_never

from pydantic import BaseModel, Field, JsonValue

from effective.api import Effect, claim_ledger, read_ledger, step
from effective.combinators import Grantor
from effective.domain import CallTool
from effective.handlers.base import digest_atom
from effective.handlers.durable import named_idempotency_key
from effective.keys import Index, Key, Name, Segment, Subject, compose_key
from effective.ops import LedgerRow, Minted, Named, Unretryable

from .cases import WITHIN, Case, in_cents
from .erp.port import (
    NOTHING_TO_MATCH,
    OPS,
    RESULTS,
    Applied,
    Apply,
    ErpOp,
    ErpResult,
    Posted,
    PostMemo,
    Read,
    Refused,
    Retire,
    Retired,
    Statement,
    Unapplied,
    Unapply,
)
from .saga import (
    Compensated,
    Completed,
    Ended,
    Landed,
    Leg,
    LegKind,
    Outcome,
    Rejected,
    Unlanded,
    resumed,
    saga,
)

APPLY, UNAPPLY = "apply-payment", "unapply-payment"
"""The step names of the payment's apply and of its undo."""

MEMO, APPLY_MEMO, UNAPPLY_MEMO = "credit-memo", "apply-memo", "unapply-memo"
"""The step names of the memo's post, of its apply, and of the apply's undo."""

RETIRE_MEMO = "retire-refused-memo"
"""The step name of the retire of a refused memo's key."""

REMIND = "remind"
"""The step, and the tool it calls, that sends the customer a collection notice for what is still
owed."""


TERMS = "settlement-terms"
"""The ledger kind of a round's claimed credit."""

ENDED = "settlement-ended"
"""The ledger kind of how a round's settlement ended, appended after its saga."""

CLAIMANT = "claimant"
"""The tool that names a settlement: it answers with the idempotency key minted for its call."""


def _dollars(amount: Decimal) -> str:
    """`amount` in dollars and cents, as the firm writes it down; an amount finer than a cent
    raises `Inexact`."""
    return str(amount.quantize(Decimal("0.01"), context=Context(traps=[Inexact])))


class Unabsorbed(ValueError):
    """A settlement's credit that its case's shortfall does not absorb."""


@dataclass(frozen=True)
class Round:
    """Which settlement of a case a resolution makes: the books it is kept in, and its number."""

    books: str
    number: int = 0

    def __post_init__(self) -> None:
        Name(self.books)


class Superseded(BaseModel):
    """A resolution whose round another settlement holds, at `held`: it performs nothing."""

    credit: Decimal
    held: Decimal


class Unopened(BaseModel):
    """A settlement whose round may not start, since the round before it, `earlier`, did not end
    compensated: it is still running when `ending` is `None`, and otherwise its case is settled or
    continues in that round. It performs nothing."""

    earlier: int
    ending: str | None


type Settlement = Ended | Superseded | Unopened


def claim_of(case: Case, round: Round) -> Key:
    """Where the ledger holds the claim of `round` for `case`: its terms."""
    books, invoice, payment = Name(round.books), Subject(case.invoice.id), Subject(case.payment.id)
    number = Index(round.number)
    return compose_key(t"settle:{books},{invoice},{payment},round={number:default=0}")


def _ended_of(case: Case, round: Round, continued: int = 0) -> Key:
    """Where the ledger holds how `round`'s settlement ended, or how its `continued`th
    continuation did."""
    books, invoice, payment = Name(round.books), Subject(case.invoice.id), Subject(case.payment.id)
    number, again = Index(round.number), Index(continued)
    return compose_key(
        t"settlement-ended:{books},{invoice},{payment},"
        t"round={number:default=0},continued={again:default=0}"
    )


def _ended_row(case: Case, round: Round, outcome: Ended, continued: int = 0) -> LedgerRow:
    result = outcome.model_dump(mode="json")
    held = _ended_of(case, round, continued)
    return LedgerRow(event_id=held, kind=ENDED, ending=ending(outcome), result=result)


def ending(ended: Ended) -> str:
    """How a settlement ended, as its ledger row names it."""
    match ended:
        case Completed():
            return "completed"
        case Compensated():
            return "compensated"
        case Unlanded():
            return "unlanded"
        case unreachable:
            assert_never(unreachable)


def about(case: Case, round: Round, leg: str, attempt: int = 0, continued: int = 0) -> Named:
    """The fact a leg's effect is about: the settlement of `case` in `round`, the leg, its
    attempt, and the continuation of the settlement that asked it."""
    settlement, named, tried = claim_of(case, round), Name(leg), Index(attempt)
    again = Index(continued)
    return Named(
        compose_key(
            t"leg:{named},attempt={tried:default=0},continued={again:default=0};"
            t"{settlement:domain=address}"
        )
    )


def key_of(fact: Named) -> str:
    """The idempotency key a step about `fact` reaches its tool under."""
    return named_idempotency_key(fact.fact).stored()


def answered(name: str, op: ErpOp, fact: Named | Minted) -> Effect[ErpResult]:
    """What the ERP answers `op`, sent as the step `name` under the key `fact` gives it."""
    call = CallTool(name=ERP, args=op.model_dump(mode="json"), result_schema=dict)
    return RESULTS.validate_python((yield from step(name, call, idempotency_key=fact)))


def performed(name: str, op: ErpOp, fact: Named) -> Effect[Outcome]:
    """What the ERP did with `op`, as a saga's leg takes it: a posted entry lands with its id, an
    application with what its entry has left to match, and a refusal rejects the leg."""
    result: ErpResult = yield from answered(name, op, fact)
    match result:
        case Posted(entry=entry):
            return Landed(value=entry)
        case Applied(residual=residual):
            return Landed(value=residual)
        case Unapplied():
            return Landed()
        case Retired(entry=entry):
            return Landed(value=entry)
        case Statement() as statement:
            return Landed(value=statement)
        case Refused(reason=reason):
            return Rejected(reason=reason)
        case unreachable:
            assert_never(unreachable)


class MemoInDoubt(RuntimeError, Unretryable):
    """A refused memo whose key names an entry that is not the memo asked standing: the entry is
    reversed, or it is another. The run stops with no ending recorded, since the entry may be
    corrected, and what it came to is a person's to decide."""

    def __init__(self, key: str, found: Retired | Refused) -> None:
        super().__init__(key, found)
        self.key, self.found = key, found

    def __str__(self) -> str:
        return f"the key {self.key} of a refused memo names an entry in doubt: {self.found}"


class UnreadableRetire(ValueError):
    """An answer to a retire that the port does not give."""

    def __init__(self, retires: str, answer: object) -> None:
        super().__init__(retires, answer)
        self.retires, self.answer = retires, answer

    def __str__(self) -> str:
        return f"the retire of {self.retires} was answered {self.answer!r}"


def retired(name: str, op: Retire, fact: Named) -> Effect[Retired | Refused]:
    """A key retired: the entry its post landed, or none, and none will land under it after. A
    retire the ERP cannot answer raises, and the engine asks it again."""
    result: ErpResult = yield from answered(name, op, fact)
    match result:
        case Retired() | Refused():
            return result
        case Posted() | Applied() | Unapplied() | Statement():
            raise UnreadableRetire(op.retires, result)
        case unreachable:
            assert_never(unreachable)


def posted_memo(name: str, memo: PostMemo, fact: Named, retire: Named) -> Effect[Outcome]:
    """`memo` posted about `fact`. An earlier delivery of a post the ERP refuses may still land
    under its key, so the key is retired, about `retire`, before the refusal is answered:

    | the key names                     | the memo                          |
    |-----------------------------------|-----------------------------------|
    | nothing                           | rejected, and none will land      |
    | the memo, standing                | landed                            |
    | a reversed memo, or another entry | in doubt: `MemoInDoubt` is raised |
    """
    key = key_of(fact)
    outcome: Outcome = yield from performed(name, memo, fact)
    match outcome:
        case Landed():
            return outcome
        case Rejected():
            found = yield from retired(RETIRE_MEMO, Retire(retires=key, expects=memo), retire)
            return _unrefused(key, found, outcome)
        case unreachable:
            assert_never(unreachable)


def _unrefused(key: str, found: Retired | Refused, refused: Rejected) -> Landed | Rejected:
    """What a refused memo came to, given what its retired `key` names."""
    match found:
        case Retired(entry=None):
            return refused
        case Retired(entry=entry, standing=True):
            return Landed(value=entry)
        case Retired() | Refused():
            raise MemoInDoubt(key, found)
        case unreachable:
            assert_never(unreachable)


def _told(name: str, tool: str, args: dict[str, Any], fact: Named) -> Effect[Outcome]:
    """A tool that answers `{"ok": bool, "reason": str}`, read as an outcome."""
    call = CallTool(name=tool, args=args, result_schema=dict)
    match (yield from step(name, call, idempotency_key=fact)):
        case {"ok": True}:
            return Landed()
        case {"reason": str(reason)}:
            return Rejected(reason=reason)
        case _:
            # the answer itself is the step's checkpoint
            return Rejected(reason="the tool's answer is unreadable")


ERP = "erp"
"""The tool every ERP op is sent through."""


class Sent(BaseModel, frozen=True):
    """A step a leg sends: the step's name, the tool it calls and its arguments, each argument in
    `filled` taken from what the leg it names landed, and each in `keyed` the idempotency key the
    step it names is sent under in the run. The arguments are JSON values, the form the plan's
    digest reads, and each send gets its own copy, so what a tool does with them leaves the plan
    as approved."""

    step: str
    tool: str
    args: dict[str, JsonValue]
    filled: dict[str, str] = Field(default_factory=dict)
    keyed: dict[str, str] = Field(default_factory=dict)

    def args_with(self, landed: Mapping[str, Any], key: Callable[[str], str]) -> dict[str, Any]:
        """The arguments sent, given what the legs `landed` and the `key` each step is sent
        under."""
        return (
            deepcopy(self.args)
            | {arg: landed[leg] for arg, leg in self.filled.items()}
            | {arg: key(step) for arg, step in self.keyed.items()}
        )


class Planned(BaseModel, frozen=True):
    """A leg as data: its name and kind, the step it sends, and the step that undoes it."""

    name: str
    kind: LegKind
    act: Sent
    undo: Sent | None = None


def settlement(case: Case, credit: Decimal, reason: str, round: Round) -> list[Planned]:
    """The plan that credits `credit`, applies the payment and then the memo, tells the customer,
    and queues what is still owed. The notice is the settlement's pivot, so a payment in full is
    told of a $0 credit too. A credit the case does not absorb raises `Unabsorbed` before any leg
    exists."""
    if not in_cents(case.gap):
        raise Unabsorbed(f"the shortfall {case.gap} is not in whole cents")
    if not case.absorbs(credit):
        raise Unabsorbed(f"{credit} is not {WITHIN}")
    owed = case.gap - credit
    credited, still_owed = _dollars(credit), _dollars(owed)
    invoice, payment = case.invoice.id, case.payment.id
    fact = partial(about, case, round)
    received = case.payment.received
    memo = PostMemo(invoice=invoice, amount=Decimal(credited), date=received, reason=reason)
    post_memo = Planned(
        name=MEMO,
        kind=LegKind.COMPENSABLE,
        act=Sent(step=MEMO, tool=ERP, args=memo.model_dump(mode="json")),
        undo=Sent(
            step="reverse-credit-memo",
            tool=ERP,
            args={"op": "reverse", "reason": "reversal"},
            filled={"entry": MEMO},
        ),
    )
    applied = Apply(entry=payment, invoice=invoice)
    unapplied = Unapply(entry=payment, invoice=invoice, undoes=key_of(fact(APPLY)))
    apply_payment = Planned(
        name=APPLY,
        kind=LegKind.COMPENSABLE,
        act=Sent(step=APPLY, tool=ERP, args=applied.model_dump(mode="json")),
        undo=Sent(step=UNAPPLY, tool=ERP, args=unapplied.model_dump(mode="json")),
    )
    apply_memo = Planned(
        name=APPLY_MEMO,
        kind=LegKind.COMPENSABLE,
        act=Sent(
            step=APPLY_MEMO,
            tool=ERP,
            args={"op": "apply", "invoice": invoice},
            filled={"entry": MEMO},
        ),
        undo=Sent(
            step=UNAPPLY_MEMO,
            tool=ERP,
            args={"op": "unapply", "invoice": invoice, "undoes": key_of(fact(APPLY_MEMO))},
            filled={"entry": MEMO},
        ),
    )
    notify = Planned(
        name="notify",
        kind=LegKind.PIVOT,
        act=Sent(step="notify", tool="notify", args={"invoice": invoice, "credit": credited}),
    )
    remind = Planned(
        name=REMIND,
        kind=LegKind.RETRIABLE,
        act=Sent(step=REMIND, tool=REMIND, args={"invoice": invoice, "owed": still_owed}),
    )
    credits = [post_memo, apply_payment, apply_memo] if credit else [apply_payment]
    return [*credits, notify, *([remind] if owed else [])]


def legs_of(
    plan: list[Planned],
    named: Callable[..., Named],
    grantor: Grantor | None = None,
    continued: int = 0,
) -> list[Leg]:
    """The legs that send what `plan` says, each step's effect about the fact `named` gives its
    name: a retriable leg's attempts counted within the `continued`-th continuation, which `named`
    is told after the step, with more attempts as `grantor` grants them."""

    def sending(sent: Sent, retried: bool) -> Callable[[int, Mapping[str, Any]], Effect[Outcome]]:
        def send(attempt: int, landed: Mapping[str, Any]) -> Effect[Outcome]:
            fact = named(sent.step, *((attempt, continued) if retried else ()))
            args = sent.args_with(landed, lambda step: key_of(named(step)))
            if sent.tool != ERP:
                return _told(sent.step, sent.tool, args, fact)
            match OPS.validate_python(args):
                case PostMemo() as memo:
                    return posted_memo(sent.step, memo, fact, named(RETIRE_MEMO))
                case op:
                    return performed(sent.step, op, fact)

        return send

    def leg(planned: Planned) -> Leg:
        retried = planned.kind is LegKind.RETRIABLE
        undo = None if planned.undo is None else partial(sending(planned.undo, False), 0)
        granted = grantor if retried else None
        return Leg(planned.name, planned.kind, sending(planned.act, retried), undo, granted)

    return [leg(planned) for planned in plan]


def planned(plan: list[Planned]) -> Segment:
    """The digest of `plan`: every leg's name and kind, and each step it sends or undoes with."""
    return digest_atom([leg.model_dump(mode="json") for leg in plan])


class Replanned(ValueError, Unretryable):
    """A settlement, a continuation or a posting whose plan changed since it was approved, refused
    before any leg runs: `approval` names the row that recorded the plan, and `approved` and
    `planning` are the digests of the plan it recorded and the plan now."""

    def __init__(self, approval: str, approved: object, planning: object) -> None:
        super().__init__(approval, approved, planning)
        self.approval, self.approved, self.planning = approval, approved, planning

    def __str__(self) -> str:
        return f"{self.approval} recorded plan {self.approved}, and it now plans {self.planning}"


def settle(
    case: Case, credit: Decimal, reason: str, round: Round
) -> Callable[[], Effect[Settlement]]:
    """The program that claims `round` for this settlement, settles it, and appends how it ended.
    The claim carries the name minted for the claimant step, so one settlement owns the round, a
    settlement finding another's claim ends `Superseded`, and the claim is the op an approval of
    the credit gates. A round after the first opens only once the round before it ended
    compensated."""
    plan = settlement(case, credit, reason, round)
    run, digest = saga(legs_of(plan, partial(about, case, round))), planned(plan)
    settled = claim_of(case, round)
    earlier = Round(round.books, round.number - 1) if round.number else None

    def program() -> Effect[Settlement]:
        if earlier is not None:
            match (yield from _endings(case, earlier)):
                case [*_, {"ending": "compensated"}]:
                    pass
                case [*_, {"ending": str(ended)}]:
                    return Unopened(earlier=earlier.number, ending=ended)
                case _:
                    return Unopened(earlier=earlier.number, ending=None)
        call = CallTool(name=CLAIMANT, args={}, result_schema=str)
        claimant = yield from step(CLAIMANT, call, idempotency_key=Minted())
        terms = LedgerRow(
            event_id=settled,
            kind=TERMS,
            invoice=case.invoice.id,
            credit=_dollars(credit),
            deducted=_dollars(case.gap),
            reason=reason,
            broken=[name for name, holds in INVARIANTS.items() if not holds(case)],
            claimant=claimant,
            plan=digest,
        )

        def superseded(held: dict[str, Any]) -> Superseded | None:
            """`None` when the round's claim is this settlement's own, for the plan it runs. A
            resume whose code derives terms that ask nobody passes the gate unasked, so the plan
            is compared here."""
            if held.get("claimant") != claimant:
                return Superseded(credit=credit, held=Decimal(held["credit"]))
            if (claimed := held.get("plan")) != digest:
                raise Replanned("the round's claim", claimed, digest)
            return None

        read = yield from read_ledger(settled)
        if read is not None and (ended := superseded(read)) is not None:
            return ended
        if (ended := superseded((yield from claim_ledger(terms)))) is not None:
            return ended
        outcome = yield from run()
        yield from claim_ledger(_ended_row(case, round, outcome))
        return outcome

    return program


class Uncontinued(BaseModel):
    """A continuation that ran nothing, since the round's latest ending, `ending`, is not
    unlanded, or nobody claimed the round when it is `None`."""

    ending: str | None


def resume(case: Case, round: Round) -> Callable[[], Effect[Ended | Uncontinued]]:
    """The program that continues `round`'s settlement of `case` at the leg that did not land,
    under the round's keys, numbered by the endings already on the ledger, and appends how that
    ended. It reads the round's claim, for the credit and its reason, and the round's endings.
    Only retriable legs remain, so a continuation posts nothing and undoes nothing."""

    def program() -> Effect[Ended | Uncontinued]:
        terms = yield from read_ledger(claim_of(case, round))
        endings = yield from _endings(case, round)
        match terms, endings:
            case {"credit": str(credit), "reason": str(reason)} as held, [
                *_,
                {"ending": "unlanded", "result": result},
            ]:
                plan = settlement(case, Decimal(credit), reason, round)
                if (approved := held.get("plan")) != (digest := planned(plan)):
                    raise Replanned("the round's approval", approved, digest)
                unlanded, continued = Unlanded.model_validate(result), len(endings)
                legs = legs_of(plan, partial(about, case, round), continued=continued)
                outcome = yield from resumed(legs, unlanded.landed, unlanded.leg)()
                yield from claim_ledger(_ended_row(case, round, outcome, continued))
                return outcome
            case dict(), [*_, {"ending": str(ended)}]:
                return Uncontinued(ending=ended)
            case _:
                return Uncontinued(ending=None)

    return program


@dataclass(frozen=True)
class Unclaimed:
    """The first round of a case nobody has claimed."""

    round: Round


@dataclass(frozen=True)
class Claimed:
    """A round claimed and not ended."""

    round: Round


@dataclass(frozen=True)
class Done:
    """A round whose settlement, or its last continuation, completed."""

    round: Round


@dataclass(frozen=True)
class Unfinished:
    """A round whose settlement, or its last continuation, ended unlanded."""

    round: Round


type Standing = Unclaimed | Claimed | Done | Unfinished


def _endings(case: Case, round: Round) -> Effect[list[dict[str, Any]]]:
    """How `round`'s settlement ended and how each continuation of it did, in order."""
    endings: list[dict[str, Any]] = []
    while (row := (yield from read_ledger(_ended_of(case, round, len(endings))))) is not None:
        endings.append(row)
    return endings


def standing(case: Case, books: str) -> Effect[Standing]:
    """What the ledger says of `case` in `books`, read round by round: a round that ended
    compensated passes the case to the next."""
    number = 0
    while True:
        round = Round(books, number)
        if (yield from read_ledger(claim_of(case, round))) is None:
            return Unclaimed(round)
        match (yield from _endings(case, round)):
            case []:
                return Claimed(round)
            case [*_, {"ending": "compensated"}]:
                number += 1
            case [*_, {"ending": "completed"}]:
                return Done(round)
            case [*_, {"ending": "unlanded"}]:
                return Unfinished(round)
            case unreadable:
                raise ValueError(f"an ending the ledger cannot hold: {unreadable[-1]}")


def statement(invoice: str) -> Effect[Statement]:
    """The invoice's statement, read as a step, so a replay reads what the first attempt read."""
    match (yield from answered("statement", Read(invoice=invoice), Minted())):
        case Statement() as read:
            return read
        case unexpected:
            raise ValueError(f"the statement of {invoice} reads as {unexpected}")


def left_standing(applied: Outcome, invoice: str, whole: Decimal) -> Effect[Outcome]:
    """How a customer's memo for `whole` was `applied` to `invoice`, landing with all of it left
    over when the invoice owes nothing: they paid it without the memo, which is theirs all the
    same. Any other refusal stands."""
    if applied != Rejected(reason=NOTHING_TO_MATCH):
        return applied
    read = yield from statement(invoice)
    return applied if read.owed else Landed(value=whole)


INVARIANTS = {
    "same-customer": lambda case: case.payment.customer == case.invoice.customer,
    "paid-in-full": lambda case: case.payment.amount == case.invoice.amount,
}
"""What a payment matched to its invoice satisfies."""
