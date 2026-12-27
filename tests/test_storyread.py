"""A run read back through the body its system registered, from its store's records alone: where
each run's reading ends, and that reading runs none of the body's effects."""

import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast

import pytest
from _office import OFFICE, office_store, work, writes_off

from effective import engines, operating, runread, storyread
from effective.api import await_event, call_tool, compose_key, gather, scoped
from effective.config.telemetry import Spans, claim_traced
from effective.cost import MeteredInterpreter
from effective.handlers.durable import DurableHandler
from effective.keys import Segment
from effective.keys.marker import Run
from effective.layers import op_layer
from effective.ops import DONE_EVENT_PARAM, LedgerRow
from effective.spawning import run_child
from effective.viewing import viewing_body

pytestmark = pytest.mark.unit


@pytest.fixture(params=["sqlite", "postgres"])
def store(request, tmp_path: Path) -> Iterator[Any]:
    with office_store(request.param, tmp_path) as opened:
        yield opened


class Outside:
    """The world a body reaches, and all it was asked: its tools, and its work around them."""

    def __init__(self, failing: str | None = None) -> None:
        self.failing = failing
        self.asked: list[str] = []

    def tool(self, op: Any) -> str:
        self.asked.append(op.name)
        if op.name == self.failing:
            raise RuntimeError(f"{op.name} is down")
        return op.name.upper()


def no_model(op: Any) -> Any:
    raise AssertionError(f"no workflow here asks a model: {op!r}")


def registering(name: str, program: Callable[[str], Any], outside: Outside) -> Callable[..., None]:
    """The task `name`, whose body writes a ledger and says so once its workflow has ended."""

    def register(engine: Any) -> None:
        @engine.register_task(name, default_max_attempts=1, governance=OFFICE)
        def body(params: dict[str, Any], ctx: Any) -> Any:
            with engines.ledger(engine, params["run_id"]) as ledger:
                domain = MeteredInterpreter(llm=no_model, tools=outside.tool)
                handler = DurableHandler(ctx, domain, ledger=ledger)
                result = handler.run(lambda: program(params["run_id"]))
                outside.asked.append("after the workflow")
                return result

    return register


def pair(run_id: str) -> Any:
    first = yield from call_tool("first", {}, str)
    second = yield from call_tool("second", {}, str)
    return [first, second]


def apart(run_id: str) -> Any:
    def branch(name: str) -> Callable[[], Any]:
        return lambda: scoped(compose_key(t"at:{0}"), lambda: call_tool(name, {}, str))

    return (yield from gather([branch("first"), branch("second")]))


def credit(run_id: str) -> Any:
    yield from call_tool("first", {}, str)
    return (yield from writes_off(run_id, 500))


def ran(store: Any, program: Callable[[str], Any], outside: Outside) -> Any:
    """`program` started and worked until nothing is ready: its registration and its task."""
    engine, _url, _queue = store
    name = getattr(program, "__name__", "workflow")
    register = registering(name, program, outside)
    register(engine)
    task = engine.spawn(name, {"run_id": f"r-{name}"})
    work(engine)
    return register, task


def read(store: Any, register: Any, task: Any) -> storyread.Reading:
    _engine, url, queue = store
    with runread.opened(url, queue=queue) as reads:
        return storyread.reading(reads, register, task)


def held(store: Any, task: Any) -> str:
    """Everything the store holds of the run, as text."""
    _engine, url, queue = store
    with runread.opened(url, queue=queue) as reads:
        (run,) = reads.runs([task])
        tape = [(c.key.stored(), c.state) for c in reads.tape(task)]
        return json.dumps([str(run), tape, reads.ledger(run.run_id)], default=str)


@pytest.mark.parametrize(
    ("program", "failing", "ends"),
    [
        (pair, None, storyread.Returned(["FIRST", "SECOND"])),
        (apart, None, storyread.Returned(["FIRST", "SECOND"])),
        (pair, "second", storyread.RecordEnds("step;tool:second")),
        (apart, "first", storyread.RecordEnds("gather:0,0;at:0;step;tool:first")),
    ],
    ids=["finished", "finished branches", "failed", "a failed branch"],
)
def test_a_reading_ends_where_the_record_does_and_asks_nothing(store, program, failing, ends):
    outside = Outside(failing)
    register, task = ran(store, program, outside)
    before, asked = held(store, task), list(outside.asked)
    reading = read(store, register, task)
    assert reading.ends == ends
    assert (held(store, task), outside.asked) == (before, asked)


def test_a_waiting_run_is_read_to_its_wait_and_a_decided_one_past_it(store):
    engine, url, queue = store
    outside = Outside()
    register, task = ran(store, credit, outside)
    waiting = read(store, register, task).ends
    (asked,) = operating.approvals(url, queue=queue)
    with runread.opened(url, queue=queue) as reads:
        (park,) = reads.parks()
    assert waiting == storyread.Waiting(park.wake_event)
    operating.decide(url, [asked], "approve", by="controller", queue=queue)
    work(engine)
    before = held(store, task)
    assert read(store, register, task).ends == storyread.Returned("written off")
    assert held(store, task) == before
    assert outside.asked == ["first", "after the workflow"]


def test_a_reading_by_a_workflow_that_has_since_changed_says_so(store):
    def swapped(run_id: str) -> Any:
        second = yield from call_tool("second", {}, str)
        first = yield from call_tool("first", {}, str)
        third = yield from call_tool("third", {}, str)
        return [first, second, third]

    def shorter(run_id: str) -> Any:
        return [(yield from call_tool("first", {}, str))]

    outside = Outside()
    _register, task = ran(store, pair, outside)
    for changed in (swapped, shorter):
        reading = read(store, registering("pair", changed, outside), task)
        assert isinstance(reading.ends, storyread.Changed), changed.__name__


def test_a_workflow_that_fails_on_its_own_is_read_to_its_error(store):
    def refuses(run_id: str) -> Any:
        price = yield from call_tool("first", {}, str)
        raise ValueError(f"{price} is no price")

    register, task = ran(store, refuses, Outside())
    ends = read(store, register, task).ends
    assert isinstance(ends, storyread.Raised)
    assert str(ends.error) == "FIRST is no price"


def test_a_workflow_that_reaches_the_ledger_itself_is_refused_and_not_said_to_return(store):
    """What it wrote is on no step, so a reading cannot know what it was answered."""
    engine, _url, _queue = store

    def register(on: Any) -> None:
        @on.register_task("direct")
        def body(params: dict[str, Any], ctx: Any) -> Any:
            with engines.ledger(on, params["run_id"]) as ledger:

                def writes() -> Any:
                    yield from call_tool("first", {}, str)
                    row = LedgerRow(event_id=compose_key(t"note:{Segment('n-1')}"), kind="note")
                    return ledger.append(row) or "noted"

                domain = MeteredInterpreter(llm=no_model, tools=Outside().tool)
                return DurableHandler(ctx, domain, ledger=ledger).run(writes)

    register(engine)
    task = engine.spawn("direct", {"run_id": "r-direct"})
    work(engine)
    ends = read(store, register, task).ends
    assert isinstance(ends, storyread.Raised), ends


def test_a_run_this_system_does_not_register_or_cannot_start_reading_is_unread(store):
    outside = Outside()
    _register, task = ran(store, pair, outside)

    def keyless(engine: Any) -> None:
        @engine.register_task("pair")
        def body(params: dict[str, Any], ctx: Any) -> Any:
            raise LookupError("no key for the search service")

    unread = read(store, keyless, task).ends
    assert isinstance(unread, storyread.Unreadable)
    assert "no key for the search service" in unread.reason
    assert isinstance(read(store, lambda engine: None, task).ends, storyread.Unreadable)


def told(store: Any, register: Any, task: Any) -> Any:
    """The story's own record, and its steps."""
    _engine, url, queue = store
    found = storyread.told(url, register, task, queue=queue)
    assert found is not None
    about, *steps = found
    return about, steps


def test_a_layer_that_asks_again_leaves_a_waiting_run_waiting(store):
    """The reader's own limits end its walk past every layer, as an engine's signals do."""
    engine, _url, _queue = store
    asked: list[Any] = []

    @op_layer
    def persists(op: Any) -> Any:
        for _ in range(3):
            asked.append(op)
            try:
                return (yield op)
            except Exception:  # a layer that takes any error for a passing one
                continue
        return "gave up"

    def register(on: Any) -> None:
        @on.register_task("patient")
        def body(params: dict[str, Any], ctx: Any) -> Any:
            domain = MeteredInterpreter(llm=no_model, tools=Outside().tool)
            handler = DurableHandler(ctx, domain, op_layers=(persists,))
            return handler.run(lambda: await_event(compose_key(t"word:{0}"), str))

    register(engine)
    task = engine.spawn("patient", {"run_id": "r-patient"})
    work(engine)
    asked.clear()
    assert read(store, register, task).ends == storyread.Waiting("word:0")
    assert len(asked) == 1


def waits_for(schema: Any) -> Callable[[str], Any]:
    def waiting(run_id: str) -> Any:
        yield from call_tool("first", {}, str)
        return [(yield from await_event(compose_key(t"word:{0}"), schema))]

    return waiting


def test_an_event_that_delivered_null_is_read_as_delivered(store):
    engine, _url, _queue = store
    register, task = ran(store, waits_for(type(None)), Outside())
    engine.emit_event(compose_key(t"word:{0}"), None)
    work(engine)
    assert read(store, register, task).ends == storyread.Returned([None])


def test_a_run_cancelled_while_it_waited_ends_there_though_its_event_came_later(store):
    engine, _url, _queue = store
    register, task = ran(store, waits_for(str), Outside())
    engine.cancel(task)
    assert told(store, register, task)[0].ends == "cancelled"
    engine.emit_event(compose_key(t"word:{0}"), "late")
    assert read(store, register, task).ends == storyread.Waiting("word:0")
    assert told(store, register, task)[0].ends == "cancelled"


def test_a_run_cancelled_at_a_later_wait_ends_there_and_not_at_an_earlier_one(store):
    def waits_twice(run_id: str) -> Any:
        yield from await_event(compose_key(t"word:{0}"), str)
        yield from await_event(compose_key(t"word:{1}"), str)

    engine, _url, _queue = store
    register, task = ran(store, waits_twice, Outside())
    engine.emit_event(compose_key(t"word:{0}"), "in time")
    work(engine)
    engine.cancel(task)
    engine.emit_event(compose_key(t"word:{1}"), "late")
    assert read(store, register, task).ends == storyread.Waiting("word:1")


def test_a_finished_run_whose_workflow_now_waits_or_raises_early_has_changed(store):
    def raises_early(run_id: str) -> Any:
        yield from call_tool("first", {}, str)
        raise ValueError("no more")

    def waits_after(run_id: str) -> Any:
        yield from pair(run_id)
        yield from await_event(compose_key(t"word:{0}"), str)

    outside = Outside()
    _register, task = ran(store, pair, outside)
    for changed in (raises_early, waits_after):
        ends = read(store, registering("pair", changed, outside), task).ends
        assert isinstance(ends, storyread.Changed), changed.__name__


def test_a_child_is_read_as_itself_though_it_answered_its_parent_afterward(store):
    engine, _url, _queue = store

    def register(on: Any) -> None:
        @on.register_task("child")
        def child(params: dict[str, Any], ctx: Any) -> Any:
            domain = MeteredInterpreter(llm=no_model, tools=Outside().tool)
            handler = DurableHandler(ctx, domain)
            return run_child(ctx, params, handler, lambda: call_tool("first", {}, str))

    register(engine)
    done = compose_key(t"child-answered:{Run('c-1')}").stored()
    task = engine.spawn("child", {"run_id": "r-child", DONE_EVENT_PARAM: done})
    work(engine)
    assert read(store, register, task).ends == storyread.Returned("FIRST")


def test_what_a_body_does_as_its_workflow_ends_is_done_for_a_reader_only_in_a_finally(store):
    engine, _url, _queue = store
    done: list[str] = []

    def register(on: Any) -> None:
        @on.register_task("tidy")
        def body(params: dict[str, Any], ctx: Any) -> Any:
            domain = MeteredInterpreter(llm=no_model, tools=Outside().tool)
            try:
                result = DurableHandler(ctx, domain).run(lambda: call_tool("first", {}, str))
                done.append("after")
                return result
            finally:
                done.append("finally")

    register(engine)
    task = engine.spawn("tidy", {"run_id": "r-tidy"})
    work(engine)
    assert done == ["after", "finally"]
    read(store, register, task)
    assert done == ["after", "finally", "finally"]


def test_a_viewed_body_claims_no_trace():
    """An archive writes a batch for each claim, a claim that traced nothing included."""
    claimed: list[str] = []

    class Archive:
        @contextmanager
        def claimed(self, task_id: str) -> Iterator[Any]:
            claimed.append(task_id)
            yield lambda span: None

    spans = Spans(sink=lambda span: None, content=False, batches=cast(Any, Archive()))
    with viewing_body(), claim_traced(spans, "t-1") as layers:
        assert (layers, claimed) == ((), [])
    with claim_traced(spans, "t-1"):
        assert claimed == ["t-1"]


class Killed(BaseException):
    """The worker's process ended."""


def test_a_run_whose_worker_was_killed_is_read_to_its_last_recorded_step(store, monkeypatch):
    engine, _url, _queue = store
    outside = Outside()

    def killed(op: Any) -> str:
        if op.name == "second":
            raise Killed
        return op.name.upper()

    monkeypatch.setattr(outside, "tool", killed)
    register = registering("pair", pair, outside)
    register(engine)
    task = engine.spawn("pair", {"run_id": "r-killed"})
    with pytest.raises(Killed):
        work(engine)
    reading = read(store, register, task)
    assert reading.ends == storyread.RecordEnds("step;tool:second")
    assert [key.stored() for key in reading.read][-1] == "step;tool:first"


def files(root: Path) -> dict[str, bytes]:
    """Every file under `root` but the store, which its reader's lock may touch."""
    kept = (path for path in root.rglob("*") if path.is_file() and ".db" not in path.name)
    return {str(path.relative_to(root)): path.read_bytes() for path in kept}


def readings(url: str, register: Any) -> dict[str, list[storyread.Reading]]:
    """Every run of the store read back, by its workflow, oldest first."""
    found: dict[str, list[storyread.Reading]] = {}
    with runread.opened(url) as reads:
        for run in reversed(reads.runs()):
            found.setdefault(run.task_name, []).append(
                storyread.reading(reads, register, run.task_id)
            )
    return found


FIRM = """\
books: {{kind: scripted, at: {root}/books.json}}
telemetry:
  sink: {{kind: otlp-jsonl, at: {root}/spans.jsonl, content: false}}
approvers:
  - {{name: controller, limit: 50000}}
"""


@pytest.mark.spine
def test_a_firms_runs_are_read_while_they_wait_and_once_they_end(tmp_path, monkeypatch):
    from examples.agentfirm.deployment import CONFIG, deployment_config, production
    from examples.agentfirm.operate import requested

    (tmp_path / "firm.yaml").write_text(FIRM.format(root=tmp_path))
    monkeypatch.setenv(CONFIG, str(tmp_path / "firm.yaml"))
    url = str(tmp_path / "firm.db")
    operating.start_runs(url, production, [requested(url, "sla-cap", deployment_config())])
    operating.work(url, production, until_empty=True)
    before = files(tmp_path)
    waiting = readings(url, production)
    assert [type(one.ends) for one in waiting["resolve"]] == [storyread.Waiting]
    assert files(tmp_path) == before

    operating.decide(url, operating.approvals(url), "approve", by="controller")
    operating.work(url, production, until_empty=True)
    before = files(tmp_path)
    ended = readings(url, production)
    (settled,) = ended["resolve"]
    assert isinstance(settled.ends, storyread.Returned)
    assert settled.ends.result["balances"]["open"] == 1_800_000
    with runread.opened(url) as reads:
        (run,) = (one for one in reads.runs() if one.task_name == "resolve")
        assert settled.ends.result == reads.results([run.task_id])[run.task_id]
    assert {type(one.ends) for one in ended["collect"]} <= {storyread.Waiting, storyread.Returned}
    assert files(tmp_path) == before


@pytest.mark.spine
def test_a_research_run_is_read_back_to_its_report(tmp_path, monkeypatch):
    from test_deep_research import NAMED, QUESTION

    from examples.deep_research import __main__ as command
    from examples.deep_research import deployment

    (tmp_path / "here.yaml").write_text(f"dir: {tmp_path / 'kept'}\n")
    kestrel = deployment.LOCAL.with_name("kestrel.yaml")
    monkeypatch.setenv(deployment.CONFIG, f"{kestrel}:{tmp_path / 'here.yaml'}")
    assert command.main(["research", QUESTION, *NAMED]) == 0
    before = files(tmp_path)
    (read_back,) = readings(str(tmp_path / "kept" / deployment.STORE), deployment.production)[
        "research"
    ]
    assert isinstance(read_back.ends, storyread.Returned)
    assert read_back.ends.result["stopped"] == "settled"
    assert files(tmp_path) == before
