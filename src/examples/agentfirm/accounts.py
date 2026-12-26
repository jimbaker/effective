"""Each invoice's account, read from the run store: what was billed, paid, and credited, what is
still owed, where it stands, and what has happened to it, in the words of those who collect it.

Runs of `resolve` settle an invoice, and runs of `collect` watch what it still owes. The ledger's
rows are gathered into the account of the invoice they are about, whichever run wrote them. Each
figure is a record of its own:

| figure      | is                                                                               |
|-------------|----------------------------------------------------------------------------------|
| billed      | the invoice's amount, in the case its obligation opened on                       |
| paid        | each payment the firm applied, counted once, whole                               |
| credited    | each credit posted for the invoice, whole, and an early payment's discount       |
| written off | what a write-off forgave                                                         |
| unapplied   | the part of those payments and credits that was more than the invoice owed,      |
|             | which stays on the customer's account                                            |
| still owed  | what the books showed when the firm last read them                               |

"""

from collections import Counter
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import date, datetime
from enum import StrEnum
from string.templatelib import Template
from typing import Any, assert_never
from uuid import UUID

from pydantic import ValidationError

from effective import operating, runread
from effective.ledgerread import StoredRow
from effective.markdown import plain
from effective.operating import ApprovalRecord, Describe
from effective.permission import DECIDED, REQUESTED
from effective.runread import Reads
from effective.runs import RunState, RunStatus

from .cases import Case, Document
from .qtc.notices import LOGGED
from .qtc.obligation import OBLIGATION, Obligation, State, chains
from .settle import ATTEMPT_ENDED, DECISION, ENDED, OPENED
from .sla.claim import CREDIT
from .sla.contract import Cents, amount, cents_of
from .sla.posting import POSTED


class Stage(StrEnum):
    """What the firm is doing when it records a step, in the order an invoice first meets each."""

    CASH = "apply the cash"
    CREDIT = "decide the credit"
    POSTING = "post the credit"
    COLLECTING = "collect what is owed"
    CLOSED = "close the invoice"


@dataclass(frozen=True)
class Step:
    """One thing that happened to an invoice: when the firm recorded it, in which run, and what
    it was."""

    at: datetime
    run: str | None
    kind: str
    """The ledger kind of the row that says so."""
    stage: Stage
    said: Template


@dataclass(frozen=True)
class Wanted:
    """What a request asks an approver for: a credit, paid to `recipient`, or a write-off."""

    invoice: str
    cents: Cents
    recipient: str | None = None
    proposed: Cents | None = None
    """The credit the models proposed, which the contract's terms may not grant."""
    reviewed: str | None = None
    """What the model that reviewed the proposal says of the credit, where one did."""
    cites: str = ""
    """The documents that model relied on."""

    @property
    def stage(self) -> Stage:
        return Stage.COLLECTING if self.recipient is None else Stage.CREDIT

    @property
    def what(self) -> str:
        return "write-off" if self.recipient is None else "credit"

    @property
    def named(self) -> str:
        return plain(t"a {self.what} of {dollars(self.cents)}")


def wanted(detail: Sequence[Mapping[str, Any]]) -> Wanted | None:
    """What a request's terms ask for, or `None` for terms the firm's own policies did not write:
    a store's policy may name fewer. The terms a request records are text, its amounts in cents."""
    models = {name: said for terms in detail if "decided" in terms for name, said in terms.items()}
    for terms in detail:
        match terms:
            case {"invoice": str(invoice), "amount": str(cents), "recipient": str(recipient)}:
                asks = Wanted(invoice, int(cents), recipient)
                return _weighed(asks, models) if models else asks
            case {"invoice": str(invoice), "amount": str(cents), "obligation": _}:
                return Wanted(invoice, int(cents))
            case _:
                continue
    return None


def _weighed(asks: Wanted, models: Mapping[str, Any]) -> Wanted:
    """The credit asked for, with what the models decided of it."""
    said = {"reviewed": models.get("reviewed"), "cites": models.get("cites", "")}
    return replace(asks, proposed=int(models["decided"]), **said)


def _billing(case: Case) -> str:
    """The customer of a case's invoice and the month it bills, as a person reads them."""
    customer, period = case.invoice.customer.title(), case.invoice.period
    try:
        billed = date.fromisoformat(plain(t"{period}-01"))
    except ValueError:
        return plain(t"{customer}, {period}")
    return plain(t"{customer}, {billed:%B %Y}")


@dataclass(frozen=True)
class Account:
    """One invoice: the case that opened it, its runs, newest first, its obligation's revisions
    and its other ledger rows, oldest first, and the requests about it that wait for an
    approver."""

    case: Case
    runs: tuple[RunStatus, ...]
    rows: tuple[StoredRow, ...]
    revisions: tuple[Obligation, ...]
    credits: Mapping[str, Cents]
    """Each credit admitted for the invoice, by its digest."""
    asked: tuple[tuple[ApprovalRecord, Wanted], ...]
    alike: bool = False
    """Whether another invoice goes by the same customer and month."""

    @property
    def invoice(self) -> str:
        return self.case.invoice.id

    @property
    def customer(self) -> str:
        return self.case.invoice.customer.title()

    @property
    def name(self) -> str:
        """The invoice as a person asks for it, with its number where another goes by the same
        customer and month."""
        named = _billing(self.case)
        return plain(t"{named} ({self.invoice})") if self.alike else named

    @property
    def contracts(self) -> tuple[Document, ...]:
        """Each contract its cases hold, once."""
        cases = [self.case, *(case for run in self.runs if (case := case_of(run)) is not None)]
        held = [one for case in cases for one in case.documents if one.kind == "contract"]
        return tuple({(one.id, one.text): one for one in held}.values())

    @property
    def obligation(self) -> Obligation | None:
        return self.revisions[-1] if self.revisions else None

    @property
    def due(self) -> date | None:
        """The day the invoice falls due: the last its obligation was given, which an office that
        collects it may extend, or, before the obligation opens, the day its case's terms say;
        none for a case without terms."""
        if (held := self.obligation) is not None:
            return held.due
        return None if self.case.terms is None else self.case.terms.due

    def days_past_due(self, today: date) -> int | None:
        """How many days past its due day the invoice is on `today`, negative before it, while it
        is open and owes something; none otherwise, as when a settlement has recorded a payment
        in full and not yet discharged the obligation."""
        if (due := self.due) is None or self.closed or self.owed <= 0:
            return None
        return (today - due).days

    @property
    def billed(self) -> Cents:
        return cents_of(self.invoice, self.case.invoice.amount)

    @property
    def owed(self) -> Cents:
        """What the books showed owed when last read: by a revision of the obligation on new
        evidence, or by an attempt's ending, which is as old as the revision it names. While a
        write-off is under way, or its memo stands uncorrected, the books show the memo, so an
        ending then is not read."""
        readings: list[tuple[int, int, datetime, Cents]] = []
        evidence: Any = None
        for row in self.rows:
            match row.row:
                case {"kind": "obligation", "evidence": read, "owed": int(owed)}:
                    if read != evidence:
                        at = row.row["revision"]
                        readings.append((at, 0, row.recorded_at, owed))
                        evidence = read
                case {
                    "kind": "settlement-attempt-ended",
                    "result": {"balances": {"open": int(owed)}, "obligation": {**held}},
                }:
                    if held["state"] in SHOWN or _refused(held["detail"]):
                        readings.append((held["revision"], 1, row.recorded_at, owed))
                case _:
                    continue
        return max(readings)[-1] if readings else self.billed

    @property
    def paid(self) -> Cents:
        return sum(self._payments().values())

    @property
    def unapplied(self) -> Cents:
        """What the payments, the credits, and an early payment's discount had left over once the
        invoice owed nothing. A row from before this was kept counts as leaving nothing."""
        ended = [row.row["result"] for row in self.rows if row.row["kind"] == ENDED]
        discounts = [end.get("unapplied", 0) for end in ended if end.get("discount")]
        credits = [row.row.get("unapplied", 0) for row in self._completed]
        payments = {
            self._payers.get(row.run_id): row.row["result"]["balances"]["unapplied"]
            for row in self.rows
            if row.row["kind"] == ENDED
        } | {
            one.detail["payment"]: int(one.detail.get("unapplied", 0))
            for one in self.revisions
            if one.note == "remittance applied"
        }
        return sum(payments.values()) + sum(credits) + max(discounts, default=0)

    @property
    def _completed(self) -> list[StoredRow]:
        """The endings of the postings that posted their credit."""
        posted = [row for row in self.rows if row.row["kind"] == POSTED]
        return [row for row in posted if row.row["ending"] == "completed"]

    @property
    def _payers(self) -> dict[str | None, str]:
        """The payment each settlement's run settles, by the run."""
        by = {str(run.task_id): case.payment.id for run in self.runs if (case := case_of(run))}
        sent = [row for row in self.rows if row.row["kind"] == OPENED]
        paid = {row.run_id: row.row["request"].get("remittance") for row in sent}
        return by | {run: one["payment"] for run, one in paid.items() if one is not None}

    def _payments(self) -> dict[str, Cents]:
        """Each payment applied, by its id: a settlement's, once its run went on to record what
        was left, which it does only after the cash is applied, and a collector's."""
        sent = [row.row["request"] for row in self.rows if row.row["kind"] == OPENED]
        paid = [one for request in sent if (one := request.get("remittance")) is not None]
        amounts = {one["payment"]: one["amount"] for one in paid}
        after = [row for row in self.rows if row.row["kind"] in AFTER_CASH]
        applied = {self._payers.get(row.run_id) for row in after}
        collected = {
            one.detail["payment"]: int(one.detail["amount"])
            for one in self.revisions
            if one.note == "remittance applied"
        }
        return {one: cents for one, cents in amounts.items() if one in applied} | collected

    @property
    def credited(self) -> Cents:
        posted = {row.row["credit"] for row in self._completed}
        ended = [row.row["result"] for row in self.rows if row.row["kind"] == ATTEMPT_ENDED]
        discount = max((result.get("discount", 0) for result in ended), default=0)
        return sum(self.credits[digest] for digest in posted) + discount

    @property
    def written_off(self) -> Cents:
        match self.revisions:
            case (*_, Obligation(owed=forgiven), Obligation(state=State.WRITTEN_OFF)):
                return forgiven
            case _:
                return 0

    @property
    def failed(self) -> tuple[RunStatus, ...]:
        """The failed runs no later run has taken over from: a run on the same payment, or another
        collector, that is at work or recorded something. One that found the work held did
        neither."""
        wrote = {row.run_id for row in self.rows}
        taken: set[tuple[str, str | None]] = set()
        failed: list[RunStatus] = []
        for run in self.runs:
            case = case_of(run)
            work = (run.task_name, None if case is None else case.payment.id)
            if run.state == RunState.FAILED and work not in taken:
                failed.append(run)
            if run.state.live or run.state == RunState.FAILED or str(run.task_id) in wrote:
                taken.add(work)
        return tuple(failed)

    @property
    def closed(self) -> bool:
        held = self.obligation
        return held is not None and held.state in (State.DISCHARGED, State.WRITTEN_OFF)

    @property
    def standing(self) -> str:
        """Where the account stands, and with whom."""
        if self.asked:
            named = [asks.named for _, asks in self.asked]
            names = named[0] if len(named) == 1 else plain(t"{len(named)} requests")
            stopped = t", and a run stopped, which needs an operator" if self.failed else ""
            return plain(t"waiting for approval of {names}{stopped}")
        if self.failed:
            return "stopped, and needs an operator"
        if (held := self.obligation) is None:
            return "being opened"
        if held.state == State.OPEN and not any(run.state.live for run in self.runs):
            return "still open, and no one is collecting it"
        return _stands(held)

    @property
    def steps(self) -> list[Step]:
        """What has happened to the invoice, oldest first."""
        if not self.rows:
            return []
        billed = t"{dollars(self.billed)} was billed on {written(self.case.invoice.issued)}."
        steps = [Step(self.rows[0].recorded_at, None, OPENED, Stage.CASH, billed)]
        asked: dict[str | None, Mapping[str, Any]] = {}
        for row in self.rows:
            if row.row["kind"] == REQUESTED:
                asked[row.run_id] = row.row
                if (again := asked_again(row.row["detail"])) is not None:
                    _undecided(steps, row.run_id, again["because"])
            found = self._told(row.row, asked.get(row.run_id), self._payers.get(row.run_id))
            if found is not None:
                stage, said = found
                kind = row.row["kind"]
                # A question the firm does not know is told where the work had got to.
                at = steps[-1].stage if stage is None else stage
                steps.append(Step(row.recorded_at, row.run_id, kind, at, said))
        return steps

    def _told(
        self, row: Mapping[str, Any], asked: Mapping[str, Any] | None, payment: str | None
    ) -> tuple[Stage | None, Template] | None:
        """What a row says happened, or `None` for one that keeps the firm's own bookkeeping.
        `asked` is the request its run last made, which a decision answers, and `payment` the one
        its run settles."""
        match row:
            case {"kind": "settlement-opened", "request": {"remittance": {**paid}}}:
                given = t"{self.customer}'s payment of {dollars(paid['amount'])}, dated "
                advice = t", with the note “{paid['advice']}”" if paid["advice"] else t""
                return Stage.CASH, t"{given}{written(paid['received'])}, was submitted{advice}."
            case {"kind": "settlement-opened"}:
                return Stage.CASH, t"{self.customer} claimed a credit, with no payment."
            case {"kind": "settlement-decision", "credit": int(credit), "cites": [*cites]}:
                return Stage.CREDIT, _proposal(credit, cites, row.get("reviewed"))
            case {"kind": "approval_requested"}:
                return _requested(row["request"], row["detail"])
            case {"kind": "approval_decided"}:
                return _decided(row["approver"], row["answer"], asked or {})
            case {"kind": "sla-posted"}:
                return Stage.POSTING, self._posted(row)
            case {"kind": "settlement-ended", "result": {**result}}:
                return _settled(result, payment)
            case {"kind": "obligation"}:
                return _revised(self.revisions[row["revision"]])
            case {"kind": "notice-logged", "what": "reminder", "content": {"owed": owed}}:
                return Stage.COLLECTING, t"A reminder of the {dollars(owed)} owed was written."
            case _:
                return None

    def _posted(self, row: Mapping[str, Any]) -> Template:
        if row["ending"] == "completed":
            posted = dollars(self.credits[row["credit"]])
            said = t"The credit of {posted} was posted as memo {row['memo']}."
            return _telling(said, row.get("unapplied", 0), "it")
        return t"The credit was not posted: {row['reason']}. Another settlement has to post it."


def _proposal(credit: Cents, cites: Sequence[str], reviewed: str | None) -> Template:
    under = t", citing {', '.join(cites)}" if cites else t""
    review = "" if reviewed is None else t" {reviewing(reviewed)}"
    return t"The models proposed a credit of {dollars(credit)}{under}.{review}"


def reviewing(reason: str) -> Template:
    """What the model that reviewed a proposal says of its credit."""
    return t"The model that reviewed it says: {reason.removesuffix('.')}."


def _refused(detail: Mapping[str, str]) -> bool:
    """Whether a breached obligation is one whose write-off an approver refused, which posted no
    memo, rather than one approved and not completed."""
    return "approver" in detail


def _stands(held: Obligation) -> str:
    """Where an invoice stands whose runs neither ask nor failed: what its obligation says."""
    office = spoken(held.office)
    match held.state:
        case State.OPEN:
            return plain(t"{office} is collecting it")
        case State.OFFERED:
            to, by = spoken(held.offered_to), day(held.respond_by)
            return plain(t"offered to {to}, to answer by {by}")
        case State.WRITING_OFF:
            return "being written off"
        case State.DISCHARGED:
            return "settled"
        case State.WRITTEN_OFF:
            return "written off"
        case State.BREACHED if _refused(held.detail):
            return plain(t"write-off refused, and {office} still answers for it")
        case State.BREACHED:
            return plain(t"write-off approved and not completed, and {office} must correct it")
        case unreachable:
            assert_never(unreachable)


def _requested(request: str, detail: Sequence[Mapping[str, Any]]) -> tuple[Stage | None, Template]:
    asks = wanted(detail)
    again = "" if asked_again(detail) is None else " again"
    if asks is None:
        return None, t"Approval was asked{again}: {request}"
    return asks.stage, t"Approval was asked{again} for {asks.named}."


def asked_again(detail: Sequence[Mapping[str, Any]]) -> Mapping[str, Any] | None:
    """The terms of a request that is asked again, which say in `because` what kept the answer
    before it from deciding; `None` for one asked the first time."""
    return next((terms for terms in detail if terms.get("because")), None)


def _undecided(steps: list[Step], run: str | None, why: str) -> None:
    """Say of the run's last answer that it did not take effect, and why."""
    for n, step in reversed([*enumerate(steps)]):
        if (step.run, step.kind) == (run, DECIDED):
            steps[n] = replace(step, said=t"{step.said} It did not take effect: {why}.")
            return


def _decided(by: str, answer: Any, asked: Mapping[str, Any]) -> tuple[Stage | None, Template]:
    """What an approver answered to each policy that `asked`. An answer is kept as it was sent, so
    one that leaves a policy out, or says something else to it, decides nothing."""
    given = answer.get("answers") if isinstance(answer, Mapping) else None
    answers = given if isinstance(given, Mapping) else {}
    each = [answers.get(policy) for policy in asked.get("binds", {})]
    sent = [one for one in each if isinstance(one, Mapping)]
    decisions = {str(one.get("decision")) for one in sent}
    if "reject" in decisions:
        said = "rejected"
    elif decisions == {"approve"} and len(sent) == len(each):
        said = "approved"
    else:
        said = "sent an answer that did not decide"
    reasons = dict.fromkeys(str(one["reason"]) for one in sent if one.get("reason"))
    because = t": {'; '.join(reasons)}." if reasons else t"."
    asks = wanted(asked.get("detail", ()))
    if asks is None:
        return None, t"{by} {said} the request ({asked.get('request', 'not recorded')}){because}"
    return asks.stage, t"{by} {said} the {asks.what}{because}"


def _over(cents: Cents, of: str) -> Template:
    """How much of a payment or a credit was more than the invoice owed."""
    left = t"{dollars(cents)} of {of} was more than the invoice owed, and stays unapplied"
    return t"{left} on the customer's account."


def _telling(said: Template, cents: Cents, of: str) -> Template:
    """`said`, and what of the payment or the credit was left over when anything was."""
    return t"{said} {_over(cents, of)}" if cents else said


def _settled(result: Mapping[str, Any], payment: str | None) -> tuple[Stage, Template] | None:
    """How a settlement ended, where no other row says it."""
    match result:
        case {"result": "settled", "discount": int(discount)} if discount:
            given = t"The early payment discount of {dollars(discount)} was given."
            return Stage.CREDIT, _telling(given, result.get("unapplied", 0), "it")
        case {"result": "settled", "balances": {"unapplied": int(left)}} if left:
            return Stage.CLOSED, _over(left, plain(t"payment {payment}"))
        case {"result": "settled"}:
            return None
        case {"result": "exhausted" | "already-granted", "granted": int(granted)}:
            return (
                Stage.CREDIT,
                t"No further credit was due: {dollars(granted)} was already given for the period.",
            )
        case {"result": "unposted", "reason": reason}:
            return Stage.POSTING, t"The settlement ended with its credit not posted: {reason}."
        case {"result": "denied" | "stopped", "reason": reason}:
            return Stage.CREDIT, t"No credit was given: {reason}."
        case {"result": ended}:
            return Stage.CREDIT, t"The settlement ended with no credit: {spoken(ended)}."
    return None


def _revised(held: Obligation) -> tuple[Stage, Template] | None:
    """What one revision of the obligation says happened."""
    owed = dollars(held.owed)
    match held.state:
        case State.OPEN:
            return _open(held, owed)
        case State.OFFERED:
            to, by = spoken(held.offered_to), day(held.respond_by)
            return Stage.COLLECTING, t"It was overdue, and was offered to {to}, to answer by {by}."
        case State.WRITING_OFF:
            return None
        case State.DISCHARGED:
            left, payment = int(held.detail.get("unapplied", 0)), held.detail.get("payment")
            said = _telling(t"Nothing more is owed.", left, plain(t"payment {payment}"))
            return Stage.CLOSED, said
        case State.WRITTEN_OFF:
            memo = held.detail.get("memo", "none")
            return Stage.CLOSED, t"What was owed was written off, as memo {memo}."
        case State.BREACHED if _refused(held.detail):
            refused = (
                t"The write-off was refused, and the {owed} stays with {spoken(held.office)}."
            )
            return Stage.COLLECTING, refused
        case State.BREACHED:
            found = "; ".join(plain(t"{name}: {value}") for name, value in held.detail.items())
            return Stage.COLLECTING, t"The write-off was not completed. {held.note} ({found})."
        case unreachable:
            assert_never(unreachable)


def _open(held: Obligation, owed: str) -> tuple[Stage, Template] | None:
    match held:
        case Obligation(note="the cash applied", owed=0):
            return None
        case Obligation(note="the cash applied"):
            return Stage.CASH, t"That left {owed} owed, due {day(held.due)}."
        case Obligation(note="the offer lapsed", detail={"offered to": offeree}):
            return Stage.COLLECTING, t"No one in {spoken(offeree)} took it up."
        case Obligation(note="grace to collect"):
            return Stage.COLLECTING, t"It was given until {day(held.due)} to be paid."
        case Obligation(note="accepted"):
            return Stage.COLLECTING, t"It was taken on by {spoken(held.office)}."
        case Obligation(note="remittance applied", detail={"payment": payment}):
            return Stage.COLLECTING, t"Payment {payment} was applied, which left {owed} owed."
        case Obligation(note="remittance not applied", detail={"payment": payment}):
            why = held.detail.get("reason", "no reason was given")
            return Stage.COLLECTING, t"Payment {payment} was not applied: {why}."
        case _:
            return Stage.COLLECTING, t"{owed} was still owed, due {day(held.due)}."


SHOWN = frozenset({State.OPEN, State.OFFERED, State.DISCHARGED})
"""The states of an obligation in which the books show what the invoice owes and no memo of a
write-off under way."""
AFTER_CASH = frozenset({OBLIGATION, DECISION, REQUESTED, ATTEMPT_ENDED})
"""What a settlement's run records only once its payment is applied."""


@dataclass(frozen=True)
class Reading:
    """The store as one reader reads it, a page or a verb: its runs, the requests that still
    wait, and each invoice's account."""

    reads: Reads
    runs: tuple[RunStatus, ...]
    asked: tuple[ApprovalRecord, ...]
    held: Mapping[str, Account]

    @property
    def cases(self) -> dict[UUID, Case | None]:
        """Each run's case, by the run's id."""
        return {run.task_id: case_of(run) for run in self.runs}


@contextmanager
def reading(store: str, queue: str, describe: Describe | None = None) -> Iterator[Reading]:
    """The store's invoices as one reader reads them, from one snapshot of the store, so each
    request that waits is in the account of the run that waits on it; `describe` says what each
    request asks."""
    with runread.opened(store, queue=queue) as reads:
        runs = tuple(reads.runs())
        asked = tuple(operating.approvals_read(reads, runs, describe=describe))
        yield Reading(reads, runs, asked, accounts(reads, asked, runs))


def accounts(
    reads: Reads, asked: Sequence[ApprovalRecord] = (), read: Iterable[RunStatus] | None = None
) -> dict[str, Account]:
    """Each invoice's account by the invoice's id, newest first. A run whose case is not known,
    and a request that names no invoice of these, are in none. An invoice's case is that of the
    run that opened its obligation, or else the newest run's, since a case that failed before
    then may state an invoice the books do not hold. `read` holds the runs where the caller has
    read them already."""
    runs: dict[str, list[RunStatus]] = {}
    cases: dict[str, Case] = {}
    by_task: dict[str, Case] = {}
    for run in reads.runs() if read is None else read:
        if (invoice := invoice_of(run)) is not None:
            runs.setdefault(invoice, []).append(run)
            if (case := case_of(run)) is not None:
                cases.setdefault(invoice, case)
                by_task[str(run.task_id)] = case
    wrote = {str(run.task_id): invoice for invoice, held in runs.items() for run in held}
    kinds = (OPENED, OBLIGATION, DECISION, REQUESTED, DECIDED, CREDIT, POSTED)
    kinds += (ATTEMPT_ENDED, ENDED, LOGGED)
    held = [row for kind in kinds for row in reads.of_kind(kind) if not row.hypothetical]
    credits = {row.row["digest"]: row.row for row in held if row.row["kind"] == CREDIT}
    for row in held:
        if (named := _named(row.row)) is not None:
            wrote.setdefault(str(row.run_id), named)
        if row.row["kind"] == OBLIGATION and row.row["revision"] == 0 and named in cases:
            cases[named] = by_task.get(str(row.run_id), cases[named])
    rows: dict[str, list[StoredRow]] = {}
    for row in held:
        if (invoice := _about(row, credits, wrote)) is not None:
            rows.setdefault(invoice, []).append(row)
    revisions = chains(row.row for row in held)
    waiting = [(one, asks) for one in asked if (asks := wanted(one.detail)) is not None]
    billed = Counter(map(_billing, cases.values()))
    return {
        invoice: Account(
            case,
            tuple(runs[invoice]),
            tuple(sorted(rows.get(invoice, ()), key=lambda row: row.recorded_at)),
            tuple(revisions.get(invoice, ())),
            {d: row["amount"] for d, row in credits.items() if row["invoice"] == invoice},
            tuple((one, asks) for one, asks in waiting if asks.invoice == invoice),
            alike=billed[_billing(case)] > 1,
        )
        for invoice, case in cases.items()
    }


def _named(row: Mapping[str, Any]) -> str | None:
    """The invoice a row names, when it names one."""
    match row:
        case {"kind": "settlement-opened", "request": {"invoice": {"id": str(invoice)}}}:
            return invoice
        case {"kind": "settlement-attempt-ended" | "settlement-ended", "result": {**result}}:
            return (result.get("obligation") or {}).get("id")
        case {"kind": "approval_requested", "detail": [*detail]} if asks := wanted(detail):
            return asks.invoice
        case {"kind": "obligation", "id": str(invoice)}:
            return invoice
        case {"kind": "notice-logged", "obligation": str(invoice)}:
            return invoice
        case _:
            return None


def _about(
    row: StoredRow, credits: Mapping[str, Mapping[str, Any]], wrote: Mapping[str, str]
) -> str | None:
    """The invoice a row is about: the one it names, or else the one its run is about. A posting
    names its credit, which a later settlement of another invoice may be the one to post."""
    if row.row["kind"] == POSTED:
        credit = credits.get(row.row["credit"])
        return None if credit is None else credit["invoice"]
    return _named(row.row) or wrote.get(str(row.run_id))


def invoice_of(run: RunStatus) -> str | None:
    """The invoice a run is about: a settlement's case's, or the one a collector watches."""
    if (case := case_of(run)) is not None:
        return case.invoice.id
    named = (run.params or {}).get("invoice")
    return named if isinstance(named, str) else None


def case_of(run: RunStatus) -> Case | None:
    match run.params:
        case {"manifest": {"case": held}}:
            try:
                return Case.model_validate(held)
            except ValidationError:
                return None
        case _:
            return None


def dollars(cents: Cents) -> str:
    return plain(t"${amount(cents):,.2f}")


def written(on: str) -> str:
    """A recorded date as a person writes it, or as it was recorded when it is not a date."""
    try:
        return day(date.fromisoformat(on))
    except ValueError:
        return on


def day(on: date | None) -> str:
    return "no date" if on is None else plain(t"{on:%B} {on.day}, {on.year}")


def spoken(name: str | None) -> str:
    """An office's or an ending's name, without the hyphens a key needs."""
    return "no one" if name is None else name.replace("-", " ")


__all__ = [
    "Account",
    "Stage",
    "Step",
    "Wanted",
    "accounts",
    "asked_again",
    "case_of",
    "day",
    "dollars",
    "invoice_of",
    "reviewing",
    "spoken",
    "wanted",
]
