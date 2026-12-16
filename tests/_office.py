"""The office the operating verbs' tests act on: a write-off that waits on the controller's
approval under `OFFICE`, and a note that completes, on either engine."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest

from effective.api import append_ledger, compose_key
from effective.cost import MeteredInterpreter, Usage
from effective.engines import open
from effective.engines.absurd import AbsurdEngine
from effective.engines.sqlite import SqliteApp, SqliteLedger
from effective.handlers.durable import DurableHandler
from effective.keys import Segment
from effective.ops import LedgerRow
from effective.permission import ApprovalPolicy, Governance

WRITE_OFF = ApprovalPolicy(
    policy="approve-write-off",
    row="write-off",
    prompt="approve this write-off?",
    measure="amount",
    approvers={"controller": 1000},
    terms=("amount",),
)
OFFICE = Governance(gate="office", policies=(WRITE_OFF,))

OUTCOME = {
    ("approve", "controller"): "completed",
    ("reject", "controller"): "failed",
    ("approve", "auditor"): "waiting",
}
"""The write-off's state once a worker resumes it under a decision: the auditor is no approver of
`WRITE_OFF`, so the gate asks again and the run waits."""


def writes_off(run_id: str, amount: int):
    yield from append_ledger(
        LedgerRow(
            event_id=compose_key(t"write-off:{Segment(run_id)}"),
            kind="write-off",
            amount=amount,
            proposed_by="office",
        )
    )
    return "written off"


def notes(run_id: str):
    yield from append_ledger(
        LedgerRow(
            event_id=compose_key(t"note:{Segment(run_id)}"), kind="note", proposed_by="office"
        )
    )
    return "noted"


def ledger_of(engine, run_id: str | None):
    match engine:
        case SqliteApp():
            return SqliteLedger(engine.conn, run_id, engine.write_lock)
        case _:
            from _durable import pg_ledger

            return pg_ledger(run_id, dsn=engine.dsn)


def work(engine) -> None:
    for _ in range(12):
        if not engine.work_batch():
            break


def register_office(engine) -> None:
    """Register the office's workflows on `engine`: a write-off that waits on the controller's
    approval, and a note that completes."""

    @engine.register_task("write-off", governance=OFFICE)
    def written_off(params, ctx):
        return DurableHandler(
            ctx,
            MeteredInterpreter(llm=lambda _op: ({}, Usage()), tools=lambda _op: "ran"),
            ledger=ledger_of(engine, params["run_id"]),
        ).run(lambda: writes_off(params["run_id"], 500))

    @engine.register_task("note")
    def noted(params, ctx):
        return DurableHandler(
            ctx,
            MeteredInterpreter(llm=lambda _op: ({}, Usage()), tools=lambda _op: "ran"),
            ledger=ledger_of(engine, params["run_id"]),
        ).run(lambda: notes(params["run_id"]))


def spawn_office(engine) -> dict[str, str]:
    """A write-off waiting on the controller's approval, then a note that completes; their ledger
    run ids by workflow."""
    run_ids = {name: f"r-{name}-{uuid4().hex[:8]}" for name in ("write-off", "note")}
    register_office(engine)
    engine.spawn("write-off", {"run_id": run_ids["write-off"]})
    engine.spawn("note", {"run_id": run_ids["note"]})
    work(engine)
    return run_ids


@contextmanager
def office_store(kind: str, tmp_path: Path) -> Iterator[tuple[Any, str, str]]:
    """An engine of `kind`, sqlite or postgres, to write with, and the URL and queue the verbs name
    the same store by."""
    if kind == "sqlite":
        url = f"sqlite:///{tmp_path / 'runs.db'}"
        engine, queue = open(url), "default"
    else:
        from _durable import DSN, pg_ready

        if not pg_ready():
            pytest.skip("needs Postgres/Absurd (just pgt-up)")
        url, queue = DSN, "op_" + uuid4().hex[:12]
        engine = open(url, queue=queue)
        assert isinstance(engine, AbsurdEngine)
        engine.app.create_queue()
    try:
        yield engine, url, queue
    finally:
        if isinstance(engine, AbsurdEngine):
            engine.app.drop_queue()
        engine.close()
