"""A SQLite worker's claim is one write transaction: another connection cannot write between the
claim's choice of a task and its marking the task running, so a cancel either comes before the
claim, and the task never runs, or after it, and the running attempt finds it cancelled."""

import sqlite3

import pytest

from effective.engines.sqlite import SqliteApp


def test_no_other_connection_writes_between_the_claims_choice_and_its_mark(tmp_path, monkeypatch):
    path = str(tmp_path / "runs.db")
    worker, canceller = SqliteApp(path), SqliteApp(path)
    canceller.conn.execute("PRAGMA busy_timeout = 0")
    worker.register_task("task")(lambda params, ctx: "done")
    task = worker.spawn("task", {})
    chosen = worker.conn
    refused: list[BaseException] = []

    class Choosing:
        """The worker's connection, cancelling from the other connection once a task is chosen."""

        def __getattr__(self, name):
            return getattr(chosen, name)

        def execute(self, sql, *args):
            found = chosen.execute(sql, *args)
            if sql.startswith("SELECT task_id FROM tasks"):
                try:
                    canceller.cancel(task)
                except sqlite3.OperationalError as locked:
                    refused.append(locked)
            return found

    monkeypatch.setattr(worker, "conn", Choosing())
    worker.work_batch()
    monkeypatch.undo()
    assert [str(error) for error in refused] == ["database is locked"]
    (state,) = chosen.execute("SELECT state FROM tasks").fetchone()
    assert state == "completed"
    worker.close()
    canceller.close()


@pytest.mark.parametrize("cancelled_first", [True, False])
def test_a_cancel_before_the_claim_stops_the_run_and_one_after_it_finds_it_finished(
    tmp_path, cancelled_first
):
    path = str(tmp_path / "runs.db")
    worker, canceller = SqliteApp(path), SqliteApp(path)
    worker.register_task("task")(lambda params, ctx: "done")
    task = worker.spawn("task", {})
    if cancelled_first:
        canceller.cancel(task)
    worker.work_batch()
    canceller.cancel(task)
    (state,) = worker.conn.execute("SELECT state FROM tasks").fetchone()
    assert state == ("cancelled" if cancelled_first else "completed")
    worker.close()
    canceller.close()
