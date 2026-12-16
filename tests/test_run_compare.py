"""`run compare`: one workflow's runs compared node by node across the configs they were spawned
under, measured by their spans, and `run list --config`, which names a config's runs."""

import io
import json
import sys
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from _office import office_store, work
from fastapi.testclient import TestClient

from effective import nouns, operating
from effective.api import ask_llm, call_tool, compose_key, scoped
from effective.cli import group
from effective.command import run as run_command
from effective.cost import MeteredInterpreter, Usage
from effective.handlers.durable import DurableHandler
from effective.keys import Run
from effective.operating_api import SignedIn, api
from effective.ops import CONFIG_PARAM
from effective.telemetry import SpanSource, otlp_jsonl_sink, traced

PLAIN, REVIEWED, UNTRACED = "0a0a0a0a0a0a0a0a", "0b0b0b0b0b0b0b0b", "0d0d0d0d0d0d0d0d"


@pytest.fixture(params=["sqlite", "postgres"])
def store(request, tmp_path: Path):
    with office_store(request.param, tmp_path) as opened:
        yield opened


def _reads(reviewed: bool):
    """Two reads, and a review of them when `reviewed`."""

    def program():
        yield from call_tool("read", {"path": "a"}, str)
        yield from call_tool("read", {"path": "b"}, str)
        if reviewed:
            yield from call_tool("review", {}, str)
        return "read"

    return program


def _runs(store, spans: Path | None, *configs: tuple[str, bool]) -> None:
    """A run of `_reads` for each config named, reviewed as it says, its spans written to `spans`
    for each run but one of `UNTRACED`."""
    engine, _url, _queue = store

    @engine.register_task("reads")
    def reads(params, ctx):
        traces = spans is not None and params[CONFIG_PARAM]["digest"] != UNTRACED
        layers = (traced(otlp_jsonl_sink(spans), session_id=str(ctx.task_id)),) if traces else ()
        interpreter = MeteredInterpreter(
            llm=lambda _op: ({}, Usage()), tools=lambda _op: "ran", domain_layers=layers
        )
        return DurableHandler(ctx, interpreter).run(_reads(params["reviewed"]))

    for config, reviewed in configs:
        engine.spawn("reads", {CONFIG_PARAM: {"digest": config}, "reviewed": reviewed})
    work(engine)


def compared(capsys, monkeypatch, *argv: str, stdin: str = "") -> tuple[int, list[dict]]:
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    code = run_command(group("effective", **nouns.commands()), [*argv, "--format", "jsonl"])
    return code, [json.loads(line) for line in capsys.readouterr().out.splitlines() if line]


def _by_key(records: list[dict]) -> dict[str, dict[str, dict]]:
    """Each compared node's groups, by the node's key and each group's config."""
    return {
        r["key"]: {group["config"]: group for group in r["groups"]}
        for r in records
        if r["kind"] == "compared"
    }


@pytest.mark.spine
def test_runs_of_two_configs_are_compared_node_by_node(store, tmp_path, capsys, monkeypatch):
    _engine, url, queue = store
    spans = tmp_path / "spans.jsonl"
    _runs(store, spans, (PLAIN, False), (PLAIN, False), (REVIEWED, True))
    where = ["--store", url, "--queue", queue, "--spans", str(spans)]

    code, records = compared(
        capsys, monkeypatch, "run", "compare", "--config", PLAIN, "--config", REVIEWED, *where
    )

    nodes = _by_key(records)
    (read,) = [key for key in nodes if "tool:read" in key]
    (review,) = [key for key in nodes if "tool:review" in key]
    assert code == 0
    assert [(g["runs"], g["of"], g["unmeasured"]) for g in nodes[read].values()] == [
        (2, 2, 0),
        (1, 1, 0),
    ]
    assert [(g["runs"], g["duration_ns"] is None) for g in nodes[review].values()] == [
        (0, True),
        (1, False),
    ]
    assert not [r for r in records if r["kind"] == "diagnostic"]


def test_a_request_names_each_config_to_compare_by_repeating_its_name(store):
    _engine, url, queue = store
    _runs(store, None, (PLAIN, False), (REVIEWED, True))
    served = api(
        url, queue=queue, authenticate=lambda _: SignedIn("ann", frozenset()), grants=None
    )

    answered = TestClient(served).get(f"/run/compare?config={PLAIN}&config={REVIEWED}")

    assert answered.status_code == 200
    nodes = _by_key(answered.json()["records"])
    assert {config for groups in nodes.values() for config in groups} == {PLAIN, REVIEWED}


def test_runs_with_no_spans_are_counted_unmeasured_and_named(store, tmp_path, capsys, monkeypatch):
    _engine, url, queue = store
    spans = tmp_path / "spans.jsonl"
    _runs(store, spans, (PLAIN, False), (UNTRACED, False))
    where = ["--store", url, "--queue", queue, "--spans", str(spans)]

    code, records = compared(
        capsys, monkeypatch, "run", "compare", "--config", PLAIN, "--config", UNTRACED, *where
    )

    nodes = _by_key(records)
    (read,) = [key for key in nodes if "tool:read" in key]
    assert code == 0
    assert [(g["unmeasured"], g["duration_ns"] is None) for g in nodes[read].values()] == [
        (0, False),
        (1, True),
    ]
    (untraced,) = operating.runs(url, queue=queue, config=UNTRACED)
    assert {r["finding"] for r in records if r["kind"] == "diagnostic"} == {"unmeasured"}
    assert {task for r in records if r["kind"] == "diagnostic" for task in r["task_ids"]} == {
        str(untraced.task_id)
    }


def test_run_records_piped_in_are_compared_by_the_configs_they_carry(
    store, tmp_path, capsys, monkeypatch
):
    _engine, url, queue = store
    spans = tmp_path / "spans.jsonl"
    _runs(store, spans, (PLAIN, False), (PLAIN, False), (REVIEWED, True))
    where = ["--store", url, "--queue", queue]
    _, reviewed = compared(capsys, monkeypatch, "run", "list", "--config", REVIEWED, *where)
    _, plain = compared(capsys, monkeypatch, "run", "list", "--config", PLAIN, *where)
    stale = {**plain[0], "config": None}  # the store's record, not the stream's, gives the config
    stream = "".join(json.dumps(record) + "\n" for record in (plain[0], stale, *reviewed))

    code, records = compared(
        capsys, monkeypatch, "run", "compare", "-", *where, "--spans", str(spans), stdin=stream
    )

    nodes = _by_key(records)
    (read,) = [key for key in nodes if "tool:read" in key]
    assert ([record["config"] for record in reviewed], len(plain)) == ([REVIEWED], 2)
    assert code == 0
    assert {config: group["of"] for config, group in nodes[read].items()} == {
        PLAIN: 1,  # the record piped twice is one run
        REVIEWED: 1,
    }


@pytest.mark.parametrize(
    "configs",
    [[PLAIN], [PLAIN, "0c0c0c0c0c0c0c0c"]],
    ids=["one config", "a config with no run"],
)
def test_a_comparison_the_store_cannot_make_is_refused(store, capsys, monkeypatch, configs):
    _engine, url, queue = store
    _runs(store, None, (PLAIN, False), (REVIEWED, True))
    named = [flag for config in configs for flag in ("--config", config)]

    code, records = compared(
        capsys, monkeypatch, "run", "compare", *named, "--store", url, "--queue", queue
    )

    assert (code, records) == (2, [])


def test_a_piped_run_the_store_does_not_hold_is_refused(store, tmp_path, capsys, monkeypatch):
    _engine, url, queue = store
    _runs(store, None, (PLAIN, False), (REVIEWED, True))
    where = ["--store", url, "--queue", queue]
    _, listed = compared(capsys, monkeypatch, "run", "list", *where)
    elsewhere = {**listed[0], "task_id": str(uuid4())}
    stream = "".join(json.dumps(record) + "\n" for record in (*listed, elsewhere))

    code, records = compared(capsys, monkeypatch, "run", "compare", "-", *where, stdin=stream)

    assert (code, records) == (2, [])


def _asking(store, spans: Path, *runs: tuple[str, str, float, int, bool]) -> dict[str, UUID]:
    """A run for each of `runs`: its config, its label (a `Run` coordinate its keys carry, as a
    chain's do under `smol`), the
    price of each ask, how many asks it makes before one read, and whether its spans are written
    to `spans`. The task ids, by label."""
    engine, _url, _queue = store

    @engine.register_task("asks")
    def asks(params, ctx):
        def program():
            for _ in range(params["asks"]):
                yield from ask_llm("ask", "what?", str)
            yield from call_tool("read", {}, str)
            return "asked"

        sink = otlp_jsonl_sink(spans)
        priced = Usage(prompt_tokens=1, completion_tokens=1, cost=params["price"])
        interpreter = MeteredInterpreter(
            llm=lambda _op: ("an answer", priced),
            tools=lambda _op: "ran",
            domain_layers=(traced(sink, session_id=str(ctx.task_id)),) if params["traced"] else (),
        )
        scope = compose_key(t"smol:{Run(params['label'])}")  # a namespace production mints
        return DurableHandler(ctx, interpreter).run(lambda: scoped(scope, program))

    spawned = {
        label: engine.spawn(
            "asks",
            {
                CONFIG_PARAM: {"digest": config},
                "label": label,
                "price": price,
                "asks": count,
                "traced": traced_,
            },
        )
        for config, label, price, count, traced_ in runs
    }
    work(engine)
    return spawned


def test_a_node_s_mean_is_over_the_runs_whose_spans_measure_it(store, tmp_path):
    _engine, url, queue = store
    spans = tmp_path / "spans.jsonl"
    ran = _asking(
        store,
        spans,
        (PLAIN, "a1", 0.01, 2, True),
        (PLAIN, "a2", 0.0, 2, True),  # measured, and free
        (PLAIN, "a3", 0.04, 2, False),  # unmeasured: counted, and out of the mean
        (REVIEWED, "b1", 0.03, 1, True),
    )
    source = SpanSource(where=str(spans), read=lambda _task_id: spans.read_text())

    found = operating.compare(url, [PLAIN, REVIEWED], queue=queue, spans=source)

    nodes = {r.key: r.groups for r in found if isinstance(r, operating.ComparedRecord)}
    (ask,) = [key for key in nodes if "llm:ask" in key]
    (read,) = [key for key in nodes if "tool:read" in key]
    plain, reviewed = nodes[ask]
    assert (plain.runs, plain.of, plain.unmeasured, reviewed.runs) == (3, 3, 1, 1)
    assert (plain.cost, reviewed.cost) == (pytest.approx(0.01), pytest.approx(0.03))
    assert [group.cost for group in nodes[read]] == [None, None]  # a tool's span has no price

    def timed(label: str, part: str) -> int:
        drawn = operating.run_graph(url, [ran[label]], queue=queue, spans=source)
        return sum(
            r.node.duration_ns or 0
            for r in drawn
            if isinstance(r, operating.NodeRecord) and part in r.node.key
        )

    assert plain.duration_ns == pytest.approx(
        (timed("a1", "llm:ask") + timed("a2", "llm:ask")) / 2
    )
    assert nodes[read][1].duration_ns == pytest.approx(timed("b1", "tool:read"))


def test_a_piped_run_without_a_config_is_refused(store, capsys, monkeypatch):
    engine, url, queue = store
    _runs(store, None, (PLAIN, False), (REVIEWED, True))
    engine.spawn("reads", {"reviewed": False})  # spawned with no config to compare it by
    work(engine)
    where = ["--store", url, "--queue", queue]
    _, listed = compared(capsys, monkeypatch, "run", "list", *where)
    stream = "".join(json.dumps(record) + "\n" for record in listed)

    code, records = compared(capsys, monkeypatch, "run", "compare", "-", *where, stdin=stream)

    assert (code, records) == (2, [])


def test_a_run_measured_at_only_some_of_a_node_s_steps_is_counted_unmeasured(store, tmp_path):
    """A folded node sums its steps' spans; a run whose spans measure one of its two asks would
    enter the mean at half its time and cost, so it is counted unmeasured and left out."""
    _engine, url, queue = store
    spans = tmp_path / "spans.jsonl"
    _asking(store, spans, (PLAIN, "a1", 0.01, 2, True), (REVIEWED, "b1", 0.03, 2, True))
    kept = [line for line in spans.read_text().splitlines(True) if "ask#2" not in line]
    assert len(kept) < len(spans.read_text().splitlines())  # a span of the second ask was dropped
    source = SpanSource(where=str(spans), read=lambda _task_id: "".join(kept))

    found = operating.compare(url, [PLAIN, REVIEWED], queue=queue, spans=source)

    nodes = {r.key: r.groups for r in found if isinstance(r, operating.ComparedRecord)}
    (ask,) = [key for key in nodes if "llm:ask" in key]
    groups = {group.config: group for group in nodes[ask]}
    assert all(
        (group.unmeasured, group.cost, group.duration_ns) == (1, None, None)
        for group in groups.values()
    )


def test_a_comparison_without_the_key_map_is_refused_with_how_to_build_it(
    store, tmp_path, capsys, monkeypatch
):
    """An installed copy ships no key map (`KeyMap.load`); the fold `run compare` and the
    `cycles` view need one, so each verb refuses, naming the recipe that builds it."""
    from effective.graph import view
    from effective.keys import registry

    _engine, url, queue = store
    _runs(store, None, (PLAIN, False), (REVIEWED, True))
    monkeypatch.setattr(registry, "DEFAULT_PATH", tmp_path / "absent.json")
    monkeypatch.chdir(tmp_path)
    view._source_map.cache_clear()
    argv = ["run", "compare", "--store", url, "--queue", queue]
    try:
        code = nouns.main([*argv, "--config", PLAIN, "--config", REVIEWED])
    finally:
        view._source_map.cache_clear()

    assert code != 0
    assert "just key-registry" in capsys.readouterr().err


def test_runs_of_two_workflows_are_refused(store):
    """A key names a place in one workflow, so two workflows' runs are not compared node by node,
    even where their keys coincide."""
    engine, url, queue = store
    _runs(store, None, (PLAIN, False))

    @engine.register_task("rereads")
    def rereads(params, ctx):
        interpreter = MeteredInterpreter(llm=lambda _op: ({}, Usage()), tools=lambda _op: "ran")
        return DurableHandler(ctx, interpreter).run(_reads(False)())

    engine.spawn("rereads", {CONFIG_PARAM: {"digest": REVIEWED}})
    work(engine)

    with pytest.raises(operating.MixedWorkflows):
        operating.compare(url, [PLAIN, REVIEWED], queue=queue)
