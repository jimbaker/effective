"""Resolve one accounts-receivable case, on a scripted Odoo or on Odoo Community.

    uv run python -m examples.agent_firm sla-cap
    uv run python -m examples.agent_firm sla-cap --odoo     # against `just odoo-up`
    uv run python -m examples.agent_firm sla-cap --no-critic --show

The run is stood up by a config, `FIRM`: the case, whether the critic is engaged, the books, the
model behind each role, who approves, the budget, and the Odoo password as a `SecretRef`, which
the transport resolves at each call. Each flag is one more layer over it (`effective.cli`), and
the run admits the config's digest with its manifest.

The firm's model proposes the credit the customer deducted, a critic reads the contract and
revises it, and the settlement parks until a controller approves it; then the saga posts the
memo, applies the payment and the memo, tells the customer, and queues what is still owed. A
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
from decimal import Decimal
from functools import partial
from pathlib import Path
from random import choices
from string import ascii_lowercase
from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, field_validator

from effective import Usage
from effective.budget import MeasuredBudget
from effective.cli import configured
from effective.command import run as written
from effective.config.combinator import FLOAT, Config, both, digest, given, optional, over, resolve
from effective.config.secrets import Credentials, SecretRef
from effective.engines.sqlite import SqliteApp, SqliteLedger
from effective.govern import govern
from effective.handlers.durable import DurableHandler
from effective.keys import Segment
from effective.ledgerread import sqlite_payloads
from effective.parked import answer

from .ar import REMIND, Round
from .cases import CASES, Case
from .engage import CritiqueWire, Proposal, Verdict
from .erp.odoo import ODOO_PASSWORD, OdooErp, XmlRpc, environ_credentials, seed
from .erp.port import Erp
from .knowledge import Pinned
from .manifest import Manifest, head
from .resolve import APPROVAL, ASKED, admitted, announced, approval, bindings, ruled
from .world import World, scripted

PROPOSER, CONTROLLER = Segment("ar-clerk"), Segment("controller")
APPROVERS = frozenset({CONTROLLER})
"""Who may approve a settlement in this script."""
MAIN = Round("main")
"""The first round of the scripted books, which each run opens afresh."""

CODE = "examples.agent_firm"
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


FIRM = both(
    given("case", "sla-cap"),
    given("critic", True),
    given("erp", "scripted"),
    given("models.proposer", "scripted"),
    given("models.critic", "scripted"),
    given("approvers", [str(CONTROLLER)]),
    given("budget", None, optional(FLOAT)),
    given("odoo.password", ODOO_PASSWORD),
)
"""What stands a run of this script up, before any flag."""

NO_CRITIC = over(FIRM, given("critic", False), layer="no-critic")
"""The firm without its critic: it credits what the customer deducted."""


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
    model_config = ConfigDict(frozen=True, extra="forbid")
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
    case: Case,
    odoo: bool,
    credentials: Credentials = environ_credentials,
    password: SecretRef = ODOO_PASSWORD,
) -> tuple[Erp, Round]:
    """The run's books, and the first round of them. A live Odoo keeps every run's keys under one
    case's ids, so each run on it opens books of its own."""
    if not odoo:
        return scripted(), MAIN
    transport, tag = XmlRpc.from_env(credentials, password), "".join(choices(ascii_lowercase, k=8))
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
    `kept_in`, durably on SQLite, answering each approval park as the next of `rulers`, whom
    the gate admits when they are among `approvers`. The run is spawned under the v1 contract,
    so its tape records each model call's usage; `run_id` names it, a fresh id by default."""
    app = SqliteApp(str(db))
    manifest = admit(head(SqliteLedger(app.conn, None, app.write_lock).read, kept_in))

    @app.register_task("resolve")
    def task(params: dict[str, Any], ctx: Any) -> Any:
        run_id, admission = params["run_id"], Manifest.admitted(params)
        gate = govern(
            approval(PROPOSER, approvers),
            gate="credit",
            run_id=run_id,
            announce=announced,
            ruled=ruled,
        )
        ledger = SqliteLedger(app.conn, run_id, app.write_lock)
        budget = None
        if admission.budget is not None:
            budget = MeasuredBudget(overall=float(admission.budget), run_id=run_id)
        handler = DurableHandler(
            ctx,
            world.domain(),
            ledger=ledger,
            op_layers=(gate,),
            budget=budget,
        )
        return handler.run(admitted(admission))

    try:
        run_id = run_id or str(uuid4())
        params = {"run_id": run_id} | manifest.params()
        task_id = app.spawn("resolve", params)
        done, waiting = app.run_until_result(task_id), list(rulers)
        while waiting and (parked := [p for p in app.parked() if p.task_id == task_id]):
            rows = sqlite_payloads(app.conn, run_id)
            asked = [row for row in rows if row["kind"] == ASKED]
            if not asked:  # parked for something no approver answers: its budget, say
                break
            print("asked:    ", asked[-1]["ask"], *asked[-1]["detail"])
            for park in parked[: len(waiting)]:
                effect = bindings(rows, park.wake_event)[APPROVAL]
                ruler = waiting.pop(0)
                print("approved: ", park.wake_event, effect, "by", ruler)
                ruling = {"decision": "approve", "effect": effect}
                answer(app, park, {"answers": {APPROVAL: ruling}}, by=ruler)
            done = app.run_until_result(task_id)
        if done is None or done.state != "completed":
            raise RuntimeError(f"the run ended {done}")
        return done.result
    finally:
        app.close()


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


def admits(case: Case, round: Round, config: Config | None = None) -> Callable[[Pinned], Manifest]:
    """What a run of this script admits, at the knowledge it pins: `config`'s values and its
    digest, where `config` stands up `case`: `FIRM` with `case` as a layer when it is left out."""
    config = config or over(FIRM, given("case", case.name), layer="case")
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
        config=digest(config),
    )
    return lambda pinned: admit(knowledge=pinned)


class OtherCase(ValueError):
    """A config that stands up another case than the one admitted."""

    def __init__(self, case: str, configured: str) -> None:
        super().__init__(case, configured)
        self.case, self.configured = case, configured

    def __str__(self) -> str:
        return f"the config stands up {self.configured}, not {self.case}"


def resolved(config: Config) -> FirmConfig:
    """`config`'s values as the firm reads them."""
    return resolve(config, FirmConfig)


def told(args: Mapping[str, Any]) -> dict[str, Any]:
    """The customer's notice and collection, printed."""
    print(
        "told:     ",
        {name: value for name, value in args.items() if name != "idempotency_key"},
    )
    return {"ok": True}


def settle(config: Config, *, kept_in: Path | None = None, run_id: str | None = None) -> None:
    """Resolve the case `config` names, as `config` stands the firm up, and print what the run
    did. The run's database is kept in `kept_in`, a temporary directory by default."""
    settled = resolved(config)
    case = CASES[settled.case]
    erp, round = books(case, settled.erp == "odoo", password=settled.odoo.password)
    world = scripted_firm(case, erp, told)
    rulers = [Segment(name) for name in settled.approvers]
    with tempfile.TemporaryDirectory() as directory:
        db = Path(kept_in or directory) / "firm.db"
        admit = admits(case, round, config)
        result = run(
            admit, world, round.books, db, rulers, approvers=frozenset(rulers), run_id=run_id
        )
    print("result:   ", result)
    for entry in world.erp.entries(case.invoice.id):
        print("entry:    ", entry.kind, entry.amount)
    print("owed:     ", world.erp.residual(case.invoice.id), "on", case.invoice.id)
    print("calls:    ", dict(world.calls))


def main(argv: Sequence[str] | None = None) -> int:
    """The command line: `case`, and a flag for each name `FIRM` declares, `--odoo` for
    `erp=odoo`."""
    firm = configured(
        FIRM,
        FirmConfig,
        lambda settled, layered: settle(layered),
        name="examples.agent_firm",
        positional=("case",),
        aliases={"odoo": {"erp": "odoo"}},
    )
    return written(firm, sys.argv[1:] if argv is None else argv)


if __name__ == "__main__":
    sys.exit(main())
