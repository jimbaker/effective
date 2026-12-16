"""`runread`'s results: what each completed run returned, read in the snapshot that lists the runs,
so a reader that only reads opens no engine that writes."""

import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from uuid import UUID

import psycopg
import pytest
from _office import office_store, register_office, spawn_office, work

from effective import runread
from effective.engines.absurd import queue_table
from effective.runs import RunState


def _fail(params, ctx):
    raise RuntimeError("the books would not balance")


def _nothing(params, ctx):
    return None


@pytest.mark.parametrize("kind", ["sqlite", "postgres"])
def test_a_run_s_result_is_read_only_once_it_completes(kind, tmp_path: Path):
    with office_store(kind, tmp_path) as (engine, url, queue):
        spawn_office(engine)  # a note completes; a write-off waits on its approval
        engine.register_task("failing", default_max_attempts=1)(_fail)
        engine.register_task("nothing")(_nothing)
        engine.spawn("failing", {})
        engine.spawn("nothing", {})
        work(engine)
        engine.spawn("note", {"run_id": "r-still-ready"})  # spawned, never worked
        cancelled = engine.spawn("note", {"run_id": "r-cancelled"})
        engine.cancel(cancelled)
        with runread.opened(url, queue=queue) as reads:
            runs = reads.runs()
            results = reads.results(run.task_id for run in runs)
        states = {run.task_id: run.state for run in runs}
        assert sorted(states.values()) == sorted(
            [
                RunState.COMPLETED,
                RunState.COMPLETED,
                RunState.PARKED,
                RunState.FAILED,
                RunState.READY,
                RunState.CANCELLED,
            ]
        )
        assert results == {
            task_id: engine.fetch_task_result(task_id).result
            for task_id, state in states.items()
            if state is RunState.COMPLETED
        }
        assert sorted(results.values(), key=str) == [None, "noted"]


def _stored_result(url: str, queue: str, task_id: UUID, raw: str) -> None:
    """Write `raw`, JSON text, as the stored result of the completed task `task_id`."""
    if url.startswith("sqlite:"):
        with closing(sqlite3.connect(url.removeprefix("sqlite:///"))) as conn, conn:
            conn.execute("UPDATE tasks SET result = ? WHERE task_id = ?", (raw, str(task_id)))
    else:
        tasks = queue_table("t", queue)
        with psycopg.connect(url) as conn:
            conn.execute(
                t"UPDATE absurd.{tasks:i} SET completed_payload = {raw}::jsonb "
                t"WHERE task_id = {task_id}"
            )


@pytest.fixture
def digits_limited():
    """Python's limit on the digits it converts to an integer, at its default of 4,300."""
    held = sys.get_int_max_str_digits()
    sys.set_int_max_str_digits(4300)
    yield
    sys.set_int_max_str_digits(held)


@pytest.mark.parametrize("kind", ["sqlite", "postgres"])
def test_only_the_runs_asked_for_are_decoded(kind, tmp_path: Path, digits_limited):
    """A run not asked for is never decoded: here its stored result is a number with more digits
    than Python converts to an integer."""
    with office_store(kind, tmp_path) as (engine, url, queue):
        register_office(engine)
        asked, other = (engine.spawn("note", {"run_id": f"r-{n}"}) for n in range(2))
        work(engine)
        _stored_result(url, queue, other, "1" + "0" * 4400)
        with runread.opened(url, queue=queue) as reads:
            assert reads.results([asked]) == {asked: "noted"}
            assert reads.results([]) == {}
            with pytest.raises(ValueError, match="integer string conversion"):
                reads.results([other])


@pytest.mark.parametrize("kind", ["sqlite", "postgres"])
def test_a_result_that_arrives_after_the_first_read_is_absent_from_the_snapshot(
    kind, tmp_path: Path
):
    with office_store(kind, tmp_path) as (engine, url, queue):
        register_office(engine)
        engine.spawn("note", {"run_id": "r-late"})
        with runread.opened(url, queue=queue) as reads:
            ((listed),) = reads.runs()
            work(engine)  # the note completes while the snapshot is open
            assert reads.results([listed.task_id]) == {}
        assert listed.state is RunState.READY
        with runread.opened(url, queue=queue) as reads:
            assert reads.results([listed.task_id]) == {listed.task_id: "noted"}
