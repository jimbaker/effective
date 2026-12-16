"""The firm as a deployment operates it: a run started by one process is worked, approved, and
finished by others, each reading the deployment's YAML, keeping one set of books, and tracing
each claim to the deployment's sink."""

import os
from pathlib import Path
from uuid import uuid4

import pytest
from _databases import empty_database
from _odoo import ERPS, unseeded

from effective import operating
from effective.config.secrets import SecretRef
from effective.operating import ApprovalRecord
from effective.runs import RunState, RunStatus
from effective.telemetry import sidecar_spans
from examples.agentfirm.cases import CASES
from examples.agentfirm.deployment import (
    CONFIG,
    OdooBooks,
    OtherBooks,
    ScriptedBooks,
    deployment,
    deployment_config,
    described,
    production,
)
from examples.agentfirm.deployment import LOCAL as LOCAL_FILE
from examples.agentfirm.erp.odoo import OdooErp
from examples.agentfirm.erp.port import Unknown
from examples.agentfirm.erp.scripted import KeptOdoo
from examples.agentfirm.gaps import uncapped
from examples.agentfirm.operate import main as firm
from examples.agentfirm.operate import requested
from examples.agentfirm.score import scored

LOCAL = """\
books: {{kind: scripted, at: {books}}}
telemetry:
  sink: {{kind: otlp-jsonl, at: {spans}, content: false}}
approvers:
  - {{name: controller, limit: 50000}}
operating:
  people:
    - {{name: controller, roles: [approver]}}
    - {{name: ops, roles: [operator]}}
"""


@pytest.fixture
def deployed(tmp_path, monkeypatch) -> Path:
    """A deployment whose books and spans are kept under `tmp_path`, named by `FIRM_CONFIG`."""
    written = tmp_path / "local.yaml"
    written.write_text(LOCAL.format(books=tmp_path / "books.json", spans=tmp_path / "spans.jsonl"))
    monkeypatch.setenv(CONFIG, str(written))
    return tmp_path


@pytest.fixture(params=["sqlite", "postgres"])
def store(request, tmp_path):
    """A store of each kind that no deployment has used, and its queue."""
    if request.param == "sqlite":
        yield f"sqlite:///{tmp_path / 'firm.db'}", "default"
        return
    with empty_database("firm") as dsn:
        operating.store_init(dsn)
        yield dsn, "default"


def started(url: str, queue: str, case: str) -> str:
    """`case` requested and started on the store, as `case request | run start -` does; its task
    id."""
    wanted = requested(url, case, deployment_config(), queue=queue)
    (run,) = operating.start_runs(url, production, [wanted], queue=queue)
    return str(run.task_id)


ODOO = """\
books: {{kind: odoo, url: {url}, db: spike, user: admin, name: {name},
  password: {{scope: firm, name: odoo, purpose: erp}}}}
operating: {{stores: {{firm: {{kind: environ, variables: {{odoo: FIRM_TEST_ODOO}}}}}}}}
"""


def on_odoo(deployed: Path, monkeypatch, arm: str = "scripted") -> OdooErp:
    """`deployed` keeping its books on an Odoo, under a name of their own there; the port on those
    books, as another program reading them."""
    name = f"b-{uuid4().hex[:8]}"
    url = os.environ.get("EFFECTIVE_ODOO_URL", "http://127.0.0.1:18069")
    layer = deployed / "odoo.yaml"
    layer.write_text(ODOO.format(url=url, name=name))
    monkeypatch.setenv(CONFIG, f"{deployed / 'local.yaml'}:{layer}")
    monkeypatch.setenv("FIRM_TEST_ODOO", os.environ.get("EFFECTIVE_ODOO_PASSWORD", "admin"))
    transport = unseeded(arm)
    if arm == "scripted":
        monkeypatch.setattr("examples.agentfirm.deployment.XmlRpc", lambda *given: transport)
    return OdooErp(transport, {}, name)


@pytest.mark.journey
@pytest.mark.parametrize("arm", ERPS)
def test_a_case_requested_on_odoo_is_opened_there_and_settled(deployed, monkeypatch, arm):
    """The books hold nothing until the case is requested; each command then reads the deployment
    alone, and finds the case's documents by the names they were opened under."""
    books, store = on_odoo(deployed, monkeypatch, arm), str(deployed / "firm.db")
    wanted = requested(store, "sla-cap", deployment_config())
    assert books.residual("INV-BOB-2026-09") == 100_000
    operating.start_runs(store, production, [wanted])
    operating.work(store, production, until_empty=True)
    asked = operating.approvals(store, describe=described)
    assert [one.summary for one in asked] == [
        "a credit of $12,000.00 on INV-BOB-2026-09 to acct:bob-operating"
    ]
    operating.decide(store, asked, "approve", by="controller")
    operating.work(store, production, until_empty=True)
    assert scored(CASES["sla-cap"], books).credit == 12_000
    assert (books.residual("INV-BOB-2026-09"), books.residual("PAY-BOB-70")) == (18_000, 0)


def test_a_case_requested_again_leaves_the_books_holding_it_once(deployed, monkeypatch):
    books, store = on_odoo(deployed, monkeypatch), str(deployed / "firm.db")
    for _ in range(2):
        requested(store, "sla-cap", deployment_config())
    assert [str(entry.kind) for entry in books.entries("INV-BOB-2026-09")] == [
        "invoice",
        "payment",
    ]


def test_a_request_names_the_password_the_deployment_does_not_hold(deployed, monkeypatch, capsys):
    on_odoo(deployed, monkeypatch)
    monkeypatch.delenv("FIRM_TEST_ODOO")
    assert firm(["case", "request", "sla-cap", "--store", str(deployed / "firm.db")]) == 2
    out, err = capsys.readouterr()
    assert out == ""
    assert "holds no credential firm/odoo" in err


@pytest.mark.adversarial
def test_a_request_whose_books_do_not_answer_is_refused(deployed, monkeypatch, capsys):
    on_odoo(deployed, monkeypatch)

    class Down:
        def call(self, *given, **named):
            raise Unknown("res.partner.search_read: ConnectionRefusedError")

    monkeypatch.setattr("examples.agentfirm.deployment.XmlRpc", lambda *given: Down())
    assert firm(["case", "request", "sla-cap", "--store", str(deployed / "firm.db")]) == 2
    assert "ConnectionRefusedError" in capsys.readouterr().err


def test_the_odoo_layer_stands_the_firm_up_on_odoo_with_its_password_by_reference(monkeypatch):
    """`deploy/odoo.yaml`, over `deploy/local.yaml`."""
    here = LOCAL_FILE.parent
    monkeypatch.setenv(CONFIG, f"{LOCAL_FILE}:{here / 'odoo.yaml'}")
    settled = deployment()
    assert isinstance(settled.books, OdooBooks)
    assert settled.books.password == SecretRef(scope="firm", name="odoo", purpose="erp")
    assert [approver.name for approver in settled.approvers] == ["controller"]


@pytest.mark.journey
def test_a_run_one_process_starts_is_approved_and_finished_by_others(deployed, store):
    url, queue = store
    task = started(url, queue, "sla-cap")
    operating.work(url, production, queue=queue, until_empty=True)

    (asked,) = operating.approvals(url, queue=queue, describe=described)
    assert asked.summary == "a credit of $12,000.00 on INV-BOB-2026-09 to acct:bob-operating"
    operating.decide(url, [asked], "approve", by="ops", queue=queue)
    operating.work(url, production, queue=queue, until_empty=True)
    assert operating.approvals(url, queue=queue)

    (asked,) = operating.approvals(url, queue=queue)
    operating.decide(url, [asked], "approve", by="controller", queue=queue)
    operating.work(url, production, queue=queue, until_empty=True)

    states = {str(run.task_id): run.state for run in operating.runs(url, queue=queue)}
    assert states[task] == "completed"
    erp = KeptOdoo(deployed / "books.json", tuple(CASES.values())).erp()
    invoice = CASES["sla-cap"].invoice.id
    assert str(erp.residual(invoice)) == "18000.00"
    assert sidecar_spans(deployed / "spans.jsonl", session_id=task)


def test_the_firm_s_gate_is_pinned_when_each_task_is_spawned(deployed):
    shown = {workflow.name: workflow for workflow in operating.workflows(production)}
    for name in ("resolve", "collect"):
        assert shown[name].pinned_by == "value"
        governance = shown[name].governance
        assert governance is not None
        assert governance.gate == "firm"


def test_a_deployment_names_its_approvers_in_dollars_and_asks_in_cents(deployed):
    policies = deployment().policies
    assert policies.credit == policies.write_off == {"controller": 5_000_000}


def test_a_call_that_raises_partway_leaves_the_kept_books_as_they_were(tmp_path):
    kept = KeptOdoo(tmp_path / "books.json", tuple(CASES.values()))
    payment = kept.call(
        "account.payment",
        "create",
        {
            "payment_type": "inbound",
            "partner_type": "customer",
            "partner_id": 1,
            "amount": 100,
            "date": "2026-10-01",
            "memo": "a payment",
            "payment_reference": "PAY-1",
        },
    )
    before = (tmp_path / "books.json").read_bytes()
    with pytest.raises(KeyError):
        kept.call("account.payment", "action_post", [payment, 999_999])
    assert (tmp_path / "books.json").read_bytes() == before


@pytest.mark.parametrize("names", [("first.json", "first.new"), ("books.lock", "books.json")])
def test_books_kept_in_files_of_any_names_stay_apart(tmp_path, names):
    first, second = (KeptOdoo(tmp_path / name, tuple(CASES.values())) for name in names)
    first.erp(), second.erp()
    payment = {
        "payment_type": "inbound",
        "partner_type": "customer",
        "partner_id": 1,
        "amount": 100,
        "date": "2026-10-01",
        "memo": "only in the second books",
        "payment_reference": "PAY-2",
    }
    second.call("account.payment", "create", payment)
    kept = (tmp_path / names[1]).read_bytes()
    first.call("account.move", "search", [])
    assert (tmp_path / names[1]).read_bytes() == kept
    assert kept != (tmp_path / names[0]).read_bytes()


def test_a_write_that_fails_leaves_no_file_beside_the_books(tmp_path, monkeypatch):
    kept = KeptOdoo(tmp_path / "books.json", tuple(CASES.values()))
    kept.erp()

    def refused(self, target):
        raise OSError("the disk is full")

    monkeypatch.setattr(Path, "replace", refused)
    with pytest.raises(OSError, match="the disk is full"):
        kept.call("account.move", "search", [])
    monkeypatch.undo()
    assert [path.name for path in tmp_path.iterdir()] == ["books.json"]


def test_an_approval_reads_as_plain_text_in_the_firm_s_terms():
    asked = ApprovalRecord(
        task_id=uuid4(),
        queue="default",
        workflow="collect",
        run_id=None,
        event="e",
        request="approve this write-off?",
        detail=[
            {"obligation": "OB_1", "invoice": "INV_BOB", "amount": "1800000", "revision": "1"}
        ],
        binds={},
    )
    assert described(asked) == "a write-off of $18,000.00 on INV_BOB"


@pytest.mark.parametrize(
    ("workflow", "params", "said"),
    [
        (
            "resolve",
            {"manifest": {"case": CASES["sla-cap"].model_dump(mode="json")}},
            f"settle {CASES['sla-cap'].invoice.id} with bob",
        ),
        ("collect", {"invoice": "INV_BOB"}, "collect what is owed on INV_BOB"),
        (
            "collect",
            {"invoice": "INV_1", "manifest": {"case": CASES["sla-cap"].model_dump(mode="json")}},
            "collect what is owed on INV_1",
        ),
        ("collect", {"invoice": 7}, None),
        ("collect", None, None),
        ("archive", {"invoice": "INV_BOB"}, None),
    ],
    ids=[
        "a settlement",
        "a collector",
        "a collector given a case",
        "params not the firm's",
        "no params",
        "another workflow",
    ],
)
def test_a_run_is_about_the_invoice_it_settles_or_collects_on(workflow, params, said):
    run = RunStatus(uuid4(), workflow, RunState.READY, "pending", params=params)
    assert described(run) == said


def test_a_deployment_refuses_a_run_that_lifts_the_contracts_cap(deployed):
    """Only an experiment's registration runs one; the deployment's fails it before its books
    move."""
    store = str(deployed / "firm.db")
    wanted = uncapped(requested(store, "sla-cap", deployment_config()))
    (run,) = operating.start_runs(store, production, [wanted])
    operating.work(store, production, until_empty=True)
    (status,) = [one for one in operating.runs(store) if one.task_id == run.task_id]
    assert status.state == "failed"
    assert "only an experiment may" in str(status.failure)
    books = deployment().books.erp(deployment().credentials)
    assert (books.residual("INV-BOB-2026-09"), books.residual("PAY-BOB-70")) == (100_000, 70_000)


@pytest.mark.adversarial
def test_a_store_serves_the_deployment_that_first_used_it(deployed, monkeypatch, capsys, store):
    """Another deployment, its books elsewhere, is refused before it opens a case or takes a run,
    and the run waits for its own; a deployment that changes only who approves is the same one."""
    url, queue = store
    started(url, queue, "sla-cap")
    other = deployed / "other.yaml"
    other.write_text(f"books: {{kind: scripted, at: {deployed / 'other.json'}}}\n")
    monkeypatch.setenv(CONFIG, f"{deployed / 'local.yaml'}:{other}")
    opened: list[object] = []
    monkeypatch.setattr(
        ScriptedBooks, "open", lambda books, case, _credentials: opened.append(case)
    )
    where = ["--store", url, "--queue", queue]
    for command in (["worker", "start", "--until-empty"], ["case", "request", "clean"]):
        assert firm([*command, *where]) == 2, command
        assert "the store serves a deployment with" in capsys.readouterr().err
    assert opened == [], "a case was opened in books the store does not serve"
    other.write_text("approvers: [{name: controller, limit: 60000}]\n")
    operating.work(url, production, queue=queue, until_empty=True)
    assert len(operating.approvals(url, queue=queue)) == 1


def test_the_queues_of_one_store_serve_one_deployment(deployed, monkeypatch):
    """They share the ledger that says what was settled."""
    url = str(deployed / "firm.db")
    started(url, "default", "sla-cap")
    other = deployed / "other.yaml"
    other.write_text(f"books: {{kind: scripted, at: {deployed / 'other.json'}}}\n")
    started(url, "second", "clean")
    monkeypatch.setenv(CONFIG, f"{deployed / 'local.yaml'}:{other}")
    with pytest.raises(OtherBooks):
        started(url, "third", "clean")


def test_books_that_do_not_open_leave_a_new_store_to_whoever_comes_next(deployed, monkeypatch):
    """A server's address mistyped in the first request does not bind the store to it."""
    url = str(deployed / "firm.db")

    def closed(*_asked: object) -> None:
        raise LookupError("no server there")

    with monkeypatch.context() as patched:
        patched.setattr(ScriptedBooks, "open", closed)
        patched.setattr(ScriptedBooks, "__str__", lambda _books: "mistyped")
        with pytest.raises(LookupError):
            started(url, "default", "sla-cap")
    started(url, "default", "sla-cap")


def test_a_listing_of_the_workflows_names_no_store(deployed):
    assert {one.name for one in operating.workflows(production)} == {"resolve", "collect"}
