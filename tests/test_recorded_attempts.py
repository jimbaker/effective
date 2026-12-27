"""Which attempt of a run recorded each step, as each engine's store keeps it: a run taken up again
says which steps the attempt before it had recorded."""

from collections.abc import Iterator
from contextlib import closing
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from _office import office_store, work

from effective import engines, runread
from effective.api import call_tool
from effective.cost import MeteredInterpreter
from effective.engines.sqlite import SqliteApp
from effective.handlers.durable import DurableHandler

pytestmark = pytest.mark.unit


@pytest.fixture(params=["sqlite", "postgres"])
def store(request, tmp_path: Path) -> Iterator[Any]:
    with office_store(request.param, tmp_path) as opened:
        yield opened


def _failing_once(engine: Any, tool: str) -> UUID:
    """A run of three tool calls whose `tool` raises the first time, worked until it is done."""
    failed: list[str] = []

    def answered(op: Any) -> str:
        if op.name == tool and not failed:
            failed.append(op.name)
            raise RuntimeError("the service is down")
        return op.name

    def program() -> Any:
        for name in ("first", "second", "third"):
            yield from call_tool(name, {}, str)

    @engine.register_task("three", default_max_attempts=3)
    def body(params: dict[str, Any], ctx: Any) -> None:
        domain = MeteredInterpreter(llm=_no_model, tools=answered)
        with engines.ledger(engine, "r-1") as ledger:
            DurableHandler(ctx, domain, ledger=ledger).run(program)

    task = engine.spawn("three", {})
    work(engine)
    return task


def _no_model(op: Any) -> Any:
    raise AssertionError(f"no model is asked here: {op!r}")


def _attempts(url: Any, queue: str, task: UUID) -> list[int | None]:
    with runread.opened(url, queue=queue) as reads:
        tape = reads.tape(task)
    return [step.attempt for step in tape if "tool:" in step.key.stored()]


@pytest.mark.parametrize(
    ("failing", "attempts"),
    [(None, [1, 1, 1]), ("first", [2, 2, 2]), ("second", [1, 2, 2])],
)
def test_each_recorded_step_names_the_attempt_that_recorded_it(store, failing, attempts):
    engine, url, queue = store
    assert _attempts(url, queue, _failing_once(engine, failing)) == attempts


def test_a_store_written_before_attempts_were_kept_reads_and_goes_on(tmp_path):
    path = tmp_path / "old.db"
    with closing(SqliteApp(str(path))) as engine:
        task = _failing_once(engine, "second")
        engine.conn.execute("ALTER TABLE checkpoints DROP COLUMN attempt")
    assert _attempts(path, "default", task) == [None, None, None]
    with closing(SqliteApp(str(path))) as engine:
        later = _failing_once(engine, "second")
    assert _attempts(path, "default", task) == [None, None, None]
    assert _attempts(path, "default", later) == [1, 2, 2]
