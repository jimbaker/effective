"""The paper's month on the scripted Odoo, for the suites that settle it: Bob's invoice and
payment, a gate holding Alice's policy, and settlements run as tasks, each by its own
executor, with the engine's clock held on the day Bob paid."""

import json
from collections.abc import Callable, Mapping
from contextlib import nullcontext
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID

from _clock import HeldClock
from _paper import OUTAGE, PAPER
from pydantic import TypeAdapter

from effective.api import Effect, call_tool
from effective.engines.sqlite import SqliteApp, SqliteLedger
from effective.handlers.durable import DurableHandler
from effective.keys import Segment
from effective.ledgerread import sqlite_payloads
from effective.parked import answer
from effective.permission import bindings
from examples.agentfirm.assembly import Policies, operations, register
from examples.agentfirm.cases import SLA_CAP, Case
from examples.agentfirm.erp.port import (
    Apply,
    Entry,
    ErpOp,
    ErpResult,
    Issue,
    Read,
    Receive,
    Refused,
    Statement,
)
from examples.agentfirm.erp.scripted import ScriptedOdoo
from examples.agentfirm.knowledge import NO_RULES, Pinned
from examples.agentfirm.manifest import Manifest
from examples.agentfirm.qtc.collect import Supervision
from examples.agentfirm.qtc.events import Remittance
from examples.agentfirm.settle import (
    Billed,
    Decided,
    Request,
    Settlement,
    SlaFiling,
    Undecided,
    settle_cash,
)
from examples.agentfirm.sla.authority import APPROVE_CREDIT
from examples.agentfirm.sla.claim import CREDIT, Claim
from examples.agentfirm.sla.posting import POSTED
from examples.agentfirm.world import World

ALICE, AGENT = "alice", "claims-agent"
CUSTOMER = SLA_CAP.invoice.customer
"""The ERP's partner the books are seeded with."""
BOB = Billed(
    id="INV-BOB-2026-09", issued=date(2026, 9, 1), due=date(2026, 10, 1), amount=10_000_000
)
PAID = Remittance(payment="PAY-BOB-70", amount=7_000_000, received=date(2026, 9, 28), advice="")
POLICIES = Policies(credit={ALICE: 5_000_000}, write_off={ALICE: 5_000_000})
"""Alice's limit: she approves a credit or a write-off up to $50,000."""
SUPERVISION = Supervision(
    ladder=("collections", "collections-lead"), grace_days=14, offer_days=3, watches=8
)


def filing(channel: str, claimed: int = 3_000_000, paid: bool = True) -> SlaFiling:
    return SlaFiling(
        invoice=BOB,
        contract=PAPER,
        telemetry=OUTAGE,
        claim=Claim(
            customer=PAPER.customer,
            service=PAPER.service,
            period=OUTAGE.period,
            invoice=BOB.id,
            channel=channel,
            claimed=claimed,
        ),
        claimant=f"run-{channel}",
        recipient="acct:bob-operating",
        remittance=PAID if paid else None,
    )


def settled_as(
    executor: str, bound: int = 3, remitted: int = 1, supervision: Supervision = SUPERVISION
) -> Settlement:
    """The process's settings for a settlement `executor` runs: the claims agent proposing,
    `bound` attempts, `remitted` remittances read, and its obligation supervised so."""
    return Settlement(
        executor=executor,
        proposer=AGENT,
        attempts=4,
        settlement_attempts=bound,
        supervision=supervision,
        remitted=remitted,
    )


@dataclass
class RejectingFirstApply:
    """The scripted Odoo, rejecting the first application of a memo whose key names `leg`."""

    inner: Any
    leg: str = "sla-memo:apply-credit"
    times: int = 1
    rejected: list[str] = field(default_factory=list)

    def perform(self, op: ErpOp, key: str) -> ErpResult:
        match op:
            case Apply() if self.leg in key and len(self.rejected) < self.times:
                self.rejected.append(key)
                return Refused(reason="the invoice is closed for the period")
            case _:
                return self.inner.perform(op, key)

    def entries(self, invoice: str) -> list[Entry]:
        return self.inner.entries(invoice)

    def residual(self, document: str) -> Decimal:
        return self.inner.residual(document)

    def keyed(self, invoice: str) -> int:
        return self.inner.keyed(invoice)


@dataclass
class Month:
    """The paper's books on the scripted Odoo, a gate with Alice's policy, and settlements
    run as tasks, each by its own executor."""

    sqlite_app: Callable[..., SqliteApp]
    layers: tuple[Any, ...] = ()
    """Op layers each settlement runs under, besides the gate."""
    rejecting: str | None = None
    """The key of the memo application the ERP rejects the first time, if any."""
    rejections: int = 1
    """How many of those applications it rejects."""
    models: Mapping[str, Any] = field(default_factory=dict)
    """The firm's model and its critic, as `World` takes them, for a resolution."""
    supervision: Supervision = SUPERVISION
    """How a resolution's obligation is supervised."""
    policies: Policies = POLICIES
    """Who approves the firm's credits and write-offs, and up to how much."""

    def __post_init__(self) -> None:
        self.clock = HeldClock(datetime(2026, 9, 28, tzinfo=UTC))
        """The engine's clock, held on the day Bob's payment arrived."""
        self.app = self.sqlite_app(":memory:", clock=self.clock)
        odoo = ScriptedOdoo.seeded([SLA_CAP]).erp()
        self.erp = (
            odoo
            if self.rejecting is None
            else RejectingFirstApply(odoo, self.rejecting, self.rejections)
        )
        self.issue(BOB)
        self.receive(PAID)

        self.decisions: list[dict[str, Any]] = []
        """What the scripted models decide, one answer a call, oldest first."""
        self.obligations_seen: list[int] = []
        """How many obligation revisions the ledger held as each decision was asked."""

        def decided(args: Mapping[str, Any]) -> dict[str, Any]:
            rows = self.app.conn.execute("SELECT kind FROM ledger WHERE kind = 'obligation'")
            self.obligations_seen.append(len(rows.fetchall()))
            return self.decisions.pop(0)

        self.world = World(
            erp=self.erp,
            operations=operations(self.app),
            tools={"decide": decided},
            **self.models,
        )

        def ledger(run: str) -> nullcontext[SqliteLedger]:
            return nullcontext(SqliteLedger(self.app.conn, run, self.app.write_lock))

        self.registered = lambda: register(
            self.app, ledger, self.world, self.policies, self.layers
        )
        gate = self.registered()

        def task(params: dict[str, Any], ctx: Any) -> Any:
            ledger = SqliteLedger(self.app.conn, str(ctx.task_id), self.app.write_lock)
            request, settlement = params["request"], Settlement.model_validate(params["as"])
            layers = (gate(settlement.executor), *self.layers)
            handler = DurableHandler(ctx, self.world.domain(), ledger=ledger, op_layers=layers)
            decide = models if params.get("decide") else None
            return handler.run(lambda: settle_cash(_request(request), settlement, decide))

        self.gate = gate
        self.app.register_task("settle")(task)
        self.app.register_task("inline")(lambda params, ctx: None)

    def collected(self) -> None:
        """Register the firm's own collector again, after a test registered another."""
        self.registered()

    def issue(self, invoice: Billed) -> None:
        self.erp.perform(
            Issue(
                document=invoice.id,
                customer=CUSTOMER,
                amount=Decimal(invoice.amount) / 100,
                date=invoice.issued.isoformat(),
                due=invoice.due.isoformat(),
                reason="the month's service",
            ),
            invoice.id,
        )

    def receive(self, remittance: Remittance) -> None:
        self.erp.perform(
            Receive(
                document=remittance.payment,
                customer=CUSTOMER,
                amount=Decimal(remittance.amount) / 100,
                date=remittance.received.isoformat(),
            ),
            remittance.payment,
        )

    def settle(
        self,
        request: Any,
        executor: str = "run-1",
        remitted: int = 1,
        decide: bool = False,
        bound: int = 3,
        max_attempts: int | None = None,
    ) -> UUID:
        """`request` settled by `executor` as a task; with `decide`, the scripted models'
        next decision runs in its attempt."""
        params = {
            "request": request.model_dump(mode="json"),
            "as": settled_as(executor, bound, remitted).model_dump(),
            "decide": decide,
        }
        task = self.app.spawn("settle", params, max_attempts)
        self.app.run_until_result(task)
        return task

    def resolve(self, case: Case, *, critic: bool = True, executor: str = "run-1") -> UUID:
        """`case` resolved by `executor` as a task, with the world's models deciding."""
        manifest = Manifest(
            case=case,
            books="paper",
            critic=critic,
            knowledge=Pinned(height=0, digest=NO_RULES.digest),
            code="tests",
            models={},
            settlement=settled_as(executor, supervision=self.supervision),
        )
        task = self.app.spawn("resolve", manifest.params())
        self.app.run_until_result(task)
        return task

    def inline(self, request: Any, executor: str, layers: tuple[Any, ...] = ()) -> Any:
        """A settlement run on this thread, in a task of its own, so it can run inside another
        settlement's op."""
        task = self.app.spawn("inline", {})
        settlement = settled_as(executor)
        ledger = SqliteLedger(self.app.conn, str(task), self.app.write_lock)
        handler = DurableHandler(
            self.app.context(task),
            self.world.domain(),
            ledger=ledger,
            op_layers=(self.gate(executor), *layers),
        )
        return handler.run(lambda: settle_cash(request, settlement))

    def decide(self, task: UUID, decision: str, approver: str = ALICE) -> None:
        (park,) = [p for p in self.app.parked() if p.task_id == task]
        effect = bindings(sqlite_payloads(self.app.conn, str(task)), park.wake_event)
        resolution = {
            "answers": {APPROVE_CREDIT: {"decision": decision, "effect": effect[APPROVE_CREDIT]}}
        }
        answer(self.app, park, resolution, by=Segment(approver))
        self.app.run_until_result(task)

    def result(self, task: UUID) -> Any:
        done = self.app.fetch_task_result(task)
        assert done is not None
        assert done.state == "completed", done
        return done.result

    def owed(self, invoice: str = BOB.id) -> Decimal:
        read = self.erp.perform(Read(invoice=invoice), "read")
        assert isinstance(read, Statement)
        return read.owed

    def endings(self) -> list[tuple[int, str]]:
        rows = self.app.conn.execute("SELECT payload FROM ledger WHERE kind = ?", (POSTED,))
        return [(json.loads(r[0])["generation"], json.loads(r[0])["ending"]) for r in rows]

    def credited(self) -> int:
        rows = self.app.conn.execute("SELECT count(*) FROM ledger WHERE kind = ?", (CREDIT,))
        return rows.fetchone()[0]


REQUEST: TypeAdapter[Request] = TypeAdapter(Request)
DECISION: TypeAdapter[Decided | Undecided] = TypeAdapter(Decided | Undecided)


def models() -> Effect[Decided | Undecided]:
    """The scripted models' decision, a durable step, so a resumed attempt reads the one it
    recorded."""
    return DECISION.validate_python((yield from call_tool("decide", {}, dict)))


def _request(params: dict[str, Any]) -> Request:
    return REQUEST.validate_python(params)
