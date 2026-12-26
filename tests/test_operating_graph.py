"""`run graph`: a run's tape as node and edge records, in the view asked for, joined with the spans
of one span file when the operator names it, and the steps and spans that join leaves apart."""

import io
import json
import re
from contextlib import contextmanager
from dataclasses import replace
from itertools import pairwise
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from _office import office_store, work
from fastapi.testclient import TestClient

from effective import nouns, operating, runread
from effective.api import await_event, call_tool
from effective.cli import group
from effective.command import Records
from effective.command import run as run_command
from effective.config.telemetry import Telemetry
from effective.cost import MeteredInterpreter, Usage
from effective.graph.view import RunGraph, regroup, restrict
from effective.handlers.durable import DurableHandler
from effective.keys import Key
from effective.operating_api import SignedIn, System, api
from effective.operating_pages import graph_of
from effective.ops import CONFIG_PARAM
from effective.telemetry import Span, SpanSource, SpansUnread, otlp_jsonl_sink, traced

pytestmark = pytest.mark.spine


@pytest.fixture(params=["sqlite", "postgres"])
def store(request, tmp_path: Path):
    with office_store(request.param, tmp_path) as opened:
        yield opened


def _reads():
    """A run that reads two files, by one tool."""
    yield from call_tool("read", {"path": "a"}, str)
    yield from call_tool("read", {"path": "b"}, str)
    return "read"


def _reading(store, spans: Path, *, kept: int):
    """Register `_reads` on the store's engine, its first `kept` spans reaching `spans`, and
    return a function that runs it once and gives the run's task id."""
    engine, _url, _queue = store
    to_file, sent = otlp_jsonl_sink(spans), []

    def first(span: Span) -> None:
        sent.append(span)
        if len(sent) <= kept:
            to_file(span)

    @engine.register_task("reads")
    def reads(params, ctx):
        interpreter = MeteredInterpreter(
            llm=lambda _op: ({}, Usage()),
            tools=lambda _op: "ran",
            domain_layers=(traced(first, session_id=str(ctx.task_id)),),
        )
        return DurableHandler(ctx, interpreter).run(_reads)

    def run() -> str:
        task_id = engine.spawn("reads", {})
        work(engine)
        return str(task_id)

    return run


def _ran(store, spans: Path, *, kept: int) -> str:
    """The task id of a run of `_reads` whose first `kept` spans reach `spans`."""
    return _reading(store, spans, kept=kept)()


def _graph(capsys, *argv: str) -> list[dict]:
    assert nouns.main(["run", "graph", *argv]) == 0
    return [json.loads(line) for line in capsys.readouterr().out.splitlines()]


def _of(records: list[dict], kind: str) -> list[dict]:
    """The nodes, edges, or diagnostics in `records`, a node or an edge as the graph holds it."""
    return [record.get(kind, record) for record in records if record["kind"] == kind]


def _reads_of(nodes: list[dict]) -> list[dict]:
    """The nodes of `_reads`' tool calls, apart from the run's admission."""
    return [node for node in nodes if "tool:read" in node["key"]]


def test_a_run_s_graph_is_its_tape_in_order_and_reads_no_spans_unasked(store, tmp_path, capsys):
    _engine, url, queue = store
    task = _ran(store, tmp_path / "spans.jsonl", kept=2)
    records = _graph(capsys, task, "--store", url, "--queue", queue)

    tape = [step.key for step in operating.history(url, UUID(task), queue=queue)]
    nodes = _of(records, "node")
    assert [node["key"] for node in nodes] == tape
    assert {node["duration_ns"] for node in nodes} == {None}
    edges = [(edge["src"], edge["dst"]) for edge in _of(records, "edge")]
    assert edges == list(pairwise(tape))
    assert not _of(records, "diagnostic")


def test_a_run_s_graph_with_its_spans_names_each_step_and_span_the_join_leaves_apart(
    store, tmp_path, capsys
):
    _engine, url, queue = store
    spans = tmp_path / "spans.jsonl"
    task = _ran(store, spans, kept=1)
    stray = Span(name="tool.read.9", kind="TOOL", session_id=task, key=Key.parse("read#9"))
    otlp_jsonl_sink(spans)(stray)
    records = _graph(capsys, task, "--store", url, "--queue", queue, "--spans", str(spans))

    first, second = _reads_of(_of(records, "node"))
    assert first["duration_ns"] is not None
    assert second["duration_ns"] is None
    found = {(record["finding"], record["where"]) for record in _of(records, "diagnostic")}
    assert found == {("unmeasured", second["key"]), ("unplaced", "read#9")}


def test_a_run_s_graph_folded_by_its_cycles_keeps_each_execution_as_a_member(
    store, tmp_path, capsys
):
    _engine, url, queue = store
    task = _ran(store, tmp_path / "spans.jsonl", kept=2)
    unrolled = _of(_graph(capsys, task, "--store", url, "--queue", queue), "node")
    records = _graph(capsys, task, "--store", url, "--queue", queue, "--view", "cycles")
    folded = _of(records, "node")

    (read,) = _reads_of(folded)
    assert read["count"] == 2
    assert set(read["members"]) == {node["key"] for node in _reads_of(unrolled)}
    graph = graph_of(records)
    assert graph is not None
    assert (graph.cyclic, "occurrence" in graph.dropped) == (True, True)


def _span_of(task: str, tmp_path: Path, replaced: str, by: str) -> bytes:
    """One span of `task`'s, as a sink writes it, with the first match of the pattern `replaced`
    in its line put `by`."""
    written = tmp_path / "one.jsonl"
    span = Span(
        name="LM.0",
        kind="LLM",
        session_id=task,
        key=Key.parse("read#9"),
        usage_attributes={"effective.cost.usd": 0.01},
    )
    otlp_jsonl_sink(written)(span)
    line, made = re.subn(replaced, by, written.read_text(), count=1)
    assert made == 1
    return line.encode()


def test_runs_read_from_a_stream_fold_into_one_graph_that_names_them(
    store, tmp_path, capsys, monkeypatch
):
    _engine, url, queue = store
    spans = tmp_path / "spans.jsonl"
    run = _reading(store, spans, kept=4)
    tasks = {run(), run()}
    on_store = ("--store", url, "--queue", queue, "--spans", str(spans), "--view", "cycles")
    alone = {task: _graph(capsys, task, *on_store) for task in tasks}

    assert nouns.main(["run", "list", "--store", url, "--queue", queue]) == 0
    monkeypatch.setattr("sys.stdin", io.StringIO(capsys.readouterr().out))
    records = _graph(capsys, "-", *on_store)

    (read,) = _reads_of(_of(records, "node"))
    assert read["count"] == 4
    once = [_reads_of(_of(drawn, "node")) for drawn in alone.values()]
    assert read["duration_ns"] == sum(node["duration_ns"] for (node,) in once)
    edges = {(edge["src"], edge["dst"]): edge["count"] for edge in _of(records, "edge")}
    for drawn in alone.values():
        for edge in _of(drawn, "edge"):
            edges[edge["src"], edge["dst"]] -= edge["count"]
    assert set(edges.values()) == {0}
    (record,) = (r for r in records if r["kind"] == "node" and "tool:read" in r["node"]["key"])
    assert {(member["task_id"], member["key"]) for member in record["members"]} == {
        (task, step.key)
        for task in tasks
        for step in operating.history(url, UUID(task), queue=queue)
        if "tool:read" in step.key
    }
    assert {record["kind"] for record in records} == {"graph", "node", "edge"}
    assert {task for record in records for task in record["task_ids"]} == tasks


def test_a_span_file_no_run_can_read_is_named_once_for_them_all(
    store, tmp_path, capsys, monkeypatch
):
    _engine, url, queue = store
    run = _reading(store, tmp_path / "spans.jsonl", kept=4)
    tasks = {run(), run()}
    old = tmp_path / "old.jsonl"
    old.write_text('{"spanId": "0f", "name": "read"}\n')
    assert nouns.main(["run", "list", "--store", url, "--queue", queue]) == 0
    monkeypatch.setattr("sys.stdin", io.StringIO(capsys.readouterr().out))
    records = _graph(capsys, "-", "--store", url, "--queue", queue, "--spans", str(old))

    (said,) = _of(records, "diagnostic")
    assert (said["finding"], set(said["task_ids"])) == ("unread", tasks)


def test_runs_of_two_workflows_or_one_the_store_does_not_hold_draw_no_graph(
    store, tmp_path, capsys
):
    engine, url, queue = store
    task = UUID(_ran(store, tmp_path / "spans.jsonl", kept=2))

    @engine.register_task("reads-too")
    def reads_too(params, ctx):
        interpreter = MeteredInterpreter(llm=lambda _op: ({}, Usage()), tools=lambda _op: "ran")
        return DurableHandler(ctx, interpreter).run(_reads)

    other = engine.spawn("reads-too", {})
    work(engine)
    with pytest.raises(operating.MixedWorkflows):
        operating.run_graph(url, [task, other], queue=queue)
    with pytest.raises(operating.RunsNotHeld):
        operating.run_graph(url, [task, uuid4()], queue=queue)
    on_store = ("--store", url, "--queue", queue)
    assert nouns.main(["run", "graph", str(uuid4()), *on_store]) == 2
    said = capsys.readouterr()
    assert (said.out, bool(said.err)) == ("", True)


def test_a_stream_holding_no_run_records_is_refused(store, tmp_path, monkeypatch):
    _engine, url, queue = store
    _ran(store, tmp_path / "spans.jsonl", kept=2)
    monkeypatch.setattr("sys.stdin", io.StringIO('{"kind": "approval"}\n'))
    assert nouns.main(["run", "graph", "-", "--store", url, "--queue", queue]) != 0


UNREAD = {
    "a missing file": lambda _task, _tmp: None,
    "spans in an older format": lambda _task, _tmp: b'{"spanId": "0f", "name": "read"}\n',
    "bytes that are no text": lambda _task, _tmp: b"\xff\xfe\n",
    "an OTLP line with no spans in it": lambda _task, _tmp: b'{"resourceSpans": null}\n',
    "a cost that is no number": lambda task, tmp: _span_of(
        task, tmp, r'\{"doubleValue": 0\.01\}', '{"stringValue": "bad"}'
    ),
    "a cost too large for a float": lambda task, tmp: _span_of(
        task, tmp, r'\{"doubleValue": 0\.01\}', '{"intValue": "1' + "0" * 400 + '"}'
    ),
    "a time too large for an integer": lambda task, tmp: _span_of(
        task, tmp, r'"endTimeUnixNano": "\d+"', '"endTimeUnixNano": 1e400'
    ),
    "a key that is no text": lambda task, tmp: _span_of(
        task, tmp, r'\{"stringValue": "read#9"\}', '{"arrayValue": {"values": []}}'
    ),
}


@pytest.mark.parametrize("written", UNREAD.values(), ids=UNREAD.keys())
def test_a_span_file_that_cannot_be_read_is_named_and_the_tape_still_drawn(
    store, tmp_path, capsys, written
):
    _engine, url, queue = store
    task = _ran(store, tmp_path / "spans.jsonl", kept=2)
    spans = tmp_path / "unread.jsonl"
    if (text := written(task, tmp_path)) is not None:
        spans.write_bytes(text)
    records = _graph(capsys, task, "--store", url, "--queue", queue, "--spans", str(spans))

    assert _of(records, "node")
    (said,) = _of(records, "diagnostic")
    assert (said["finding"], said["where"]) == ("unread", str(spans))


def test_a_span_file_named_on_a_surface_that_opens_none_is_left_unopened(store, tmp_path):
    """Offered on a surface that opens no files, the span file is named and left unopened."""
    _engine, url, queue = store
    spans = tmp_path / "spans.jsonl"
    task = _ran(store, spans, kept=2)
    (graphing,) = [verb for verb in nouns.verbs() if verb.name == "run graph"]
    chosen = operating.GraphShown(
        store=url, queue=queue, format=None, task=task, view="unrolled", spans=str(spans)
    )
    offered = graphing.does(chosen, operating.Surface(str))
    assert isinstance(offered, Records)
    assert isinstance(offered.found, list)
    assert {r.node.duration_ns for r in offered.found if isinstance(r, operating.NodeRecord)} == {
        None
    }
    (said,) = (r for r in offered.found if isinstance(r, operating.DiagnosticRecord))
    assert (said.finding, said.where) == ("unread", str(spans))


def test_a_span_file_is_opened_once_for_every_run_it_measures_even_when_unread(store, tmp_path):
    _engine, url, queue = store
    tasks = [_ran(store, tmp_path / "spans.jsonl", kept=2) for _ in range(2)]
    opened: list[str] = []

    def missing(name: str) -> str:
        opened.append(name)
        raise FileNotFoundError(name)

    (graphing,) = [verb for verb in nouns.verbs() if verb.name == "run graph"]
    listed = [run for run in operating.runs(url, queue=queue) if str(run.task_id) in tasks]
    chosen = operating.GraphShown(
        store=url, queue=queue, format=None, task="-", view="unrolled", spans="spans.jsonl"
    )
    stream = "".join(run.model_dump_json() + "\n" for run in listed)
    offered = graphing.does(chosen, operating.Surface(lambda: stream, opened=missing))

    assert isinstance(offered, Records)
    assert isinstance(offered.found, list)
    (said,) = (r for r in offered.found if isinstance(r, operating.DiagnosticRecord))
    assert (opened, said.finding, sorted(map(str, said.task_ids))) == (
        ["spans.jsonl"],
        "unread",
        sorted(tasks),
    )


def test_a_defect_in_measuring_a_run_is_raised_and_not_reported_as_unread_spans(
    store, tmp_path, monkeypatch
):
    _engine, url, queue = store
    spans = tmp_path / "spans.jsonl"
    task = _ran(store, spans, kept=2)

    def defective(*_args, **_kwargs):
        raise ValueError("a fold invariant broke")

    monkeypatch.setattr(operating, "span_measurements", defective)
    source = SpanSource(where="spans.jsonl", read=lambda _task_id: spans.read_text())

    with pytest.raises(ValueError, match="a fold invariant broke"):
        operating.run_graph(url, [UUID(task)], queue=queue, spans=source)


def _asks():
    """A run that reads a file, waits for an event, and reads another."""
    yield from call_tool("read", {"path": "a"}, str)
    yield from await_event("go", dict)
    yield from call_tool("read", {"path": "b"}, str)
    return "read"


@pytest.fixture
def moving(store):
    """Two runs of `_asks`, of two configs, each parked on its event; a function that delivers it
    and lets them finish; and the store's URL and queue."""
    engine, url, queue = store

    @engine.register_task("asks")
    def asks(params, ctx):
        interpreter = MeteredInterpreter(llm=lambda _op: ({}, Usage()), tools=lambda _op: "ran")
        return DurableHandler(ctx, interpreter).run(_asks)

    tasks = [engine.spawn("asks", {CONFIG_PARAM: {"digest": digest * 16}}) for digest in "ab"]
    work(engine)

    def move_on() -> None:
        engine.emit_event("go", {})
        work(engine)

    return tasks, move_on, url, queue


def _drawn_as(records) -> list[str]:
    """The keys of the nodes a graph or a comparison holds."""
    return [
        r.node.key if isinstance(r, operating.NodeRecord) else r.key
        for r in records
        if isinstance(r, operating.NodeRecord | operating.ComparedRecord)
    ]


def _drawn_by(
    verb: str, url: str, queue: str, tasks: list[UUID], spans: SpanSource | None = None
) -> list[str]:
    if verb == "compare":
        return _drawn_as(operating.compare(url, [], queue=queue, spans=spans, task_ids=tasks))
    return _drawn_as(operating.run_graph(url, tasks, queue=queue, spans=spans))


@pytest.mark.parametrize("verb", ["graph", "compare"])
def test_a_run_that_moves_on_while_its_spans_are_read_is_drawn_as_it_stood(moving, verb):
    tasks, move_on, url, queue = moving

    def drawn(spans: SpanSource | None = None) -> list[str]:
        if verb == "compare":
            return _drawn_as(operating.compare(url, [], queue=queue, spans=spans, task_ids=tasks))
        return _drawn_as(operating.run_graph(url, tasks, queue=queue, spans=spans))

    def moves_on(_task_id: str) -> str:
        move_on()
        return ""

    stood = drawn()
    assert "event;go" in stood
    assert drawn(SpanSource(where="spans.jsonl", read=moves_on)) == stood
    assert drawn() != stood


@pytest.mark.parametrize("verb", ["graph", "compare"])
def test_a_run_that_moves_on_between_two_reads_of_the_store_is_drawn_as_it_stood(
    moving, monkeypatch, verb
):
    tasks, move_on, url, queue = moving
    stood = _drawn_by(verb, url, queue, tasks)
    opened = runread.opened

    @contextmanager
    def moves_on_after(*args, **kwargs):
        with opened(*args, **kwargs) as reads:
            yield reads
        move_on()

    monkeypatch.setattr(runread, "opened", moves_on_after)
    assert _drawn_by(verb, url, queue, tasks) == stood


def test_a_wait_of_another_run_that_names_no_event_leaves_a_run_s_graph_readable(store, tmp_path):
    engine, url, queue = store
    task = _ran(store, tmp_path / "spans.jsonl", kept=2)

    @engine.register_task("strays")
    def strays(params, ctx):
        ctx.await_event(Key.parse("step;tool:read"))

    engine.spawn("strays", {})
    work(engine)
    assert _drawn_as(operating.run_graph(url, [UUID(task)], queue=queue))


def _served(url: str, queue: str, spans: SpanSource | None, views=None) -> TestClient:
    """The operating verbs over HTTP, every signed-in caller granted them, measuring a run's
    graph by `spans`, with a system's `views`."""
    app = api(
        url,
        queue=queue,
        authenticate=lambda _request: SignedIn("tracer", frozenset()),
        grants=None,
        spans=spans,
        system=System(views=views or {}),
    )
    return TestClient(app)


def _served_graph(client: TestClient, task: str, **asked: str) -> tuple[int, list[dict]]:
    answered = client.get("/run/graph", params={"task": task, **asked})
    return answered.status_code, answered.json()["records"]


def test_a_served_graph_is_measured_by_the_deployment_s_spans(store, tmp_path):
    _engine, url, queue = store
    spans = tmp_path / "spans.jsonl"
    task = _ran(store, spans, kept=2)
    deployed = Telemetry.model_validate(
        {"sink": {"kind": "otlp-jsonl", "at": str(spans), "content": False}, "archive": None}
    )

    code, records = _served_graph(_served(url, queue, deployed.source()), task)

    assert (code, _of(records, "diagnostic")) == (200, [])
    assert all(node["duration_ns"] is not None for node in _reads_of(_of(records, "node")))


@pytest.mark.parametrize(
    ("written", "failure"),
    [
        (lambda _task, _tmp: None, "sink: FileNotFoundError"),
        (
            lambda task, tmp: _span_of(
                task, tmp, r'"endTimeUnixNano": "\d+"', '"endTimeUnixNano": "private-path"'
            ),
            "sink: UnreadSpanLine",
        ),
    ],
    ids=["a sink with no file", "a span holding private text"],
)
def test_a_deployment_s_spans_that_cannot_be_read_are_named_by_kind_alone(
    store, tmp_path, written, failure
):
    _engine, url, queue = store
    task = _ran(store, tmp_path / "spans.jsonl", kept=2)
    hidden = tmp_path / "private-path" / "spans.jsonl"
    if (text := written(task, tmp_path)) is not None:
        hidden.parent.mkdir()
        hidden.write_bytes(text)
    deployed = Telemetry.model_validate(
        {"sink": {"kind": "otlp-jsonl", "at": str(hidden), "content": False}, "archive": None}
    )

    code, records = _served_graph(_served(url, queue, deployed.source()), task)

    (said,) = _of(records, "diagnostic")
    assert (code, said["finding"], said["where"], said["why"]) == (
        200,
        "unread",
        "the deployment's otlp-jsonl sink",
        failure,
    )
    assert "private-path" not in json.dumps(records)


def test_a_request_that_names_a_span_file_is_refused_and_reads_nothing(store, tmp_path):
    """A request cannot point the server at a file: the server sets where spans are read."""
    _engine, url, queue = store
    spans = tmp_path / "spans.jsonl"
    task = _ran(store, spans, kept=2)
    read: list[str] = []

    def reading(task_id: str) -> str:
        read.append(task_id)
        return ""

    client = _served(url, queue, SpanSource(where="the deployment's spans", read=reading))
    answered = client.get("/run/graph", params={"task": task, "spans": str(spans)})

    assert (answered.status_code, read) == (422, [])
    assert str(spans) not in answered.text


def _whole(graph: RunGraph) -> RunGraph:
    """A system's view: the run as one node."""
    return regroup(graph, lambda _key: "the run", dropped=())


VIEWS = {"whole": _whole}


def _drawn_on(surface: str, url: str, queue: str, task: str, view: str, capsys):
    """The records `run graph TASK --view VIEW` gives on `surface`, with the system's `VIEWS`,
    or the refusal's text."""
    if surface == "server":
        answered = _served(url, queue, None, VIEWS).get(
            "/run/graph", params={"task": task, "view": view}
        )
        said = answered.json()
        return said["records"] if answered.status_code == 200 else said["refused"]
    mounted = group("reads", **nouns.commands(views=VIEWS))
    argv = ["run", "graph", task, "--store", url, "--queue", queue, "--view", view]
    code, said = run_command(mounted, argv), capsys.readouterr()
    return [json.loads(line) for line in said.out.splitlines()] if code == 0 else said.err


@pytest.mark.parametrize("surface", ["command line", "server"])
def test_a_system_s_view_draws_the_run_as_the_system_projects_it(store, tmp_path, capsys, surface):
    _engine, url, queue = store
    task = _ran(store, tmp_path / "spans.jsonl", kept=2)

    records = _drawn_on(surface, url, queue, task, "whole", capsys)

    (node,) = _of(records, "node")
    unrolled = _of(_graph(capsys, task, "--store", url, "--queue", queue), "node")
    assert node["key"] == "the run"
    assert set(node["members"]) == {each["key"] for each in unrolled}


@pytest.mark.parametrize("surface", ["command line", "server"])
def test_a_view_neither_effective_nor_the_system_offers_is_refused(
    store, tmp_path, capsys, surface
):
    _engine, url, queue = store
    task = _ran(store, tmp_path / "spans.jsonl", kept=2)

    said = _drawn_on(surface, url, queue, task, "sideways", capsys)

    assert isinstance(said, str)
    assert all(name in said for name in ("sideways", "unrolled", "whole"))


@pytest.mark.parametrize(
    "mounted",
    [
        lambda views: nouns.commands(views=views),
        lambda views: api(
            "unused.db",
            authenticate=lambda _request: SignedIn("tracer", frozenset()),
            grants=None,
            system=System(views=views),
        ),
    ],
    ids=["command line", "server"],
)
def test_a_system_s_view_named_as_one_of_effective_s_is_refused_when_mounted(mounted):
    with pytest.raises(operating.ViewNamedTwice, match="cycles"):
        mounted({"cycles": _whole})


@pytest.mark.parametrize("name", list(operating.VIEWS))
def test_a_view_named_draws_as_the_view_the_name_stands_for(store, tmp_path, name):
    _engine, url, queue = store
    task = UUID(_ran(store, tmp_path / "spans.jsonl", kept=2))

    by_name = operating.run_graph(url, [task], queue=queue, view=name)

    assert by_name == operating.run_graph(url, [task], queue=queue, view=operating.VIEWS[name])
    assert {type(record) for record in by_name} >= {operating.GraphRecord, operating.NodeRecord}


def test_a_graph_of_several_runs_says_what_each_run_s_view_hid(store, tmp_path):
    """A view that hides nodes lists them in `hidden`; drawing several runs in it keeps that
    list, so a reader of the joined graph can still ask what was left out."""
    _engine, url, queue = store
    tasks = [UUID(_ran(store, tmp_path / "spans.jsonl", kept=2)) for _ in range(2)]

    def without_reads(graph: RunGraph) -> RunGraph:
        return restrict(graph, lambda node: "tool:read" not in node.key)

    def joined(drawn: list[UUID]) -> RunGraph:
        (record,) = [
            r
            for r in operating.run_graph(url, drawn, queue=queue, view=without_reads)
            if isinstance(r, operating.GraphRecord)
        ]
        return record.graph

    one, both = joined(tasks[:1]), joined(tasks)

    assert one.hidden
    assert set(both.hidden) == set(one.hidden)


def test_a_cycles_view_without_the_key_map_is_refused_with_how_to_build_it(
    store, tmp_path, capsys, monkeypatch
):
    """The `cycles` view folds by the key map an installed copy does not ship (`KeyMap.load`),
    so `run graph` refuses, naming the recipe that builds it."""
    from effective.graph import view
    from effective.keys import registry

    _engine, url, queue = store
    task = _ran(store, tmp_path / "spans.jsonl", kept=2)
    monkeypatch.setattr(registry, "DEFAULT_PATH", tmp_path / "absent.json")
    monkeypatch.chdir(tmp_path)
    view._source_map.cache_clear()
    try:
        code = nouns.main(
            ["run", "graph", task, "--store", url, "--queue", queue, "--view", "cycles"]
        )
    finally:
        view._source_map.cache_clear()

    assert code != 0
    assert "just key-registry" in capsys.readouterr().err


def test_a_graph_is_measured_by_the_spans_a_failed_read_still_holds(store, tmp_path):
    """A deployment that could read its sink and not its archive says so, and its graph is
    measured by what the sink held."""
    _engine, url, queue = store
    spans = tmp_path / "spans.jsonl"
    task = UUID(_ran(store, spans, kept=2))

    def half_read(_task_id: str) -> str:
        raise SpansUnread("FileNotFoundError", partial=spans.read_text())

    drawn = operating.run_graph(
        url, [task], queue=queue, spans=SpanSource(where="two places", read=half_read)
    )

    whole = operating.run_graph(
        url,
        [task],
        queue=queue,
        spans=SpanSource(where="one place", read=lambda _: spans.read_text()),
    )

    def measured(records) -> dict[str, int | None]:
        return {
            r.node.key: r.node.duration_ns for r in records if isinstance(r, operating.NodeRecord)
        }

    unread = [
        r for r in drawn if isinstance(r, operating.DiagnosticRecord) and r.finding == "unread"
    ]
    assert [r.why for r in unread] == ["FileNotFoundError"]
    assert measured(drawn) == measured(whole)
    assert any(ns is not None for ns in measured(drawn).values())


@pytest.mark.parametrize("folded", [False, True], ids=["by key", "folded first"])
def test_a_graph_of_several_runs_hides_only_what_no_run_draws(store, tmp_path, folded):
    """A key one run's view hid and another's drew is drawn, so it is not listed hidden, whether
    the view hides a step or a node it folded the steps into."""
    _engine, url, queue = store
    tasks = [UUID(_ran(store, tmp_path / "spans.jsonl", kept=2)) for _ in range(2)]
    hid: list[str] = []

    def hides_in_the_first(graph: RunGraph) -> RunGraph:
        if folded:
            graph = regroup(graph, lambda key: "phase", dropped=graph.dropped)
        if hid:  # the first run drawn hides; the second draws what it hid
            return graph
        shown = restrict(graph, lambda node: not (folded or "tool:read" in node.key))
        hid.extend(shown.hidden)
        return shown

    drawn = operating.run_graph(url, tasks, queue=queue, view=hides_in_the_first)
    (joined,) = [r.graph for r in drawn if isinstance(r, operating.GraphRecord)]
    nodes = [r.node for r in drawn if isinstance(r, operating.NodeRecord)]
    keys = {key for node in nodes for key in (node.key, *(node.members or ()))}
    assert hid
    assert set(hid) <= keys
    assert not set(joined.hidden) & keys


def test_a_graph_of_several_runs_lists_the_keys_each_run_could_not_read(store, tmp_path):
    """The keys a fold could not read in each run are all listed in the graph that joins them."""
    _engine, url, queue = store
    tasks = [UUID(_ran(store, tmp_path / "spans.jsonl", kept=2)) for _ in range(2)]
    unread = iter([("vendor:one",), ("vendor:two",)])

    def unclaiming(graph: RunGraph) -> RunGraph:
        return replace(graph, unclaimed=next(unread))

    drawn = operating.run_graph(url, tasks, queue=queue, view=unclaiming)
    (joined,) = [r.graph for r in drawn if isinstance(r, operating.GraphRecord)]
    assert set(joined.unclaimed or ()) == {"vendor:one", "vendor:two"}
