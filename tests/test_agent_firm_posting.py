"""Posting an admitted credit in generations: once, resumed under its keys after a crash, posted
again in a new generation after a compensation with one net credit in the books, the compensated
generation fenced, and a generation whose compensation the port rejects left open. The ERP is the
scripted Odoo behind a wrapper that rejects or crashes the memo's first application."""

import json
from collections.abc import Callable, Generator
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import pytest

from effective.api import Effect
from effective.engines.sqlite import SqliteApp, SqliteLedger
from effective.handlers.durable import DurableHandler
from effective.layers import op_layer
from effective.ops import AppendLedgerRow, WorkflowOp
from examples.agent_firm.ar import key_of
from examples.agent_firm.cases import SLA_CAP
from examples.agent_firm.erp.odoo import OdooErp
from examples.agent_firm.erp.port import (
    Apply,
    Entry,
    ErpOp,
    ErpResult,
    Kind,
    PostMemo,
    Read,
    Refused,
    Reverse,
    Statement,
)
from examples.agent_firm.erp.scripted import ScriptedOdoo
from examples.agent_firm.sla.claim import Credit
from examples.agent_firm.sla.posting import (
    APPLY,
    GENERATION,
    MEMO,
    POSTED,
    CreditPosted,
    InFlight,
    Unposted,
    fact_of,
    posted,
)
from examples.agent_firm.world import World

INVOICE = SLA_CAP.invoice.id
CREDIT = Credit(
    customer="bob",
    service="managed-service",
    period="sep-2026",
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
"""The paper's $12,000 credit, admitted as the period's first revision."""


class Crashed(Exception):
    """The ERP's process died before it answered."""


@dataclass
class Faulty:
    """An ERP that rejects, or crashes on, the first application of a memo, and may reject every
    reversal."""

    inner: OdooErp
    reject_apply: bool = False
    crash_apply: bool = False
    reject_reversal: bool = False
    applied: list[str] = field(default_factory=list)

    def perform(self, op: ErpOp, key: str) -> ErpResult:
        match op:
            case Apply() if (self.reject_apply or self.crash_apply) and not self.applied:
                self.applied.append(key)
                if self.crash_apply:
                    raise Crashed(key)
                return Refused(reason="the invoice is closed for the period")
            case Reverse() if self.reject_reversal:
                return Refused(reason="the period is locked")
            case _:
                return self.inner.perform(op, key)

    def entries(self, invoice: str) -> list[Entry]:
        return self.inner.entries(invoice)

    def residual(self, document: str) -> Decimal:
        return self.inner.residual(document)

    def keyed(self, invoice: str) -> int:
        return self.inner.keyed(invoice)


@dataclass
class Books:
    sqlite_app: Callable[..., SqliteApp]
    erp: Faulty = field(default_factory=lambda: Faulty(ScriptedOdoo.seeded([SLA_CAP]).erp()))

    def __post_init__(self) -> None:
        self.app = self.sqlite_app(":memory:")
        self.world = World(erp=self.erp)
        self.runs = 0
        self.app.register_task("inline")(lambda params, ctx: None)

    def run(self, program: Callable[[], Effect[Any]]) -> Any:
        """`program` as a task of its own: the result, or `None` when the task failed."""
        name = f"p{self.runs}"
        self.runs += 1

        def task(params: dict[str, Any], ctx: Any) -> Any:
            ledger = SqliteLedger(self.app.conn, str(ctx.task_id), self.app.write_lock)
            return DurableHandler(ctx, self.world.domain(), ledger=ledger).run(program)

        self.app.register_task(name, default_max_attempts=1)(task)
        done = self.app.run_until_result(self.app.spawn(name, {}))
        assert done is not None
        return done.result if done.state == "completed" else None

    def post(self, executor: str = "run-1") -> Any:
        return self.run(lambda: posted(CREDIT, "2026-09-28", executor=executor))

    def inline(self, executor: str, layers: tuple[Any, ...] = ()) -> Any:
        """A posting by `executor` run on this thread, in a task of its own, so it can run inside
        another posting's call to the ERP."""
        task = self.app.spawn("inline", {})
        ledger = SqliteLedger(self.app.conn, str(task), self.app.write_lock)
        handler = DurableHandler(
            self.app.context(task), self.world.domain(), ledger=ledger, op_layers=layers
        )
        return handler.run(lambda: posted(CREDIT, "2026-09-28", executor=executor))

    def owed(self) -> Decimal:
        read = self.erp.inner.perform(Read(invoice=INVOICE), "read")
        assert isinstance(read, Statement)
        return read.owed

    def memos(self) -> list[Kind]:
        kinds = (Kind.CREDIT_MEMO, Kind.REVERSAL)
        return [entry.kind for entry in self.erp.entries(INVOICE) if entry.kind in kinds]

    def endings(self) -> list[dict[str, Any]]:
        rows = self.app.conn.execute("SELECT payload FROM ledger WHERE kind = ?", (POSTED,))
        return [json.loads(row[0]) for row in rows]


@pytest.fixture
def books(sqlite_app) -> Books:
    return Books(sqlite_app)


def test_a_credit_posts_once_however_often_it_is_posted(books):
    before = books.owed()
    first, again = (CreditPosted.model_validate(books.post()) for _ in range(2))
    assert first == again
    assert first.generation == 0
    assert books.owed() == before - Decimal(12000)
    assert books.memos() == [Kind.CREDIT_MEMO]


def test_a_posting_interrupted_resumes_in_its_generation_under_its_keys(sqlite_app):
    books = Books(sqlite_app, Faulty(ScriptedOdoo.seeded([SLA_CAP]).erp(), crash_apply=True))
    before = books.owed()
    assert books.post() is None, "the ERP crashed under the first attempt"
    assert books.endings() == []
    resumed = CreditPosted.model_validate(books.post())
    assert resumed.generation == 0
    assert books.owed() == before - Decimal(12000)
    assert books.memos() == [Kind.CREDIT_MEMO]


def test_a_compensated_posting_posts_again_in_a_new_generation_and_credits_once(sqlite_app):
    books = Books(sqlite_app, Faulty(ScriptedOdoo.seeded([SLA_CAP]).erp(), reject_apply=True))
    before = books.owed()
    compensated = Unposted.model_validate(books.post())
    assert (compensated.generation, compensated.rejected) == (0, APPLY)
    assert books.owed() == before
    again = CreditPosted.model_validate(books.post())
    assert again.generation == 1
    assert books.owed() == before - Decimal(12000)
    assert books.memos() == [Kind.CREDIT_MEMO, Kind.REVERSAL, Kind.CREDIT_MEMO]
    assert [(row["generation"], row["ending"]) for row in books.endings()] == [
        (0, "compensated"),
        (1, "completed"),
    ]


def test_a_compensated_generations_memo_key_is_fenced(sqlite_app):
    books = Books(sqlite_app, Faulty(ScriptedOdoo.seeded([SLA_CAP]).erp(), reject_apply=True))
    books.post()
    memo = PostMemo(invoice=INVOICE, amount=Decimal(12000), date="2026-09-28", reason="x")
    match books.erp.inner.perform(memo, key_of(fact_of(CREDIT, 0, MEMO))):
        case Refused(reason=reason):
            assert reason == "the key names a reversed move"
        case unexpected:
            pytest.fail(repr(unexpected))


def test_a_compensation_the_port_rejects_leaves_its_generation_open_to_resume(sqlite_app):
    """The memo's application and then its reversal are rejected: the run fails with no ending
    recorded and the memo standing. Once the port accepts the application, the next posting
    resumes the same generation under the same keys, and the memo it posted is the one
    applied."""
    erp = Faulty(ScriptedOdoo.seeded([SLA_CAP]).erp(), reject_apply=True, reject_reversal=True)
    books = Books(sqlite_app, erp)
    before = books.owed()
    assert books.post() is None
    assert books.endings() == []
    assert (books.memos(), books.owed()) == ([Kind.CREDIT_MEMO], before)
    resumed = CreditPosted.model_validate(books.post())
    assert resumed.generation == 0
    assert (books.memos(), books.owed()) == ([Kind.CREDIT_MEMO], before - Decimal(12000))


class Interleaving:
    """A transport that runs `inside` once, as the reversal of a memo is loaded, before the load
    goes through."""

    def __init__(self, inner: Any, inside: Callable[[], Any]) -> None:
        self.inner, self.inside, self.answered = inner, inside, []

    def call(self, model: str, method: str, *args: Any, **kwargs: Any) -> Any:
        if not self.answered and (model, method) == ("account.move", "load"):
            fields, rows = args[0], args[1]
            if rows[0][fields.index("reversed_entry_id/.id")]:
                self.answered.append(self.inside())
        return self.inner.call(model, method, *args, **kwargs)


def test_a_second_executor_cannot_post_inside_a_generations_reversal(sqlite_app):
    """Run 1's application is rejected, and as it reverses its memo run 2 posts the same credit:
    run 2 finds the generation held and posts nothing, run 1 records the compensation, and run
    2's next posting opens a generation of its own. The books carry one net credit."""
    books = Books(sqlite_app, Faulty(ScriptedOdoo.seeded([SLA_CAP]).erp(), reject_apply=True))
    before = books.owed()
    erp = books.erp.inner
    erp.transport = Interleaving(erp.transport, lambda: books.inline("run-2"))
    first = Unposted.model_validate(books.post("run-1"))
    assert first.generation == 0
    assert erp.transport.answered == [InFlight(generation=0, executor="run-1").model_dump()]
    again = CreditPosted.model_validate(books.post("run-2"))
    assert again.generation == 1
    assert books.owed() == before - Decimal(12000)
    assert books.memos() == [Kind.CREDIT_MEMO, Kind.REVERSAL, Kind.CREDIT_MEMO]


def test_an_open_generation_waits_for_its_own_executor(sqlite_app):
    books = Books(sqlite_app, Faulty(ScriptedOdoo.seeded([SLA_CAP]).erp(), crash_apply=True))
    assert books.post("run-1") is None
    assert InFlight.model_validate(books.post("run-2")) == InFlight(generation=0, executor="run-1")
    assert CreditPosted.model_validate(books.post("run-1")).generation == 0
    assert CreditPosted.model_validate(books.post("run-2")).generation == 0


def test_a_caller_that_loses_the_claim_to_a_finished_executor_answers_its_memo(books):
    """Run 2 reads no ending, and before it claims the generation, run 1 claims it and posts:
    run 2 finds the generation held, reads its ending, and answers with run 1's memo."""
    ran: list[Any] = []

    @op_layer
    def first_to_claim(op: WorkflowOp) -> Generator[WorkflowOp, Any, Any]:
        match op:
            case AppendLedgerRow(row=row) if row.kind == GENERATION and not ran:
                ran.append(books.inline("run-1"))
            case _:
                pass
        return (yield op)

    lost = CreditPosted.model_validate(books.inline("run-2", (first_to_claim,)))
    assert lost == CreditPosted.model_validate(ran[0])
    assert books.memos() == [Kind.CREDIT_MEMO]
