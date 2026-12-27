"""The firm's own pages, in the words of the people who collect its invoices.

| page               | shows                                                                   |
|--------------------|-------------------------------------------------------------------------|
| `/`                | what needs a decision, what failed, what is owed, and each invoice      |
| `/approvals`       | each request, why it is asked, the contract behind it, and the decision |
| `/invoices/{id}`   | one invoice's figures, what has happened to it, and how it was settled  |

Each reads the run store through `accounts`. The operating pages show the same work by its runs,
and an invoice's page links to them.
"""

from collections.abc import Mapping, Sequence
from string.templatelib import Template
from uuid import UUID

from effective.handlers.base import digest_id
from effective.markdown import plain
from effective.operating import ApprovalRecord, PhaseCounts, PhaseRecord
from effective.operating_api import NotFound, Page, Titled, Visit
from effective.page_parts import Passed, Tile, phase_map, phase_path, tiles
from effective.runs import RunState, RunStatus

from .accounts import (
    Account,
    Stage,
    Wanted,
    asked_again,
    invoice_of,
    reading,
    reviewing,
    wanted,
)
from .cases import Case, Document
from .deployment import described, production
from .sla.contract import cents_of
from .words import day, dollars, figure, spoken

APPROVALS, INVOICES = "/approvals", "/invoices"
WAITING = "waiting"
"""Where on the home page its list of requests is."""
HOME = ("invoice list", "invoice show", "approval list", "run list", "run show")
"""The verbs a person's roles must grant to read the home page: those that tell what it tells."""
ONE = HOME
"""The verbs an invoice's page needs, which tells the same of one invoice."""
DECIDES = (
    *("approval list", "approval approve", "approval reject"),
    *("invoice list", "invoice show", "invoice contract"),
)
"""The verbs the approvals page needs: it lists, its buttons decide, and each card tells what its
invoice owes, what has happened to it, and the contract it is billed under."""


# --- the home page ------------------------------------------------------------------------


def home(visit: Visit) -> Template:
    with reading(visit.store, visit.queue, described) as read:
        runs, asked, held, cases = read.runs, read.asked, read.held, read.cases
    every = list(held.values())
    failed = [run for run in runs if run.state == RunState.FAILED]
    still_open, done = [a for a in every if not a.closed], [a for a in every if a.closed]
    waiting = [
        _asked(visit, one, record, asks, cases[record.task_id])
        for one in every
        for record, asks in one.asked
    ]
    waiting += [_unplaced(visit, one) for one in unplaced(asked, every)]
    figures = [
        Tile(str(len(asked)), "waiting for approval", plain(t"#{WAITING}"), urgent=bool(asked)),
        Tile(
            str(len(failed)),
            "failed",
            visit.to("view/run/list", state=RunState.FAILED),
            urgent=bool(failed),
        ),
        Tile(figure(sum(one.owed for one in still_open)), "still owed"),
        Tile(str(len(still_open)), "open invoice" if len(still_open) == 1 else "open invoices"),
    ]
    return t"""{tiles(figures)}
    {_listed("Waiting for approval", waiting, "Nothing is waiting.", at=WAITING)}
    {_listed("Failed", [_failed(visit, run, held) for run in failed], "Nothing has failed.")}
    <section><h2>Open invoices</h2>{_table(visit, still_open, "No invoice is open.")}</section>
    <section><h2>How far each invoice has got</h2>{_progress(every)}</section>
    <section><h2>Closed invoices</h2>{_table(visit, done, "No invoice has closed.")}</section>
    <p><small>Paid and credited are whole payments and credits; an invoice's page shows any part
    of them that was more than it owed. What is still owed is what the books showed when the firm
    last read them.</small></p>
    """


def unplaced(asked: Sequence[ApprovalRecord], every: Sequence[Account]) -> list[ApprovalRecord]:
    """The requests no account holds: their terms are not the firm's own, or their invoice is not
    one of these."""
    placed = {one.event for account in every for one, _ in account.asked}
    return [one for one in asked if one.event not in placed]


def _asked(
    visit: Visit, account: Account, record: ApprovalRecord, asks: Wanted, case: Case | None
) -> Template:
    return t"""<li>{_link(visit, account)}: {asks.named}. {_why(account, asks, case)}
    {_again(record)}</li>"""


def _unplaced(visit: Visit, asked: ApprovalRecord) -> Template:
    """A request in the words the operating pages use, where a person reads all its terms."""
    return (
        t"<li><a href={visit.to('view/approval/list')}>{asked.summary or asked.request}</a></li>"
    )


def _failed(visit: Visit, run: RunStatus, held: Mapping[str, Account]) -> Template:
    account = held.get(invoice_of(run) or "")
    if account is not None:
        return t"<li>{_link(visit, account)}: {_reason(run)}</li>"
    at = visit.to_run(str(run.task_id))
    return t"<li><a href={at}>A run whose invoice is not known</a>: {_reason(run)}</li>"


def _reason(failed: RunStatus) -> str:
    return failed.failure or "it gave no reason"


def _table(visit: Visit, shown: Sequence[Account], none: str) -> Template:
    if not shown:
        return t'<p class="empty">{none}</p>'
    rows = [
        t"""<tr><td>{_link(visit, one)}</td>{[_amount(n) for n in _amounts(one)]}
        <td>{one.standing}</td></tr>"""
        for one in shown
    ]
    return t"""<div class="rows"><table><thead><tr><th>Invoice</th>
    <th class="amount">Billed</th><th class="amount">Paid</th><th class="amount">Credited</th>
    <th class="amount">Still owed</th><th>Where it stands</th></tr></thead>
    <tbody>{rows}</tbody></table></div>"""


def _amounts(one: Account) -> tuple[int, int, int, int]:
    return one.billed, one.paid, one.credited, one.owed


def _amount(held: int) -> Template:
    return t'<td class="amount">{dollars(held)}</td>'


HOME_CSS = ".amount { text-align: right; }"


def _progress(every: Sequence[Account]) -> Template:
    """How many invoices reached each stage, and how many wait or failed in it."""
    reached: dict[str, set[UUID]] = {stage: set() for stage in Stage}
    waiting: dict[str, set[UUID]] = {stage: set() for stage in Stage}
    failed: dict[str, set[UUID]] = {stage: set() for stage in Stage}
    for one in every:
        last = one.runs[-1].task_id
        for step in one.steps:
            reached[step.stage].add(last)
        for _, asks in one.asked:
            waiting[asks.stage].add(last)
        for run in one.failed:
            failed[_stopped_in(one, run)].add(last)
    phases = {
        stage.value: PhaseRecord(
            reached=tuple(reached[stage]),
            waiting=tuple(waiting[stage]),
            failed=tuple(failed[stage]),
        )
        for stage in Stage
    }
    return phase_map([stage.value for stage in Stage], PhaseCounts(phases=phases, outside={}))


def _stopped_in(account: Account, run: RunStatus) -> Stage:
    """The stage a failed run had reached: that of the last step it recorded."""
    wrote = [step.stage for step in account.steps if step.run == str(run.task_id)]
    return wrote[-1] if wrote else Stage.CASH


# --- the approvals page -------------------------------------------------------------------


def approvals(visit: Visit) -> Template:
    with reading(visit.store, visit.queue, described) as read:
        asked, every, cases = read.asked, list(read.held.values()), read.cases
        cards = [
            _card(visit, one, record, asks, cases[record.task_id])
            for one in every
            for record, asks in one.asked
        ]
    if not asked:
        return t'<p class="empty">Nothing is waiting for approval.</p>'
    rest = [_unplaced(visit, one) for one in unplaced(asked, every)]
    others = _listed("Other requests", rest, "") if rest else t""
    return t"{cards}{others}"


def _card(
    visit: Visit, account: Account, record: ApprovalRecord, asks: Wanted, case: Case | None
) -> Template:
    """One request: what it asks, why, the contract of the case that asked it, and the buttons that
    decide it."""
    credit = asks.recipient is not None
    this = digest_id(record.event)
    field, heading = plain(t"reason-{this}"), plain(t"asks-{this}")
    yes, no = plain(t"approve-{this}"), plain(t"reject-{this}")
    reject = "Reject: give no credit" if credit else "Reject: keep it owed"
    documents = (case or account.case).documents
    facts = [
        _why(account, asks, case),
        plain(t"The credit is paid to {asks.recipient}.") if credit else None,
        _proposed(asks),
        _review(asks),
        plain(t"This one decision answers: {record.request}") if len(record.binds) > 1 else None,
    ]
    return t"""<article class="card" aria-labelledby={heading}>
    <h2 id={heading}>{_link(visit, account)}: {asks.named}</h2>
    {[t"<p>{fact}</p>" for fact in facts if fact]}{_again(record)}
    {[_document(one) for one in documents if one.kind == "contract"]}
    <form method="post" hx-boost="true">
    <input type="hidden" name="record" value={record.model_dump_json()}>
    <input type="hidden" name="back" value={visit.to(APPROVALS)}>
    <label>Reason (optional) <input name="reason" id={field} hx-preserve></label>
    <button id={yes} formaction={visit.to("view/approval/approve")}
    aria-describedby={heading}>Approve {asks.named}</button>
    <button id={no} class="outline" formaction={visit.to("view/approval/reject")}
    aria-describedby={heading}>{reject}</button>
    </form></article>"""


def _why(account: Account, asks: Wanted, case: Case | None) -> str:
    """Why the firm asks: the payment a credit is claimed with, or who was offered what is owed.
    `case` is that of the run that asks, whose payment it is."""
    if asks.recipient is not None:
        paid = (case or account.case).payment
        given = cents_of(paid.id, paid.amount)
        return plain(
            t"{account.customer} was billed {dollars(account.billed)}, and claims the credit with"
            t" a payment of {dollars(given)}. {dollars(account.owed)} is still owed."
        )
    held = account.obligation
    since = "" if held is None else t", due {day(held.due)}"
    lapsed = [one.detail["offered to"] for one in account.revisions if "offered to" in one.detail]
    offices = " and ".join(spoken(one) for one in dict.fromkeys(lapsed))
    tried = t" It was offered to {offices}, and no one took it up." if offices else ""
    moved = (
        t" The request is to forgive {dollars(asks.cents)}. What is owed has changed since,"
        t" so the firm will not write off this amount as it stands."
        if asks.cents != account.owed
        else ""
    )
    return plain(t"{account.customer} owes {dollars(account.owed)}{since}.{tried}{moved}")


def _proposed(asks: Wanted) -> str | None:
    """That the contract's terms gave another credit than the models proposed."""
    if asks.proposed is None or asks.proposed == asks.cents:
        return None
    models, granted = dollars(asks.proposed), dollars(asks.cents)
    return plain(t"The models proposed {models}. The contract's terms give {granted}.")


def _review(asks: Wanted) -> str | None:
    """What the model that reviewed the credit says, and what it relied on."""
    if asks.reviewed is None:
        return None
    relied = t" It relied on {asks.cites}." if asks.cites else t""
    return plain(t"{reviewing(asks.reviewed)}{relied}")


def _again(asked: ApprovalRecord) -> Template | str:
    """Why a request someone answered still waits."""
    terms = asked_again(asked.detail)
    if terms is None:
        return ""
    limit = str(terms.get("limit", ""))
    firms = wanted([terms]) is not None and limit.isdecimal()  # its limits are in cents
    to = t" (the approver's limit is {dollars(int(limit))})" if firms else ""
    return t'<p class="note">Decided, and still waiting: {terms["because"]}{to}</p>'


def _document(one: Document) -> Template:
    return t"""<details><summary>The contract, {one.id}</summary>
    <p class="document">{one.text}</p></details>"""


CARD_CSS = """
.card { max-width: 48rem; margin-block: var(--space-4); padding: var(--space-5); }
.card h2 { margin-top: 0; }
.card .document { white-space: pre-line; }
.card summary { padding: var(--space-3) var(--space-4); }
.card form { display: flex; flex-wrap: wrap; gap: var(--space-3); }
.card form label { flex: 1 1 100%; }
.card form input { max-width: 24rem; display: block; }
"""
"""The cards' styles, over `effective.theme`'s variables."""


# --- an invoice's page --------------------------------------------------------------------


def invoice(visit: Visit) -> Titled:
    with reading(visit.store, visit.queue, described) as read:
        account = read.held.get(visit.named["invoice"])
        if account is None:
            raise NotFound("The firm holds no invoice with this number.")
    counted = [*zip(_amounts(account), ("billed", "paid", "credited", "still owed"), strict=True)]
    extra = ((account.unapplied, "unapplied"), (account.written_off, "written off"))
    counted += [one for one in extra if one[0]]
    runs = [_operated(visit, run) for run in account.runs]
    body = t"""<p>{account.invoice}: {account.standing}.</p>
    {tiles([Tile(figure(amount), counts) for amount, counts in counted])}
    <section><h2>What has happened</h2>{phase_path(_passed(account))}</section>
    {_step_by_step(visit, account)}
    <section><h2>For an operator</h2><ul>{runs}</ul></section>
    {_every(visit)}"""
    return Titled(account.name, body)


def _step_by_step(visit: Visit, account: Account) -> Template | str:
    """The story of the first run that settled the invoice, for a person who may read what came of
    it. Where several did, one for each payment, the others' stories are on their own pages."""
    settled = (run for run in reversed(account.runs) if run.task_name == "resolve")
    if (run := next(settled, None)) is None:
        return ""
    if (steps := visit.story(production, run.task_id, describe=described)) is None:
        return ""
    return t"""<section><h2>How it was settled</h2><details>
    <summary>Each step, why it was done, and what came of it</summary>
    {steps}</details></section>"""


def _every(visit: Visit) -> Template | str:
    return t"<p><a href={visit.to('/')}>Every invoice</a></p>" if visit.may(*HOME) else ""


def _passed(account: Account) -> list[Passed]:
    """The account's steps, each stretch in one stage together, and what waits or failed in the
    last stretch of its stage."""
    stretches: list[tuple[Stage, list[Template]]] = []
    shown = ""
    for step in account.steps:
        if not stretches or stretches[-1][0] is not step.stage:
            stretches.append((step.stage, []))
            shown = ""
        said = stretches[-1][1]
        at = plain(t"{step.at:%Y-%m-%d %H:%M} UTC")
        if at != shown:
            said.append(t"<time datetime={step.at.isoformat()}>{at}</time>")
            shown = at
        said.append(t"<p>{step.said}</p>")
    last = {stage: n for n, (stage, _) in enumerate(stretches)}
    states = {last[asks.stage]: "waiting" for _, asks in account.asked if asks.stage in last}
    for run in account.failed:
        if (stage := _stopped_in(account, run)) not in last:
            last[stage] = len(stretches)
            stretches.append((stage, []))
        states[last[stage]] = "failed"
        stretches[last[stage]][1].append(t'<p class="note refused">It stopped: {_reason(run)}</p>')
    return [Passed(stage, t"{said}", states.get(n)) for n, (stage, said) in enumerate(stretches)]


INVOICE_CSS = """
.path time { display: block; color: var(--muted-foreground); font-size: 0.875rem; }
.path p { margin-block: var(--space-1); }
"""


def _operated(visit: Visit, run: RunStatus) -> Template:
    """A link to the run's story, or to the first of its pages that a person may open. Each leads
    one whose roles allow it to all the run recorded."""
    what = {"resolve": "A settlement", "collect": "A collector"}.get(run.task_name, run.task_name)
    task = str(run.task_id)
    at = visit.to("view/run/story", task=task) if visit.may("run story") else visit.to_run(task)
    return t"<li><a href={at}>{what}, {run.state}</a></li>"


# --- what the pages share -----------------------------------------------------------------


def _link(visit: Visit, account: Account) -> Template | str:
    """The invoice's name, linked to its page where the reader may open it."""
    if not visit.may(*ONE):
        return account.name
    at = visit.to(plain(t"{INVOICES}/{account.invoice}"))
    return t"<a href={at}>{account.name}</a>"


def _listed(heading: str, lines: Sequence[Template], none: str, at: str | None = None) -> Template:
    body = t"<ul>{lines}</ul>" if lines else t'<p class="empty">{none}</p>'
    return t"<section id={at}><h2>{heading}</h2>{body}</section>"


PAGES = (
    Page("/", "Invoices", home, needs=HOME, style=HOME_CSS),
    Page(APPROVALS, "Approvals", approvals, needs=DECIDES, style=CARD_CSS),
    Page(plain(t"{INVOICES}/{{invoice}}"), "One invoice", invoice, needs=ONE, style=INVOICE_CSS),
)
"""The pages `firm serve` and a host serve beside the operating pages."""

__all__ = ["PAGES"]
