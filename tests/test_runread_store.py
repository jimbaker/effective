"""`effective.runread` reads a store named by URL, SQLite or Postgres, read-only: what a command
or a pane needs to list runs, show one, and read the root's history on either engine."""

import sqlite3
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import pytest

from effective import operating, runread
from effective.api import append_ledger, await_event, call_tool, compose_key
from effective.cost import MeteredInterpreter, Usage
from effective.engines import open
from effective.engines.absurd import AbsurdEngine
from effective.engines.sqlite import SqliteApp, SqliteLedger, read_only
from effective.handlers.durable import DurableHandler
from effective.keys import Segment
from effective.ops import LedgerRow
from effective.permission import ApprovalPolicy, Governance
from effective.runread import StoreNotFound, UnreadableLocation
from effective.runs import RunState, UnmappedState

WRITE_OFF = ApprovalPolicy(
    policy="approve-write-off",
    row="write-off",
    prompt="approve this write-off?",
    measure="amount",
    approvers={"controller": 1000},
    terms=("amount",),
)


def _ok(run_id: str):
    yield from call_tool("work", {}, str)
    yield from append_ledger(
        LedgerRow(
            event_id=compose_key(t"note:{Segment(run_id)}"), kind="note", proposed_by="office"
        )
    )
    return "done"


def _boom(_run_id: str):
    raise ValueError("the payload was not what the park awaited")
    yield  # pragma: no cover  -- a workflow is a generator


def _parks(run_id: str):
    return (yield from await_event(compose_key(t"review:{Segment(run_id)}"), dict))


WORKFLOWS = {"ok": _ok, "boom": _boom, "parks": _parks}


@pytest.fixture(params=["sqlite", "postgres"])
def store(request, tmp_path: Path):
    """An engine to write with, and the URL and queue a reader names the same store by."""
    if request.param == "sqlite":
        url = f"sqlite:///{tmp_path / 'runs.db'}"
        engine, queue = open(url), "default"
    else:
        from _durable import DSN, pg_ready

        if not pg_ready():
            pytest.skip("needs Postgres/Absurd (just pgt-up)")
        url, queue = DSN, "read_" + uuid4().hex[:12]
        engine = open(url, queue=queue)
        assert isinstance(engine, AbsurdEngine)
        engine.app.create_queue()
    try:
        yield engine, url, queue
    finally:
        if isinstance(engine, AbsurdEngine):
            engine.app.drop_queue()
        engine.close()


def _ledger(engine, run_id: str):
    match engine:
        case SqliteApp():
            return SqliteLedger(engine.conn, run_id, engine.write_lock)
        case _:
            from _durable import pg_ledger

            return pg_ledger(run_id, dsn=engine.dsn)


def _ran(engine) -> dict[str, str]:
    """Spawn one run of each workflow, oldest `ok`, and work them; the ledger's run ids."""
    run_ids = {name: f"r-{name}-{uuid4().hex[:8]}" for name in WORKFLOWS}
    for name, workflow in WORKFLOWS.items():

        @engine.register_task(name)
        def task(params, ctx, _wf=workflow):
            return DurableHandler(
                ctx,
                MeteredInterpreter(llm=lambda _op: ({}, Usage()), tools=lambda _op: "ran"),
                ledger=_ledger(engine, params["run_id"]),
            ).run(lambda: _wf(params["run_id"]))

    for name in WORKFLOWS:
        engine.spawn(name, {"run_id": run_ids[name]}, max_attempts=1)
    for _ in range(12):
        if not engine.work_batch():
            break
    return run_ids


def test_runs_read_by_url_tell_the_three_endings_apart_newest_first(store):
    engine, url, queue = store
    _ran(engine)
    runs = runread.runs(url, queue=queue)
    assert [(r.task_name, r.state) for r in runs] == [
        ("parks", RunState.PARKED),
        ("boom", RunState.FAILED),
        ("ok", RunState.COMPLETED),
    ]
    parks, boom, ok = runs
    assert "the payload was not what the park awaited" in (boom.failure or "")
    assert ok.failure is None
    assert parks.waiting_on is not None
    assert "review" in parks.waiting_on


def test_one_run_read_by_url_shows_its_record_its_park_and_its_ledger(store):
    engine, url, queue = store
    run_ids = _ran(engine)
    by_name = {r.task_name: r for r in runread.runs(url, queue=queue)}

    assert by_name["ok"].run_id == run_ids["ok"]
    rows = runread.ledger(url, by_name["ok"].run_id, queue=queue)
    assert [row["kind"] for row in rows] == ["note"]
    assert runread.status(url, by_name["ok"].task_id, queue=queue) == by_name["ok"]
    assert runread.status(url, uuid4(), queue=queue) is None
    assert runread.view(url, by_name["ok"].task_id, queue=queue).nodes

    parked = by_name["parks"].task_id
    assert [p.task_id for p in runread.parks(url, parked, queue=queue)] == [parked]
    assert runread.parks(url, by_name["ok"].task_id, queue=queue) == ()
    assert runread.tape(url, by_name["ok"].task_id, queue=queue)


def test_every_run_s_keys_read_at_once_are_the_keys_of_each_run_s_tape(store):
    """`keys()` reads every run's tape but its states, which a page over many runs does without."""
    engine, url, queue = store
    _ran(engine)
    _ran(engine)
    with runread.opened(url, queue=queue) as reads:
        tapes = {run.task_id: reads.tape(run.task_id) for run in reads.runs()}
        kept = {task: tuple(c.key for c in tape) for task, tape in tapes.items() if tape}
        assert reads.keys() == kept
    assert any(len(keys) > 1 for keys in kept.values())


def test_a_run_that_moves_on_between_two_reads_is_read_in_one_state(store):
    """A page that counts runs reads their states and then their keys: a run finished between the
    two would otherwise count as waiting in a phase it waited in no longer."""
    engine, url, queue = store
    _ran(engine)
    with runread.opened(url, queue=queue) as reads:
        (parked,) = (run for run in reads.runs() if run.state == RunState.PARKED)
        assert parked.waiting_on is not None
        operating.send(url, parked.waiting_on, {}, queue=queue)
        for _ in range(4):
            engine.work_batch()
        assert [park.task_id for park in reads.parks()] == [parked.task_id]
        assert reads.runs()[0].state == RunState.PARKED
    (moved,) = (run for run in runread.runs(url, queue=queue) if run.task_id == parked.task_id)
    assert moved.state == RunState.COMPLETED


def test_the_roots_history_reads_every_revision_in_order_with_who_set_it(store):
    engine, url, queue = store
    assert runread.root_history(url, queue=queue) == ()
    first = Governance(gate="office", policies=(WRITE_OFF,))
    second = Governance(gate="firm", policies=(WRITE_OFF,))
    engine.set_root(first, by="cfo")
    engine.set_root(second, by="controller")
    history = runread.root_history(url, queue=queue)
    assert [(r.revision, r.governance, r.set_by) for r in history] == [
        (1, first, "cfo"),
        (2, second, "controller"),
    ]
    assert history[0].set_at <= history[1].set_at


def test_a_sqlite_store_is_named_by_a_path_or_a_url(tmp_path):
    path = tmp_path / "runs.db"
    engine = open(f"sqlite:///{path}")
    _ran(engine)
    engine.close()
    assert runread.runs(path) == runread.runs(str(path)) == runread.runs(f"sqlite:///{path}")


@pytest.mark.parametrize(
    ("location", "refused"),
    [
        ("sqlite://", UnreadableLocation),
        ("sqlite:///x.db?mode=rw", UnreadableLocation),
        ("mysql://host/db", UnreadableLocation),
    ],
)
def test_a_location_no_reader_can_open_is_refused(location, refused):
    with pytest.raises(refused):
        runread.runs(location)


def test_reading_a_missing_sqlite_store_creates_nothing(tmp_path):
    missing = tmp_path / "typo.db"
    with pytest.raises(StoreNotFound):
        runread.runs(f"sqlite:///{missing}")
    assert not missing.exists()


def test_a_file_name_sqlite_reads_as_uri_syntax_names_that_file_and_no_other(tmp_path):
    """`?`, `#`, and `%` in a store's file name are the file's name, not URI syntax: a read opens
    that file, read-only, and creates no other store."""
    from effective.checkpoints import read_sqlite_task
    from effective.parked import read_sqlite_parked
    from effective.runs import read_sqlite_runs

    path = tmp_path / "runs.db?mode=rw%23#copy"
    engine = SqliteApp(str(path))
    _ran(engine)
    engine.close()
    before = sorted(p.name for p in tmp_path.iterdir())
    parks, _, ok = runread.runs(path)
    assert [r.task_name for r in read_sqlite_runs(path)] == ["parks", "boom", "ok"]
    assert [p.task_id for p in read_sqlite_parked(path)] == [parks.task_id]
    assert read_sqlite_task(path, ok.task_id)
    with closing(read_only(path)) as conn, pytest.raises(sqlite3.OperationalError):
        conn.execute("CREATE TABLE written (x)")
    made = {p.name for p in tmp_path.iterdir()} - set(before)
    assert made <= {f"{path.name}-wal", f"{path.name}-shm"}  # a WAL store's own sidecars


def test_one_run_is_read_without_reading_the_others(tmp_path: Path):
    """A run is read by its id alone: a store whose other runs cannot be read still shows it, and
    reading each run a store holds costs a read of that run, not of the whole queue."""
    url = f"sqlite:///{tmp_path / 'runs.db'}"
    engine = open(url)
    try:
        _ran(engine)
    finally:
        engine.close()
    by_name = {r.task_name: r for r in runread.runs(url)}
    with closing(sqlite3.connect(tmp_path / "runs.db")) as conn, conn:
        conn.execute("UPDATE tasks SET state = 'unknown' WHERE name = 'boom'")
    with pytest.raises(UnmappedState):
        runread.runs(url)
    assert runread.status(url, by_name["ok"].task_id) == by_name["ok"]
    assert runread.view(url, by_name["ok"].task_id).nodes
