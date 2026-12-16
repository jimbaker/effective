"""The firm as a deployment operates it: the YAML that stands it up, the registration every
operating command and the server use, and how an approval reads.

The deployment is the YAML files `FIRM_CONFIG` names, separated by `:` and layered in order over
`DEPLOYMENT`, or the firm's own `deploy/local.yaml` when it names none:

| name        | what it sets                                                               |
|-------------|----------------------------------------------------------------------------|
| `books`     | the books the firm keeps, by kind: `scripted`, a scripted Odoo kept in the |
|             | file `at` names, which every process naming it shares; or `odoo`, the      |
|             | books called `name` in an Odoo database, its password a `SecretRef`        |
|             | resolved through `operating.stores`                                        |
| `critic`    | whether the firm engages its critic before a credit is asked               |
| `budget`    | the dollar cap on a run's model calls, or `null` for none                  |
| `approvers` | who approves a credit or a write-off, each up to `limit` dollars           |
| `telemetry` | the sink each claim of a run traces to, and the archive that keeps them    |
| `operating` | the people who operate the firm, and what each role may do                 |

`production` registers the firm's tasks, `resolve` and `collect`, as the deployment sets them, for
effective's operating commands (`effective.operating`) and its server (`effective.serving`) to
work the firm's runs with. The scripted models answer each case from a script, so the firm runs
with no keys.
"""

import os
from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal, assert_never

from pydantic import BaseModel, ConfigDict, Field

from effective import Usage, engines
from effective import config as cfg
from effective.config.files import deployment_layers
from effective.config.secrets import Credentials, SecretRef
from effective.config.stores import SecretStores, provider
from effective.config.telemetry import ARCHIVE, SINK, Telemetry, spans_of
from effective.engines.absurd import AbsurdEngine
from effective.engines.sqlite import SqliteApp
from effective.keys import Segment, compose_key
from effective.markdown import plain
from effective.nouns import default_roles
from effective.operating import ApprovalRecord, Registration
from effective.ops import LedgerRow
from effective.runs import RunStatus
from effective.serving import Operators, operating_config

from .accounts import case_of, wanted
from .ar import REMIND
from .assembly import Policies, operations, register
from .cases import CASES, Case, case
from .engage import CritiqueWire, Proposal, Verdict
from .erp.odoo import OdooErp, XmlRpc
from .erp.scripted import KeptOdoo
from .invoices import invoice
from .qtc.collect import Supervision
from .settle import Settlement
from .world import Scripted, World

CONFIG = "FIRM_CONFIG"
"""The environment variable that names a deployment's YAML files."""

LOCAL = Path(__file__).parent / "deploy" / "local.yaml"
"""The deployment a firm on one machine runs as, when `FIRM_CONFIG` names none."""

BOOKS = cfg.one_of(
    "kind",
    {
        "scripted": cfg.record(at=cfg.STR),
        "odoo": cfg.record(
            url=cfg.STR, db=cfg.STR, user=cfg.STR, password=cfg.SECRET, name=cfg.STR
        ),
    },
)
"""The books a deployment keeps, by kind."""

KEPT = "deployment-books"
"""The ledger kind of which books a store serves."""

CODE = "examples.agentfirm"
"""The code a run is admitted under."""

MAIN = "main"
"""The books a deployment's runs keep the firm's knowledge and settlements in."""

PROPOSER = Segment("ar-clerk")
"""The office that proposes a credit, so no approver of one."""

SUPERVISION = Supervision(
    ladder=("collections", "collections-lead"), grace_days=14, offer_days=3, watches=8
)
"""How the obligation a settlement leaves owed is supervised."""

DEPLOYMENT = cfg.union(
    cfg.given("books", {"kind": "scripted", "at": "books.json"}, BOOKS),
    cfg.given("critic", True),
    cfg.given("budget", None, cfg.optional(cfg.FLOAT)),
    cfg.given(
        "approvers",
        [{"name": "controller", "limit": 50_000}],
        cfg.list_of(cfg.record(name=cfg.STR, limit=cfg.INT)),
    ),
    cfg.given(
        "telemetry.sink", {"kind": "otlp-jsonl", "at": "spans.jsonl", "content": False}, SINK
    ),
    cfg.given("telemetry.archive", None, ARCHIVE),
    operating_config(default_roles((case, invoice))),
)
"""What a deployment of the firm sets, each with the value it has before any file."""


class ScriptedBooks(BaseModel):
    """A scripted Odoo, kept in the file `at`."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    kind: Literal["scripted"]
    at: str

    def __str__(self) -> str:
        return plain(t"scripted at {self.at}")

    def erp(self, credentials: Credentials) -> OdooErp:
        return KeptOdoo(Path(self.at), tuple(CASES.values())).erp()

    def open(self, case: Case, credentials: Credentials) -> None:
        """The books hold every case from when the file is first made."""


class OdooBooks(BaseModel):
    """The books called `name` in the database `db` of the Odoo server at `url`, so one database
    can keep several. Odoo serves its API at the origin's root, so a path on the URL is dropped."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    kind: Literal["odoo"]
    url: str
    db: str
    user: str
    password: SecretRef
    name: Annotated[str, Field(min_length=1)]

    def __str__(self) -> str:
        return plain(t"{self.name} in the Odoo database {self.db} at {self.url}")

    def erp(self, credentials: Credentials) -> OdooErp:
        return OdooErp(
            XmlRpc(self.url, self.db, self.user, credentials, self.password), {}, self.name
        )

    def open(self, case: Case, credentials: Credentials) -> None:
        """Hold `case` in the books, once however often it is opened. The password is resolved
        first, so a deployment without one is told which credential it lacks."""
        credentials(self.password)
        self.erp(credentials).open(case)


type Books = Annotated[ScriptedBooks | OdooBooks, Field(discriminator="kind")]


class OtherBooks(ValueError):
    """A deployment at a store that serves one with other books."""

    def __init__(self, kept: str, asked: str) -> None:
        super().__init__(kept, asked)
        self.kept, self.asked = kept, asked

    def __str__(self) -> str:
        return plain(
            t"the store serves a deployment with the books: {self.kept}; this deployment has the "
            t"books: {self.asked}"
        )


def hold_store(engine: SqliteApp | AbsurdEngine, books: Books) -> None:
    """Hold `engine`'s store for the deployment that keeps `books`, the first to use it, and refuse
    another on any queue: the queues share one ledger, which says what was settled, and a worker
    with other books would settle the store's runs there."""
    row = LedgerRow(event_id=compose_key(t"deployment-books"), kind=KEPT, books=str(books))
    with engines.ledger(engine, None) as ledger:
        _refuse_others(ledger.append(row), books)


def check_store(engine: SqliteApp | AbsurdEngine, books: Books) -> None:
    """Refuse a store held for other books, and leave one that no deployment holds as it is."""
    with engines.ledger(engine, None) as ledger:
        _refuse_others(ledger.read(compose_key(t"deployment-books")), books)


def _refuse_others(held: Mapping[str, Any] | None, books: Books) -> None:
    if held is not None and held["books"] != str(books):
        raise OtherBooks(held["books"], str(books))


class Approver(BaseModel):
    """Someone who approves the firm's credits and write-offs, each up to `limit` dollars."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    name: str
    limit: int


class Deployment(BaseModel):
    """`DEPLOYMENT` resolved."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    books: Books
    critic: bool
    budget: float | None
    approvers: list[Approver]
    telemetry: Telemetry
    operating: Operators

    @property
    def credentials(self) -> Credentials:
        """What resolves the deployment's secrets, the stores `operating.stores` names."""
        return provider(SecretStores(stores=self.operating.stores))

    @property
    def policies(self) -> Policies:
        """Whom the firm's credits and write-offs are asked of, and up to how much, in cents."""
        limits = {approver.name: approver.limit * 100 for approver in self.approvers}
        return Policies(credit=limits, write_off=limits)


def deployment_config(environ: Mapping[str, str] = os.environ) -> cfg.Config:
    """The files `FIRM_CONFIG` names, or `deploy/local.yaml`, layered over `DEPLOYMENT`."""
    return deployment_layers(DEPLOYMENT, variable=CONFIG, default=[LOCAL], environ=environ)


def deployment(environ: Mapping[str, str] = os.environ) -> Deployment:
    """The deployment the files `FIRM_CONFIG` names set, or `deploy/local.yaml`."""
    return cfg.resolve(deployment_config(environ), Deployment)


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


def scripts(case: Case) -> Scripted:
    """The firm's model and its critic for `case`, as the script answers them."""
    return (lambda op: deducted(case)), (lambda op: (CRITIQUES[case.name], Usage()))


def settled_as(executor: str) -> Settlement:
    """How a case is settled: by the run `executor`, proposed by the AR clerk, with the first
    remittance read, and the credit capped at what the contract grants."""
    return Settlement(
        executor=executor,
        proposer=str(PROPOSER),
        attempts=4,
        settlement_attempts=3,
        supervision=SUPERVISION,
        remitted=1,
    )


def registration(settled: Deployment, *, experiment: bool = False) -> Registration:
    """The firm's tasks as `settled` sets them, for an engine to register; an `experiment`'s also
    run a settlement whose contract does not cap its credit. Keep an experiment in a store and
    books of its own: a credit approved there is posted by whichever run next finds it unposted."""

    def register_on(engine: Any) -> None:
        if isinstance(engine, SqliteApp | AbsurdEngine):  # not a listing of the workflows
            hold_store(engine, settled.books)
        world = World(
            erp=settled.books.erp(settled.credentials),
            scripts=scripts,
            critiques=frozenset({CritiqueWire}),
            tools={"notify": told, REMIND: told},
            operations=operations(engine),
        )
        register(
            engine,
            lambda run: engines.ledger(engine, run),
            world,
            settled.policies,
            spans=spans_of(settled.telemetry),
            experiment=experiment,
        )

    return register_on


def production(engine: Any) -> None:
    """The firm's tasks as the deployment `FIRM_CONFIG` names sets them, on `engine`."""
    registration(deployment())(engine)


def told(args: Mapping[str, Any]) -> dict[str, Any]:
    """The customer's notice and collection, sent nowhere: a deployment on one machine has no
    customer to reach."""
    return {"ok": True}


def described(asked: ApprovalRecord | RunStatus) -> str | None:
    """What an approval asks for, in the firm's terms: a credit or a write-off, how much, on which
    invoice; and what a run is about: an invoice to settle, or one to collect on."""
    match asked:
        case RunStatus(task_name="resolve"):
            if (case := case_of(asked)) is None:
                return None
            return plain(t"settle {case.invoice.id} with {case.invoice.customer}")
        case RunStatus(task_name="collect", params={"invoice": str(watched)}):
            return plain(t"collect what is owed on {watched}")
        case RunStatus():
            return None
        case ApprovalRecord():
            asks = wanted(asked.detail)
            if asks is None:
                return asked.request
            about = plain(t"{asks.named} on {asks.invoice}")
            return about if asks.recipient is None else plain(t"{about} to {asks.recipient}")
        case unreachable:
            assert_never(unreachable)
