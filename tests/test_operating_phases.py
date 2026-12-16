"""`operating.phase_counts`: for each phase a view draws, the runs that reached it, those waiting
in it, and those that failed after it, on either engine."""

from contextlib import AbstractContextManager, nullcontext
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from _office import office_store, work

from effective import operating, runread
from effective.api import await_event, await_until, call_tool, compose_key
from effective.cost import MeteredInterpreter, Usage
from effective.graph.view import RunGraph, phased, restrict
from effective.handlers.durable import DurableHandler
from effective.keys import Segment
from effective.operating import PhaseRecord
from effective.runs import RunState
from effective.testing import HeldClock

NAMED = {
    "governed": "open",
    "step;tool:open": "open",
    "step;tool:check": "check",
    "event;review": "review",
    "$awaitEvent:review": "review",
    "step;tool:close": "close",
}


def _view(graph: RunGraph) -> RunGraph:
    def of(key: str) -> str:
        named = (name for opener, name in NAMED.items() if key.startswith(opener))
        if (name := next(named, None)) is None:
            raise operating.OutsideView("no phase holds " + key)
        return name

    return phased(graph, of)


def _case(case: str, ending: str, until: str | None = None):
    """Open a case and check it; then finish, wait for a review, or run an op of no phase. A check
    that fails ends the run in the phase before it, since the failed op is on no tape."""
    if ending == "strays":
        return (yield from call_tool("wander", {}, str))
    yield from call_tool("open", {}, str)
    yield from call_tool("check", {"fails": ending == "fails"}, str)
    if until is not None:
        at = datetime.fromisoformat(until)
        yield from await_until(compose_key(t"review:{Segment(case)}"), dict, deadline=at)
    if ending == "waits":
        yield from await_event(compose_key(t"review:{Segment(case)}"), dict)
        yield from call_tool("close", {}, str)
    return "done"


@pytest.fixture(params=["sqlite", "postgres"])
def worked(request, tmp_path: Path):
    """A store holding one run of each ending: its engine, URL, and queue, and the task ids of the
    finished, the waiting, the failed, and the stray run."""
    with office_store(request.param, tmp_path) as (engine, url, queue):

        def tools(op):
            if op.args.get("fails"):
                raise ValueError("the check could not be made")
            return "ran"

        @engine.register_task("case")
        def case(params, ctx):
            interpreter = MeteredInterpreter(llm=lambda _op: ({}, Usage()), tools=tools)
            return DurableHandler(ctx, interpreter).run(
                lambda: _case(params["case"], params["ending"], params.get("until"))
            )

        for ending in ("finishes", "waits", "fails", "strays"):
            params = {"case": f"c{uuid4().hex}", "ending": ending}
            engine.spawn("case", params, max_attempts=1)
        work(engine)
        finished, waiting, failed, strayed = reversed(operating.runs(url, queue=queue))
        assert [r.state for r in (finished, waiting, failed)] == [
            "completed",
            "waiting",
            "failed",
        ], waiting.failure
        tasks = (run.task_id for run in (finished, waiting, failed, strayed))
        yield engine, url, queue, *tasks


def _counted(url: str, queue: str, task_ids: list[UUID], view: operating.View):
    with runread.opened(url, queue=queue) as reads:
        states = {run.task_id: run.state for run in reads.runs() if run.task_id in task_ids}
        return operating.phase_counts(states, reads.keys(), reads.parks(), view=view)


def _waiting(counted: operating.PhaseCounts) -> dict[str, tuple[UUID, ...]]:
    return {name: phase.waiting for name, phase in counted.phases.items()}


def test_each_phase_names_the_runs_that_reached_wait_in_and_failed_after_it(worked):
    _engine, url, queue, finished, waiting, failed, strayed = worked

    counted = _counted(url, queue, [finished, waiting, failed, strayed], _view)

    assert list(counted.outside) == [strayed], counted.outside
    assert counted.phases == {
        "open": PhaseRecord(reached=(failed, waiting, finished), failed=(failed,)),
        "check": PhaseRecord(reached=(waiting, finished)),
        "review": PhaseRecord(reached=(waiting,), waiting=(waiting,)),
    }
    assert "wander" in counted.outside[strayed]


def test_a_run_whose_wait_is_answered_moves_on_from_its_phase(worked):
    engine, url, queue, _finished, waiting, *_ = worked
    run = operating.run(url, waiting, queue=queue)
    assert run is not None
    asked = run.waiting_on
    assert asked is not None
    operating.send(url, asked, {}, queue=queue)
    work(engine)
    counted = _counted(url, queue, [waiting], _view)
    assert not counted.outside
    # Postgres keeps a record of the answered await, and SQLite keeps none.
    answered = set() if url.startswith("sqlite") else {"review"}
    assert _waiting(counted) == dict.fromkeys({"open", "check", "close"} | answered, ())


def test_a_run_whose_wait_the_view_hides_waits_in_no_phase(worked):
    _engine, url, queue, _finished, waiting, *_ = worked

    def hiding(graph: RunGraph) -> RunGraph:
        return _view(restrict(graph, lambda node: node.kind != "await"))

    counted = _counted(url, queue, [waiting], hiding)
    assert _waiting(counted) == {"open": (), "check": ()}


def test_a_failed_run_counts_at_the_last_op_the_view_shows(worked):
    _engine, url, queue, _finished, _waiting, failed, _strayed = worked

    def hiding(graph: RunGraph) -> RunGraph:
        return _view(restrict(graph, lambda node: node.key == "governed"))

    phases = _counted(url, queue, [failed], hiding).phases
    assert {name: phase.failed for name, phase in phases.items()} == {"open": (failed,)}


def test_a_wait_past_its_deadline_waits_in_no_phase_until_a_worker_takes_the_run(worked):
    """No answer reaches the wait any more, and the run has not moved on from it: it waits in
    neither the review nor the check before it."""
    engine, url, queue, *_ = worked
    until = datetime.now(UTC) + timedelta(days=1)
    case = {"case": f"c{uuid4().hex}", "ending": "expires", "until": until.isoformat()}
    task_id = engine.spawn("case", case, max_attempts=1)
    work(engine)
    with runread.opened(url, queue=queue) as reads:
        held = {task_id: RunState.PARKED}, reads.keys()
        before = operating.phase_counts(*held, reads.parks(), view=_view)
        assert _waiting(before)["review"] == (task_id,)
        after = until + timedelta(days=1)
        if url.startswith("sqlite"):
            clock: AbstractContextManager[object] = HeldClock(after)
        else:
            reads.conn.execute(
                "SELECT set_config('absurd.fake_now', %s, true)", (after.isoformat(),)
            )
            clock = nullcontext()
        with clock:
            counted = operating.phase_counts(*held, reads.parks(), view=_view)
        assert _waiting(counted) == {"open": (), "check": ()}


def test_a_failed_run_counts_in_a_phase_whatever_its_name(worked):
    _engine, url, queue, _finished, _waiting_run, failed, _strayed = worked
    unnamed = _counted(url, queue, [failed], lambda graph: phased(graph, lambda _key: ""))
    assert unnamed.phases == {"": PhaseRecord(reached=(failed,), failed=(failed,))}
