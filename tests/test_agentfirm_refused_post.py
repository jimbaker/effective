"""A credit memo whose post the ERP refuses while an earlier delivery of it may still land, on both
engines: what the settlement does with whatever it finds under the memo's key. The ERP is the
scripted Odoo behind a wrapper that refuses the first post of a memo, after acting on the books.

| under the key                       | the settlement                                     |
|-------------------------------------|----------------------------------------------------|
| nothing                             | is compensated, and a later delivery lands nothing |
| a draft of the memo                 | posts it and applies it                            |
| the memo, standing                  | applies it                                         |
| the memo, reversed                  | fails, its generation or round open; the discount, |
|                                     | whose key is its invoice's, is refused             |
| an entry that is not the memo asked | fails, and leaves the entry as it is               |
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal
from itertools import count
from typing import Any
from uuid import uuid4

import pytest
from _conformance import Fault, FaultPosition
from _odoo import fresh_round

from effective.api import Effect
from examples.agentfirm.ar import REMIND, MemoInDoubt, Round, settle, standing
from examples.agentfirm.cases import SLA_CAP, DiscountTerm
from examples.agentfirm.erp.odoo import OdooErp
from examples.agentfirm.erp.port import (
    Entry,
    ErpOp,
    ErpResult,
    Kind,
    PostMemo,
    Refused,
    Reverse,
    Unknown,
)
from examples.agentfirm.erp.scripted import ScriptedOdoo
from examples.agentfirm.qtc.events import Remittance
from examples.agentfirm.settle import Billed, EarlyPaymentDiscount, _discount
from examples.agentfirm.sla.claim import Credit
from examples.agentfirm.sla.posting import admitting, posted
from examples.agentfirm.world import World

INVOICE = SLA_CAP.invoice.id
DAY = "2026-09-28"
CREDITED = Decimal(12000)
LOCKED = Refused(reason="the period is locked")

type Meanwhile = Callable[["Refusing", PostMemo, str], None]


@dataclass
class Refusing:
    """An ERP that refuses the first post of a memo, once `meanwhile` has acted on the books as an
    earlier delivery of that post, or a clerk, would."""

    meanwhile: Meanwhile
    odoo: ScriptedOdoo = field(default_factory=lambda: ScriptedOdoo.seeded([SLA_CAP]))
    refused: list[tuple[PostMemo, str]] = field(default_factory=list)

    left: list[Kind] = field(default_factory=list)
    """The firm's entries when the post was refused."""
    transport: Any = None

    @property
    def inner(self) -> OdooErp:
        return OdooErp(self.transport or self.odoo, self.odoo.documents)

    def perform(self, op: ErpOp, key: str) -> ErpResult:
        if isinstance(op, PostMemo) and not self.refused:
            self.refused.append((op, key))
            self.meanwhile(self, op, key)
            self.left = self.kinds()
            return LOCKED
        return self.inner.perform(op, key)

    def late(self) -> ErpResult:
        """The refused post's earlier delivery, landing now."""
        return self.inner.perform(*self.refused[0])

    def entries(self, invoice: str) -> list[Entry]:
        return self.inner.entries(invoice)

    def residual(self, document: str) -> Decimal:
        return self.inner.residual(document)

    def keyed(self, invoice: str) -> int:
        return self.inner.keyed(invoice)

    def kinds(self) -> list[Kind]:
        firm = (Kind.CREDIT_MEMO, Kind.REVERSAL)
        return [entry.kind for entry in self.entries(INVOICE) if entry.kind in firm]


def _nothing(erp: Refusing, memo: PostMemo, key: str) -> None:
    pass


def _landed(erp: Refusing, memo: PostMemo, key: str) -> str:
    erp.inner.perform(memo, key)
    (entry,) = [e for e in erp.entries(INVOICE) if e.kind is Kind.CREDIT_MEMO]
    return entry.id


def _standing(erp: Refusing, memo: PostMemo, key: str) -> None:
    _landed(erp, memo, key)


def _draft(erp: Refusing, memo: PostMemo, key: str) -> None:
    erp.odoo.moves[int(_landed(erp, memo, key))].state = "draft"


def _reversed(erp: Refusing, memo: PostMemo, key: str) -> None:
    undo = Reverse(entry=_landed(erp, memo, key), reason="reversed by a clerk")
    erp.inner.perform(undo, f"clerk-{uuid4()}")


def _edited(erp: Refusing, memo: PostMemo, key: str) -> None:
    other = memo.model_copy(update={"amount": memo.amount / 2})
    erp.inner.perform(other, key)


def _edited_draft(erp: Refusing, memo: PostMemo, key: str) -> None:
    other = memo.model_copy(update={"amount": memo.amount / 2})
    erp.odoo.moves[int(_landed(erp, other, key))].state = "draft"


@dataclass
class Settling:
    """One way the firm credits `SLA_CAP`, on an engine: a posting in generations, or a settlement
    in rounds."""

    backend: Any
    erp: Refusing
    run: Callable[[], Effect[Any]]
    again: Callable[[], Effect[Any]]
    last: Any = None

    def task(self, program: Callable[[], Effect[Any]], fault: Fault | None = None) -> Any:
        name = f"refused-{uuid4().hex[:8]}"
        tools = {"notify": lambda _: {"ok": True}, REMIND: lambda _: {"ok": True}}
        domain = World(erp=self.erp, tools=tools).domain()
        self.backend.register(name, lambda _: program(), domain, fault or Fault(), ())
        self.last = self.backend.spawn(name, name)
        return self.backend.run_until_result(self.last)

    def attempts(self) -> int:
        """The attempts the last task took."""
        return self.backend.task_attempts(self.last)


def _posting(backend: Any, erp: Refusing) -> Settling:
    credit = Credit(
        customer="bob",
        service="managed-service",
        period=f"sep-2026-{uuid4().hex[:8]}",
        invoice=INVOICE,
        channel="deduction",
        revision=1,
        amount=1_200_000,
        granted=1_200_000,
        entitled=1_200_000,
        contract="sha256-contract",
        recipient="acct:bob-operating",
        proposed_by="claims-agent",
        claimant="run-1",
    )
    settling = Settling(
        backend,
        erp,
        lambda: posted(credit, executor="run-1", token="run-1"),
        lambda: posted(credit, executor="run-2", token="run-2"),
    )
    assert settling.task(lambda: admitting(DAY)(credit)).state == "completed"
    return settling


def _round(backend: Any, erp: Refusing) -> Settling:
    round = fresh_round()

    def again() -> Effect[Any]:
        held = yield from standing(SLA_CAP, round.books)
        if held.round.number == round.number:
            return None
        return (yield from settle(SLA_CAP, CREDITED, "r", Round(round.books, held.round.number))())

    return Settling(backend, erp, settle(SLA_CAP, CREDITED, "r", round), again)


SETTLINGS = {"posting": _posting, "round": _round}


@pytest.fixture(params=SETTLINGS)
def settling(request, backend) -> Callable[[Meanwhile], Settling]:
    return lambda meanwhile: SETTLINGS[request.param](backend, Refusing(meanwhile))


@pytest.mark.adversarial
def test_a_refused_posts_earlier_delivery_lands_nothing_once_it_is_compensated(settling):
    """The credit posts again in a new generation or round; the delivery of its first post lands
    last. One memo stands for one credit."""
    firm = settling(_nothing)
    assert firm.task(firm.run).state == "completed"
    assert firm.task(firm.again).state == "completed"
    late = firm.erp.late()
    assert firm.erp.kinds() == [Kind.CREDIT_MEMO]
    assert isinstance(late, Refused)


@pytest.mark.adversarial
@pytest.mark.parametrize("meanwhile", [_standing, _draft], ids=["standing", "a-draft"])
def test_a_refused_posts_memo_found_under_its_key_is_applied(settling, meanwhile):
    firm = settling(meanwhile)
    before = firm.erp.residual(INVOICE)
    assert firm.task(firm.run).state == "completed"
    (memo,) = [e for e in firm.erp.entries(INVOICE) if e.kind is Kind.CREDIT_MEMO]
    assert firm.erp.residual(memo.id) == 0
    assert before - firm.erp.residual(INVOICE) >= CREDITED
    firm.task(firm.again)
    assert firm.erp.kinds() == [Kind.CREDIT_MEMO]


@dataclass
class Unanswering:
    """A transport that answers no post of a draft, `unanswered` times."""

    inner: Any
    unanswered: int

    def call(self, model: str, method: str, *args: Any, **kwargs: Any) -> Any:
        if self.unanswered and (model, method) == ("account.move", "action_post"):
            self.unanswered -= 1
            raise Unknown("no answer")
        return self.inner.call(model, method, *args, **kwargs)


@pytest.mark.adversarial
def test_a_retire_the_erp_does_not_answer_is_asked_again(settling):
    """The memo's draft under the key does not post at the first retire: the attempt fails, the
    task's retry retires the key again, and the memo lands in its generation or round."""

    def meanwhile(erp: Refusing, memo: PostMemo, key: str) -> None:
        _draft(erp, memo, key)
        erp.transport = Unanswering(erp.odoo, 1)

    firm = settling(meanwhile)
    assert firm.task(firm.run).state == "completed"
    assert firm.erp.transport.unanswered == 0
    firm.task(firm.again)
    assert firm.erp.kinds() == [Kind.CREDIT_MEMO]


@pytest.mark.adversarial
@pytest.mark.parametrize("position", list(FaultPosition))
@pytest.mark.parametrize("meanwhile", [_nothing, _standing, _draft])
def test_a_crash_anywhere_in_a_refused_post_leaves_one_memo(settling, meanwhile, position):
    """The worker dies at each op of the run that met the refusal, the retire among them. The run
    and the next between them leave one memo, applied, and the first post's delivery lands none."""
    for k in count(1):
        firm, fault = settling(meanwhile), Fault(k=k, position=position)
        assert firm.task(firm.run, fault).state == "completed", k
        if not fault.fired:
            break
        assert firm.task(firm.again).state == "completed", k
        firm.erp.late()
        assert firm.erp.kinds() == [Kind.CREDIT_MEMO], k
        (memo,) = [e for e in firm.erp.entries(INVOICE) if e.kind is Kind.CREDIT_MEMO]
        assert firm.erp.residual(memo.id) == 0, k
    assert k > 1


@pytest.mark.adversarial
@pytest.mark.parametrize(
    "meanwhile",
    [_reversed, _edited, _edited_draft],
    ids=["reversed", "another-amount", "a-draft-of-another-amount"],
)
def test_a_refused_post_whose_key_names_another_outcome_is_left_open(settling, meanwhile):
    """The run fails on its first attempt, the refusal being on record, and records no ending; a
    later run posts nothing."""
    firm = settling(meanwhile)
    done = firm.task(firm.run)
    assert (firm.backend.failure_kind(done), firm.attempts()) == ("MemoInDoubt", 1)
    assert firm.erp.kinds() == firm.erp.left
    firm.task(firm.again)
    assert firm.erp.kinds() == firm.erp.left


@pytest.mark.adversarial
@pytest.mark.parametrize(
    ("meanwhile", "answer", "kinds"),
    [
        (_nothing, {"discount": 0, "discount_refused": LOCKED.reason}, []),
        (_standing, {"discount": 40_000, "unapplied": 0}, [Kind.CREDIT_MEMO]),
        (_draft, {"discount": 40_000, "unapplied": 0}, [Kind.CREDIT_MEMO]),
        (
            _reversed,
            {"discount": 0, "discount_refused": "the discount was reversed"},
            [Kind.CREDIT_MEMO, Kind.REVERSAL],
        ),
        (_edited, MemoInDoubt.__name__, [Kind.CREDIT_MEMO]),
        (_edited_draft, MemoInDoubt.__name__, []),
    ],
    ids=["nothing", "standing", "a-draft", "reversed", "another", "a-draft-of-another"],
)
def test_a_refused_discount_answers_what_its_key_names(backend, meanwhile, answer, kinds):
    """An invoice earns its discount once: a discount reversed before now is refused, and one the
    ERP refused can land no more."""
    issued = date(2026, 9, 1)
    request = EarlyPaymentDiscount(
        invoice=Billed(id=INVOICE, issued=issued, due=date(2026, 10, 1), amount=2_000_000),
        remittance=Remittance(payment="PMT-9", amount=1_960_000, received=issued, advice=""),
        term=DiscountTerm(percent=2, days=10),
    )
    erp = Refusing(meanwhile)
    tag = uuid4().hex[:8]
    backend.register(tag, lambda _: _discount(request), World(erp=erp).domain(), Fault(), ())
    done = backend.run_until_result(backend.spawn(tag, tag))
    late = erp.late()
    assert (done.result if done.state == "completed" else backend.failure_kind(done)) == answer
    assert erp.kinds() == kinds
    assert isinstance(late, Refused) == (meanwhile not in (_standing, _draft))
