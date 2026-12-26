"""A task's spans traced per claim on both engines: each claim sends to the deployment's sink as it
runs and keeps its spans as a batch of its own when it ends, a claim that parks and one that
resumes included."""

import gzip
import io
import json

import httpx2
import pytest
from test_gcs_spans import Bucket

from effective.api import await_event
from effective.config import gcp
from effective.config.telemetry import ArchiveConfig, OtlpJsonlConfig, Spans, Telemetry, spans_of
from effective.gcs_spans import SpanBatches
from effective.handlers.durable import DurableHandler
from effective.keys import Key
from effective.telemetry import Span, otlp_jsonl_sink, span_measurements

pytestmark = pytest.mark.conformance


def _batches(bucket: Bucket, **kwargs) -> SpanBatches:
    client = httpx2.Client(transport=httpx2.MockTransport(bucket))
    return SpanBatches("runs", token=lambda: "token", http=client, **kwargs)


def _span(task_id: str, key: str) -> Span:
    return Span(
        name="LM.0",
        kind="LLM",
        session_id=task_id,
        key=Key.parse(key),
        usage_attributes={"effective.cost.usd": 0.01},
    )


class NoDomain:
    def run(self, op):
        raise AssertionError(op)


def test_a_claim_that_fails_and_the_one_that_retries_each_keep_their_spans(engine, tmp_path):
    bucket, file = Bucket(), tmp_path / "spans.jsonl"
    batches = _batches(bucket)
    spans = Spans(sink=otlp_jsonl_sink(file), content=True, batches=batches)
    claims: list[str] = []

    @engine.register_task("intake", default_max_attempts=2)
    def intake(params, ctx):
        task_id = str(ctx.task_id)
        claims.append(task_id)
        with spans.claimed(task_id) as sink:
            sink(_span(task_id, ("read", "read#2")[len(claims) - 1]))
            if len(claims) == 1:
                raise RuntimeError("the first claim fails after its call")
        return "done"

    task = engine.spawn("intake", {})
    done = engine.run_until_result(task)

    assert done is not None
    assert done.state == "completed"
    kept = span_measurements(batches.text(str(task)), session_id=str(task))
    assert set(kept) == {"read", "read#2"}
    assert kept == span_measurements(file.read_text(), session_id=str(task))


def test_a_claim_that_parks_and_the_one_that_resumes_each_keep_their_spans(engine, tmp_path):
    bucket, file = Bucket(), tmp_path / "spans.jsonl"
    batches = _batches(bucket)
    spans = Spans(sink=otlp_jsonl_sink(file), content=True, batches=batches)
    claims: list[str] = []

    def waiting():
        return (yield from await_event("go", dict))

    @engine.register_task("parks")
    def parks(params, ctx):
        task_id = str(ctx.task_id)
        claims.append(task_id)
        with spans.claimed(task_id) as sink:
            sink(_span(task_id, ("read", "read#2")[len(claims) - 1]))
            return DurableHandler(ctx, NoDomain()).run(waiting)

    task = engine.spawn("parks", {})
    parked = engine.run_until_result(task)
    assert parked is not None
    assert not parked.state.terminal
    engine.emit_event("go", {"ok": True})
    done = engine.run_until_result(task)

    assert done is not None
    assert done.state == "completed"
    kept = span_measurements(batches.text(str(task)), session_id=str(task))
    assert set(kept) == {"read", "read#2"}
    assert kept == span_measurements(file.read_text(), session_id=str(task))


@pytest.mark.parametrize("content", [False, True])
def test_a_batch_keeps_a_span_s_content_only_when_its_archive_says_so(tmp_path, content):
    batches = _batches(Bucket())
    spans = Spans(
        sink=otlp_jsonl_sink(tmp_path / "spans.jsonl"),
        content=True,
        batches=batches,
        archive_content=content,
    )
    failed = Span(name="tool.read.0", kind="TOOL", session_id="run-1", error="no receipt.pdf")
    with spans.claimed("run-1") as sink:
        sink(failed)
    assert ("receipt.pdf" in batches.text("run-1")) is content


def test_an_event_without_content_keeps_one_id_in_the_sink_and_the_batch(tmp_path):
    file, batches = tmp_path / "spans.jsonl", _batches(Bucket())
    spans = Spans(sink=otlp_jsonl_sink(file), content=False, batches=batches)
    with spans.claimed("run-1") as sink:
        sink(Span(name="read receipt.pdf", kind="CHAIN", session_id="run-1"))

    def ids(text: str) -> list[str]:
        return [
            json.loads(line)["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["spanId"]
            for line in text.splitlines()
        ]

    assert ids(batches.text("run-1")) == ids(file.read_text())


def _failing_clock() -> int:
    raise OverflowError("no time")


@pytest.mark.parametrize("content", [False, True])
def test_a_span_the_archive_cannot_hold_is_logged_and_the_claim_keeps_its_result(
    tmp_path, content
):
    file, said = tmp_path / "spans.jsonl", io.StringIO()
    batches = _batches(Bucket(), clock=_failing_clock)
    spans = Spans(
        sink=otlp_jsonl_sink(file),
        content=True,
        batches=batches,
        archive_content=content,
        stderr=said,
    )
    with spans.claimed("run-1") as sink:
        sink(_span("run-1", "read"))
        result = "the call was made"

    assert result == "the call was made"
    assert "OverflowError" in said.getvalue()
    assert set(span_measurements(file.read_text(), session_id="run-1")) == {"read"}


@pytest.mark.parametrize(
    ("archive", "kept"),
    [(None, set()), (ArchiveConfig(bucket="runs", content=True), {"read"})],
    ids=["no archive", "an archive"],
)
def test_a_deployment_s_telemetry_sends_to_its_sink_and_keeps_in_its_archive(
    tmp_path, monkeypatch, archive, kept
):
    monkeypatch.setattr(gcp, "application_default", lambda: lambda: "token")
    bucket, file = Bucket(), tmp_path / "spans.jsonl"
    sink = OtlpJsonlConfig(kind="otlp-jsonl", at=str(file), content=False)
    client = httpx2.Client(transport=httpx2.MockTransport(bucket))
    spans = spans_of(Telemetry(sink=sink, archive=archive), http=client)
    with spans.claimed("run-1") as claimed:
        claimed(_span("run-1", "read"))

    assert set(span_measurements(file.read_text())) == {"read"}
    stored = "".join(gzip.decompress(batch).decode() for batch in bucket.objects.values())
    assert set(span_measurements(stored)) == kept
