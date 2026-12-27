"""Spans kept in Cloud Trace: sent through the Telemetry API's OTLP endpoint, and a task's spans
read back through Cloud Trace's v1 API as the text of one span file, so `span_measurements` reads
them as it reads the `otlp-jsonl` sink's file. Both reach the services' REST APIs (lint:
public-prose: the vendor services this module writes to and reads) with a token for the host's
identity, such as `effective.config.gcp.application_default`'s, which needs the `gcp` extra.

    sink = cloud_trace_sink("acme-ops", token=application_default())
    traced(sink, session_id=str(ctx.task_id))
    ...
    text = CloudTraceSpans("acme-ops", token=application_default()).text(task_id)
    measured = span_measurements(text, session_id=task_id)

**Sending.** Each span is posted as one OTLP/JSON `TracesData` to
`https://telemetry.googleapis.com/v1/traces`, its resource naming the project
(`gcp.project_id`), as Google's OTLP guide asks. A rejected span or an unreachable service raises
`TraceNotSent`, which the config's sink (`effective.config.telemetry.opened`) logs
and drops. Sending needs `roles/telemetry.tracesWriter` (or `roles/telemetry.writer`) and
`roles/serviceusage.serviceUsageConsumer`.

**Reading.** `projects.traces.list` finds a task's traces by an exact label filter on
`gen_ai.conversation.id`, with `view=COMPLETE`, over the trace store's retention (30 days). v1
gives each span its id in decimal, its times in RFC 3339, and every attribute, its resource's
included, as a string label under the attribute's key. The reader writes each span back as an
OTLP line with its id in hex, its kind, and each label as its attribute, read back as the writer
typed it (`telemetry.label_value`), a list among them, which is sent as its JSON
(`telemetry.lists_as_labels`). A trace's spans of another task are left out, and a span whose id
or time cannot be read raises `TraceUnread` as unreadable. A span is listed about two minutes after
it is sent. A trace holding `span_limit` spans or more, 10,000 being the most one read
returns, raises `TraceUnread` as possibly truncated, rather than undercounting. Reading needs
`roles/cloudtrace.user`.

A read the service refuses or that cannot reach it raises `TraceUnread`, and a span not sent
raises `TraceNotSent`; neither holds the request or the token (`effective.gcp_rest`). A failure to
get the token propagates from the `token` callable.
"""

import io
import json
import re
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import PurePosixPath
from typing import Any, Literal

import httpx2
from pydantic import BaseModel, Field, ValidationError

from effective.gcp_rest import answered
from effective.telemetry import Sink, Span, label_value, lists_as_labels, otlp_line

TELEMETRY = httpx2.URL("https://telemetry.googleapis.com/v1/traces")
CLOUD_TRACE = httpx2.URL("https://cloudtrace.googleapis.com")
RETENTION = timedelta(days=30)
"""How long the trace store keeps a span: the `_Trace` bucket's retention."""
SPAN_LIMIT = 10_000
"""The most spans one read of a trace returns."""
_KIND = {"RPC_SERVER": 2, "RPC_CLIENT": 3}
"""v1's span kinds as OTLP's; any other, `SPAN_KIND_UNSPECIFIED` among them, is unspecified (0)."""
_UTC_STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d{1,9})?Z")
_FILTERABLE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9._-]*")


@dataclass(frozen=True)
class LabelFilter:
    """A `traces.list` filter for traces with a span whose label `key` is exactly `value`: a
    value of letters, digits, `.`, `_`, and `-` starting with a letter, a digit, or `_`, which the
    filter grammar spells unquoted. Raises `UnfilterableTask` for any other."""

    key: Literal["gen_ai.conversation.id"]
    value: str

    def __post_init__(self) -> None:
        if not _FILTERABLE.fullmatch(self.value):
            raise UnfilterableTask(self.value)

    def render(self) -> str:
        return f"+{self.key}:{self.value}"


class TraceNotSent(OSError):
    """A span the Telemetry API did not take, named by the HTTP status it answered, the type of
    the failure that reached no answer, or `rejected` for a span it answered 200 for and counted
    among its `partialSuccess.rejectedSpans`."""

    def __init__(self, project: str, status: int | str) -> None:
        super().__init__(project, status)
        self.project = project
        self.status = status

    def __str__(self) -> str:
        return f"a span was not sent to Cloud Trace in {self.project}: {self.status}"


class TraceUnread(OSError):
    """A failed read of a task's traces, named by the HTTP status Cloud Trace answered, the type of
    the failure that reached no answer, `truncated` for a trace at the span limit, or `unreadable`
    for an answer whose spans could not be read."""

    def __init__(self, project: str, task_id: str, status: int | str) -> None:
        super().__init__(project, task_id, status)
        self.project = project
        self.task_id = task_id
        self.status = status

    def __str__(self) -> str:
        return f"the traces of {self.task_id} in {self.project} could not be read: {self.status}"


class UnfilterableTask(ValueError):
    """A task id that a label filter cannot spell unquoted: one that is empty, starts with `.` or
    `-`, or holds a character other than a letter, a digit, `.`, `_`, or `-`."""

    def __init__(self, task_id: str) -> None:
        super().__init__(task_id)
        self.task_id = task_id

    def __str__(self) -> str:
        return f"{self.task_id!r} cannot be spelled in a Cloud Trace label filter"


def cloud_trace_sink(
    project: str,
    *,
    token: Callable[[], str],
    http: httpx2.Client | None = None,
    clock: Callable[[], int] = time.time_ns,
    service_name: str = "effective",
) -> Sink:
    """Post each span to the Telemetry API for `project`. Raises `TraceNotSent` for a span it
    does not take."""
    client = http or httpx2.Client(timeout=10)
    resource = {"key": "gcp.project_id", "value": {"stringValue": project}}

    def emit(span: Span) -> None:
        line = otlp_line(span, now_ns=clock(), service_name=service_name)
        for spans in line["resourceSpans"]:
            spans["resource"]["attributes"].append(resource)
            for sent in (one for scoped in spans["scopeSpans"] for one in scoped["spans"]):
                sent["attributes"] = lists_as_labels(sent["attributes"])
        failure, text = answered(
            client,
            "POST",
            TELEMETRY,
            token(),
            content=json.dumps(line, default=str).encode(),
            content_type="application/json",
        )
        if failure is None and _rejected(text):
            failure = "rejected"
        if failure is not None:
            raise TraceNotSent(project, failure)

    return emit


class CloudTraceSpans:
    """A task's spans in `project`'s Cloud Trace, read with a bearer `token`."""

    def __init__(
        self,
        project: str,
        *,
        token: Callable[[], str],
        http: httpx2.Client | None = None,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        span_limit: int = SPAN_LIMIT,
    ) -> None:
        self.project = project
        self.token = token
        self.http = http or httpx2.Client(timeout=30)
        self.clock = clock
        self.span_limit = span_limit

    def text(self, task_id: str) -> str:
        """Every span of `task_id` the trace store holds, as the text of one span file. Raises
        `UnfilterableTask` for an id a filter cannot spell, and `TraceUnread` for a read Cloud
        Trace does not answer or a trace that may be truncated."""
        label = LabelFilter("gen_ai.conversation.id", task_id).render()
        since = (self.clock() - RETENTION).astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")
        url = CLOUD_TRACE.copy_with(
            path=PurePosixPath("/v1/projects", self.project, "traces").as_posix()
        )
        lines, page = io.StringIO(), None
        while True:
            params = {
                "filter": label,
                "view": "COMPLETE",
                "startTime": since,
                **({"pageToken": page} if page else {}),
            }
            failure, text = answered(self.http, "GET", url, self.token(), params=params)
            if failure is not None:
                raise TraceUnread(self.project, task_id, failure)
            try:
                found = _TracesPage.model_validate_json(text)
            except ValidationError:
                raise TraceUnread(self.project, task_id, "unreadable") from None
            for trace in found.traces:
                if len(trace.spans) >= self.span_limit:
                    raise TraceUnread(self.project, task_id, "truncated")
                own = [span for span in trace.spans if _task_of(span) == task_id]
                if (written := _otlp_lines(trace.trace_id, own)) is None:
                    raise TraceUnread(self.project, task_id, "unreadable")
                for line in written:
                    lines.write(line)
                    lines.write("\n")
            if not (page := found.next_page_token):
                return lines.getvalue()


def _rejected(text: str) -> bool:
    """Whether an export's answer counts a span among those it rejected."""
    try:
        answer = json.loads(text) if text.strip() else {}
        return int(answer.get("partialSuccess", {}).get("rejectedSpans", 0)) > 0
    except ValueError, TypeError, AttributeError:
        return False


class _Trace(BaseModel):
    """One trace of Cloud Trace's v1 answer; its spans are read by `_otlp_lines`."""

    trace_id: str = Field(alias="traceId")
    spans: list[dict[str, Any]] = []


class _TracesPage(BaseModel):
    """One page of Cloud Trace's v1 answer to a list of traces."""

    traces: list[_Trace] = []
    next_page_token: str | None = Field(default=None, alias="nextPageToken")


def _task_of(span: Mapping[str, Any]) -> str | None:
    labels = span.get("labels")
    return labels.get("gen_ai.conversation.id") if isinstance(labels, dict) else None


def _otlp_lines(trace_id: str, spans: Sequence[Mapping[str, Any]]) -> list[str] | None:
    """Each of a v1 trace's spans as one OTLP/JSON line of a span file, or `None` when a span
    cannot be read: an id that is no integer, or a time that is not RFC 3339 in UTC."""
    try:
        return list(_lines_of(trace_id, spans))
    except KeyError, TypeError, ValueError:
        return None


def _lines_of(trace_id: str, spans: Sequence[Mapping[str, Any]]) -> Iterator[str]:
    for span in spans:
        parent = span.get("parentSpanId")
        otlp = {
            "traceId": trace_id,
            "spanId": _hex(span["spanId"]),
            **({"parentSpanId": _hex(parent)} if parent else {}),
            "name": span.get("name", ""),
            "kind": _KIND.get(span.get("kind", ""), 0),
            "startTimeUnixNano": str(_ns(span["startTime"])),
            "endTimeUnixNano": str(_ns(span["endTime"])),
            "attributes": [
                {"key": key, "value": label_value(key, value)}
                for key, value in span.get("labels", {}).items()
            ],
        }
        line = {"resourceSpans": [{"resource": {}, "scopeSpans": [{"spans": [otlp]}]}]}
        yield json.dumps(line)


def _hex(decimal: str) -> str:
    """A v1 span id, a 64-bit integer in decimal, as OTLP's 16 hex digits."""
    return format(int(decimal), "016x")


def _ns(stamp: str) -> int:
    """An RFC 3339 time in UTC (`Z`), with 0 to 9 fractional digits, as nanoseconds since the
    epoch. Raises `ValueError` for any other form, an offset included."""
    if not _UTC_STAMP.fullmatch(stamp):
        raise ValueError(stamp)
    whole, _, fraction = stamp.removesuffix("Z").partition(".")
    seconds = datetime.fromisoformat(whole).replace(tzinfo=UTC).timestamp()
    return int(seconds) * 10**9 + int(fraction.ljust(9, "0"))
