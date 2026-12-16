"""Posting an admitted credit in generations: once, resumed under its keys after a crash, posted
again in a new generation after a compensation with one net credit in the books, the compensated
generation fenced, and a generation whose compensation the port rejects left open; a plan changed
since the credit's approval, and a credit no row admits, are refused before any leg. The ERP is
the scripted Odoo behind a wrapper that rejects or crashes the memo's first application."""

import json
from collections.abc import Callable, Generator
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

import pytest

from effective.api import Effect, claim_ledger
from effective.domain import CallTool
from effective.engines.sqlite import SqliteApp, SqliteLedger
from effective.handlers.durable import DurableHandler
from effective.layers import op_layer
from effective.ops import AppendLedgerRow, LedgerRow, Step, WorkflowOp
from examples.agentfirm.ar import Planned, key_of
from examples.agentfirm.cases import SLA_CAP
from examples.agentfirm.erp.odoo import OdooErp
from examples.agentfirm.erp.port import (
    Apply,
    Entry,
    ErpOp,
    ErpResult,
    Kind,
    PostMemo,
    Read,
    Receive,
    Refused,
    Reverse,
    Statement,
    Unapply,
)
from examples.agentfirm.erp.scripted import ScriptedOdoo
from examples.agentfirm.sla import posting
from examples.agentfirm.sla.claim import Credit
from examples.agentfirm.sla.posting import (
    APPLY,
    GENERATION,
    MEMO,
    POSTED,
    CreditPosted,
    InFlight,
    Unposted,
    admitting,
    fact_of,
    generation_of,
    plan_of,
    posted,
)
from examples.agentfirm.world import World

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
DAY = "2026-09-28"
"""The day Bob paid, which the credit's approved plan posts it on."""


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
    admitted: bool = True
    """Whether the credit's row is claimed, with the plan that posts it on the day Bob paid."""

    def __post_init__(self) -> None:
        self.app = self.sqlite_app(":memory:")
        self.world = World(erp=self.erp)
        self.runs = 0
        self.app.register_task("inline")(lambda params, ctx: None)
        self.failures: list[Any] = []
        if self.admitted:
            assert self.run(lambda: admitting(DAY)(CREDIT)) is not None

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
        if done.state != "completed":
            self.failures.append(done.failure)
            return None
        return done.result

    def post(self, executor: str = "run-1", token: str | None = None) -> Any:
        """A posting by the invocation `token` names, under `executor`, in a task of its own; the
        token defaults to the executor's name, and a call passing an earlier call's token is that
        invocation's retry."""
        return self.run(lambda: posted(CREDIT, executor=executor, token=token or executor))

    def inline(self, executor: str, layers: tuple[Any, ...] = ()) -> Any:
        """A posting by `executor`'s own invocation run on this thread, in a task of its own, so it
        can run inside another posting's call to the ERP."""
        task = self.app.spawn("inline", {})
        ledger = SqliteLedger(self.app.conn, str(task), self.app.write_lock)
        handler = DurableHandler(
            self.app.context(task), self.world.domain(), ledger=ledger, op_layers=layers
        )
        return handler.run(lambda: posted(CREDIT, executor=executor, token=executor))

    def owed(self) -> Decimal:
        read = self.erp.inner.perform(Read(invoice=INVOICE), "read")
        assert isinstance(read, Statement)
        return read.owed

    def memos(self) -> list[Kind]:
        kinds = (Kind.CREDIT_MEMO, Kind.REVERSAL)
        return [entry.kind for entry in self.erp.entries(INVOICE) if entry.kind in kinds]

    def endings(self) -> list[dict[str, Any]]:
        return self.rows(POSTED)

    def rows(self, kind: str) -> list[dict[str, Any]]:
        found = self.app.conn.execute("SELECT payload FROM ledger WHERE kind = ?", (kind,))
        return [json.loads(row[0]) for row in found]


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


def test_an_application_refused_for_another_reason_is_undone_though_nothing_is_owed(sqlite_app):
    """The period is closed, and the invoice is paid: only an ERP with nothing to match leaves the
    memo standing."""
    erp = ScriptedOdoo.seeded([SLA_CAP]).erp()
    paid = Receive(
        document="PAY-2", customer=SLA_CAP.invoice.customer, amount=SLA_CAP.gap, date=DAY
    )
    erp.perform(paid, "late")
    for at, payment in enumerate((SLA_CAP.payment.id, paid.document)):
        erp.perform(Apply(entry=payment, invoice=INVOICE), f"apply-{at}")
    assert erp.residual(INVOICE) == 0
    books = Books(sqlite_app, erp=Faulty(erp, reject_apply=True))
    undone = Unposted.model_validate(books.run(lambda: posted(CREDIT, executor="a", token="a")))
    assert undone.reason == "the invoice is closed for the period"
    stands = books.run(lambda: posted(CREDIT, executor="a", token="b"))
    assert CreditPosted.model_validate(stands).unapplied == CREDIT.amount


def test_a_compensated_generations_memo_key_is_fenced(sqlite_app):
    books = Books(sqlite_app, Faulty(ScriptedOdoo.seeded([SLA_CAP]).erp(), reject_apply=True))
    books.post()
    memo = PostMemo(invoice=INVOICE, amount=Decimal(12000), date=DAY, reason="x")
    match books.erp.inner.perform(memo, key_of(fact_of(CREDIT, 0, MEMO))):
        case Refused(reason=reason):
            assert reason == "the key names a reversed move"
        case unexpected:
            pytest.fail(repr(unexpected))


def test_a_compensation_the_port_rejects_fails_its_task_with_the_generation_open(sqlite_app):
    """The memo's application and then its reversal are rejected. The refusal is on record, so a
    retry would replay it though the port would now accept the reversal: the task fails on that
    attempt, with the memo standing and no ending. A later invocation finds the generation held."""
    erp = Faulty(ScriptedOdoo.seeded([SLA_CAP]).erp(), reject_apply=True, reject_reversal=True)
    books = Books(sqlite_app, erp)
    before, attempts = books.owed(), list[int]()

    def task(params: dict[str, Any], ctx: Any) -> Any:
        attempts.append(len(attempts))
        erp.reject_reversal = not attempts[1:]
        ledger = SqliteLedger(books.app.conn, str(ctx.task_id), books.app.write_lock)
        handler = DurableHandler(ctx, books.world.domain(), ledger=ledger)
        return handler.run(lambda: posted(CREDIT, executor="run-1", token="run-1"))

    books.app.register_task("posting", default_max_attempts=3)(task)
    done = books.app.run_until_result(books.app.spawn("posting", {}))
    assert done is not None
    assert done.state == "failed"
    assert done.failure is not None
    assert done.failure.kind == "UndoRejected"
    assert attempts == [0]
    assert books.endings() == []
    assert (books.memos(), books.owed()) == ([Kind.CREDIT_MEMO], before)
    assert books.post(executor="run-2") == {"generation": 0, "executor": "run-1"}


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


@pytest.mark.parametrize("executor", ["run-1", "run-2"], ids=["same-executor", "another-executor"])
def test_an_open_generation_waits_for_the_invocation_that_claimed_it(sqlite_app, executor):
    """Run 1's posting crashes inside its generation. Another invocation, under run 1's executor
    or another, finds the generation held and posts nothing; run 1's retry resumes it."""
    books = Books(sqlite_app, Faulty(ScriptedOdoo.seeded([SLA_CAP]).erp(), crash_apply=True))
    assert books.post("run-1", token="first") is None
    held = InFlight.model_validate(books.post(executor, token="second"))
    assert held == InFlight(generation=0, executor="run-1")
    assert CreditPosted.model_validate(books.post("run-1", token="first")).generation == 0
    assert CreditPosted.model_validate(books.post(executor, token="second")).generation == 0


def test_an_open_generation_claimed_with_no_token_is_left_to_a_person(books):
    """A generation open on the ledger names its executor and no invocation's token, as one claimed
    before generations were held by token does: no posting of the credit runs, its executor's
    included, and the refusal names the generation."""
    before = books.owed()
    untokened = LedgerRow(
        event_id=generation_of(CREDIT, 0),
        kind=GENERATION,
        credit=CREDIT.digest,
        generation=0,
        executor="run-1",
    )
    books.run(lambda: claim_ledger(untokened))
    assert books.post("run-1") is None
    assert [failure.kind for failure in books.failures] == ["Untokened"]
    assert (books.memos(), books.owed()) == ([], before)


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


def redated(plan: list[Planned]) -> list[Planned]:
    """The memo dated two days after the day the plan was approved with."""
    act = plan[0].act.model_copy(update={"args": plan[0].act.args | {"date": "2026-09-30"}})
    return [plan[0].model_copy(update={"act": act}), *plan[1:]]


def unapplied(plan: list[Planned]) -> list[Planned]:
    """The memo posted and never applied to the invoice."""
    return [leg for leg in plan if leg.name != APPLY]


def unreversed(plan: list[Planned]) -> list[Planned]:
    """The memo left standing when its application is rejected."""
    return [leg.model_copy(update={"undo": None}) if leg.name == MEMO else leg for leg in plan]


@pytest.mark.parametrize("changed", [redated, unapplied, unreversed])
def test_a_plan_changed_since_its_approval_is_refused_before_any_leg(books, changed, monkeypatch):
    """The credit's row approved the plan that posts it on the day Bob paid; the code now plans
    another posting date, other legs or another compensation."""
    before = books.owed()
    monkeypatch.setattr(posting, "plan_of", lambda credit, day: changed(plan_of(credit, day)))
    assert books.post() is None
    assert [failure.kind for failure in books.failures] == ["Replanned"]
    assert (books.memos(), books.owed(), books.rows(GENERATION)) == ([], before, [])


@pytest.mark.parametrize(
    ("admitted", "posted_first"),
    [(False, False), (True, False), (True, True)],
    ids=["no-row", "another-credits-row", "after-its-posting"],
)
def test_a_credit_its_revisions_row_does_not_hold_is_not_posted(
    sqlite_app, admitted, posted_first
):
    """The revision's row is missing, or holds the credit another run proposed, whether or not
    that credit's posting completed."""
    books = Books(sqlite_app, admitted=admitted)
    if posted_first:
        assert books.post() is not None
    memos, owed, generations = books.memos(), books.owed(), books.rows(GENERATION)
    other = CREDIT.model_copy(update={"claimant": "run-2"})
    assert books.run(lambda: posted(other, executor="run-2", token="run-2")) is None
    assert [failure.kind for failure in books.failures] == ["Unadmitted"]
    assert (books.memos(), books.owed(), books.rows(GENERATION)) == (memos, owed, generations)


def test_the_unapply_a_plan_holds_undoes_the_application_of_the_generation_running_it():
    """The application is the plan's last leg, so the saga never reaches its undo; the plan still
    holds it, keyed by reference, and the generation running it fills in its own key."""
    (_, apply) = posting._legs(plan_of(CREDIT, DAY), CREDIT, 3)
    assert apply.undo is not None
    sending = apply.undo({MEMO: "MEMO-1", APPLY: None})
    match next(sending):
        case Step(op=CallTool(args=args)):
            sending.close()
        case unexpected:
            pytest.fail(repr(unexpected))
    assert Unapply.model_validate(args).undoes == key_of(fact_of(CREDIT, 3, APPLY))


def test_a_posting_recorded_before_its_residual_was_kept_is_still_complete():
    assert posting._answer(2, {"ending": "completed", "memo": "13"}) == posting.CreditPosted(
        memo="13", generation=2, unapplied=0
    )
