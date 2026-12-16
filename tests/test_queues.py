"""A queue scopes a store's runs on both engines, as Absurd's queues do: a worker claims only its
own queue's tasks, and an idempotency key, an event's name, and the policy in force are each one
per queue. The ledger is the store's. SQLite keeps its queues in one file, so one transaction
reaches every queue and the ledger."""

import re
import shlex
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import pytest

from effective import nouns, operating, runread
from effective.api import await_event, compose_key, gather, gather_frame
from effective.cli import group
from effective.command import run as run_command
from effective.cost import MeteredInterpreter, Usage
from effective.engines import open
from effective.engines import sqlite as sqlite_engine
from effective.engines.absurd import AbsurdEngine
from effective.engines.sqlite import QueueNameRefused, SqliteApp, UnqueuedStore
from effective.handlers.durable import DurableHandler
from effective.permission import ApprovalPolicy, Governance

type Engine = SqliteApp | AbsurdEngine

sqlite_engine_has = sqlite_engine.has_queues

REVIEW = compose_key(t"review")

WRITE_OFF = Governance(
    gate="write-off",
    policies=(
        ApprovalPolicy(
            policy="approve-write-off",
            row="write-off",
            prompt="approve this write-off?",
            measure="amount",
            approvers={"controller": 1000},
            terms=("amount",),
        ),
    ),
)


def _review():
    return (yield from await_event(REVIEW, dict))


def _gathered():
    return (yield from gather([lambda: await_event(REVIEW, dict)]))


def _reviewed_in_a_branch(_params, ctx):
    return DurableHandler(
        ctx, MeteredInterpreter(llm=lambda _op: ({}, Usage()), tools=lambda _op: "ran")
    ).run(_gathered)


def _reviewed(_params, ctx):
    return DurableHandler(
        ctx, MeteredInterpreter(llm=lambda _op: ({}, Usage()), tools=lambda _op: "ran")
    ).run(_review)


@pytest.fixture(params=["sqlite", "postgres"])
def store(request, tmp_path: Path) -> Iterator[tuple[str, Callable[[str], Engine]]]:
    """A store's URL, and an engine on it working the queue it is given."""
    opened: list[Engine] = []
    if request.param == "sqlite":
        url = f"sqlite:///{tmp_path / 'runs.db'}"
    else:
        from _durable import DSN, pg_ready

        if not pg_ready():
            pytest.skip("needs Postgres/Absurd (just pgt-up)")
        url = DSN

    def on(queue: str) -> Engine:
        engine = open(url, queue=queue)
        if isinstance(engine, AbsurdEngine):
            engine.app.create_queue()
        engine.register_task("reviewed")(_reviewed)
        engine.register_task("reviewed in a branch")(_reviewed_in_a_branch)
        opened.append(engine)
        return engine

    try:
        yield url, on
    finally:
        for engine in opened:
            if isinstance(engine, AbsurdEngine):
                engine.app.drop_queue()
            engine.close()


def _queues() -> tuple[str, str]:
    mark = uuid4().hex[:8]
    return f"paid_{mark}", f"held_{mark}"


def test_a_worker_claims_only_its_own_queues_runs(store):
    url, on = store
    paid_queue, held_queue = _queues()
    paid, held = on(paid_queue), on(held_queue)
    task = paid.spawn("reviewed", {}, max_attempts=1)

    assert not held.work_batch()
    assert paid.work_batch()
    assert [run.task_id for run in runread.runs(url, queue=paid_queue)] == [task]
    assert runread.runs(url, queue=held_queue) == ()


def test_an_idempotency_key_names_one_task_per_queue(store):
    _url, on = store
    paid_queue, held_queue = _queues()
    paid, held = on(paid_queue), on(held_queue)

    first = paid.spawn("reviewed", {}, idempotency_key="case-1")
    again = paid.spawn("reviewed", {}, idempotency_key="case-1")
    elsewhere = held.spawn("reviewed", {}, idempotency_key="case-1")

    assert first == again
    assert elsewhere != first


def test_an_event_wakes_only_the_runs_of_the_queue_it_is_sent_on(store):
    _url, on = store
    paid_queue, held_queue = _queues()
    paid, held = on(paid_queue), on(held_queue)
    task = held.spawn("reviewed", {}, max_attempts=1)
    held.work_batch()

    paid.emit_event(REVIEW, {"by": "paid"})
    assert not held.work_batch()
    held.emit_event(REVIEW, {"by": "held"})
    assert held.work_batch()
    snapshot = held.fetch_task_result(task)
    assert snapshot is not None
    assert snapshot.result == {"by": "held"}


def test_an_event_sent_on_another_queue_before_a_run_waits_does_not_answer_it(store):
    url, on = store
    paid_queue, held_queue = _queues()
    paid, held = on(paid_queue), on(held_queue)
    paid.emit_event(REVIEW, {"by": "paid"})
    task = held.spawn("reviewed", {}, max_attempts=1)
    held.work_batch()

    (run,) = runread.runs(url, queue=held_queue)
    assert run.waiting_on is not None
    held.emit_event(REVIEW, {"by": "held"})
    held.work_batch()
    snapshot = held.fetch_task_result(task)
    assert snapshot is not None
    assert snapshot.result == {"by": "held"}


def test_a_branch_does_not_find_an_event_sent_on_another_queue(store):
    """A gather branch reads a delivered event by peeking, not by parking, so it reads the
    queue's events table through its own path on each engine."""
    _url, on = store
    paid_queue, held_queue = _queues()
    paid, held = on(paid_queue), on(held_queue)
    branch = gather_frame(0, 0, REVIEW)
    paid.emit_event(branch, {"by": "paid"})
    task = held.spawn("reviewed in a branch", {}, max_attempts=1)
    held.work_batch()
    held.emit_event(branch, {"by": "held"})
    while held.work_batch():
        pass

    snapshot = held.fetch_task_result(task)
    assert snapshot is not None
    assert snapshot.result == [{"by": "held"}]


def test_a_run_is_read_cancelled_and_fetched_only_through_its_own_queue(store):
    url, on = store
    paid_queue, held_queue = _queues()
    paid, held = on(paid_queue), on(held_queue)
    task = held.spawn("reviewed", {}, max_attempts=1)
    held.work_batch()

    assert paid.fetch_task_result(task) is None
    assert runread.tape(url, task, queue=paid_queue) == ()
    assert runread.tape(url, task, queue=held_queue) != ()
    with pytest.raises(LookupError):
        paid.cancel(task)
    (run,) = runread.runs(url, queue=held_queue)
    assert run.waiting_on is not None


def test_each_queue_keeps_its_own_policy(store):
    url, on = store
    paid_queue, held_queue = _queues()
    paid, held = on(paid_queue), on(held_queue)

    paid.set_root(WRITE_OFF, by="cfo")

    assert paid.root() is not None
    assert held.root() is None
    assert [r.set_by for r in runread.root_history(url, queue=paid_queue)] == ["cfo"]
    assert runread.root_history(url, queue=held_queue) == ()
    assert held.set_root(WRITE_OFF, by="cfo").revision == 1


def test_a_task_registered_on_one_queue_is_not_spawned_on_another(store):
    _url, on = store
    paid_queue, held_queue = _queues()
    paid = on(paid_queue)

    with pytest.raises(ValueError, match="registered for queue"):
        paid.spawn("reviewed", {}, idempotency_key="case-1", queue=held_queue)


def _before_queues(path: Path) -> None:
    """A store as this engine wrote it before queues: a waiting run, its event not yet sent, a
    second event sent, and one revision of the root."""
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(
            "CREATE TABLE tasks (task_id UUID PRIMARY KEY, name TEXT NOT NULL,"
            " params TEXT NOT NULL, state TEXT NOT NULL, attempt INTEGER NOT NULL DEFAULT 1,"
            " max_attempts INTEGER NOT NULL DEFAULT 5, available_at REAL NOT NULL DEFAULT 0,"
            " waiting_event TEXT, claimed_by TEXT, claim_expires_at REAL, result TEXT,"
            " failure TEXT, idempotency_key TEXT);"
            "CREATE TABLE checkpoints (task_id UUID NOT NULL, name TEXT NOT NULL, state TEXT,"
            " PRIMARY KEY (task_id, name));"
            "CREATE TABLE events (name TEXT NOT NULL PRIMARY KEY, payload TEXT,"
            " emitted_at REAL NOT NULL DEFAULT (unixepoch('subsec')));"
            "CREATE TABLE root_scope (revision INTEGER PRIMARY KEY, governance TEXT NOT NULL,"
            " set_by TEXT NOT NULL, set_at REAL NOT NULL);"
            "CREATE UNIQUE INDEX tasks_idempotency ON tasks (name, idempotency_key);"
            "CREATE INDEX tasks_by_idempotency_key ON tasks (idempotency_key);"
        )
        conn.execute(
            "INSERT INTO tasks (task_id, name, params, state, waiting_event, idempotency_key)"
            " VALUES ('0193c0de-0000-7000-8000-000000000001', 'reviewed', '{}', 'waiting',"
            " 'review', 'case-1')"
        )
        conn.execute("INSERT INTO events (name, payload) VALUES ('sent', '{\"by\": \"ops\"}')")
        conn.execute(
            "INSERT INTO root_scope VALUES (1, ?, 'cfo', 0)", (WRITE_OFF.model_dump_json(),)
        )
        conn.commit()


def test_a_store_written_before_queues_reads_only_once_an_engine_has_opened_it(tmp_path):
    path = tmp_path / "runs.db"
    _before_queues(path)

    with pytest.raises(UnqueuedStore):
        runread.runs(path)

    SqliteApp(str(path)).close()

    (run,) = runread.runs(path)
    assert run.waiting_on == "review"
    assert runread.delivered(path, "sent") == {"by": "ops"}
    assert [r.set_by for r in runread.root_history(path)] == ["cfo"]


def test_a_store_written_before_queues_keeps_its_keys_and_policy_on_the_default_queue(tmp_path):
    path = tmp_path / "runs.db"
    _before_queues(path)
    app = SqliteApp(str(path))
    app.register_task("reviewed")(_reviewed)

    kept = app.spawn("reviewed", {}, idempotency_key="case-1")
    revision = app.set_root(WRITE_OFF, by="cfo").revision
    app.close()

    assert str(kept) == "0193c0de-0000-7000-8000-000000000001"
    assert revision == 2


def test_a_store_whose_queues_fail_to_be_added_is_left_as_it_was(tmp_path, monkeypatch):
    """The queues are added in one transaction: a failure after the tasks gain their column, in
    moving the events, leaves the store as it was written, and an engine opening it later adds
    them whole."""
    path = tmp_path / "runs.db"
    _before_queues(path)
    monkeypatch.setattr(sqlite_engine, "_EVENTS_QUEUED", "INSERT INTO nowhere VALUES (1);")

    with pytest.raises(sqlite3.OperationalError):
        SqliteApp(str(path))

    with closing(sqlite3.connect(path)) as conn:
        assert not sqlite_engine.has_queues(conn)
    monkeypatch.undo()
    SqliteApp(str(path)).close()
    assert runread.delivered(path, "sent") == {"by": "ops"}


@pytest.mark.parametrize("queue", ["", "q" * 58])
def test_a_queue_absurd_would_refuse_is_refused_before_the_store_is_opened(tmp_path, queue):
    path = tmp_path / "runs.db"
    with pytest.raises(QueueNameRefused):
        SqliteApp(str(path), queue=queue)
    assert not path.exists()


def test_an_engine_that_finds_another_has_just_added_the_queues_opens_the_store(
    tmp_path, monkeypatch
):
    """Two workers open one old store at once: both find it without queues, and the second to
    take the write lock finds the first's work done."""
    path = tmp_path / "runs.db"
    _before_queues(path)
    SqliteApp(str(path)).close()
    answers = iter([False])
    monkeypatch.setattr(
        sqlite_engine, "has_queues", lambda conn: next(answers, sqlite_engine_has(conn))
    )

    SqliteApp(str(path)).close()

    assert [run.waiting_on for run in runread.runs(path)] == ["review"]


def test_a_store_written_before_queues_is_refused_with_the_command_that_sets_it_up(
    tmp_path, capsys
):
    path = tmp_path / "my runs.db"
    _before_queues(path)
    cli = group("effective", **nouns.commands())

    assert run_command(cli, ["run", "list", "--store", str(path)]) == 2
    # The refusal is markdown, so the text it quotes arrives escaped: unescape it as a renderer
    # would.
    said = re.sub(r"\\(.)", r"\1", capsys.readouterr().err)
    suggested = re.search(r"`effective (store init [^`]+)`", said)
    assert suggested is not None
    assert run_command(cli, shlex.split(suggested[1])) == 0
    (run,) = operating.runs(path)
    assert run.waiting_on == "review"
