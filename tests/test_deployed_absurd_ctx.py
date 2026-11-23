"""A body registered on either engine, handing the handler the ctx the engine gave it, runs a
gather's waits the same way: each branch waits on its framed event, and the run ends with both."""

from contextlib import closing
from typing import Any
from uuid import uuid4

import pytest
from _durable import absurd, pg_ready

from effective.api import await_event, call_tool, gather, gather_frame
from effective.engines import TaskState
from effective.engines.absurd import SdkCtx
from effective.handlers.durable import DurableHandler
from effective.keys import Subject, compose_key


class _NoDomain:
    def run(self, op: Any) -> Any:
        raise AssertionError(f"no domain op expected, got {op}")


class _Named:
    def run(self, op: Any) -> Any:
        return op.name


def _deployed(engine: Any, workflow: Any) -> Any:
    name = f"deployed-{uuid4().hex[:8]}"
    engine.register_task(name)(lambda params, ctx: DurableHandler(ctx, _NoDomain()).run(workflow))
    return engine.spawn(name, {})


def test_a_deployed_body_awaits_in_each_gather_branch(engine):
    token = uuid4().hex[:8]
    first, second = (compose_key(t"ev:{Subject(f'e{token}{i}')}") for i in (0, 1))

    def waits():
        return (yield from gather([lambda n=n: await_event(n, dict) for n in (first, second)]))

    task = _deployed(engine, waits)
    engine.work_batch()
    assert engine.run_until_result(task).state == TaskState.WAITING
    engine.emit_event(gather_frame(0, 0, first), {"n": 0})
    assert engine.run_until_result(task).state == TaskState.WAITING
    engine.emit_event(gather_frame(0, 1, second), {"n": 1})
    snap = engine.run_until_result(task)

    assert (snap.state, snap.result) == (TaskState.COMPLETED, [{"n": 0}, {"n": 1}]), snap


def test_a_branch_that_changes_an_awaited_payload_changes_nothing_a_later_await_reads(engine):
    event = compose_key(t"ev:{Subject(f'e{uuid4().hex[:8]}')}")

    def changes():
        first = yield from await_event(event, dict)
        first["nested"].append(2)
        return (yield from await_event(event, dict))

    def waits():
        return (yield from gather([changes]))

    engine.emit_event(gather_frame(0, 0, event), {"nested": [1]})
    snap = engine.run_until_result(_deployed(engine, waits))

    assert (snap.state, snap.result) == (TaskState.COMPLETED, [{"nested": [1]}]), snap


@pytest.mark.skipif(not pg_ready(), reason="needs Postgres/Absurd (just pgt-up)")
def test_a_body_over_sdk_ctx_checkpoints_and_waits_with_its_branches_in_index_order():
    """`SdkCtx`, the adapter a body chooses for branches in index order, runs a step, a top-level
    wait and a branch's wait."""
    event = compose_key(t"ev:{Subject(f'e{uuid4().hex[:8]}')}")

    def steps_then_waits():
        named = yield from call_tool("a", {}, str)
        return [named, (yield from await_event(event, dict))]

    def waits_in_a_branch():
        return (yield from gather([lambda: await_event(event, dict)]))

    with closing(absurd()) as engine:
        tasks = []
        for workflow in (steps_then_waits, waits_in_a_branch):
            name = f"sdk-{uuid4().hex[:8]}"
            engine.register_task(name)(
                lambda params, ctx, w=workflow: DurableHandler(SdkCtx(ctx), _Named()).run(w)
            )
            tasks.append(engine.spawn(name, {}, max_attempts=1))
        engine.work_batch()
        engine.work_batch()
        engine.emit_event(event, {"n": 0})
        engine.emit_event(gather_frame(0, 0, event), {"n": 1})
        top, branched = (engine.run_until_result(task) for task in tasks)

    assert top is not None
    assert branched is not None
    assert (top.state, top.result) == (TaskState.COMPLETED, ["a", {"n": 0}]), top
    assert (branched.state, branched.result) == (TaskState.COMPLETED, [{"n": 1}]), branched
