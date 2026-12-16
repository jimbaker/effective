"""Resolve one accounts-receivable case, on a scripted Odoo or on Odoo Community.

    uv run python -m examples.agentfirm sla-cap
    uv run python -m examples.agentfirm sla-cap --odoo     # against `just odoo-up`
    uv run python -m examples.agentfirm config show sla-cap --no-critic

The run is stood up by a config, `FIRM`: the case, whether the critic is engaged, the books, the
model behind each role, who approves, the budget, and the Odoo password as a `SecretRef`, which
the transport resolves at each call. Each flag is one more layer over it (`effective.cli`), and
the run admits the config's digest with its manifest.

The settlement applies the payment and records what is still owed before any model is asked; the
firm's model proposes the credit the customer deducted and a critic reads the contract and revises
it, which the approver reads as evidence; the contract computes the credit, which parks until a
controller approves it, then posts and is applied; and the obligation's collector is enqueued. A
script answers every model call and the approval, so the run needs no keys.

| case       | what the run does                                             |
|------------|---------------------------------------------------------------|
| `clean`    | applies the payment, and asks nobody                          |
| `discount` | credits the $400 early-payment discount the contract allows   |
| `sla-cap`  | credits $12,000 of the $30,000 deducted: the contract's grant |
"""

import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from decimal import Decimal
from functools import partial
from pathlib import Path
from random import choices
from string import ascii_lowercase
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, field_validator

from effective import Usage
from effective import config as cfg
from effective.cli import configurable, configured
from effective.command import run as written
from effective.config.secrets import Credentials, SecretRef
from effective.engines.sqlite import SqliteApp, SqliteLedger
from effective.keys import Segment
from effective.ledgerread import sqlite_payloads
from effective.parked import answer
from effective.permission import ASKED, bindings

from .ar import REMIND, Round
from .assembly import Policies, operations, register
from .cases import CASES, Case
from .engage import CritiqueWire, Proposal, Verdict
from .erp.odoo import ODOO_PASSWORD, OdooErp, XmlRpc, environ_credentials, seed
from .erp.port import Erp
from .knowledge import Pinned
from .manifest import Manifest, head
from .qtc.collect import Supervision
from .settle import Settlement
from .world import World, scripted

PROPOSER, CONTROLLER = Segment("ar-clerk"), Segment("controller")
APPROVERS = frozenset({CONTROLLER})
"""Who may approve a settlement in this script."""
MAIN = Round("main")
"""The first round of the scripted books, which each run opens afresh."""
LIMIT = 5_000_000
"""Up to how much, in cents, each approver may approve a credit or a write-off."""
SUPERVISION = Supervision(
    ladder=("collections", "collections-lead"), grace_days=14, offer_days=3, watches=8
)
"""How the obligation a settlement leaves owed is supervised."""

CODE = "examples.agentfirm"
"""The code a run of this script is admitted under."""

CRITIQUES = {
    "sla-cap": CritiqueWire(
        verdict=Verdict.REVISE,
        credit=Decimal(12000),
        cites=["MSA-BOB"],
        reason="5.1 and 5.2: 25% and 5% of the $40,000 covered fee, not 30% of the whole fee",
    ),
    "discount": CritiqueWire(
        verdict=Verdict.ACCEPT,
        credit=Decimal(400),
        cites=["MSA-FRANK"],
        reason="2/10 net 30, and the payment arrived on day 7",
    ),
}
"""What the critic finds in each case's contract."""


def deducted(case: Case) -> Proposal:
    """The firm's proposal: credit what the customer deducted, on the documents the case holds."""
    cites = tuple(document.id for document in case.documents)
    return Proposal(credit=case.gap, rationale="the customer's deduction", cites=cites)


FIRM = cfg.union(
    cfg.given("case", "sla-cap"),
    cfg.given("critic", True),
    cfg.given("erp", "scripted"),
    cfg.given("models.proposer", "scripted"),
    cfg.given("models.critic", "scripted"),
    cfg.given("approvers", [str(CONTROLLER)]),
    cfg.given("budget", None, cfg.optional(cfg.FLOAT)),
    cfg.given("odoo.url", "http://127.0.0.1:18069"),
    cfg.given("odoo.db", "spike"),
    cfg.given("odoo.user", "admin"),
    cfg.given("odoo.password", ODOO_PASSWORD),
)
"""What stands a run of this script up, before any flag."""

NO_CRITIC = cfg.over(FIRM, cfg.given("critic", False), layer="no-critic")
"""The firm without its critic: its models decide the whole deduction, and the contract still
grants $12,000."""


class UnknownCase(ValueError):
    """A case the script holds no documents for."""

    def __init__(self, case: str) -> None:
        super().__init__(case)
        self.case = case

    def __str__(self) -> str:
        return f"{self.case!r} is not one of {', '.join(sorted(CASES))}"


class Models(BaseModel):
    """The model behind each role. This script answers both from a script, so it runs no other."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    proposer: Literal["scripted"]
    critic: Literal["scripted"]


class Odoo(BaseModel):
    """The Odoo server the books are kept on, defaulting to the pod `just odoo-up` starts. Odoo
    serves its API at the origin's root, so a path on the URL is dropped."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    url: str
    db: str
    user: str
    password: SecretRef


class FirmConfig(BaseModel):
    """`FIRM` resolved: what one run is stood up with."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    case: str
    critic: bool
    erp: Literal["scripted", "odoo"]
    models: Models
    approvers: list[str]
    budget: float | None
    odoo: Odoo

    @field_validator("case")
    @classmethod
    def _known(cls, case: str) -> str:
        if case not in CASES:
            raise UnknownCase(case)
        return case


def books(
    case: Case, odoo: Odoo | None, credentials: Credentials = environ_credentials
) -> tuple[Erp, Round]:
    """The run's books, and the first round of them. A live Odoo keeps every run's keys under one
    case's ids, so each run on it opens books of its own."""
    if odoo is None:
        return scripted(), MAIN
    transport = XmlRpc(odoo.url, odoo.db, odoo.user, credentials, odoo.password)
    tag = "".join(choices(ascii_lowercase, k=8))
    return OdooErp(transport, seed(transport, [case], tag), tag), Round(tag)


def run(
    admit: Callable[[Pinned], Manifest],
    world: World,
    kept_in: str,
    db: Path,
    rulers: Sequence[Segment] = (CONTROLLER,),
    *,
    approvers: frozenset[Segment] = APPROVERS,
    run_id: str | None = None,
) -> Any:
    """Resolve what `admit` admits at the head of the firm's knowledge kept in the books
    `kept_in`, durably on SQLite, through the firm's tasks (`assembly`), answering each approval
    park as the next of `rulers`, whom the gate admits when they are among `approvers`. The run
    is spawned under the v1 contract, so its tape records each model call's usage; `run_id`
    names it and the settlement's executor, a fresh id by default."""
    app = SqliteApp(str(db))
    run_id = run_id or str(uuid4())
    pinned = head(SqliteLedger(app.conn, None, app.write_lock).read, kept_in)
    manifest = admit(pinned).model_copy(update={"settlement": settled_as(run_id)})
    world.operations = {**world.operations, **operations(app)}
    limits = {str(ruler): LIMIT for ruler in approvers}

    def ledger(run: str) -> AbstractContextManager[SqliteLedger]:
        return nullcontext(SqliteLedger(app.conn, run, app.write_lock))

    register(app, ledger, world, Policies(credit=limits, write_off=limits))
    try:
        task_id = app.spawn("resolve", {"run_id": run_id} | manifest.params())
        done, waiting = app.run_until_result(task_id), list(rulers)
        while waiting and (parked := [p for p in app.parked() if p.task_id == task_id]):
            rows = sqlite_payloads(app.conn, str(task_id))
            asked = [row for row in rows if row["kind"] == ASKED]
            if not asked:  # parked for something no approver answers: its budget, say
                break
            print("asked:    ", asked[-1]["ask"], *asked[-1]["detail"])
            for park in parked[: len(waiting)]:
                bound = bindings(rows, park.wake_event)
                ruler = waiting.pop(0)
                print("approved: ", park.wake_event, *bound.values(), "by", ruler)
                rulings = {
                    policy: {"decision": "approve", "effect": effect}
                    for policy, effect in bound.items()
                }
                answer(app, park, {"answers": rulings}, by=ruler)
            done = app.run_until_result(task_id)
        if done is None or done.state != "completed":
            raise RuntimeError(f"the run ended {done}")
        return done.result
    finally:
        app.close()


def settled_as(executor: str) -> Settlement:
    """How this script's settlement is run: by `executor`, proposed by the AR clerk, with the
    first remittance read."""
    return Settlement(
        executor=executor,
        proposer=str(PROPOSER),
        attempts=4,
        settlement_attempts=3,
        supervision=SUPERVISION,
        remitted=1,
    )


def scripted_firm(case: Case, erp: Erp, told: Callable[[Mapping[str, Any]], Any]) -> World:
    """The world a run of this script reaches: its scripted proposer and critic, `erp`, and `told`
    answering the customer's notice and collection."""
    return World(
        erp=erp,
        llm=lambda op: deducted(case),
        critic=lambda op: (CRITIQUES[case.name], Usage()),
        critiques=frozenset({CritiqueWire}),
        tools={"notify": told, REMIND: told},
    )


def admits(
    case: Case, round: Round, config: cfg.Config | None = None
) -> Callable[[Pinned], Manifest]:
    """What a run of this script admits, at the knowledge it pins: `config`'s values and its
    digest, where `config` stands up `case`: `FIRM` with `case` as a layer when it is left out."""
    config = config or cfg.over(FIRM, cfg.given("case", case.name), layer="case")
    settled = resolved(config)
    if settled.case != case.name:
        raise OtherCase(case.name, settled.case)
    budget = None if settled.budget is None else Decimal(str(settled.budget))
    admit = partial(
        Manifest,
        case=case,
        round=round,
        critic=settled.critic,
        code=CODE,
        models=settled.models.model_dump(),
        budget=budget,
        config=cfg.digest(config),
    )
    return lambda pinned: admit(knowledge=pinned)


class OtherCase(ValueError):
    """A config that stands up another case than the one admitted."""

    def __init__(self, case: str, configured: str) -> None:
        super().__init__(case, configured)
        self.case, self.configured = case, configured

    def __str__(self) -> str:
        return f"the config stands up {self.configured}, not {self.case}"


def resolved(config: cfg.Config) -> FirmConfig:
    """`config`'s values as the firm reads them."""
    return cfg.resolve(config, FirmConfig)


def told(args: Mapping[str, Any]) -> dict[str, Any]:
    """The customer's notice and collection, printed."""
    print(
        "told:     ",
        {name: value for name, value in args.items() if name != "idempotency_key"},
    )
    return {"ok": True}


def settle(config: cfg.Config, *, kept_in: Path | None = None, run_id: str | None = None) -> None:
    """Resolve the case `config` names, as `config` stands the firm up, and print what the run
    did. The run's database is kept in `kept_in`, a temporary directory by default."""
    settled = resolved(config)
    case = CASES[settled.case]
    erp, round = books(case, settled.odoo if settled.erp == "odoo" else None)
    world = scripted_firm(case, erp, told)
    rulers = [Segment(name) for name in settled.approvers]
    with tempfile.TemporaryDirectory() as directory:
        db = Path(kept_in or directory) / "firm.db"
        admit = admits(case, round, config)
        result = run(
            admit, world, round.books, db, rulers, approvers=frozenset(rulers), run_id=run_id
        )
    print("result:   ", *described(result))
    for entry in world.erp.entries(case.invoice.id):
        print("entry:    ", entry.kind, entry.amount)
    print("owed:     ", world.erp.residual(case.invoice.id), "on", case.invoice.id)
    print("calls:    ", dict(world.calls))


def described(result: Mapping[str, Any]) -> tuple[object, ...]:
    """How a settlement ended, the credit it posted, and what it left owed and who holds it."""
    credit, owed = result.get("credit") or {}, result.get("obligation") or {}
    return (
        result["result"],
        "credited",
        in_dollars(credit.get("amount", 0)),
        "owed",
        in_dollars(owed.get("owed", 0)),
        "held by",
        owed.get("office"),
    )


def in_dollars(cents: int) -> Decimal:
    return (Decimal(cents) / 100).quantize(Decimal("0.01"))


def main(argv: Sequence[str] | None = None) -> int:
    """The command line: `case`, and a flag for each name `FIRM` declares, `--odoo` for
    `erp=odoo`."""
    firm = configured(
        FIRM,
        FirmConfig,
        lambda settled, layered: settle(layered),
        name="examples.agentfirm",
        positional=("case",),
        aliases={"odoo": {"erp": "odoo"}},
    )
    return written(configurable(firm), sys.argv[1:] if argv is None else argv)


if __name__ == "__main__":
    sys.exit(main())
