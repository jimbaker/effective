"""The ERP port's contract on the scripted Odoo and a live one, with a fault at every call an op
makes, before the call or after the server committed it.

| pin                     | what holds                                                           |
|-------------------------|----------------------------------------------------------------------|
| once per key            | after a faulted op and its replay: one key, one match, to the cent   |
| a fault is unknown      | a faulted op answers only what landed                                |
| a replay finds it       | the replay of an op that landed answers `EXISTING`                   |
| a refusal is data       | a refused row, or an entry nobody holds, is `Refused`, unwritten     |
| a key names one move    | an op whose key names a different move is `Refused`                  |
| an apply reads its line | the second of two equal memos applies `CREATED`, on its own line     |
| an apply's claim        | an apply lands once per key, and nothing after the undo naming it    |
| an undo's claim         | an undo lands once per apply it names                                |
| the fence's code        | an action under the fence's name holding other code is never run     |
| matches move            | the fence reads the matches as it acts, not as the adapter read them |
| a shared match          | an undo removes a match at the last release only, and says which     |
| installments            | a payment applies across an invoice's installments, and unapplies    |
| an issued invoice       | is a document the port reads, applies to and refuses to issue twice  |
| a retired key           | names the entry its post landed, or lands nothing after it           |
"""

import re
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from functools import partial
from threading import Barrier
from typing import Any
from uuid import uuid4

import pytest
from _odoo import ERPS, another_customer, another_invoice, connected, faulted, opened, unseeded
from _turns import Turns, schedules
from _witness import WatchedLock

from examples.agentfirm.cases import CLEAN, SLA_CAP, Untermed
from examples.agentfirm.erp.odoo import (
    DOCUMENTS,
    FENCE,
    FENCE_NAME,
    FIELDS,
    CaseRefused,
    Claim,
    CustomerUnread,
    OdooErp,
    Row,
    Transport,
    document_name,
    name_of,
)
from examples.agentfirm.erp.port import (
    Applied,
    Apply,
    Entry,
    ErpOp,
    ErpResult,
    Found,
    Issue,
    Kind,
    Posted,
    PostMemo,
    Read,
    Receive,
    Refused,
    Retire,
    Retired,
    Reverse,
    Statement,
    Unapplied,
    Unapply,
    Unknown,
)
from examples.agentfirm.erp.scripted import Partner, ScriptedOdoo

INVOICE, PAYMENT = SLA_CAP.invoice.id, SLA_CAP.payment.id
BILLED, PAID, GAP = SLA_CAP.invoice.amount, SLA_CAP.payment.amount, SLA_CAP.gap
"""The case's invoice, the payment against it, and what the payment leaves open."""
CLEAN_INVOICE = CLEAN.invoice.id
TIMEOUT = 10.0
"""How long a thread of a test waits on another before the test fails."""
MEMO = PostMemo(invoice=INVOICE, amount=Decimal(1000), date="2026-09-28", reason="5.1 and 5.2")
ISSUE = Issue(
    document="INV-2001",
    customer=SLA_CAP.invoice.customer,
    amount=Decimal(100000),
    date="2026-10-01",
    due="2026-10-31",
    reason="October service",
)
RECEIVE = Receive(
    document="PAY-2001",
    customer=SLA_CAP.invoice.customer,
    amount=Decimal(18000),
    date="2026-10-15",
)


def fresh(label: str) -> str:
    """A key no earlier run minted: a live Odoo keeps every key it was given."""
    return f"{label} {uuid4().hex}"


class Position(StrEnum):
    BEFORE_CALL = "before-call"
    AFTER_COMMIT = "after-commit"


@dataclass
class Faulting:
    """A transport that raises `Unknown` at its `at`th call, before it or after it committed, and
    the methods it was called with."""

    inner: Transport
    at: int | None
    position: Position
    calls: int = 0
    methods: list[str] = field(default_factory=list)

    def call(self, model: str, method: str, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        self.methods.append(method)
        if self.calls == self.at and self.position is Position.BEFORE_CALL:
            raise Unknown(f"before {model}.{method}")
        answer = self.inner.call(model, method, *args, **kwargs)
        if self.calls == self.at and self.position is Position.AFTER_COMMIT:
            raise Unknown(f"after {model}.{method}")
        return answer


@dataclass(frozen=True)
class Scenario:
    """An op on fresh books, after `setup`, and what holds once it landed."""

    setup: Callable[[OdooErp], ErpOp]
    landed: Callable[[OdooErp, ErpOp], None]


def _memos(erp: OdooErp) -> list[Decimal]:
    return [e.amount for e in erp.entries(INVOICE) if e.kind is Kind.CREDIT_MEMO]


def _posted(erp: OdooErp, op: ErpOp) -> None:
    assert (_memos(erp), erp.keyed(INVOICE)) == ([Decimal(1000)], 1)


def _reversal(erp: OdooErp) -> ErpOp:
    match erp.perform(MEMO, fresh("the memo")):
        case Posted(entry=entry):
            return Reverse(entry=entry, reason="reversal")
        case unexpected:
            raise AssertionError(unexpected)


def _reversed(erp: OdooErp, op: ErpOp) -> None:
    *_, memo, reversal = erp.entries(INVOICE)
    assert (memo.kind, reversal.kind, reversal.reverses) == (
        Kind.CREDIT_MEMO,
        Kind.REVERSAL,
        memo.id,
    )
    assert (erp.keyed(INVOICE), erp.residual(memo.id), erp.residual(reversal.id)) == (2, 0, 0)


def _issued(erp: OdooErp, op: ErpOp) -> None:
    invoices = [e.amount for e in erp.entries(INVOICE) if e.kind is Kind.INVOICE]
    assert (invoices, erp.residual(ISSUE.document), erp.keyed(INVOICE)) == (
        [Decimal(100000), Decimal(100000)],
        Decimal(100000),
        1,
    )


def _received(erp: OdooErp, op: ErpOp) -> None:
    payments = [e.amount for e in erp.entries(INVOICE) if e.kind is Kind.PAYMENT]
    assert (payments, erp.residual(RECEIVE.document)) == (
        [PAID, Decimal(18000)],
        Decimal(18000),
    )


def _applied(erp: OdooErp, op: ErpOp) -> None:
    assert (erp.residual(PAYMENT), erp.residual(INVOICE)) == (0, GAP)


def _unapplying(erp: OdooErp) -> ErpOp:
    return _applied_under(erp, fresh("the apply"))


def _unapplied(erp: OdooErp, op: ErpOp) -> None:
    assert (erp.residual(PAYMENT), erp.residual(INVOICE)) == (PAID, BILLED)


def _retired(erp: OdooErp, op: ErpOp) -> None:
    assert isinstance(op, Retire)
    assert isinstance(erp.perform(MEMO, op.retires), Refused)
    assert (_memos(erp), erp.keyed(INVOICE)) == ([], 0)


OPS = {
    "post": Scenario(lambda erp: MEMO, _posted),
    "retire": Scenario(lambda erp: Retire(retires=fresh("the memo")), _retired),
    "issue": Scenario(lambda erp: ISSUE, _issued),
    "receive": Scenario(lambda erp: RECEIVE, _received),
    "reverse": Scenario(_reversal, _reversed),
    "apply": Scenario(lambda erp: Apply(entry=PAYMENT, invoice=INVOICE), _applied),
    "unapply": Scenario(_unapplying, _unapplied),
}


def _found(answer: ErpResult) -> Found | None:
    """How an op that landed found its write, or nothing for a refusal."""
    match answer:
        case (
            Posted(found=found)
            | Applied(found=found)
            | Unapplied(found=found)
            | Retired(found=found)
        ):
            return found
        case Refused():
            return None


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
@pytest.mark.parametrize("op", OPS)
def test_an_op_lands_once_whatever_a_fault_interrupts(arm, op):
    open_, case = opened(arm, [SLA_CAP]), OPS[op]

    def run(at: int | None, position: Position) -> list[str]:
        transport, documents, books = open_()
        erp = OdooErp(transport, documents, books)
        asked = case.setup(erp)
        faulting, key = Faulting(transport, at, position), fresh("the op")
        try:
            answer = OdooErp(faulting, documents, books).perform(asked, key)
        except Unknown:
            answer = None
        if answer is not None:
            assert _found(answer), (at, position, answer)
            case.landed(erp, asked)
        replayed = _found(erp.perform(asked, key))
        assert replayed, (at, position)
        if answer is not None:
            assert replayed is Found.EXISTING, (at, position)
        case.landed(erp, asked)
        return faulting.methods

    methods = run(None, Position.BEFORE_CALL)
    for position in Position:
        for at in faulted(arm, methods):
            run(at, position)


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
def test_a_case_is_opened_once_whatever_a_fault_interrupts(arm):
    """Books holding nothing open a case: its customer, its invoice, and its payment, each held
    once when the opening fails at any call and runs again."""

    def run(at: int | None, position: Position) -> list[str]:
        transport = unseeded(arm)
        books = f"b-{uuid4().hex[:8]}"
        faulting, erp = Faulting(transport, at, position), OdooErp(transport, {}, books)
        with suppress(Unknown):
            OdooErp(faulting, {}, books).open(SLA_CAP)
        erp.open(SLA_CAP)
        held = [(entry.kind, entry.amount) for entry in erp.entries(INVOICE)]
        assert held == [(Kind.INVOICE, BILLED), (Kind.PAYMENT, PAID)], (at, position)
        erp.perform(Apply(entry=PAYMENT, invoice=INVOICE), fresh("the apply"))
        assert (erp.residual(PAYMENT), erp.residual(INVOICE)) == (0, GAP), (at, position)
        return faulting.methods

    methods = run(None, Position.BEFORE_CALL)
    for position in Position:
        for at in faulted(arm, methods):
            run(at, position)


@pytest.mark.conformance
@pytest.mark.parametrize("arm", ERPS)
def test_books_named_apart_in_one_database_each_hold_their_own_case(arm):
    transport = unseeded(arm)
    first, second = (OdooErp(transport, {}, f"b-{uuid4().hex[:8]}") for _ in range(2))
    first.open(SLA_CAP)
    assert second.perform(Read(invoice=INVOICE), fresh("the read")) == Refused(
        reason="no document the books hold", about={"invoice": INVOICE}
    )
    second.open(SLA_CAP)
    first.perform(Apply(entry=PAYMENT, invoice=INVOICE), fresh("the apply"))
    assert (first.residual(INVOICE), second.residual(INVOICE)) == (GAP, BILLED)


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
def test_a_key_names_an_entry_of_its_own_books(arm):
    """The firm's keys name a customer, a service, and a month, which two sets of books share: an
    op under one key lands in each, is found again in each, and is undone in one alone."""
    transport = unseeded(arm)
    books = [OdooErp(transport, {}, f"b-{uuid4().hex[:8]}") for _ in range(2)]
    memo, apply, undo = fresh("the memo"), fresh("the apply"), fresh("the undo")
    for erp in books:
        erp.open(SLA_CAP)
        for found in (Found.CREATED, Found.EXISTING):
            assert _found(erp.perform(MEMO, memo)) is found
            assert _found(erp.perform(Apply(entry=PAYMENT, invoice=INVOICE), apply)) is found
    first, second = books
    applied = Unapply(entry=PAYMENT, invoice=INVOICE, undoes=apply)
    assert _found(first.perform(applied, undo)) is Found.CREATED
    assert (first.residual(INVOICE), second.residual(INVOICE)) == (BILLED, GAP)
    assert (_memos(first), _memos(second)) == ([Decimal(1000)], [Decimal(1000)])


def test_a_case_with_no_terms_is_not_opened():
    with pytest.raises(Untermed, match="sla-cap"):
        OdooErp(ScriptedOdoo(), {}, "main").open(SLA_CAP.model_copy(update={"terms": None}))


@pytest.mark.adversarial
def test_a_case_whose_customer_shares_a_name_in_the_books_is_refused_by_name():
    odoo = ScriptedOdoo()
    erp = OdooErp(odoo, {}, "main")
    for _ in range(2):
        odoo.partners[next(odoo.ids)] = Partner(SLA_CAP.invoice.customer, "main")
    with pytest.raises(CaseRefused, match="two customers the books hold share the name"):
        erp.open(SLA_CAP)


REFUSED = {
    "a row Odoo refuses": MEMO.model_copy(update={"date": "not-a-date"}),
    "an invoice nobody holds": MEMO.model_copy(update={"invoice": "INV-9999"}),
    "a negative memo": MEMO.model_copy(update={"amount": Decimal(-250)}),
    "a zero memo": MEMO.model_copy(update={"amount": Decimal(0)}),
    "a memo of a part of a cent": MEMO.model_copy(update={"amount": Decimal("0.004")}),
    "a reversal of nothing": Reverse(entry="PAY-9999", reason="reversal"),
    "a reversal of a payment": Reverse(entry=PAYMENT, reason="reversal"),
    "an apply of nothing": Apply(entry="PAY-9999", invoice=INVOICE),
    "an invoice applied to itself": Apply(entry=INVOICE, invoice=INVOICE),
    "a payment applied to another customer's invoice": Apply(
        entry=CLEAN.payment.id, invoice=INVOICE
    ),
    "an unapply of nothing": Unapply(entry=PAYMENT, invoice="INV-9999", undoes="an apply"),
    "a payment unapplied from itself": Unapply(entry=PAYMENT, invoice=PAYMENT, undoes="an apply"),
    "a read of an invoice nobody holds": Read(invoice="INV-9999"),
    "an invoice to a customer the books do not hold": ISSUE.model_copy(
        update={"customer": "Nobody Ltd"}
    ),
    "an invoice the books already hold": ISSUE.model_copy(update={"document": INVOICE}),
    "a zero invoice": ISSUE.model_copy(update={"amount": Decimal(0)}),
    "an invoice of a part of a cent": ISSUE.model_copy(update={"amount": Decimal("0.004")}),
    "a payment from a customer the books do not hold": RECEIVE.model_copy(
        update={"customer": "Nobody Ltd"}
    ),
    "a payment the books already hold": RECEIVE.model_copy(update={"document": PAYMENT}),
    "a zero payment": RECEIVE.model_copy(update={"amount": Decimal(0)}),
    "a payment of a part of a cent": RECEIVE.model_copy(update={"amount": Decimal("0.004")}),
    "a payment on a day that is no date": RECEIVE.model_copy(update={"date": "not-a-date"}),
}


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
@pytest.mark.parametrize("op", REFUSED)
def test_a_refusal_is_an_answer_and_writes_nothing(arm, op):
    erp = OdooErp(*opened(arm, [SLA_CAP, CLEAN])())
    erp.perform(Apply(entry=PAYMENT, invoice=INVOICE), fresh("the apply"))
    match erp.perform(REFUSED[op], fresh("the op")):
        case Refused():
            pass
        case unexpected:
            raise AssertionError(unexpected)
    assert (_memos(erp), erp.keyed(INVOICE)) == ([], 0)
    assert (erp.residual(PAYMENT), erp.residual(INVOICE)) == (0, GAP)
    assert (erp.residual(CLEAN_INVOICE), erp.residual(CLEAN.payment.id)) == (50000, 50000)


@pytest.mark.conformance
@pytest.mark.parametrize("arm", ERPS)
def test_an_issued_invoice_is_a_document_the_port_settles(arm):
    """An invoice the port issued is read, credited and paid by its own id, as a seeded one is."""
    erp = OdooErp(*opened(arm, [SLA_CAP])())
    assert _found(erp.perform(ISSUE, fresh("the issue"))) is Found.CREATED
    memo = ISSUE.model_copy(update={"amount": Decimal(12000)})
    match erp.perform(
        PostMemo(invoice=ISSUE.document, **memo.model_dump(include={"amount", "date", "reason"})),
        fresh("the memo"),
    ):
        case Posted(entry=credit):
            pass
        case unexpected:
            raise AssertionError(unexpected)
    erp.perform(Apply(entry=credit, invoice=ISSUE.document), fresh("the credit's apply"))
    match erp.perform(Read(invoice=ISSUE.document), fresh("the read")):
        case Statement(owed=owed):
            assert owed == Decimal(88000)
        case unexpected:
            raise AssertionError(unexpected)
    assert erp.residual(INVOICE) == Decimal(100000)


DOCUMENT_OPS = {
    "issue": (ISSUE, "INV-2002", Kind.INVOICE),
    "receive": (RECEIVE, "PAY-2002", Kind.PAYMENT),
}
"""Each op that lands a document the books then hold: the op, another document's id, and the
kind of entry it posts."""
ANOTHER = {"issue": "the key names another move", "receive": "the key names another payment"}
"""What each op answers when its key names a record it does not describe."""


def _writes_a_draft(model: str, method: str) -> bool:
    """Whether a call writes an op's draft: an invoice's load, or a payment's create."""
    return method == "load" or (model, method) == ("account.payment", "create")


@dataclass
class Interleaved:
    """A transport that runs `meanwhile` once, just before its first draft goes out, so another
    attempt lands between this attempt's checks and its write."""

    inner: Transport
    meanwhile: Callable[[], object]
    ran: bool = False

    def call(self, model: str, method: str, *args: Any, **kwargs: Any) -> Any:
        if _writes_a_draft(model, method) and not self.ran:
            self.ran = True
            self.meanwhile()
        return self.inner.call(model, method, *args, **kwargs)


def _held_as(erp: OdooErp, kind: Kind, amount: Decimal) -> int:
    return sum(1 for e in erp.entries(INVOICE) if (e.kind, e.amount) == (kind, amount))


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
@pytest.mark.parametrize("op", DOCUMENT_OPS)
def test_of_two_keys_landing_one_document_one_lands(arm, op):
    """The second key lands the document after the first checked it was free and before the
    first wrote it: the document's claim, not the check, decides."""
    asked, _, kind = DOCUMENT_OPS[op]
    transport, documents, books = opened(arm, [SLA_CAP])()
    erp = OdooErp(transport, documents, books)
    before = _held_as(erp, kind, asked.amount)
    first = OdooErp(
        Interleaved(transport, lambda: erp.perform(asked, fresh("the second"))), documents, books
    )
    match first.perform(asked, fresh("the first")):
        case Refused(reason=reason):
            assert reason == "the books already hold the document"
        case unexpected:
            raise AssertionError(unexpected)
    assert (_held_as(erp, kind, asked.amount) - before, erp.residual(asked.document)) == (
        1,
        asked.amount,
    )


@dataclass
class DiesAtClaim:
    """A transport that raises `Unknown` before its `at`th `ir.model.data` create: the attempt
    dies after writing its draft, or after claiming the document and before claiming its key."""

    inner: Transport
    at: int
    claims: int = 0

    def call(self, model: str, method: str, *args: Any, **kwargs: Any) -> Any:
        if (model, method) == ("ir.model.data", "create"):
            self.claims += 1
            if self.claims == self.at:
                raise Unknown("the attempt died")
        return self.inner.call(model, method, *args, **kwargs)


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
@pytest.mark.parametrize("op", DOCUMENT_OPS)
@pytest.mark.parametrize("dies", [1, 2], ids=["before the document's claim", "before the key's"])
def test_a_key_reused_after_a_crash_names_no_other_document(arm, op, dies):
    """A request for another document under a key whose first attempt died adopts nothing and
    claims nothing, so the second document never reads as the first."""
    asked, other_id, _ = DOCUMENT_OPS[op]
    transport, documents, books = opened(arm, [SLA_CAP])()
    erp, key = OdooErp(transport, documents, books), fresh("the op")
    with pytest.raises(Unknown):
        OdooErp(DiesAtClaim(transport, dies), documents, books).perform(asked, key)
    other = asked.model_copy(update={"document": other_id})
    match erp.perform(other, key):
        case Refused(reason=reason):
            assert reason == ANOTHER[op]
        case unexpected:
            raise AssertionError(unexpected)
    assert _found(erp.perform(asked, key)) is Found.EXISTING
    assert erp.perform(Read(invoice=other_id), fresh("the read")) == Refused(
        reason="no document the books hold", about={"invoice": other_id}
    )
    assert _found(erp.perform(other, fresh("the other's own key"))) is Found.CREATED


@dataclass
class LosesItsDraft:
    """A transport whose first draft waits for `meanwhile`, then commits and loses its answer."""

    inner: Transport
    meanwhile: Callable[[], object]
    ran: bool = False

    def call(self, model: str, method: str, *args: Any, **kwargs: Any) -> Any:
        if not _writes_a_draft(model, method) or self.ran:
            return self.inner.call(model, method, *args, **kwargs)
        self.ran = True
        self.meanwhile()
        self.inner.call(model, method, *args, **kwargs)
        raise Unknown("the draft's answer was lost")


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
@pytest.mark.parametrize("op", DOCUMENT_OPS)
def test_a_draft_recovered_after_a_lost_answer_is_checked_before_its_claims(arm, op):
    """While the second document's draft is under way, the first's attempt under the same key
    writes its draft and dies; the second recovers a draft after losing its answer, finds the
    first's, and claims nothing on it. The first then lands under its key, once."""
    asked, other_id, _ = DOCUMENT_OPS[op]
    transport, documents, books = opened(arm, [SLA_CAP])()
    erp, key = OdooErp(transport, documents, books), fresh("the op")
    other = asked.model_copy(update={"document": other_id})

    def first_dies() -> None:
        with suppress(Unknown):
            OdooErp(DiesAtClaim(transport, 1), documents, books).perform(asked, key)

    match OdooErp(LosesItsDraft(transport, first_dies), documents, books).perform(other, key):
        case Refused(reason=reason):
            assert reason == ANOTHER[op]
        case unexpected:
            raise AssertionError(unexpected)
    assert _found(erp.perform(asked, key))
    assert erp.residual(asked.document) == asked.amount
    assert erp.perform(asked, fresh("a second")) == Refused(
        reason="the books already hold the document", about={"document": asked.document}
    )
    assert _found(erp.perform(other, fresh("the other's own key"))) is Found.CREATED


@dataclass
class WaitsBeforeItsDraft:
    """A transport whose first draft waits for `meanwhile`, then commits as asked."""

    inner: Transport
    meanwhile: Callable[[], object]
    ran: bool = False

    def call(self, model: str, method: str, *args: Any, **kwargs: Any) -> Any:
        if _writes_a_draft(model, method) and not self.ran:
            self.ran = True
            self.meanwhile()
        return self.inner.call(model, method, *args, **kwargs)


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
def test_an_issue_refused_for_another_amount_under_its_key_claims_nothing(arm):
    """While the first issue's draft is under way, an issue of the same document for another
    amount under the same key claims the document and dies before claiming the key. The first
    finds the document held by a draft its key names that describes another invoice: it is
    refused, and claims the key for nothing."""
    transport, documents, books = opened(arm, [SLA_CAP])()
    erp, key = OdooErp(transport, documents, books), fresh("the issue")
    other = ISSUE.model_copy(update={"amount": Decimal(3000)})
    keyed = erp.keyed(INVOICE)

    def other_dies() -> None:
        with suppress(Unknown):
            OdooErp(DiesAtClaim(transport, 2), documents, books).perform(other, key)

    match OdooErp(WaitsBeforeItsDraft(transport, other_dies), documents, books).perform(
        ISSUE, key
    ):
        case Refused(reason=reason):
            assert reason == ANOTHER["issue"]
        case unexpected:
            raise AssertionError(unexpected)
    assert erp.keyed(INVOICE) == keyed


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
@pytest.mark.parametrize("op", DOCUMENT_OPS)
def test_books_opened_on_fewer_documents_still_hold_a_landed_one(arm, op):
    """The books' name is theirs, not their documents', so an adapter that holds fewer of them
    finds the landed document and refuses to land it again."""
    asked, _, _ = DOCUMENT_OPS[op]
    transport, documents, books = opened(arm, [SLA_CAP, CLEAN])()
    landed = asked.model_copy(update={"customer": CLEAN.invoice.customer})
    assert _found(OdooErp(transport, documents, books).perform(landed, fresh("the op")))
    fewer = {
        doc: move for doc, move in documents.items() if doc in (CLEAN_INVOICE, CLEAN.payment.id)
    }
    erp = OdooErp(transport, fewer, books)
    assert erp.residual(landed.document) == landed.amount
    match erp.perform(landed, fresh("again")):
        case Refused(reason=reason):
            assert reason == "the books already hold the document"
        case unexpected:
            raise AssertionError(unexpected)


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
@pytest.mark.parametrize("op", DOCUMENT_OPS)
def test_a_key_reused_for_another_document_is_refused(arm, op):
    asked, other_id, _ = DOCUMENT_OPS[op]
    erp, key = OdooErp(*opened(arm, [SLA_CAP])()), fresh("the op")
    assert _found(erp.perform(asked, key)) is Found.CREATED
    match erp.perform(asked.model_copy(update={"document": other_id}), key):
        case Refused(reason=reason):
            assert reason == ANOTHER[op]
        case unexpected:
            raise AssertionError(unexpected)
    assert erp.perform(Read(invoice=other_id), fresh("the read")) == Refused(
        reason="no document the books hold", about={"invoice": other_id}
    )


@pytest.mark.conformance
@pytest.mark.parametrize("arm", ERPS)
@pytest.mark.parametrize("op", DOCUMENT_OPS)
def test_a_document_to_a_name_two_customers_share_is_refused(arm, op):
    asked, _, _ = DOCUMENT_OPS[op]
    transport, documents, books = opened(arm, [SLA_CAP])()
    other = another_customer(transport, SLA_CAP.invoice.customer)
    erp = OdooErp(transport, documents | {"INV-OTHER": other}, books)
    match erp.perform(asked, fresh("the op")):
        case Refused(reason=reason):
            assert reason == "two customers the books hold share the name"
        case unexpected:
            raise AssertionError(unexpected)


@pytest.mark.conformance
@pytest.mark.parametrize("arm", ERPS)
def test_a_received_payment_settles_an_invoice(arm):
    erp = OdooErp(*opened(arm, [SLA_CAP])())
    assert _found(erp.perform(RECEIVE, fresh("the receipt"))) is Found.CREATED
    erp.perform(Apply(entry=RECEIVE.document, invoice=INVOICE), fresh("the apply"))
    assert (erp.residual(RECEIVE.document), erp.residual(INVOICE)) == (0, Decimal(82000))


@pytest.mark.conformance
@pytest.mark.parametrize("arm", ERPS)
def test_an_issued_invoice_falls_due_when_its_terms_say(arm):
    transport, documents, books = opened(arm, [SLA_CAP])()
    erp = OdooErp(transport, documents, books)
    match erp.perform(ISSUE, fresh("the issue")):
        case Posted(entry=move):
            (held,) = transport.call("account.move", "read", [int(move)], ["invoice_date_due"])
            assert held["invoice_date_due"] == ISSUE.due
        case unexpected:
            raise AssertionError(unexpected)


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
def test_a_memo_is_posted_for_an_invoice_and_for_no_other_entry(arm):
    """A memo holds its reason where an invoice holds its document id, so a memo for one whose
    reason names an invoice would be counted as that invoice's."""
    erp = OdooErp(*opened(arm, [SLA_CAP])())
    erp.perform(ISSUE, fresh("the issue"))
    beside = MEMO.model_copy(update={"invoice": ISSUE.document, "reason": INVOICE})
    match erp.perform(beside, fresh("the memo")):
        case Posted(entry=memo):
            misnamed = MEMO.model_copy(update={"invoice": memo})
        case unexpected:
            raise AssertionError(unexpected)
    assert isinstance(erp.perform(misnamed, fresh("the second memo")), Refused)
    assert [e.invoice for e in erp.entries(INVOICE) if e.kind is Kind.CREDIT_MEMO] == [
        ISSUE.document
    ]


@pytest.mark.conformance
@pytest.mark.parametrize("arm", ERPS)
def test_a_reversal_whose_reason_is_a_document_id_is_no_invoice_of_it(arm):
    erp = OdooErp(*opened(arm, [SLA_CAP])())
    erp.perform(ISSUE, fresh("the issue"))
    match erp.perform(MEMO, fresh("the memo")):
        case Posted(entry=memo):
            erp.perform(Reverse(entry=memo, reason=ISSUE.document), fresh("the reversal"))
        case unexpected:
            raise AssertionError(unexpected)
    match erp.perform(Read(invoice=ISSUE.document), fresh("the read")):
        case Statement(owed=owed):
            assert owed == ISSUE.amount
        case unexpected:
            raise AssertionError(unexpected)


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
def test_a_read_answers_the_books_as_they_stand_under_any_key(arm):
    """A read lands nothing, so one key asked again reads what moved since."""
    erp, key = OdooErp(*opened(arm, [SLA_CAP])()), fresh("the read")

    def read() -> tuple[Decimal, list[Kind]]:
        match erp.perform(Read(invoice=INVOICE), key):
            case Statement(owed=owed, entries=entries):
                return owed, [entry.kind for entry in entries]
            case unexpected:
                raise AssertionError(unexpected)

    assert read() == (100000, [Kind.INVOICE, Kind.PAYMENT])
    _applied_under(erp, fresh("the apply"))
    match erp.perform(MEMO, fresh("the memo")):
        case Posted(entry=memo):
            erp.perform(Apply(entry=memo, invoice=INVOICE), fresh("the memo's apply"))
        case unexpected:
            raise AssertionError(unexpected)
    assert read() == (GAP - MEMO.amount, [Kind.INVOICE, Kind.PAYMENT, Kind.CREDIT_MEMO])
    assert erp.keyed(INVOICE) == 1


def _applied_under(erp: OdooErp, key: str) -> Unapply:
    """The payment applied under `key`, and the undo that names it."""
    assert _found(erp.perform(Apply(entry=PAYMENT, invoice=INVOICE), key)) is Found.CREATED
    return Unapply(entry=PAYMENT, invoice=INVOICE, undoes=key)


def _applied_under_key(erp: OdooErp, key: str) -> str:
    """The payment applied under `key`, and the key."""
    return _applied_under(erp, key).undoes


def _removed(answer: ErpResult) -> bool:
    match answer:
        case Unapplied(removed=bool(removed)):
            return removed
        case unexpected:
            raise AssertionError(unexpected)


def _matched_by_a_person(erp: OdooErp, invoice: str = INVOICE) -> None:
    """The payment matched against `invoice` in Odoo, as a person matches it, with no claim."""
    (line,) = erp._receivables(erp.documents[PAYMENT])
    owed = erp.residual(invoice)
    with suppress(Unknown):
        erp.transport.call(
            "account.move", "js_assign_outstanding_line", [erp._move(invoice)], line
        )
    assert erp.residual(invoice) < owed


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
def test_an_apply_lands_nothing_after_the_undo_naming_it(arm):
    erp, key = OdooErp(*opened(arm, [SLA_CAP])()), fresh("the apply")
    erp.perform(_applied_under(erp, key), fresh("the unapply"))
    match erp.perform(Apply(entry=PAYMENT, invoice=INVOICE), key):
        case Refused():
            pass
        case unexpected:
            raise AssertionError(unexpected)
    assert (erp.keyed(INVOICE), erp.residual(INVOICE), erp.residual(PAYMENT)) == (0, BILLED, PAID)


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
def test_an_undo_naming_an_apply_that_never_landed_removes_nothing(arm):
    """The match stands, and the key that made it, asked again, answers that it landed."""
    erp, key = OdooErp(*opened(arm, [SLA_CAP])()), fresh("the apply")
    _applied_under(erp, key)
    another = Unapply(entry=PAYMENT, invoice=INVOICE, undoes=fresh("another apply"))
    assert _removed(erp.perform(another, fresh("the unapply"))) is False
    found = _found(erp.perform(Apply(entry=PAYMENT, invoice=INVOICE), key))
    assert (found, erp.keyed(INVOICE), erp.residual(INVOICE)) == (Found.EXISTING, 0, GAP)


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
def test_an_undo_lands_once_per_apply_it_names(arm):
    """Asked again after a later apply under another key, the undo answers that it landed and
    leaves the later match standing."""
    erp, key = OdooErp(*opened(arm, [SLA_CAP])()), fresh("the apply")
    undo, under = _applied_under(erp, key), fresh("the unapply")
    assert _found(erp.perform(undo, under)) is Found.CREATED
    _applied_under(erp, fresh("a later apply"))
    assert _found(erp.perform(undo, under)) is Found.EXISTING
    assert (erp.keyed(INVOICE), erp.residual(INVOICE)) == (0, GAP)


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
def test_a_refused_apply_answers_once_per_key_whatever_moved_since(arm):
    """The payment is spent on another invoice, so the apply under the key is refused; once the
    payment is freed, the key asked again is still refused and matches nothing."""
    erp, other = another_invoice(arm, PAID)
    elsewhere, key = fresh("the apply elsewhere"), fresh("the apply")
    erp.perform(Apply(entry=PAYMENT, invoice=other), elsewhere)
    apply = Apply(entry=PAYMENT, invoice=INVOICE)
    assert isinstance(erp.perform(apply, key), Refused)
    erp.perform(Unapply(entry=PAYMENT, invoice=other, undoes=elsewhere), fresh("the unapply"))
    assert isinstance(erp.perform(apply, key), Refused)
    assert (erp.residual(INVOICE), erp.residual(PAYMENT)) == (BILLED, PAID)


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
def test_an_apply_that_found_another_keys_match_lands_nothing_after_its_undo(arm):
    """The apply under the key finds the match another key made and answers `EXISTING`; its undo
    releases that match, which the other key still holds, and the key asked again lands nothing."""
    erp, key = OdooErp(*opened(arm, [SLA_CAP])()), fresh("the apply")
    _applied_under(erp, fresh("another apply"))
    apply = Apply(entry=PAYMENT, invoice=INVOICE)
    assert _found(erp.perform(apply, key)) is Found.EXISTING
    erp.perform(Unapply(entry=PAYMENT, invoice=INVOICE, undoes=key), fresh("the unapply"))
    assert isinstance(erp.perform(apply, key), Refused)
    assert (erp.residual(INVOICE), erp.residual(PAYMENT)) == (GAP, 0)


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
def test_an_unapply_says_whether_it_removed_the_match(arm):
    """Of two keys holding one match, the first undo releases it and the second removes it; each
    undo, asked again, answers as it did."""
    erp, first, second = OdooErp(*opened(arm, [SLA_CAP])()), fresh("the apply"), fresh("another")
    _applied_under(erp, first)
    assert _found(erp.perform(Apply(entry=PAYMENT, invoice=INVOICE), second)) is Found.EXISTING
    undos = [
        (Unapply(entry=PAYMENT, invoice=INVOICE, undoes=key), fresh("the unapply"))
        for key in (first, second)
    ]
    assert [_removed(erp.perform(*undo)) for undo in undos] == [False, True]
    assert [_removed(erp.perform(*undo)) for undo in undos] == [False, True]
    assert (erp.residual(INVOICE), erp.residual(PAYMENT)) == (BILLED, PAID)


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
def test_an_undo_answers_its_removal_beside_a_match_it_never_held(arm):
    """The payment holds the second installment, a person matches it to the first, and the
    payment's undo removes only the match it held."""
    erp, invoice = another_invoice(arm, Decimal(1000), installments=True)
    match erp.perform(MEMO.model_copy(update={"amount": Decimal(300)}), fresh("the memo")):
        case Posted(entry=memo):
            pass
        case unexpected:
            raise AssertionError(unexpected)
    first, second = fresh("the memo's apply"), fresh("the payment's apply")
    erp.perform(Apply(entry=memo, invoice=invoice), first)
    erp.perform(Apply(entry=PAYMENT, invoice=invoice), second)
    erp.perform(Unapply(entry=memo, invoice=invoice, undoes=first), fresh("the memo's undo"))
    assert erp.residual(invoice) == 300
    _matched_by_a_person(erp, invoice)
    undo = Unapply(entry=PAYMENT, invoice=invoice, undoes=second)
    match erp.perform(undo, fresh("the payment's undo")):
        case Unapplied(found=Found.CREATED, removed=True):
            pass
        case unexpected:
            raise AssertionError(unexpected)
    assert erp.residual(invoice) == 700


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
def test_the_last_release_removes_a_match_a_person_made(arm):
    """A compensation undoes the books to what they were before the claims, and the ERP cannot
    tell an adopted match's history from its own."""
    transport, documents, books = opened(arm, [SLA_CAP])()
    erp, key = OdooErp(transport, documents, books), fresh("the apply")
    _matched_by_a_person(erp)
    assert _found(erp.perform(Apply(entry=PAYMENT, invoice=INVOICE), key)) is Found.EXISTING
    undo = Unapply(entry=PAYMENT, invoice=INVOICE, undoes=key)
    assert _removed(erp.perform(undo, fresh("the unapply"))) is True
    assert (erp.residual(INVOICE), erp.residual(PAYMENT)) == (BILLED, PAID)


@dataclass
class BeforeRun:
    """A transport that runs `hook` once, just before the first fence action it is asked to run."""

    inner: Transport
    hook: Callable[[], object] | None

    def call(self, model: str, method: str, *args: Any, **kwargs: Any) -> Any:
        if (model, method) == ("ir.actions.server", "run") and (hook := self.hook) is not None:
            self.hook = None
            hook()
        return self.inner.call(model, method, *args, **kwargs)


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
def test_an_apply_whose_found_match_is_undone_before_its_fence_runs_matches_itself(arm):
    transport, documents, books = opened(arm, [SLA_CAP])()
    erp, first, second = (
        OdooErp(transport, documents, books),
        fresh("the apply"),
        fresh("a later apply"),
    )
    undo = Unapply(entry=PAYMENT, invoice=INVOICE, undoes=_applied_under_key(erp, first))
    later = OdooErp(
        BeforeRun(transport, lambda: erp.perform(undo, fresh("the unapply"))), documents
    )
    assert _found(later.perform(Apply(entry=PAYMENT, invoice=INVOICE), second)) is Found.CREATED
    assert erp.residual(INVOICE) == GAP


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
def test_an_undo_removes_the_apply_that_lands_before_its_fence_runs(arm):
    transport, documents, books = opened(arm, [SLA_CAP])()
    erp, key = OdooErp(transport, documents, books), fresh("the apply")
    apply = Apply(entry=PAYMENT, invoice=INVOICE)
    earlier = OdooErp(BeforeRun(transport, lambda: erp.perform(apply, key)), documents, books)
    undo = Unapply(entry=PAYMENT, invoice=INVOICE, undoes=key)
    assert _found(earlier.perform(undo, fresh("the unapply"))) is Found.CREATED
    assert isinstance(erp.perform(apply, key), Refused)
    assert (erp.residual(INVOICE), erp.residual(PAYMENT)) == (BILLED, PAID)


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
def test_an_earlier_rounds_undo_leaves_the_match_a_later_round_adopted(arm):
    """Round 0 applies, round 1 finds that match and claims it, then round 0's undo arrives: it
    releases round 0's claim and leaves the match round 1 holds."""
    erp, earlier, later = OdooErp(*opened(arm, [SLA_CAP])()), fresh("round 0"), fresh("round 1")
    apply = Apply(entry=PAYMENT, invoice=INVOICE)
    erp.perform(apply, earlier)
    assert _found(erp.perform(apply, later)) is Found.EXISTING
    erp.perform(Unapply(entry=PAYMENT, invoice=INVOICE, undoes=earlier), fresh("the unapply"))
    assert _found(erp.perform(apply, later)) is Found.EXISTING
    assert erp.residual(INVOICE) == GAP


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
def test_an_apply_that_finds_another_keys_match_claims_its_own_key(arm):
    transport, documents, books = opened(arm, [SLA_CAP])()
    erp, key = OdooErp(transport, documents, books), fresh("the apply")
    _applied_under(erp, fresh("another apply"))
    erp.perform(Apply(entry=PAYMENT, invoice=INVOICE), key)
    domain = [("module", "=", Claim.APPLIED.value), ("name", "=", name_of(key, books))]
    assert transport.call("ir.model.data", "search_count", domain) == 1


def _paused(transport: Transport, after: str) -> int:
    """A server action running `FENCE` with its transaction held open for two seconds after the
    first line that starts `after`. A sleep inside the server is the only order a test can impose
    between two transactions Odoo runs, since no event crosses its RPC boundary."""
    lines = FENCE.splitlines()
    at = next(i for i, line in enumerate(lines) if line.lstrip().startswith(after))
    indent = lines[at][: len(lines[at]) - len(lines[at].lstrip())]
    lines.insert(at + 1, f'{indent}env.cr.execute("SELECT pg_sleep(2)")')
    code = "\n".join(lines) + "\n"
    (model,) = transport.call("ir.model", "search", [("model", "=", "account.move")])
    held = {"name": f"paused {uuid4().hex}", "model_id": model, "state": "code", "code": code}
    return transport.call("ir.actions.server", "create", held)


PAUSED = """
env.cr.execute(
    "SELECT count(*) FROM pg_stat_activity"
    " WHERE state = 'active' AND query LIKE 'SELECT pg_sleep(2)%'"
)
action = {"paused": env.cr.fetchone()[0]}
"""
"""A server action answering how many fence runs are inside their pause."""


def _inside_its_pause(transport: Transport) -> None:
    """Return once a paused fence run's transaction is open, inside its pause."""
    (model,) = transport.call("ir.model", "search", [("model", "=", "account.move")])
    held = {"name": f"pause probe {uuid4().hex}", "model_id": model, "state": "code"}
    probe = transport.call("ir.actions.server", "create", held | {"code": PAUSED})
    deadline = time.monotonic() + TIMEOUT
    try:
        while transport.call("ir.actions.server", "run", [probe])["paused"] == 0:
            assert time.monotonic() < deadline, "no fence run reached its pause"
    finally:
        transport.call("ir.actions.server", "unlink", [probe])


def _fenced_by(action: int, op: str, key: str, erp: OdooErp, line: int) -> Any:
    """`action` run on a connection of its own, as the adapter runs the fence."""
    name, invoice = name_of(key, erp.books), erp.documents[INVOICE]
    context = {"op": op, "name": name, "invoice": invoice, "line": line}
    return connected().call("ir.actions.server", "run", [action], context=context)


def _live() -> tuple[Transport, OdooErp, int]:
    transport, documents, books = opened("odoo", [SLA_CAP])()
    erp = OdooErp(transport, documents, books)
    (line,) = erp._receivables(documents[PAYMENT])
    return transport, erp, line


@pytest.mark.adversarial
@pytest.mark.odoo
def test_two_releases_of_one_match_at_once_remove_it():
    """Each release, held open after it counts the other's hold, would leave the match to the
    other; serialized, the later one is the last and removes it."""
    transport, erp, line = _live()
    keys = [fresh("an apply") for _ in range(2)]
    for key in keys:
        erp.perform(Apply(entry=PAYMENT, invoice=INVOICE), key)
    slow = _paused(transport, "kept = holds(")
    try:
        with ThreadPoolExecutor(2) as pool:
            runs = [pool.submit(_fenced_by, slow, "unapply", key, erp, line) for key in keys]
            claims = sorted(run.result()["claim"] for run in runs)
    finally:
        transport.call("ir.actions.server", "unlink", [slow])
    assert claims == [Claim.RELEASED, Claim.UNDONE]
    assert erp.residual(INVOICE) == 100000


@pytest.mark.adversarial
@pytest.mark.odoo
def test_an_apply_and_its_undo_at_once_land_as_one_order_would():
    """The apply, held open after it read no claim, and its undo run at once: in either order the
    undo leaves the books unmatched, and the key asked again lands nothing."""
    transport, erp, line = _live()
    key, slow = fresh("the apply"), _paused(transport, "joins = joined()")
    try:
        with ThreadPoolExecutor(1) as pool:
            apply = pool.submit(_fenced_by, slow, "apply", key, erp, line)
            _inside_its_pause(transport)
            erp.perform(Unapply(entry=PAYMENT, invoice=INVOICE, undoes=key), fresh("the undo"))
            apply.result()
    finally:
        transport.call("ir.actions.server", "unlink", [slow])
    assert erp.residual(INVOICE) == 100000
    assert isinstance(erp.perform(Apply(entry=PAYMENT, invoice=INVOICE), key), Refused)


@pytest.mark.adversarial
@pytest.mark.odoo
def test_an_adoption_beside_the_last_release_holds_a_match_that_stands():
    """An adoption, held open after it read the match, and the release of the match's only other
    claim run at once: the adopting key ends up holding a match that stands."""
    transport, erp, line = _live()
    first, second = fresh("the first apply"), fresh("the adopting apply")
    erp.perform(Apply(entry=PAYMENT, invoice=INVOICE), first)
    slow = _paused(transport, "joins = joined()")
    try:
        with ThreadPoolExecutor(1) as pool:
            adoption = pool.submit(_fenced_by, slow, "apply", second, erp, line)
            _inside_its_pause(transport)
            undo = Unapply(entry=PAYMENT, invoice=INVOICE, undoes=first)
            erp.perform(undo, fresh("the undo"))
            adoption.result()
    finally:
        transport.call("ir.actions.server", "unlink", [slow])
    domain = [
        ("module", "=", Claim.HELD.value),
        ("name", "=like", f"{name_of(second, erp.books)}.%"),
    ]
    held = [
        row["res_id"] for row in transport.call("ir.model.data", "search_read", domain, ["res_id"])
    ]
    standing = transport.call("account.partial.reconcile", "search", [("id", "in", held)])
    assert held
    assert sorted(standing) == sorted(held)


@pytest.mark.adversarial
def test_the_scripted_fence_runs_no_code_but_the_fences():
    odoo = ScriptedOdoo.seeded([SLA_CAP])
    edited = {"name": FENCE_NAME, "state": "code", "code": FENCE.replace("unlink()", "unlink(1)")}
    action = odoo.call("ir.actions.server", "create", edited)
    context = {"op": "apply", "name": name_of(fresh("the apply")), "invoice": 1, "line": 200}
    with pytest.raises(Unknown):
        odoo.call("ir.actions.server", "run", [action], context=context)


@pytest.mark.adversarial
def test_the_fence_names_each_claim_the_adapter_reads():
    """The server action's text, which only the live arm runs, writes and answers the modules the
    adapter reads its claims under."""
    modules = set(re.findall(r'"(effective_[a-z]+)"', FENCE))
    assert modules == {claim.value for claim in Claim}


@pytest.mark.adversarial
def test_the_scripted_fence_runs_as_one_transaction(monkeypatch):
    """A second attempt of one apply under one key waits at the lock while the first is inside
    its match, then answers from the first's claim and match."""
    odoo, entered, go = ScriptedOdoo.seeded([SLA_CAP]), threading.Event(), threading.Event()
    contended = threading.Event()
    monkeypatch.setattr(odoo, "lock", WatchedLock(odoo.lock, contended))
    assign = odoo._assign

    def paused(one: int, other: int) -> None:
        entered.set()
        assert go.wait(TIMEOUT)
        assign(one, other)

    monkeypatch.setattr(odoo, "_assign", paused)
    key, apply, answers = fresh("the apply"), Apply(entry=PAYMENT, invoice=INVOICE), {}
    first = threading.Thread(target=lambda: answers.update(first=odoo.erp().perform(apply, key)))
    first.start()
    assert entered.wait(TIMEOUT)
    second = threading.Thread(target=lambda: answers.update(second=odoo.erp().perform(apply, key)))
    second.start()
    waited = contended.wait(TIMEOUT)
    go.set()
    first.join(TIMEOUT)
    second.join(TIMEOUT)
    assert waited, answers
    assert answers["first"] == Applied(residual=Decimal(0), found=Found.CREATED)
    assert answers["second"] == Applied(residual=Decimal(0), found=Found.EXISTING)


@pytest.mark.adversarial
def test_a_fence_action_holding_other_code_is_never_run():
    """An action under the fence's name whose code was edited, or written by an adapter with other
    code, is left alone, and the apply runs an action holding exactly `FENCE`."""
    odoo = ScriptedOdoo.seeded([SLA_CAP])
    edited = {"name": FENCE_NAME, "state": "code", "code": FENCE.replace("unlink()", "unlink(1)")}
    stale = odoo.call("ir.actions.server", "create", edited)
    applied = odoo.erp().perform(Apply(entry=PAYMENT, invoice=INVOICE), fresh("the apply"))
    assert _found(applied) is Found.CREATED
    codes = {row["id"]: row["code"] for row in odoo.call("ir.actions.server", "read", [stale])}
    assert codes == {stale: edited["code"]}
    assert [a["code"] for a in odoo.actions.values() if a["id"] != stale] == [FENCE]


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
def test_a_payment_applies_across_an_invoices_installments(arm):
    """Two keys hold both installments' matches; the first undo releases them, the second
    removes them."""
    erp, invoice = another_invoice(arm, Decimal(1000), installments=True)
    apply, keys = Apply(entry=PAYMENT, invoice=invoice), [fresh("the apply") for _ in range(2)]
    applied = [_found(erp.perform(apply, key)) for key in keys]
    assert applied == [Found.CREATED, Found.EXISTING]
    assert (erp.residual(invoice), erp.residual(PAYMENT)) == (0, PAID - 1000)
    for key, books in zip(keys, [(0, PAID - 1000), (1000, PAID)], strict=True):
        unapply = Unapply(entry=PAYMENT, invoice=invoice, undoes=key)
        assert _found(erp.perform(unapply, fresh("the unapply"))) is Found.CREATED
        assert (erp.residual(invoice), erp.residual(PAYMENT)) == books


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
def test_of_two_equal_memos_applying_the_second_is_not_the_first(arm):
    transport, documents, books = opened(arm, [SLA_CAP])()
    erp = OdooErp(transport, documents, books)
    first, second = (erp.perform(MEMO, fresh(key)) for key in ("the first", "the second"))
    assert isinstance(first, Posted)
    assert isinstance(second, Posted)
    applied = [
        erp.perform(Apply(entry=memo.entry, invoice=INVOICE), fresh("the apply"))
        for memo in (first, second)
    ]
    assert [answer.found for answer in applied if isinstance(answer, Applied)] == [
        Found.CREATED,
        Found.CREATED,
    ]
    assert (erp.residual(first.entry), erp.residual(second.entry)) == (0, 0)
    assert erp.residual(INVOICE) == 98000


def _issued_beside(erp: OdooErp) -> str:
    """Another invoice to the customer of `INVOICE`, by its document."""
    issue = Issue(
        document="INV-BESIDE",
        customer=SLA_CAP.invoice.customer,
        amount=Decimal(9000),
        date="2026-09-01",
        due="2026-10-01",
        reason="services",
    )
    assert _found(erp.perform(issue, fresh("the issue"))) is Found.CREATED
    return issue.document


DIVERGING: dict[str, Callable[[OdooErp], tuple[ErpOp, ErpOp]]] = {
    "another amount": lambda erp: (MEMO, MEMO.model_copy(update={"amount": Decimal(2000)})),
    "another invoice of the customer's": lambda erp: (
        MEMO,
        MEMO.model_copy(update={"invoice": _issued_beside(erp)}),
    ),
    "another customer": lambda erp: (MEMO, MEMO.model_copy(update={"invoice": CLEAN_INVOICE})),
    "another kind": lambda erp: (MEMO, _reversal(erp)),
    "another original": lambda erp: (_reversal(erp), _reversal(erp)),
}
"""Two ops given one key, the second describing a move the first did not make."""


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
@pytest.mark.parametrize("pair", DIVERGING)
def test_a_key_names_one_move_and_refuses_to_name_another(arm, pair):
    erp, key = OdooErp(*opened(arm, [SLA_CAP, CLEAN])()), fresh("the op")
    first, second = DIVERGING[pair](erp)
    landed = erp.perform(first, key)
    assert _found(landed) is Found.CREATED
    match erp.perform(second, key):
        case Refused(reason="the key names another move"):
            pass
        case unexpected:
            raise AssertionError(unexpected)
    assert erp.perform(first, key) == landed.model_copy(update={"found": Found.EXISTING})
    assert erp.keyed(INVOICE) == len(_memos(erp)) + (
        pair in {"another original", "another invoice of the customer's"}
    )


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
def test_an_unapply_leaves_the_entrys_match_on_another_invoice(arm):
    erp, small = another_invoice(arm, Decimal(500))
    keys = {invoice: fresh("the apply") for invoice in (small, INVOICE)}
    for invoice, key in keys.items():
        erp.perform(Apply(entry=PAYMENT, invoice=invoice), key)
    assert (erp.residual(small), erp.residual(INVOICE)) == (0, GAP + 500)
    erp.perform(
        Unapply(entry=PAYMENT, invoice=INVOICE, undoes=keys[INVOICE]), fresh("the unapply")
    )
    assert (erp.residual(small), erp.residual(INVOICE), erp.residual(PAYMENT)) == (
        0,
        BILLED,
        PAID - 500,
    )


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
def test_a_paid_invoice_takes_no_further_credit(arm):
    erp, small = another_invoice(arm, Decimal(500))
    erp.perform(Apply(entry=PAYMENT, invoice=small), fresh("the apply"))
    memo = erp.perform(MEMO, fresh("the memo"))
    assert isinstance(memo, Posted)
    match erp.perform(Apply(entry=memo.entry, invoice=small), fresh("the apply")):
        case Refused():
            pass
        case unexpected:
            raise AssertionError(unexpected)
    assert (erp.residual(small), erp.residual(memo.entry)) == (0, 1000)


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
def test_an_applied_memo_is_unapplied_before_it_is_reversed(arm):
    erp = OdooErp(*opened(arm, [SLA_CAP])())
    memo = erp.perform(MEMO, fresh("the memo"))
    assert isinstance(memo, Posted)
    applied = fresh("the apply")
    erp.perform(Apply(entry=memo.entry, invoice=INVOICE), applied)
    reverse = Reverse(entry=memo.entry, reason="reversal")
    match erp.perform(reverse, fresh("the reversal")):
        case Refused():
            pass
        case unexpected:
            raise AssertionError(unexpected)
    assert [e.kind for e in erp.entries(INVOICE)][-1] is Kind.CREDIT_MEMO
    erp.perform(Unapply(entry=memo.entry, invoice=INVOICE, undoes=applied), fresh("the unapply"))
    assert _found(erp.perform(reverse, fresh("the reversal"))) is Found.CREATED
    assert erp.residual(memo.entry) == 0


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
def test_a_draft_is_neither_reversed_nor_applied(arm):
    transport, documents, books = opened(arm, [SLA_CAP])()
    erp = OdooErp(transport, documents, books)
    customer = transport.call("account.move", "read", [documents[INVOICE]], ["partner_id"])
    row = Row("out_refund", customer[0]["partner_id"][0], "2026-09-28", "draft", Decimal(1000))
    (draft,) = transport.call("account.move", "load", FIELDS, [row.values("a draft")])["ids"]
    for op in (
        Reverse(entry=str(draft), reason="reversal"),
        Apply(entry=str(draft), invoice=INVOICE),
    ):
        match erp.perform(op, fresh("the op")):
            case Refused():
                pass
            case unexpected:
                raise AssertionError(unexpected)
    assert erp.residual(INVOICE) == 100000


class Interleaving:
    """A transport that, before its `at`th call, runs `replay` once: a second attempt of the op
    overlapping the first. It keeps the methods it was called with."""

    def __init__(self, inner: Transport, at: int | None, replay: Callable[[], None]) -> None:
        self.inner, self.at, self.replay, self.calls = inner, at, replay, 0
        self.methods: list[str] = []

    def call(self, model: str, method: str, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        self.methods.append(method)
        if self.calls == self.at:
            self.replay()
        return self.inner.call(model, method, *args, **kwargs)


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
@pytest.mark.parametrize("op", OPS)
def test_an_op_lands_once_when_its_replay_overlaps_it(arm, op):
    open_, case = opened(arm, [SLA_CAP]), OPS[op]

    def run(at: int | None) -> list[str]:
        transport, documents, books = open_()
        erp = OdooErp(transport, documents, books)
        asked, key, answers = case.setup(erp), fresh("the op"), []

        def replay() -> None:
            answers.append(_found(erp.perform(asked, key)))

        interleaving = Interleaving(transport, at, replay)
        answers.append(_found(OdooErp(interleaving, documents, books).perform(asked, key)))
        assert all(answers), (at, answers)
        case.landed(erp, asked)
        return interleaving.methods

    for at in faulted(arm, run(None)):
        run(at)


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.odoo
@pytest.mark.parametrize("op", ["post", "reverse"])
def test_two_attempts_at_once_land_one_entry_on_odoo(op):
    open_, case = opened("odoo", [SLA_CAP]), OPS[op]

    def trial() -> None:
        transport, documents, books = open_()
        erp = OdooErp(transport, documents, books)
        asked, key = case.setup(erp), fresh("the op")
        answers: list[Found | Unknown | None] = []

        def attempt() -> None:
            try:
                answers.append(_found(OdooErp(connected(), documents, books).perform(asked, key)))
            except Unknown as unknown:
                answers.append(unknown)

        threads = [threading.Thread(target=attempt) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        assert len(answers) == 2, answers
        assert all(answers), answers
        assert _found(erp.perform(asked, key)) is Found.EXISTING
        case.landed(erp, asked)

    for _ in range(4):
        trial()


SWITCHES = 3
"""How many times the every-schedule tests let two attempts switch turns. Three, and two is too
few: a scripted Odoo that lets an older draft take over a key a newer, unposted draft holds posts
two memos under one key only in a schedule with three switches (the first attempt's first three
calls, the second's next five, the first's next five, then the second's last six). With that fault
planted, every schedule with at most two switches passes, and four of these tests fail at three.
Three switches run about ten times the interleavings two do, so the slowest of these tests start
first (`START_FIRST` in `tests/conftest.py`)."""


def _turned(
    turns: Turns, name: str, transport: Transport, documents: Any, asked: ErpOp, key: str
) -> ErpResult:
    """One attempt of `asked`, taking a turn before each of its calls."""
    return OdooErp(turns.transport(name, transport), documents).perform(asked, key)


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("op", OPS)
def test_two_attempts_land_once_in_every_schedule_of_their_calls(op):
    """On the scripted Odoo, two attempts of one op under one key, interleaved call by call in
    every order with at most three switches between them."""
    open_, case, explored = opened("scripted", [SLA_CAP]), OPS[op], 0
    for turns in schedules(["a", "b"], switches=SWITCHES):
        transport, documents, books = open_()
        erp = OdooErp(transport, documents, books)
        asked, key = case.setup(erp), fresh("the op")
        answers = turns.run(
            {
                name: partial(_turned, turns, name, transport, documents, asked, key)
                for name in turns.names
            }
        )
        found = {name: _found(answer) for name, answer in answers.items()}
        assert all(found.values()), (turns.choices, answers)
        case.landed(erp, asked)
        explored += 1
    assert explored > 1


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("op", DOCUMENT_OPS)
def test_two_documents_under_one_key_leave_the_loser_usable_in_every_schedule(op):
    """On the scripted Odoo, two requests for different documents under one key, interleaved
    call by call in every order with at most three switches: one lands, the other is refused,
    and the refused document lands afterwards under a key of its own, whatever the winner's
    reaping did to the loser's draft and its claims."""
    asked, other_id, _ = DOCUMENT_OPS[op]
    other = asked.model_copy(update={"document": other_id})
    open_, explored = opened("scripted", [SLA_CAP]), 0
    for turns in schedules(["a", "b"], switches=SWITCHES):
        transport, documents, books = open_()
        erp, key = OdooErp(transport, documents, books), fresh("the op")
        requests = {"a": asked, "b": other}
        answers = turns.run(
            {
                name: partial(_turned, turns, name, transport, documents, requests[name], key)
                for name in turns.names
            }
        )
        landed = [name for name, answer in answers.items() if _found(answer)]
        assert len(landed) == 1, (turns.choices, answers)
        (loser,) = set(requests) - set(landed)
        assert isinstance(answers[loser], Refused), (turns.choices, answers)
        assert _found(erp.perform(requests[loser], fresh("its own key"))) is Found.CREATED, (
            turns.choices,
            answers,
        )
        explored += 1
    assert explored > 1


MODELS = {"issue": "account.move", "receive": "account.payment"}
"""The model each document op claims its document for."""


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("op", DOCUMENT_OPS)
def test_two_keys_recovering_one_stale_claim_land_the_document_once_in_every_schedule(op):
    """On the scripted Odoo, a document's claim names a record that is gone, and two keys land
    the document at once, interleaved in every order with at most three switches: each may judge
    the claim stale and remove it, and only the claim it judged goes, so one lands, the other is
    refused, and the claim that landed stands."""
    asked, _, kind = DOCUMENT_OPS[op]
    open_, explored = opened("scripted", [SLA_CAP]), 0
    for turns in schedules(["a", "b"], switches=SWITCHES):
        transport, documents, books = open_()
        erp = OdooErp(transport, documents, books)
        stale = {"module": DOCUMENTS, "name": document_name(books, asked.document)}
        transport.call("ir.model.data", "create", stale | {"model": MODELS[op], "res_id": 999_999})
        before = _held_as(erp, kind, asked.amount)
        answers = turns.run(
            {
                name: partial(_turned, turns, name, transport, documents, asked, fresh(name))
                for name in turns.names
            }
        )
        landed = [name for name, answer in answers.items() if _found(answer)]
        assert len(landed) == 1, (turns.choices, answers)
        assert _held_as(erp, kind, asked.amount) - before == 1, (turns.choices, answers)
        assert erp.residual(asked.document) == asked.amount, (turns.choices, answers)
        explored += 1
    assert explored > 1


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
@pytest.mark.parametrize("op", DOCUMENT_OPS)
def test_a_key_reused_for_another_customer_is_refused(arm, op):
    asked, _, _ = DOCUMENT_OPS[op]
    erp, key = OdooErp(*opened(arm, [SLA_CAP, CLEAN])()), fresh("the op")
    assert _found(erp.perform(asked, key)) is Found.CREATED
    match erp.perform(asked.model_copy(update={"customer": CLEAN.invoice.customer}), key):
        case Refused(reason=reason):
            assert reason == ANOTHER[op]
        case unexpected:
            raise AssertionError(unexpected)


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
def test_a_spent_payment_applies_nothing(arm):
    erp, other = another_invoice(arm, PAID)
    erp.perform(Apply(entry=PAYMENT, invoice=other), fresh("the apply"))
    match erp.perform(Apply(entry=PAYMENT, invoice=INVOICE), fresh("the apply")):
        case Refused():
            pass
        case unexpected:
            raise AssertionError(unexpected)
    assert (erp.residual(other), erp.residual(INVOICE)) == (0, 100000)


@dataclass
class Aborting:
    """A transport whose first `load` answers as Odoo does when Postgres aborted it for a
    concurrent write, without running it."""

    inner: Transport
    aborted: bool = False

    def call(self, model: str, method: str, *args: Any, **kwargs: Any) -> Any:
        if method == "load" and not self.aborted:
            self.aborted = True
            message = "could not serialize access due to concurrent update"
            return {"ids": False, "messages": [{"type": "error", "message": message}]}
        return self.inner.call(model, method, *args, **kwargs)


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
def test_a_load_the_database_aborted_is_unknown_and_lands_on_replay(arm):
    transport, documents, books = opened(arm, [SLA_CAP])()
    erp, key = OdooErp(transport, documents, books), fresh("the memo")
    with pytest.raises(Unknown):
        OdooErp(Aborting(transport), documents, books).perform(MEMO, key)
    assert _found(erp.perform(MEMO, key)) is Found.CREATED
    _posted(erp, MEMO)


def _drafts(erp: OdooErp, key: str) -> list[int]:
    domain = [("narration", "ilike", name_of(key, erp.books)), ("state", "=", "draft")]
    return erp.transport.call("account.move", "search", domain, order="id")


def _left(erp: OdooErp, key: str) -> None:
    """A draft of `MEMO` loaded under the key's name and never claimed, as a crash or a loser
    whose delete faulted leaves it."""
    (held,) = erp.transport.call("account.move", "read", [erp.documents[INVOICE]], ["partner_id"])
    row = Row("out_refund", held["partner_id"][0], MEMO.date, MEMO.reason, MEMO.amount)
    erp.transport.call("account.move", "load", FIELDS, [row.values(name_of(key, erp.books))])


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
def test_a_replay_adopts_the_draft_a_crash_left_unclaimed(arm):
    transport, documents, books = opened(arm, [SLA_CAP])()
    erp, key = OdooErp(transport, documents, books), fresh("the memo")
    _left(erp, key)
    (draft,) = _drafts(erp, key)
    match erp.perform(MEMO, key):
        case Posted(entry=entry, found=Found.EXISTING):
            assert entry == str(draft)
        case unexpected:
            raise AssertionError(unexpected)
    _posted(erp, MEMO)
    assert _drafts(erp, key) == []


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
def test_a_replay_deletes_a_draft_its_key_does_not_name(arm):
    transport, documents, books = opened(arm, [SLA_CAP])()
    erp, key = OdooErp(transport, documents, books), fresh("the memo")
    erp.perform(MEMO, key)
    _left(erp, key)
    assert _found(erp.perform(MEMO, key)) is Found.EXISTING
    _posted(erp, MEMO)
    assert _drafts(erp, key) == []


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("arm", ERPS)
def test_a_key_naming_a_reversed_move_is_refused(arm):
    """A second resolution of a case whose first was compensated lands on no undone memo."""
    erp, key = OdooErp(*opened(arm, [SLA_CAP])()), fresh("the memo")
    match erp.perform(MEMO, key):
        case Posted(entry=entry):
            erp.perform(Reverse(entry=entry, reason="reversal"), fresh("the reversal"))
        case unexpected:
            raise AssertionError(unexpected)
    match erp.perform(MEMO, key):
        case Refused(reason="the key names a reversed move"):
            pass
        case unexpected:
            raise AssertionError(unexpected)


@pytest.mark.conformance
@pytest.mark.adversarial
def test_two_divergent_memos_under_one_key_post_one_in_every_schedule():
    """On the scripted Odoo, a $1,000 and a $3,000 memo under one key, interleaved call by call
    in every order with at most three switches: one posts, the other is refused, no draft is
    left."""
    open_, explored = opened("scripted", [SLA_CAP]), 0
    other = MEMO.model_copy(update={"amount": Decimal(3000)})
    for turns in schedules(["a", "b"], switches=SWITCHES):
        transport, documents, books = open_()
        erp, key, asked = (
            OdooErp(transport, documents, books),
            fresh("the memo"),
            {"a": MEMO, "b": other},
        )
        answers = turns.run(
            {
                name: partial(_turned, turns, name, transport, documents, asked[name], key)
                for name in turns.names
            }
        )
        kinds = sorted(type(answer).__name__ for answer in answers.values())
        assert kinds == ["Posted", "Refused"], (turns.choices, answers)
        assert len(_memos(erp)) == 1, turns.choices
        assert not transport.call("account.move", "search", [("state", "=", "draft")])
        explored += 1
    assert explored > 1


def _reversed_memo(erp: OdooErp, key: str) -> str:
    match erp.perform(MEMO, key):
        case Posted(entry=entry):
            erp.perform(Reverse(entry=entry, reason="reversal"), fresh("the reversal"))
            return entry
        case unexpected:
            raise AssertionError(unexpected)


def _standing_memo(erp: OdooErp, key: str) -> str:
    match erp.perform(MEMO, key):
        case Posted(entry=entry):
            return entry
        case unexpected:
            raise AssertionError(unexpected)


def _received_payment(erp: OdooErp, key: str) -> str:
    match erp.perform(RECEIVE, key):
        case Posted(entry=entry):
            return entry
        case unexpected:
            raise AssertionError(unexpected)


RETIRED: dict[str, tuple[Callable[[OdooErp, str], str | None], bool]] = {
    "a key that landed nothing": (lambda erp, key: None, False),
    "a key whose memo stands": (_standing_memo, True),
    "a key whose memo was reversed": (_reversed_memo, False),
    "a key whose payment was received": (_received_payment, True),
}
"""What a retired key's post landed before it was retired, and whether that entry stands."""


@pytest.mark.conformance
@pytest.mark.parametrize("arm", ERPS)
@pytest.mark.parametrize("before", RETIRED)
def test_a_retired_key_answers_what_its_post_landed_and_lands_nothing_new(arm, before):
    """A key retired answers the entry its post or receipt landed, and whether it stands
    unreversed; one that landed nothing is held void, so a post sent under it lands nothing.
    Retired again, it answers the same."""
    erp, key = OdooErp(*opened(arm, [SLA_CAP])()), fresh("the memo")
    landed, standing = RETIRED[before]
    entry = landed(erp, key)
    memos = _memos(erp)
    answer = erp.perform(Retire(retires=key), fresh("the retire"))
    assert answer == Retired(
        entry=entry, standing=standing, found=Found.EXISTING if entry else Found.CREATED
    )
    again = erp.perform(Retire(retires=key), fresh("again"))
    assert again == answer.model_copy(update={"found": Found.EXISTING})
    if entry is None:
        assert isinstance(erp.perform(MEMO, key), Refused)
    assert _memos(erp) == memos


RETIRING: dict[str, tuple[ErpOp, Callable[[OdooErp], int]]] = {
    "memo": (MEMO, lambda erp: len(_memos(erp))),
    "issue": (ISSUE, lambda erp: _held_as(erp, Kind.INVOICE, ISSUE.amount)),
    "receipt": (RECEIVE, lambda erp: _held_as(erp, Kind.PAYMENT, RECEIVE.amount)),
}
"""Each op a retire can overlap, and how many entries of its kind and amount the books hold."""


@pytest.mark.conformance
@pytest.mark.adversarial
@pytest.mark.parametrize("op", RETIRING)
def test_a_post_and_the_retire_of_its_key_agree_in_every_schedule(op):
    """On the scripted Odoo, a post and the retire of its key, interleaved call by call in every
    order with at most three switches: the post lands exactly when the retire names it, and no
    draft is left."""
    open_, explored = opened("scripted", [SLA_CAP]), 0
    asked_op, held = RETIRING[op]
    for turns in schedules(["post", "retire"], switches=SWITCHES):
        transport, documents, books = open_()
        erp, key = OdooErp(transport, documents, books), fresh("the post")
        before = held(erp)
        asked: dict[str, tuple[ErpOp, str]] = {
            "post": (asked_op, key),
            "retire": (Retire(retires=key), fresh("the retire")),
        }
        answers = turns.run(
            {
                name: partial(_turned, turns, name, transport, documents, *asked[name])
                for name in turns.names
            }
        )
        match answers["post"], answers["retire"]:
            case Posted(entry=entry), Retired(entry=named, standing=True):
                assert (named, held(erp) - before) == (entry, 1), turns.choices
            case Refused(), Retired(entry=None):
                assert held(erp) == before, turns.choices
            case unexpected:
                raise AssertionError((turns.choices, unexpected))
        assert not transport.call("account.move", "search", [("state", "=", "draft")])
        assert not transport.call("account.payment", "search", [("state", "=", "draft")])
        explored += 1
    assert explored > 1


@pytest.mark.adversarial
def test_two_openings_at_once_leave_no_draft_behind():
    """Each finds no draft of the invoice before either loads one, so both load: the one that
    loses the document deletes its own."""
    transport, books = unseeded("scripted"), f"b-{uuid4().hex[:8]}"
    both = Barrier(2)

    class Together:
        """Holds its first search for a draft until the other opening has made its own."""

        def __init__(self) -> None:
            self.searched = False

        def call(self, model: str, method: str, *args: Any, **kwargs: Any) -> Any:
            answer = transport.call(model, method, *args, **kwargs)
            drafts = (model, method) == ("account.move", "search") and "narration" in str(args)
            if drafts and not self.searched:
                self.searched = True
                both.wait(timeout=10)
            return answer

    with ThreadPoolExecutor(2) as pool:
        opening = [pool.submit(OdooErp(Together(), {}, books).open, SLA_CAP) for _ in range(2)]
        for one in opening:
            one.result(timeout=20)
    drafts = [("move_type", "=", "out_invoice"), ("state", "=", "draft")]
    assert transport.call("account.move", "search", drafts, order="id") == []
    held = [entry.kind for entry in OdooErp(transport, {}, books).entries(INVOICE)]
    assert held == [Kind.INVOICE, Kind.PAYMENT]


@pytest.mark.adversarial
def test_a_customer_another_opening_loaded_meanwhile_is_the_customer():
    """Odoo refuses the load that lost to it, and the customer is there to read."""
    transport, books = unseeded("scripted"), f"b-{uuid4().hex[:8]}"

    class Lost:
        def call(self, model: str, method: str, *args: Any, **kwargs: Any) -> Any:
            answer = transport.call(model, method, *args, **kwargs)
            if (model, method) == ("res.partner", "load"):
                return {"ids": False, "messages": [{"message": "duplicate key"}]}
            return answer

    OdooErp(Lost(), {}, books).open(SLA_CAP)
    held = [entry.kind for entry in OdooErp(transport, {}, books).entries(INVOICE)]
    assert held == [Kind.INVOICE, Kind.PAYMENT]


def test_a_customer_odoo_did_not_load_is_named_without_odoos_answer():
    """What a server answers is not ours to repeat: it may hold what the call carried."""

    class Refusing:
        def call(self, model: str, method: str, *args: Any, **kwargs: Any) -> Any:
            return {"ids": False, "messages": [{"message": "hunter2"}]} if method == "load" else []

    with pytest.raises(CustomerUnread) as raised:
        OdooErp(Refusing(), {}, "b").open(SLA_CAP)
    assert "hunter2" not in f"{raised.value} {raised.value.args} {vars(raised.value)}"


@pytest.mark.conformance
@pytest.mark.parametrize("arm", ERPS)
def test_a_memo_names_its_invoice_s_document_whichever_id_it_was_posted_by(arm):
    erp = OdooErp(*opened(arm, [SLA_CAP])())
    (invoice,) = [e for e in erp.entries(INVOICE) if e.kind is Kind.INVOICE]
    by_entry = MEMO.model_copy(update={"invoice": invoice.id})
    assert _found(erp.perform(by_entry, fresh("the memo"))) is Found.CREATED
    memos = [e for e in erp.entries(INVOICE) if e.kind is Kind.CREDIT_MEMO]
    assert [memo.invoice for memo in memos] == [INVOICE]


def test_an_entry_with_no_invoice_reads_and_digests_as_one_recorded_before_it_had_the_field():
    recorded = {
        "id": "7",
        "kind": "payment",
        "amount": "68000",
        "period": "2026-10",
        "reason": "",
        "reverses": None,
    }
    assert Entry.model_validate(recorded).model_dump(mode="json") == recorded
