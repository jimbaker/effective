"""`effective.cloud_trace`: spans sent to Cloud Trace through the Telemetry API's OTLP endpoint,
and a task's spans read back through Cloud Trace's v1 API as the text of one span file."""

import json
import traceback
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any

import httpx2
import pytest

from effective.cloud_trace import (
    CloudTraceSpans,
    TraceNotSent,
    TraceUnread,
    UnfilterableTask,
    cloud_trace_sink,
)
from effective.config.telemetry import Telemetry
from effective.keys import Key
from effective.telemetry import (
    Span,
    SpansUnread,
    decode_otlp_line,
    otlp_jsonl_sink,
    problems_in,
    sidecar_spans,
    span_calls,
    span_measurements,
)

TASK = "01a24d45-0a3f-7905-ae3b-a2571f4fae51"
CANARY = "canary-7f3a"
NOW = datetime(2026, 12, 7, 0, 10, tzinfo=UTC)

# One span as `projects.traces.list` with `view=COMPLETE` answered for the one the probe wrote
# (2026-12-07), its project and run renamed: a decimal span id above 2**63, nine fractional
# digits, and every attribute, the resource's included, as a string label.
PROBED_SPAN: dict[str, Any] = {
    "spanId": "11443352842079928759",
    "kind": "RPC_CLIENT",
    "name": "effective.probe",
    "startTime": "2026-12-07T00:05:40.517198164Z",
    "endTime": "2026-12-07T00:05:40.540654953Z",
    "labels": {
        "gcp.project_id": "example-project",
        "gen_ai.conversation.id": TASK,
        "effective.key": "step;tool:read#2",
        "effective.reused": "true",
        "effective.cost.usd": "0.0042",
        "effective.iteration": "7",
        "service.name": "effective-probe",
        "gen_ai.operation.name": "chat",
    },
}
PROBED = {
    "traces": [
        {
            "projectId": "example-project",
            "traceId": "ab822ce72bab9fd8d239ce609024d2e6",
            "spans": [PROBED_SPAN],
        }
    ]
}


def _label(value: dict) -> str:
    """An OTLP value as the label Cloud Trace keeps: text as it is, an int64's decimal digits as
    they travel, and any other scalar in its JSON spelling (`0.0042`, `true`)."""
    ((kind, held),) = value.items()
    return held if kind in {"stringValue", "intValue"} else json.dumps(held)


def _stamp(ns: str) -> str:
    seconds, fraction = divmod(int(ns), 10**9)
    whole = datetime.fromtimestamp(seconds, UTC).strftime("%Y-%m-%dT%H:%M:%S")
    return f"{whole}.{fraction:09d}Z"


class Trace:
    """Cloud Trace as the probe saw it answer: the Telemetry API takes OTLP/JSON, and v1's
    `traces.list` serves each trace with its spans in v1's form, one trace in a page, found by
    an exact label filter."""

    def __init__(self, *, failing: int | None = None) -> None:
        self.traces: dict[str, list[dict]] = {}
        self.failing = failing
        self.sent: list[dict] = []

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        assert request.headers["authorization"] == "Bearer canary-7f3a"
        if request.url.host == "telemetry.googleapis.com":
            assert (request.method, request.url.path) == ("POST", "/v1/traces")
            assert request.headers["content-type"] == "application/json"
            if self.failing is not None:
                return httpx2.Response(self.failing)
            line = json.loads(request.content)
            self.sent.append(line)
            for resource in line["resourceSpans"]:
                shared = {a["key"]: _label(a["value"]) for a in resource["resource"]["attributes"]}
                for scoped in resource["scopeSpans"]:
                    for span in scoped["spans"]:
                        self.traces.setdefault(span["traceId"], []).append(
                            {
                                "spanId": str(int(span["spanId"], 16)),
                                "name": span["name"],
                                "startTime": _stamp(span["startTimeUnixNano"]),
                                "endTime": _stamp(span["endTimeUnixNano"]),
                                "labels": shared
                                | {a["key"]: _label(a["value"]) for a in span["attributes"]},
                            }
                        )
            return httpx2.Response(200, json={})
        assert (request.method, request.url.path) == (
            "GET",
            "/v1/projects/example-project/traces",
        )
        params = request.url.params
        assert (params["view"], params["startTime"]) == ("COMPLETE", "2026-11-07T00:10:00Z")
        key, _, value = params["filter"].removeprefix("+").partition(":")
        found = sorted(
            trace_id
            for trace_id, spans in self.traces.items()
            if any(span["labels"].get(key) == value for span in spans)
        )
        at = int(params.get("pageToken", "0"))
        page = {"traces": [{"traceId": t, "spans": self.traces[t]} for t in found[at : at + 1]]}
        if at + 1 < len(found):
            page["nextPageToken"] = str(at + 1)
        return httpx2.Response(200, json=page)


def _client(trace) -> httpx2.Client:
    return httpx2.Client(transport=httpx2.MockTransport(trace))


def _spans(trace, **limits) -> CloudTraceSpans:
    return CloudTraceSpans(
        "example-project", token=lambda: CANARY, http=_client(trace), clock=lambda: NOW, **limits
    )


def _sink(trace: Trace):
    return cloud_trace_sink(
        "example-project", token=lambda: CANARY, http=_client(trace), clock=lambda: 10**18
    )


def _span(key: str, *, session: str = TASK, attempt: int = 1, cost: float | None = 0.01) -> Span:
    return Span(
        name="LM.0",
        kind="LLM",
        session_id=session,
        iteration=0,
        attempt=attempt,
        key=Key.parse(key),
        usage_attributes={} if cost is None else {"effective.cost.usd": cost},
    )


def test_a_span_the_probe_wrote_reads_back_as_its_step_s_cost_and_duration():
    def probed(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json=PROBED)

    measured = span_measurements(_spans(probed).text(TASK), session_id=TASK)
    assert measured == {"step;tool:read#2": (pytest.approx(0.0042), 23_456_789)}


def test_spans_sent_to_cloud_trace_read_back_as_the_span_file_reads_them(tmp_path):
    trace, file = Trace(), tmp_path / "spans.jsonl"
    spans = [_span("read"), _span("read#2", cost=None), _span("read", attempt=2)]
    for span in spans:
        _sink(trace)(span)
        otlp_jsonl_sink(file, clock=lambda: 10**18)(span)
    _sink(trace)(_span("read", session="another-task"))

    resource = trace.sent[0]["resourceSpans"][0]["resource"]["attributes"]
    assert {"key": "gcp.project_id", "value": {"stringValue": "example-project"}} in resource
    read = span_measurements(_spans(trace).text(TASK), session_id=TASK)
    assert read == span_measurements(file.read_text(), session_id=TASK)


def test_a_span_read_from_cloud_trace_and_from_a_span_file_counts_once(tmp_path):
    trace, file = Trace(), tmp_path / "spans.jsonl"
    for span in (_span("read"), _span("read", attempt=2)):
        _sink(trace)(span)
        otlp_jsonl_sink(file, clock=lambda: 10**18)(span)
    both = _spans(trace).text(TASK) + file.read_text()
    assert span_measurements(both, session_id=TASK) == span_measurements(
        file.read_text(), session_id=TASK
    )


@pytest.mark.parametrize(
    ("decimal", "hex_id"),
    [("11443352842079928759", "9ecef4c7c7a181b7"), ("255", "00000000000000ff")],
)
def test_a_v1_span_id_reads_as_the_hex_id_it_was_sent_with(decimal, hex_id):
    span = PROBED_SPAN | {"spanId": decimal}

    def answered(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"traces": [{"traceId": "ab", "spans": [span]}]})

    (line,) = _spans(answered).text(TASK).splitlines()
    assert json.loads(line)["resourceSpans"][0]["scopeSpans"][0]["spans"][0]["spanId"] == hex_id


@pytest.mark.parametrize(
    ("start", "end", "ns"),
    [
        ("2026-12-07T00:05:40Z", "2026-12-07T00:05:41Z", 10**9),
        ("2026-12-07T00:05:40.5Z", "2026-12-07T00:05:40.750Z", 250_000_000),
        ("2026-12-07T00:05:40.000001Z", "2026-12-07T00:05:40.000002Z", 1_000),
    ],
)
def test_a_time_with_fewer_fractional_digits_reads_as_the_same_instant(start, end, ns):
    span = PROBED_SPAN | {"startTime": start, "endTime": end}

    def answered(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"traces": [{"traceId": "ab", "spans": [span]}]})

    measured = span_measurements(_spans(answered).text(TASK), session_id=TASK)
    assert measured["step;tool:read#2"][1] == ns


def test_a_trace_at_the_span_limit_is_refused_as_possibly_truncated():
    trace = Trace()
    for key in ("read", "read#2"):
        _sink(trace)(_span(key))
    with pytest.raises(TraceUnread) as raised:
        _spans(trace, span_limit=2).text(TASK)
    assert raised.value.status == "truncated"


@pytest.mark.parametrize("task", ['a"b', "a b", "a:b", "", "-run"])
def test_a_task_id_the_label_filter_cannot_spell_is_refused(task):
    with pytest.raises(UnfilterableTask):
        _spans(Trace()).text(task)


def _held(failure: BaseException) -> list[object]:
    """What a failure's traceback keeps that holds the token: a request, a response, or any local
    whose text shows it."""
    return [
        value
        for frame, _line in traceback.walk_tb(failure.__traceback__)
        for value in frame.f_locals.values()
        if isinstance(value, httpx2.Request | httpx2.Response) or CANARY in repr(value)
    ]


@pytest.mark.parametrize("failure", ["ConnectError", 403, "RuntimeError"])
def test_a_read_that_fails_raises_holding_no_request_or_token(failure):
    def refused(request: httpx2.Request) -> httpx2.Response:
        if failure == "ConnectError":
            raise httpx2.ConnectError("down", request=request)
        if failure == "RuntimeError":
            raise RuntimeError("the client is closed")
        return httpx2.Response(failure)

    with pytest.raises(TraceUnread) as raised:
        _spans(refused).text(TASK)
    unread = raised.value
    assert (unread.status, unread.__context__, unread.__cause__, _held(unread)) == (
        failure,
        None,
        None,
        [],
    )


def test_a_span_cloud_trace_refuses_raises_holding_no_request_or_token():
    with pytest.raises(TraceNotSent) as raised:
        _sink(Trace(failing=403))(_span("read"))
    unsent = raised.value
    assert (unsent.status, unsent.__context__, _held(unsent)) == (403, None, [])


def test_a_span_the_telemetry_api_takes_but_rejects_raises():
    def rejecting(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"partialSuccess": {"rejectedSpans": "1"}})

    sink = cloud_trace_sink("example-project", token=lambda: CANARY, http=_client(rejecting))
    with pytest.raises(TraceNotSent) as raised:
        sink(_span("read"))
    assert raised.value.status == "rejected"


def test_a_label_the_writer_types_reads_back_typed_and_any_other_as_text():
    span = PROBED_SPAN | {
        "labels": PROBED_SPAN["labels"]
        | {"gen_ai.usage.input_tokens": "7", "effective.reused": "false", "gen_ai.agent.name": "7"}
    }

    def answered(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"traces": [{"traceId": "ab", "spans": [span]}]})

    (line,) = _spans(answered).text(TASK).splitlines()
    (row,) = decode_otlp_line(json.loads(line))
    read = {key: row["attributes"][key] for key in span["labels"]}
    assert read == span["labels"] | {
        "gen_ai.usage.input_tokens": 7,
        "effective.reused": False,
        "effective.cost.usd": 0.0042,
        "effective.iteration": 7,
    }


def test_a_trace_s_spans_of_another_task_are_left_out():
    other = PROBED_SPAN | {"labels": PROBED_SPAN["labels"] | {"gen_ai.conversation.id": "other"}}

    def answered(request: httpx2.Request) -> httpx2.Response:
        page = {"traces": [{"traceId": "ab", "spans": [PROBED_SPAN, other]}]}
        return httpx2.Response(200, json=page)

    lines = _spans(answered).text(TASK).splitlines()
    tasks = {
        row["attributes"]["gen_ai.conversation.id"]
        for line in lines
        for row in decode_otlp_line(json.loads(line))
    }
    assert tasks == {TASK}


def test_a_time_not_in_utc_is_refused_as_unreadable():
    span = PROBED_SPAN | {"startTime": "2026-12-07T05:30:00+05:30"}

    def answered(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"traces": [{"traceId": "ab", "spans": [span]}]})

    with pytest.raises(TraceUnread) as raised:
        _spans(answered).text(TASK)
    assert raised.value.status == "unreadable"


@pytest.mark.parametrize(
    ("label", "read"),
    [
        ("NaN", "NaN"),
        ("Infinity", "Infinity"),
        ("-Infinity", "-Infinity"),
        ("9223372036854775808", '"9223372036854775808"'),  # past int64 the writer sends text
        ("7", "7"),
        ("0.0042", "0.0042"),
        ("true", "true"),
    ],
)
def test_a_typed_label_reads_back_as_a_valid_otlp_line_holding_the_writer_s_value(label, read):
    labels = PROBED_SPAN["labels"] | {"gen_ai.usage.input_tokens": label}
    span = PROBED_SPAN | {"labels": labels}

    def answered(request: httpx2.Request) -> httpx2.Response:
        page = {"traces": [{"traceId": PROBED["traces"][0]["traceId"], "spans": [span]}]}
        return httpx2.Response(200, json=page)

    (line,) = _spans(answered).text(TASK).splitlines()
    (row,) = decode_otlp_line(json.loads(line))
    assert problems_in(line) == []
    assert json.dumps(row["attributes"]["gen_ai.usage.input_tokens"]) == read


def test_a_token_count_sent_to_cloud_trace_reads_back_as_a_number_a_tally_adds(tmp_path):
    trace, file = Trace(), tmp_path / "spans.jsonl"
    sent = replace(_span("read"), usage_attributes={"gen_ai.usage.input_tokens": 7})
    _sink(trace)(sent)
    file.write_text(_spans(trace).text(TASK))
    (row,) = sidecar_spans(file, session_id=TASK)
    assert row["attributes"]["gen_ai.usage.input_tokens"] + 1 == 8


def test_the_steps_a_call_was_made_in_read_back_from_cloud_trace():
    trace = Trace()
    around = (("Decide", "Someone must"), ("Look, or “ask”", ""))
    _sink(trace)(replace(_span("read"), story=around))
    (call,) = span_calls(_spans(trace).text(TASK), session_id=TASK, source="the trace")
    assert call.story == around


@pytest.mark.parametrize("cut", ['["Decide", "Loo', '"Decide"', "7"])
def test_a_label_that_holds_no_list_of_steps_names_none(cut):
    labels = PROBED_SPAN["labels"] | {"effective.story": cut, "effective.story.reasons": cut}

    def answered(request: httpx2.Request) -> httpx2.Response:
        page = {"traces": [{"traceId": "ab", "spans": [PROBED_SPAN | {"labels": labels}]}]}
        return httpx2.Response(200, json=page)

    (call,) = span_calls(_spans(answered).text(TASK), session_id=TASK, source="the trace")
    assert call.story == ()


DEPLOYED = Telemetry.model_validate(
    {
        "sink": {"kind": "cloud-trace", "project": "example-project", "content": False},
        "archive": None,
    }
)


@pytest.fixture
def tokened(monkeypatch):
    """The host's Application Default Credentials, as a token the fake Cloud Trace accepts."""
    from effective.config import gcp

    monkeypatch.setattr(gcp, "application_default", lambda: lambda: CANARY)


def test_a_deployment_reads_a_task_s_spans_from_its_cloud_trace(tokened):
    source = DEPLOYED.source(http=_client(lambda _request: httpx2.Response(200, json=PROBED)))

    measured = span_measurements(source.read(TASK), session_id=TASK)
    other = span_measurements(source.read("another-task"), session_id="another-task")

    assert ([spent for spent, _ns in measured.values()], other) == ([0.0042], {})


@pytest.mark.parametrize(
    "answer",
    [b"[]", b'{"traces": [[]]}', b'{"traces": "none"}', b"<html>busy</html>"],
    ids=["a list", "a trace that is no object", "traces that are no list", "no JSON"],
)
def test_an_answer_of_another_shape_is_a_deployment_s_unread_spans(tokened, answer):
    source = DEPLOYED.source(http=_client(lambda _request: httpx2.Response(200, content=answer)))

    with pytest.raises(SpansUnread) as unread:
        source.read(TASK)

    assert unread.value.why == "sink: TraceUnread"


def test_credentials_the_host_lacks_are_unread_spans_that_name_no_path(monkeypatch):
    import google.auth
    from google.auth.exceptions import DefaultCredentialsError

    def missing(**_):
        raise DefaultCredentialsError("File /secret/adc.json was not found.")

    monkeypatch.setattr(google.auth, "default", missing)

    with pytest.raises(SpansUnread) as unread:
        DEPLOYED.source().read(TASK)

    assert (unread.value.why, "/secret" in str(unread.value.__context__)) == (
        "sink: NoCredentials",
        False,
    )
