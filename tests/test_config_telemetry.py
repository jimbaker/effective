"""A run's sink, chosen by a config: what it keeps of a span, and what its failure leaves."""

import io
import json
from hashlib import blake2b
from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from effective import config as cfg
from effective.config.telemetry import (
    ARCHIVE,
    SINK,
    ArchiveConfig,
    CloudTraceConfig,
    OtlpJsonlConfig,
    Telemetry,
    claim_traced,
    opened,
    spans_of,
)
from effective.cost import Usage
from effective.domain import CallTool
from effective.keys import Key
from effective.layers import drive_through, mark_reused, placement_scope
from effective.telemetry import (
    Span,
    SpansUnread,
    measured_only,
    otlp_jsonl_sink,
    sidecar_measurements,
    sidecar_spans,
    span_measurements,
    traced,
)

KEY = Key.parse("step;tool:read")


def _telemetry(sink, archive=None) -> Telemetry:
    declared = cfg.union(cfg.declare("sink", SINK), cfg.declare("archive", ARCHIVE))
    chosen = cfg.union(cfg.given("sink", sink, SINK), cfg.given("archive", archive, ARCHIVE))
    return cfg.resolve(cfg.over(declared, chosen, layer="deploy"), Telemetry)


def _sink_config(at, *, content):
    return _telemetry({"kind": "otlp-jsonl", "at": str(at), "content": content}).sink


def _call(sink, *, base=lambda op: {"r": 1}):
    with placement_scope(KEY):
        return drive_through(
            [traced(sink, session_id="run-1")],
            CallTool(name="read", args={"path": "receipt.pdf"}, result_schema=dict),
            base,
        )


@pytest.mark.parametrize("content", [False, True])
def test_a_configured_sink_keeps_content_only_when_its_config_says_so(tmp_path, content):
    path = tmp_path / "spans.jsonl"
    _call(opened(_sink_config(path, content=content)))

    (row,) = sidecar_spans(path)
    assert row["attributes"]["effective.key"] == KEY.stored()
    assert KEY.stored() in sidecar_measurements(path)
    assert ("receipt.pdf" in json.dumps(row)) is content


@pytest.mark.parametrize(
    "span",
    [
        Span(name="read receipt.pdf", kind="CHAIN", session_id="run-1"),
        Span(
            name="LM.0",
            kind="LLM",
            session_id="run-1",
            usage_attributes={"gen_ai.input.messages": "receipt.pdf", "effective.cost.usd": 0.01},
        ),
        Span(name="tool.read.0", kind="TOOL", session_id="run-1", error="no receipt.pdf"),
    ],
    ids=["an event's message", "an attribute outside usage", "an error's text"],
)
def test_a_sink_without_content_sends_none_of_it(tmp_path, span):
    path = tmp_path / "spans.jsonl"
    opened(_sink_config(path, content=False))(span)

    (row,) = sidecar_spans(path)
    assert "receipt.pdf" not in json.dumps(row)


def test_a_sink_without_content_keeps_an_operation_s_name_and_id_and_its_cost(tmp_path):
    span = Span(
        name="LM.0",
        kind="LLM",
        session_id="run-1",
        usage_attributes={"effective.cost.usd": 0.01},
        key=KEY,
    )
    path, whole = tmp_path / "spans.jsonl", tmp_path / "whole.jsonl"
    opened(_sink_config(path, content=False))(span)
    opened(_sink_config(whole, content=True))(span)

    (row,), (kept,) = sidecar_spans(path), sidecar_spans(whole)
    assert (row["name"], row["spanId"]) == (kept["name"], kept["spanId"])
    assert sidecar_measurements(path)[KEY.stored()][0] == pytest.approx(0.01)


def test_a_sink_without_content_keeps_what_a_reused_answer_cost_when_it_was_asked(tmp_path):
    bought = Usage(prompt_tokens=7, completion_tokens=3, cost=0.25)

    def kept(op):
        mark_reused(op, bought)
        return {"r": 1}

    path = tmp_path / "spans.jsonl"
    _call(opened(_sink_config(path, content=False)), base=kept)

    (row,) = sidecar_spans(path)
    assert "receipt.pdf" not in json.dumps(row)
    assert {name: at for name, at in row["attributes"].items() if "reused" in name} == {
        "effective.reused": True,
        "effective.reused.cost": 0.25,
        "effective.reused.prompt_tokens": 7,
        "effective.reused.completion_tokens": 3,
    }


def test_a_span_that_goes_through_two_sinks_without_content_keeps_its_reuse(tmp_path):
    fields = {"effective.reused": True, "effective.reused.cost": 0.25}
    span = Span(name="LM.0", kind="LLM", session_id="run-1", fields=fields, key=KEY)
    kept: list[Span] = []
    measured_only(measured_only(kept.append))(span)
    assert kept[0].usage_attributes == fields


@pytest.mark.parametrize("claimed", [0.5, "n/a"])
def test_a_field_named_for_a_measurement_leaves_the_measurement_as_it_was(tmp_path, claimed):
    span = Span(
        name="LM.0",
        kind="LLM",
        session_id="run-1",
        usage_attributes={"effective.cost.usd": 0.25},
        fields={"effective.cost.usd": claimed},
        key=KEY,
    )
    path = tmp_path / "spans.jsonl"
    opened(_sink_config(path, content=False))(span)
    assert sidecar_measurements(path)[KEY.stored()][0] == pytest.approx(0.25)


def test_a_sink_without_content_keeps_two_events_apart_and_one_event_one(tmp_path):
    first, second = (
        Span(name=said, kind="CHAIN", session_id="run-1") for said in ("read a.pdf", "read b.pdf")
    )
    path = tmp_path / "spans.jsonl"
    sink = opened(_sink_config(path, content=False))
    for span in (first, second, first):
        sink(span)

    rows = sidecar_spans(path)
    assert len({row["spanId"] for row in rows}) == len(rows) == 2
    assert ".pdf" not in json.dumps(rows)


def test_a_guessed_event_message_matches_nothing_a_sink_without_content_sends(tmp_path):
    """Hashing a candidate message as the span id and name are computed recovers nothing."""
    said = Span(name="read a.pdf", kind="CHAIN", session_id="run-1")
    path = tmp_path / "spans.jsonl"
    opened(_sink_config(path, content=False))(said)

    (row,) = sidecar_spans(path)
    guessed = {said.span_id, blake2b(said.name.encode(), digest_size=8).hexdigest()}
    assert guessed.isdisjoint({row["spanId"], row["name"]})


def test_a_sink_without_content_warns_of_a_lost_span_by_the_id_it_sent(tmp_path):
    def broken(span):
        raise OSError("disk full")

    class Broken(OtlpJsonlConfig):
        def sink(self):
            return broken

    said = Span(name="read a.pdf", kind="CHAIN", session_id="run-1")
    stderr = io.StringIO()
    config = Broken(kind="otlp-jsonl", at=str(tmp_path / "s"), content=False)
    opened(config, stderr=stderr)(said)

    assert "lost_span" in stderr.getvalue()
    assert said.span_id not in stderr.getvalue()
    assert "a.pdf" not in stderr.getvalue()


def test_a_sink_whose_warning_also_fails_still_leaves_the_call_s_result(tmp_path):
    def broken(span):
        raise OSError("disk full")

    class Broken(OtlpJsonlConfig):
        def sink(self):
            return broken

    closed = io.StringIO()
    closed.close()
    config = Broken(kind="otlp-jsonl", at=str(tmp_path / "s"), content=True)
    assert _call(opened(config, stderr=closed)) == {"r": 1}


def test_a_sink_that_fails_loses_the_span_and_not_the_call(tmp_path):
    def broken(span):
        raise OSError("disk full")

    class Broken(OtlpJsonlConfig):
        def sink(self):
            return broken

    stderr = io.StringIO()
    out = _call(
        opened(Broken(kind="otlp-jsonl", at=str(tmp_path / "s"), content=True), stderr=stderr)
    )

    assert out == {"r": 1}
    (lost,) = [json.loads(line) for line in stderr.getvalue().splitlines()]
    assert (lost["level"], lost["gen_ai.conversation.id"], lost["error"]) == (
        "WARNING",
        "run-1",
        "OSError",
    )


def test_a_sink_of_an_unknown_kind_is_refused():
    with pytest.raises(cfg.Mistyped):
        cfg.given("sink", {"kind": "stdout"}, SINK)


def test_a_sink_config_names_whether_it_keeps_content(tmp_path):
    sink = {"kind": "otlp-jsonl", "at": str(tmp_path / "s")}
    with pytest.raises(ValidationError) as refused:
        Telemetry.model_validate({"sink": sink, "archive": None})
    assert [error["loc"] for error in refused.value.errors()] == [
        ("sink", "otlp-jsonl", "content")
    ]


@pytest.mark.parametrize(
    ("given", "read"),
    [
        (
            {"kind": "otlp-jsonl", "at": "spans.jsonl", "content": False},
            OtlpJsonlConfig(kind="otlp-jsonl", at="spans.jsonl", content=False),
        ),
        (
            {"kind": "cloud-trace", "project": "acme-ops", "content": False},
            CloudTraceConfig(kind="cloud-trace", project="acme-ops", content=False),
        ),
    ],
    ids=["otlp-jsonl", "cloud-trace"],
)
def test_a_sink_s_kind_chooses_the_config_it_reads_into(given, read):
    assert _telemetry(given).sink == read


@pytest.mark.parametrize(
    ("given", "read"),
    [
        (None, None),
        (
            {"bucket": "acme-runs", "content": False},
            ArchiveConfig(bucket="acme-runs", content=False),
        ),
    ],
    ids=["none", "a bucket"],
)
def test_an_archive_a_config_names_reads_into_the_deployment_s_telemetry(given, read):
    sink = {"kind": "otlp-jsonl", "at": "spans.jsonl", "content": False}
    assert _telemetry(sink, given).archive == read


def test_each_claim_traces_its_ops_under_the_task_s_session(tmp_path):
    path = tmp_path / "spans.jsonl"
    spans = spans_of(_telemetry({"kind": "otlp-jsonl", "at": str(path), "content": False}))
    for _ in range(2):
        with claim_traced(spans, "task-7") as layers, placement_scope(KEY):
            drive_through(
                list(layers),
                CallTool(name="read", args={}, result_schema=dict),
                lambda op: {"r": 1},
            )

    rows = sidecar_spans(path)
    assert [row["attributes"]["gen_ai.conversation.id"] for row in rows] == ["task-7", "task-7"]
    assert rows[0]["spanId"] != rows[1]["spanId"]


def test_a_claim_without_spans_runs_under_no_layer():
    with claim_traced(None, "task-7") as layers:
        assert layers == ()


def test_a_deployment_s_spans_are_read_from_its_sink_and_its_archive_and_counted_once(
    tmp_path, monkeypatch
):
    at = tmp_path / "spans.jsonl"
    cost = {"effective.cost.usd": 0.01}
    sent = Span(
        name="LM.0", kind="LLM", session_id="t-1", key=Key.parse("ask"), usage_attributes=cost
    )
    kept = Span(
        name="LM.1", kind="LLM", session_id="t-1", key=Key.parse("ask#2"), usage_attributes=cost
    )
    otlp_jsonl_sink(at)(sent)
    at.write_text(at.read_text().rstrip("\n"))  # the sink's last line, with no newline yet
    archived = tmp_path / "archived.jsonl"
    otlp_jsonl_sink(archived)(sent)  # a span the sink and the archive both hold
    otlp_jsonl_sink(archived)(kept)
    monkeypatch.setattr(
        ArchiveConfig,
        "batches",
        lambda self, **_: SimpleNamespace(text=lambda task_id: archived.read_text()),
    )
    deployed = Telemetry.model_validate(
        {
            "sink": {"kind": "otlp-jsonl", "at": str(at), "content": False},
            "archive": {"bucket": "runs", "content": False},
        }
    )

    source = deployed.source()

    assert source.where == "the deployment's otlp-jsonl sink and its archive"
    measured = span_measurements(source.read("t-1"), session_id="t-1")
    assert {key: spent for key, (spent, _ns) in measured.items()} == {"ask": 0.01, "ask#2": 0.01}


@pytest.mark.parametrize("failing", ["missing sink", "missing archive", "malformed sink"])
def test_a_destination_that_cannot_be_read_leaves_the_other_s_spans_read(
    tmp_path, monkeypatch, failing
):
    """A deployment keeps its spans in two places; when one cannot be read, the read fails naming
    that one's failure and still carries the other's spans, so a page can measure from them."""
    held = tmp_path / "held.jsonl"
    otlp_jsonl_sink(held)(
        Span(
            name="LM.0",
            kind="LLM",
            session_id="t-1",
            key=Key.parse("ask"),
            usage_attributes={"effective.cost.usd": 0.01},
        )
    )
    absent, malformed = tmp_path / "absent.jsonl", tmp_path / "malformed.jsonl"
    malformed.write_text('{"resourceSpans": [{"scopeSpans": 7}]}\n')
    sink, archived = {
        "missing sink": (absent, held),
        "missing archive": (held, absent),
        "malformed sink": (malformed, held),
    }[failing]
    monkeypatch.setattr(
        ArchiveConfig,
        "batches",
        lambda self, **_: SimpleNamespace(text=lambda task_id: archived.read_text()),
    )
    deployed = Telemetry.model_validate(
        {
            "sink": {"kind": "otlp-jsonl", "at": str(sink), "content": False},
            "archive": {"bucket": "runs", "content": False},
        }
    )

    with pytest.raises(SpansUnread) as unread:
        deployed.source().read("t-1")

    assert (
        str(unread.value)
        == {
            "missing sink": "sink: FileNotFoundError",
            "missing archive": "archive: FileNotFoundError",
            "malformed sink": "sink: UnreadSpanLine",
        }[failing]
    )
    measured = span_measurements(unread.value.partial, session_id="t-1")
    assert {key: spent for key, (spent, _ns) in measured.items()} == {"ask": 0.01}
