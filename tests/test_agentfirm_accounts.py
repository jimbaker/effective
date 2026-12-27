"""An invoice's account (`examples.agentfirm.accounts`) over rows the firm's walkthrough does not
write: a credit posted while an offer stands, a collector's payment, a posting undone or taken up
by another invoice's settlement, a write-off that failed, an answer that decides nothing, and a
fork's rows beside the run's."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from uuid import UUID

import pytest

from effective.ledgerread import StoredRow
from effective.markdown import plain
from effective.runs import RunState, RunStatus
from examples.agentfirm.accounts import Account, Stage, accounts, wanted
from examples.agentfirm.cases import SLA_CAP, Case
from examples.agentfirm.qtc.obligation import Obligation, opened
from examples.agentfirm.settle import AR
from examples.agentfirm.words import dollars

BOB = SLA_CAP.invoice.id
RUN, OTHER = UUID(int=1), UUID(int=2)
DUE = date(2026, 10, 1)
CREDIT = {"kind": "sla-credit", "digest": "d1", "amount": 1_200_000, "invoice": BOB}
OWED = opened(BOB, BOB, "owes nothing", AR, DUE, 3_000_000, {"digest": "e0"}, "the cash applied")
OFFER = OWED.offered(AR, "collections", date(2026, 10, 4), "overdue")


CREDIT_TERMS = {"invoice": BOB, "amount": "1200000", "recipient": "acct:bob", "decided": "3000000"}


def revised(held: Obligation) -> dict:
    return {"kind": "obligation", **held.model_dump(mode="json")}


def posted(ending: str, credit: str = "d1", unapplied: int = 0) -> dict:
    """A posting's row as `sla.posting` writes it: one undone names why, and no memo."""
    ended: dict = {"rejected": "apply", "reason": "closed"}
    if ending == "completed":
        ended = {"memo": "13", "unapplied": unapplied}
    return {"kind": "sla-posted", "credit": credit, "ending": ending} | ended


def submitted(payment: str, cents: int) -> dict:
    """A settlement's opening, which comes before its payment is applied."""
    paid = {"payment": payment, "amount": cents, "received": "2026-09-28", "advice": ""}
    return {
        "kind": "settlement-opened",
        "request": {"invoice": {"id": BOB}, "remittance": paid},
    }


def attempted(owed: int, held: Obligation, unapplied: int = 0, **result: object) -> dict:
    balances = {"applied": 7_000_000, "unapplied": unapplied, "open": owed}
    ended = {"balances": balances, "obligation": held.model_dump(mode="json"), **result}
    return {"kind": "settlement-attempt-ended", "result": ended}


def settled(unapplied: int = 0, **result: object) -> dict:
    """A settlement's ending, whose payment left `unapplied` of itself over."""
    ended = attempted(0, SETTLED, unapplied, result="settled", **result)
    return ended | {"kind": "settlement-ended"}


def discounted(cents: int, left: int) -> dict:
    """The ending of a settlement that gave a discount, with `left` of it over."""
    ended = settled(discount=cents)
    return ended | {"result": ended["result"] | {"unapplied": left}}


def a_run(task: UUID = RUN, state: RunState = RunState.RUNNING, case: Case = SLA_CAP) -> RunStatus:
    params = {"manifest": {"case": case.model_dump(mode="json")}}
    return RunStatus(task, "resolve", state, state, params=params)


def a_collector(task: UUID, state: RunState) -> RunStatus:
    return RunStatus(task, "collect", state, state, params={"invoice": BOB})


def account(
    *written: dict, runs: tuple[RunStatus, ...] = (a_run(),), by: UUID = RUN, forked: int = 99
) -> Account:
    """Bob's account over the rows `written` by the run `by`, oldest first; those from `forked` on
    are a fork's."""
    began = datetime(2026, 10, 1, tzinfo=UTC)
    rows = [
        StoredRow(str(by), n >= forked, row, began + timedelta(minutes=n))
        for n, row in enumerate(written)
    ]
    reads = SimpleNamespace(
        runs=lambda: runs,
        of_kind=lambda kind: tuple(one for one in rows if one.row["kind"] == kind),
    )
    return accounts(reads)[BOB]  # ty: ignore[invalid-argument-type]


def figures(held: Account) -> tuple[int, ...]:
    """Paid, credited, written off, and still owed, in dollars."""
    cents = (held.paid, held.credited, held.written_off, held.owed)
    return tuple(one // 100 for one in cents)


ACCEPTED = OFFER.accepted("collections", "accepted")
REMITTED = ACCEPTED.observed(
    "collections",
    1_300_000,
    {"digest": "e1"},
    "remittance applied",
    {"payment": "PAY-2", "amount": "500000"},
)
OPENING = submitted("PAY-1", 7_000_000)
CASHED = (OPENING, revised(OWED))
CREDITED = (*CASHED, revised(OFFER), CREDIT, posted("completed"))
WRITING = OWED.writing_off(AR, "write-off approved", {"approved": "0"})
FORGIVEN = WRITING.written_off(AR, 0, {"digest": "e2"}, "written off", {"memo": "21"})
STRANDED = WRITING.breached(
    AR, "write-off memo not taken back", {"memo": "21", "step": "reverse-write-off"}
)
REFUSED = OWED.breached(AR, "write-off refused", {"approver": "controller", "reason": "no"})
SETTLED = OWED.discharged(AR, 0, {"digest": "e3"}, "settled", {})


@pytest.mark.parametrize(
    ("written", "shows"),
    [
        ((), (0, 0, 0, 100_000)),
        ((OPENING,), (0, 0, 0, 100_000)),
        (CASHED, (70_000, 0, 0, 30_000)),
        ((*CASHED, CREDIT), (70_000, 0, 0, 30_000)),
        ((*CREDITED, attempted(1_800_000, OFFER)), (70_000, 12_000, 0, 18_000)),
        (
            (*CREDITED, attempted(1_800_000, OFFER), revised(ACCEPTED)),
            (70_000, 12_000, 0, 18_000),
        ),
        (
            (*CREDITED, attempted(1_800_000, OFFER), revised(ACCEPTED), revised(REMITTED)),
            (75_000, 12_000, 0, 13_000),
        ),
        (
            (*CASHED, CREDIT, posted("compensated"), attempted(3_000_000, OWED)),
            (70_000, 0, 0, 30_000),
        ),
        ((*CASHED, revised(WRITING), attempted(0, WRITING)), (70_000, 0, 0, 30_000)),
        ((*CASHED, revised(WRITING), revised(FORGIVEN)), (70_000, 0, 30_000, 0)),
        (
            (*CASHED, revised(WRITING), revised(STRANDED), attempted(0, STRANDED)),
            (70_000, 0, 0, 30_000),
        ),
        ((*CASHED, revised(REFUSED), attempted(0, REFUSED)), (70_000, 0, 0, 0)),
        ((*CASHED, revised(SETTLED), attempted(3_000_000, OWED)), (70_000, 0, 0, 0)),
        (
            (submitted("PAY-1", 11_000_000), revised(OWED.model_copy(update={"owed": 0}))),
            (110_000, 0, 0, 0),
        ),
    ],
    ids=[
        "nothing recorded",
        "a payment submitted",
        "the cash applied",
        "a credit admitted",
        "a credit posted under an offer",
        "that offer accepted, on the older reading",
        "a collector's payment after that",
        "a posting undone",
        "the books read while a write-off is under way",
        "written off",
        "the books read with a write-off's memo left standing",
        "the books read after a write-off is refused",
        "an ending recorded late, on an older revision",
        "a payment larger than the invoice",
    ],
)
def test_each_figure_is_what_was_recorded(written, shows):
    assert figures(account(*written)) == shows


OVERPAID = ACCEPTED.discharged(
    "collections",
    0,
    {"digest": "e1"},
    "remittance applied",
    {"payment": "PAY-2", "amount": "2000000", "unapplied": "200000"},
)


@pytest.mark.parametrize(
    ("written", "unapplied", "said"),
    [
        (CREDITED, 0, "The credit of $12,000.00 was posted as memo 13."),
        (
            (*CASHED, CREDIT, posted("completed", unapplied=700_000)),
            700_000,
            "The credit of $12,000.00 was posted as memo 13. $7,000.00 of it was more than the "
            "invoice owed, and stays unapplied on the customer's account.",
        ),
        (
            (*CASHED, revised(OFFER), revised(ACCEPTED), revised(OVERPAID)),
            200_000,
            "Nothing more is owed. $2,000.00 of payment PAY-2 was more than the invoice owed, and "
            "stays unapplied on the customer's account.",
        ),
        (
            (*CASHED, settled(500_000)),
            500_000,
            "$5,000.00 of payment PAY-1 was more than the invoice owed, and stays unapplied on "
            "the customer's account.",
        ),
        (
            (*CASHED, discounted(40_000, left=20_000)),
            20_000,
            "The early payment discount of $400.00 was given. $200.00 of it was more than the "
            "invoice owed, and stays unapplied on the customer's account.",
        ),
    ],
    ids=["none", "a credit", "a collector's payment", "a settlement's payment", "a discount"],
)
def test_what_an_invoice_had_no_room_for_is_shown(written, unapplied, said):
    """A payment or a credit can be larger than what was left to pay, and the rest is still the
    customer's."""
    held = account(*written)
    assert said in [plain(step.said) for step in held.steps]
    assert held.unapplied == unapplied


def test_a_payment_a_collector_and_a_settlement_both_read_is_left_over_once():
    """The ERP applies a payment once, and answers each who asks with the same rest of it."""
    twice = ACCEPTED.discharged(
        "collections",
        0,
        {"digest": "e1"},
        "remittance applied",
        {"payment": "PAY-1", "amount": "7000000", "unapplied": "500000"},
    )
    held = account(*CASHED, revised(OFFER), revised(ACCEPTED), revised(twice), settled(500_000))
    assert (held.paid, held.unapplied) == (7_000_000, 500_000)


def test_a_fork_s_rows_are_not_the_invoice_s():
    assert figures(account(*CASHED, revised(SETTLED), forked=2)) == (70_000, 0, 0, 30_000)


def test_the_invoice_is_the_one_in_the_case_that_opened_its_obligation():
    """A case that failed first may state another amount."""
    wrong = SLA_CAP.invoice.model_copy(update={"amount": Decimal(200_000)})
    failed = a_run(OTHER, RunState.FAILED, SLA_CAP.model_copy(update={"invoice": wrong}))
    assert account(*CASHED, runs=(failed, a_run())).billed == 10_000_000
    assert account(*CASHED, runs=(a_run(), failed)).billed == 10_000_000


def test_a_credit_another_invoice_s_settlement_posts_counts_for_its_own_invoice():
    """A settlement first posts the credits its customer's earlier ones left unposted."""
    october = SLA_CAP.model_copy(
        update={"invoice": SLA_CAP.invoice.model_copy(update={"id": "INV-BOB-2026-10"})}
    )
    runs = (a_run(OTHER, case=october), a_run())
    held = account(revised(OWED), CREDIT, posted("completed"), runs=runs, by=OTHER)
    assert held.credited == 1_200_000
    assert any(step.stage is Stage.POSTING for step in held.steps)


def asking(*detail: dict, **binds: str) -> dict:
    return {"kind": "approval_requested", "request": "agree?", "detail": [*detail], "binds": binds}


def answered(**answers: object) -> dict:
    return {
        "kind": "approval_decided", "approver": "controller", "answer": {"answers": answers},
    }  # fmt: skip


@pytest.mark.parametrize(
    ("answers", "said"),
    [
        ({"firm": {"decision": "approve"}, "other": "ok"}, "controller approved the credit."),
        ({"firm": {"decision": "reject"}}, "controller rejected the credit."),
        ({}, "controller sent an answer that did not decide the credit."),
        (
            {"firm": {"decision": ["approve"]}},
            "controller sent an answer that did not decide the credit.",
        ),
        ({"firm": "ok"}, "controller sent an answer that did not decide the credit."),
    ],
)
def test_a_decision_is_told_by_what_was_answered_to_the_policies_that_asked(answers, said):
    held = account(*CASHED, asking(CREDIT_TERMS, firm="effect"), answered(**answers))
    assert plain(held.steps[-1].said) == said


def test_an_approval_that_leaves_out_a_policy_decides_nothing():
    both = asking(CREDIT_TERMS, firm="effect", store="effect")
    held = account(*CASHED, both, answered(firm={"decision": "approve"}))
    assert (
        plain(held.steps[-1].said) == "controller sent an answer that did not decide the credit."
    )


def test_grace_to_collect_says_only_the_new_date():
    """The office that took it on has more time; the revision carries the older balance."""
    given = ACCEPTED.extended("collections", date(2026, 10, 15), "grace to collect")
    held = account(*CASHED, revised(OFFER), revised(ACCEPTED), revised(given))
    assert plain(held.steps[-1].said) == "It was given until October 15, 2026 to be paid."


def test_a_question_the_firm_does_not_know_is_told_in_its_own_words():
    approved = answered(store={"decision": "approve"})
    held = account(*CASHED, asking({"subject": BOB}, store="effect"), approved)
    assert plain(held.steps[-1].said) == "controller approved the request (agree?)."
    assert held.steps[-1].stage is Stage.CASH


@pytest.mark.parametrize(
    ("written", "runs", "said"),
    [
        (OWED, (a_run(state=RunState.FAILED),), "stopped, and needs an operator"),
        (
            OWED,
            (a_run(OTHER, RunState.COMPLETED), a_run(state=RunState.FAILED)),
            "stopped, and needs an operator",
        ),
        (OWED, (a_run(state=RunState.COMPLETED),), "still open, and no one is collecting it"),
        (
            OWED,
            (a_collector(OTHER, RunState.PARKED), a_collector(RUN, RunState.FAILED), a_run()),
            "accounts receivable is collecting it",
        ),
        (
            REFUSED,
            (a_run(),),
            "write-off refused, and accounts receivable still answers for it",
        ),
        (
            STRANDED,
            (a_run(),),
            "write-off approved and not completed, and accounts receivable must correct it",
        ),
    ],
    ids=[
        "a failed run",
        "a retry that did nothing",
        "no collector",
        "a failed collector replaced",
        "refused",
        "a memo left standing",
    ],
)
def test_an_account_says_where_it_stands(written, runs, said):
    chain = {0: (OWED,), 1: (OWED, written), 2: (OWED, WRITING, written)}[written.revision]
    assert account(*(revised(one) for one in chain), runs=runs).standing == said


def test_a_period_that_is_not_a_month_is_shown_as_it_was_recorded():
    quarter = SLA_CAP.invoice.model_copy(update={"period": "2026-Q3", "issued": "in July"})
    held = account(
        revised(OWED), runs=(a_run(case=SLA_CAP.model_copy(update={"invoice": quarter})),)
    )
    assert held.name == "Bob, 2026-Q3"
    assert "in July" in held.steps[0].said.interpolations[-1].value


@pytest.mark.parametrize(
    ("detail", "named"),
    [
        ([CREDIT_TERMS], "a credit of $12,000.00"),
        ([{"invoice": BOB}, CREDIT_TERMS], "a credit of $12,000.00"),
        ([{"invoice": BOB, "amount": "5", "obligation": BOB}], "a write-off of $0.05"),
        ([{"invoice": BOB, "amount": "1200000"}], None),
        ([{"invoice": BOB}], None),
    ],
    ids=["credit", "credit, beside a store's policy", "write-off", "no recipient", "no amount"],
)
def test_a_request_is_named_only_by_terms_that_say_what_it_is(detail, named):
    asks = wanted(detail)
    assert (asks and asks.named) == named


def test_a_request_keeps_what_the_models_proposed_whichever_policy_states_it():
    store = {key: CREDIT_TERMS[key] for key in ("invoice", "amount", "recipient")}
    asks = wanted([store, CREDIT_TERMS])
    assert asks is not None
    assert asks.proposed == 3_000_000


def test_an_amount_keeps_its_cents():
    assert dollars(9_007_199_254_740_993) == "$90,071,992,547,409.93"
    assert Decimal(dollars(1_200_000).replace(",", "")[1:]) == 12_000


def test_rows_from_before_the_residual_was_kept_read_as_leaving_nothing_over():
    """A credit posted, a discount given, and a payment collected, each recorded without one."""
    credit, ending = posted("completed"), settled(discount=40_000)
    del credit["unapplied"]
    assert "unapplied" not in ending["result"]
    held = account(OPENING, CREDIT, credit, ending, revised(REMITTED))
    assert (held.unapplied, held.credited) == (0, 1_200_000)
    told = [plain(step.said) for step in account(OPENING, CREDIT, credit, ending).steps]
    assert told[-2:] == [
        "The credit of $12,000.00 was posted as memo 13.",
        "The early payment discount of $400.00 was given.",
    ]


def test_an_invoice_falls_due_on_the_day_its_obligation_was_last_given():
    """Before its obligation opens, an invoice falls due when its case's terms say; once the office
    that collects it gives it more time, on the day it was given."""
    given = ACCEPTED.extended("collections", date(2026, 10, 15), "grace to collect")
    assert account(OPENING).due == DUE
    assert account(*CASHED, revised(OFFER), revised(ACCEPTED), revised(given)).due == date(
        2026, 10, 15
    )


@pytest.mark.parametrize(
    ("today", "past"),
    [(DUE - timedelta(days=1), -1), (DUE, 0), (DUE + timedelta(days=1), 1)],
    ids=["the day before", "the due day", "the day after"],
)
def test_an_invoice_that_owes_is_counted_in_days_past_its_due_day(today, past):
    assert account(*CASHED).days_past_due(today) == past


def test_an_invoice_that_owes_nothing_is_past_due_by_no_days():
    assert account(*CASHED, revised(SETTLED), settled()).days_past_due(DUE) is None


def test_an_open_invoice_that_owes_nothing_is_past_due_by_no_days():
    """A settlement records a payment in full as an open obligation owing nothing before it
    discharges it; a reader between the two revisions sees nothing overdue."""
    paid = opened(BOB, BOB, "owes nothing", AR, DUE, 0, {"digest": "e0"}, "the cash applied")
    assert account(OPENING, revised(paid)).days_past_due(DUE + timedelta(days=30)) is None
