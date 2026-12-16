"""The root scope: the governance a store holds over every run it admits.

| what holds                                                        | where       | run on      |
|-------------------------------------------------------------------|-------------|-------------|
| a task carries the root in force at its insert, a duplicate       | the engine  | both        |
| spawn its first stamp                                             |             |             |
| no revision lands between an admission's read and insert          | the engine  | SQLite file |
| an admission commits apart from a worker's transaction            | the engine  | Postgres    |
| the root's history cannot be rewritten                            | the store   | both        |
| a parked run reads its record before its registration             | the handler | SQLite      |
| the root gates a run beside its own governance                    | the handler | SQLite      |
| the root and a run each approve a policy of one name              | the handler | SQLite      |
| a root's policy meets a kind that requires it                     | the handler | SQLite      |
| a decision is taken only from an approver the root in force names | the engine  | both        |
| a child is pinned to its parent's own governance alone            | the handler | SQLite      |
| a run marked for a root that its params lack is refused           | the handler | SQLite      |
"""

import json
import sqlite3
from contextlib import closing
from uuid import uuid4

import pytest
from _conformance import PG_DSN, Fault, SqliteBackend
from pydantic import ValidationError

from effective.api import append_ledger
from effective.cost import MeteredInterpreter, Usage
from effective.domain import SPAWN_TOOL
from effective.engines import sqlite as sqlite_engine
from effective.engines.sqlite import SqliteApp
from effective.handlers.durable import DurableHandler
from effective.interpreters.tools import make_tool_runner, spawn_tool
from effective.keys import Name, Segment, compose_key
from effective.ops import FEATURES_PARAM, GOVERNANCE_PARAM, ROOT_PARAM, LedgerRow
from effective.parked import answer
from effective.permission import (
    ApprovalPolicy,
    Governance,
    PositiveConfig,
    RootScope,
    Unregistered,
    bindings,
)
from effective.spawning import spawn_child

WRITE_OFF = ApprovalPolicy(
    policy="approve-write-off",
    row="write-off",
    prompt="approve this write-off?",
    measure="amount",
    approvers={"controller": 1000},
    terms=("amount",),
)
OFFICE = Governance(gate="office", policies=(WRITE_OFF,))
POSITIVE = Governance(
    gate="firm",
    policies=(
        PositiveConfig(
            policy="positive-write-off",
            rows=frozenset({"write-off"}),
            reason="a write-off moves a positive amount",
        ),
    ),
)


@pytest.fixture
def in_process():
    store = SqliteBackend()
    yield store
    store.close()


def _spawning(backend) -> MeteredInterpreter:
    return MeteredInterpreter(
        llm=lambda _op: ("", Usage()),
        tools=make_tool_runner({}, agents={SPAWN_TOOL: spawn_tool(backend.spawner)}),
    )


def _writes_off(amount: int):
    row = LedgerRow(
        event_id=compose_key(t"write-off-row:{Name('w0')}"),
        kind="write-off",
        amount=amount,
        proposed_by="office",
    )
    yield from append_ledger(row)
    return "written off"


def _registered(backend, program, governance: Governance | None = None) -> str:
    name = f"office-{uuid4().hex[:8]}"
    backend.register(
        name, lambda _rid: program(), _spawning(backend), Fault(), (), governance=governance
    )
    return name


def test_a_task_carries_the_root_in_force_when_it_was_inserted(rooted):
    name, root = f"noop-{uuid4().hex[:8]}", rooted.engine.root()
    held = None if root is None else root.model_dump(mode="json")
    once = compose_key(t"once:{Name(name)}").stored()
    before = rooted.engine.spawn(name, {})
    keyed = rooted.engine.spawn(name, {}, idempotency_key=once)
    first = rooted.engine.set_root(OFFICE, by="operator")
    during = rooted.engine.spawn(name, {})
    second = rooted.engine.set_root(POSITIVE, by="operator")
    after = rooted.engine.spawn(name, {})
    rekeyed = rooted.engine.spawn(name, {}, idempotency_key=once)
    stamps = {str(task): params[ROOT_PARAM] for task, params in rooted.enqueued(name)}
    assert (
        [stamps[str(task)] for task in (before, keyed, during, after)],
        rekeyed,
        rooted.engine.root(),
    ) == (
        [held, held, first.model_dump(mode="json"), second.model_dump(mode="json")],
        keyed,
        second,
    )


def test_a_roots_history_cannot_be_rewritten(rooted):
    rooted.engine.set_root(OFFICE, by="operator")
    rewrite = "UPDATE root_scope SET set_by = 'another'"
    if isinstance(rooted, SqliteBackend):
        replace = (
            "INSERT OR REPLACE INTO root_scope (revision, governance, set_by, set_at) "
            "VALUES (1, '{}', 'another', 0)"
        )
        for statement in (rewrite, replace):
            with pytest.raises(sqlite3.IntegrityError, match="append-only"):
                rooted.app.conn.execute(statement)
    else:
        import psycopg

        with (
            psycopg.connect(PG_DSN) as conn,
            pytest.raises(psycopg.errors.RaiseException, match="append-only"),
        ):
            conn.execute(rewrite)


def test_no_revision_lands_between_an_admissions_read_and_its_insert(tmp_path, monkeypatch):
    path = str(tmp_path / "store.db")
    with closing(SqliteApp(path)) as spawner, closing(SqliteApp(path)) as operator:
        first = operator.set_root(OFFICE, by="operator")
        operator.conn.execute("PRAGMA busy_timeout = 50")
        read = spawner._root
        refused: list[str] = []

        def then_set(queue: str | None = None) -> RootScope | None:
            held = read(queue)
            try:
                operator.set_root(POSITIVE, by="operator")
            except sqlite3.OperationalError as locked:
                refused.append(str(locked))
            return held

        monkeypatch.setattr(spawner, "_root", then_set)
        task = spawner.spawn("noop", {})
        ((stamp,),) = spawner.conn.execute(
            "SELECT json_extract(params, '$.__root__.revision') FROM tasks WHERE task_id = ?",
            (str(task),),
        ).fetchall()
        assert (refused, stamp, spawner.root()) == (["database is locked"], 1, first)


def test_an_admission_commits_apart_from_a_workers_open_transaction(rooted):
    if isinstance(rooted, SqliteBackend):
        pytest.skip("SQLite admits on the worker's own connection, under its lock")
    name = f"noop-{uuid4().hex[:8]}"
    worker = rooted.engine.app._conn
    with worker.transaction(force_rollback=True):
        rooted.engine.set_root(OFFICE, by="operator")
        rooted.engine.spawn(name, {})
    assert (len(rooted.enqueued(name)), rooted.engine.root() is not None) == (1, True)


def test_an_admission_reads_what_was_committed_when_its_lock_was_granted(rooted):
    """A database whose transactions default to REPEATABLE READ takes its snapshot before an
    admission's lock wait ends, and would read the revision the wait outlasted."""
    if isinstance(rooted, SqliteBackend):
        pytest.skip("SQLite's write transaction excludes every other writer")
    from effective.engines.absurd import _admission

    stricter = f"{PG_DSN}?options=-c%20default_transaction_isolation%3Drepeatable%5C%20read"
    conn, _ = _admission(stricter)
    with conn.transaction():
        ((isolation,),) = conn.execute("SHOW transaction_isolation").fetchall()
    assert isolation == "read committed"


def test_a_forked_process_admits_on_a_connection_of_its_own(rooted, monkeypatch):
    if isinstance(rooted, SqliteBackend):
        pytest.skip("SQLite admits on its app's connection")
    import os

    from effective.engines.absurd import _admission

    parents = _admission(PG_DSN)
    monkeypatch.setattr(os, "getpid", lambda: -1)
    childs = _admission(PG_DSN)
    assert (childs[0] is parents[0], childs[1] is parents[1], parents[0].closed) == (
        False,
        False,
        False,
    )
    childs[0].close()


def test_a_task_spawned_onto_another_queue_carries_that_queues_root(rooted, tmp_path):
    if isinstance(rooted, SqliteBackend):
        here = SqliteApp(str(tmp_path / "runs.db"))
        there = SqliteApp(str(tmp_path / "runs.db"), queue="held")
        try:
            held = there.set_root(POSITIVE, by="operator")
            here.set_root(OFFICE, by="operator")
            task = here.spawn(f"noop-{uuid4().hex[:8]}", {}, queue="held")
            (params,) = here.conn.execute(
                "SELECT params FROM tasks WHERE task_id = ? AND queue = 'held'", (task,)
            ).fetchone()
            assert json.loads(params)[ROOT_PARAM] == held.model_dump(mode="json")
        finally:
            here.close()
            there.close()
        return
    import psycopg

    from effective.engines.absurd import AbsurdEngine

    other = f"qroot{uuid4().hex[:8]}"
    with psycopg.connect(PG_DSN, autocommit=True) as conn:
        conn.execute(t"SELECT absurd.create_queue({other})")
    there = AbsurdEngine(PG_DSN, queue=other)
    try:
        held = there.set_root(POSITIVE, by="operator")
        rooted.engine.set_root(OFFICE, by="operator")
        name = f"noop-{uuid4().hex[:8]}"
        task = rooted.engine.spawn(name, {}, queue=other)
        with psycopg.connect(PG_DSN) as conn:
            ((stamp,),) = conn.execute(
                t"SELECT params -> {ROOT_PARAM} FROM absurd.{f't_{other}':i} "
                t"WHERE task_id = {task}"
            ).fetchall()
        assert stamp == held.model_dump(mode="json")
    finally:
        there.close()
        with psycopg.connect(PG_DSN, autocommit=True) as conn:
            conn.execute(t"SELECT absurd.drop_queue({other})")


def test_a_parked_run_its_root_governs_reads_its_record_before_its_registration(in_process):
    in_process.engine.set_root(OFFICE, by="operator")
    name = _registered(in_process, lambda: _writes_off(500))
    task = in_process.spawn(name, "r0")
    in_process.run_until_result(task)
    (asked,) = in_process.parked(task)
    effect = bindings(in_process.ledger_payloads("r0"), asked.wake_event)["root:approve-write-off"]
    in_process.register(
        name, lambda _rid: _writes_off(500), _spawning(in_process), Fault(), (), governance=OFFICE
    )
    decision = {"answers": {"root:approve-write-off": {"decision": "approve", "effect": effect}}}
    answer(in_process.engine, asked, decision, by=Segment("controller"))
    assert in_process.run_until_result(task).result == "written off"


@pytest.mark.parametrize(
    ("root", "own", "amount", "ends"),
    [
        (OFFICE, None, 500, "parked"),
        (POSITIVE, OFFICE, 500, "parked"),
        (POSITIVE, OFFICE, 0, "a write-off moves a positive amount"),
    ],
    ids=["the root alone", "beside its own", "refused by the root"],
)
def test_a_run_is_gated_by_its_stores_root_beside_its_own(in_process, root, own, amount, ends):
    in_process.engine.set_root(root, by="operator")
    task = in_process.spawn(_registered(in_process, lambda: _writes_off(amount), own), "r0")
    snap = in_process.run_until_result(task)
    assert ("parked" if in_process.parked(task) else str(snap.failure)).count(ends) > 0, snap


@pytest.mark.parametrize(
    ("row", "ends"),
    [("write-off", "a write-off moves a positive amount"), ("refund", "Ungoverned")],
    ids=["over the row it gates", "over another row"],
)
def test_a_kind_that_requires_a_policy_is_governed_by_its_roots_of_that_name_and_row(
    rooted, row, ends
):
    """A root policy of the name a task requires meets the requirement only over the kind of
    row the task names."""
    rooted.engine.set_root(POSITIVE, by="operator")
    token = uuid4().hex[:8]
    name, run, required = f"office-{token}", f"r-{token}", {"positive-write-off": row}

    def task(_params, ctx):
        with rooted.ledger(run) as ledger:
            handler = DurableHandler(ctx, _spawning(rooted), ledger=ledger, requires=required)
            return handler.run(lambda: _writes_off(0))

    rooted.register_body(name, task)
    snap = rooted.run_until_result(rooted.spawn(name, run))
    assert snap.failure is not None, snap
    assert ends in f"{snap.failure.kind}: {snap.failure.text}", snap


def test_a_child_is_pinned_to_its_parents_own_governance_and_stamped_with_its_root(in_process):
    child = f"writer-{uuid4().hex[:8]}"
    in_process.register(child, lambda _rid: _writes_off(500), _spawning(in_process), Fault(), ())
    root = in_process.engine.set_root(POSITIVE, by="operator")

    def spawns():
        yield from spawn_child(child, "c0", {"run_id": "r1"})
        return "spawned"

    in_process.run_until_result(in_process.spawn(_registered(in_process, spawns, OFFICE), "r0"))
    ((child_id, params),) = in_process.enqueued(child)
    in_process.run_until_result(child_id)
    assert (params[GOVERNANCE_PARAM], params[ROOT_PARAM], bool(in_process.parked(child_id))) == (
        OFFICE.model_dump(mode="json"),
        root.model_dump(mode="json"),
        True,
    )


@pytest.mark.parametrize(
    ("dropped", "ends"),
    [
        ({ROOT_PARAM}, "Unrooted"),
        ({ROOT_PARAM, "governance.root"}, "completed"),
    ],
    ids=["marked for a root", "spawned before the root"],
)
def test_a_run_whose_params_lack_its_stores_stamp(in_process, monkeypatch, dropped, ends):
    in_process.engine.set_root(OFFICE, by="operator")
    admitted = sqlite_engine.admitted

    def unstamped(params, *, root):
        stamped = admitted(params, root=root)
        features = {k: v for k, v in stamped[FEATURES_PARAM].items() if k not in dropped}
        kept = {k: v for k, v in stamped.items() if k not in dropped}
        return {**kept, FEATURES_PARAM: features}

    monkeypatch.setattr(sqlite_engine, "admitted", unstamped)
    snap = in_process.run_until_result(
        in_process.spawn(_registered(in_process, lambda: _writes_off(500)), "r0")
    )
    assert ends in f"{snap.state} {snap.failure}", snap


@pytest.mark.parametrize(
    ("policies", "refused"),
    [
        ((), "at least 1"),
        (({**WRITE_OFF.model_dump(), "policy": "root:w"},), "Segment"),
        (({**WRITE_OFF.model_dump(), "policy": "write off"},), "write off"),
        ((WRITE_OFF, WRITE_OFF), "named twice"),
    ],
    ids=["no policy", "a scope's spelling", "no key's spelling", "one name twice"],
)
def test_a_governance_holds_a_policy_named_apart_from_the_roots(policies, refused):
    with pytest.raises(ValidationError, match=refused):
        Governance.model_validate({"gate": "office", "policies": policies})


def test_the_root_and_a_run_each_approve_a_policy_they_both_name_by_their_own_approver(in_process):
    """One approver answers the run's ask; the root's waits for the root's approver."""
    cfo = WRITE_OFF.model_copy(update={"approvers": {"cfo": 1000, "controller": 0}})
    in_process.engine.set_root(Governance(gate="firm", policies=(cfo,)), by="operator")
    task = in_process.spawn(_registered(in_process, lambda: _writes_off(500), OFFICE), "r0")
    for approver, policy in (
        ("controller", "approve-write-off"),
        ("cfo", "root:approve-write-off"),
    ):
        in_process.run_until_result(task)
        (asked,) = in_process.parked(task)
        effect = bindings(in_process.ledger_payloads("r0"), asked.wake_event)[policy]
        decision = {"answers": {policy: {"decision": "approve", "effect": effect}}}
        answer(in_process.engine, asked, decision, by=Segment(approver))
    assert in_process.run_until_result(task).result == "written off"


LEFT = Governance(
    gate="office", policies=(WRITE_OFF.model_copy(update={"approvers": {"cfo": 1000}}),)
)
"""The office's root once its controller has left."""


@pytest.mark.parametrize(
    ("later", "by", "settles"),
    [((), "controller", True), ((), "stranger", False), ((LEFT,), "controller", False)],
    ids=["a registered approver", "an unregistered approver", "an approver who has left"],
)
def test_a_decision_is_taken_only_from_an_approver_the_root_in_force_registers(
    rooted, later, by, settles
):
    rooted.engine.set_root(OFFICE, by="operator")
    run = f"r-{uuid4().hex[:8]}"
    task = rooted.spawn(_registered(rooted, lambda: _writes_off(500)), run)
    rooted.run_until_result(task)
    (asked,) = rooted.parked(task)
    for revision in later:
        rooted.engine.set_root(revision, by="operator")
    effect = bindings(rooted.ledger_payloads(run), asked.wake_event)["root:approve-write-off"]
    decision = {"answers": {"root:approve-write-off": {"decision": "approve", "effect": effect}}}
    if settles:
        answer(rooted.engine, asked, decision, by=Segment(by))
    else:
        with pytest.raises(Unregistered, match=by):
            answer(rooted.engine, asked, decision, by=Segment(by))
    snap = rooted.run_until_result(task)
    assert (snap.result == "written off", bool(rooted.parked(task))) == (settles, not settles)
