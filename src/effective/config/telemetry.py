"""Where a run's spans go, chosen by a config, as `effective.config.stores` chooses where its
credentials are kept.

    telemetry:
      sink: {kind: otlp-jsonl, at: spans.jsonl, content: false}
      archive: null

    telemetry:
      sink: {kind: cloud-trace, project: acme-ops, content: false}
      archive: {bucket: acme-runs, content: false}

A deployment declares `telemetry.sink` at `SINK` and `telemetry.archive` at `ARCHIVE`, the
archive `null` unless it keeps its spans in a bucket. It reads them into a `telemetry: Telemetry`
field of its model, and opens them in its registration, where each claim of a task traces under
the task's id:

    spans = spans_of(deployment.telemetry)
    with spans.claimed(str(ctx.task_id)) as sink:
        traces = (traced(sink, session_id=str(ctx.task_id)),)
        MeteredInterpreter(..., domain_layers=(*retried, *traces))

A claim sends each span to the sink as it is made, and, with an archive, keeps its spans as one
batch in the bucket when it ends (`effective.gcs_spans`), so a run's spans outlive the trace
store's retention. A claim that parks and the claim that resumes it each keep a batch.

| kind          | sends each span                                                     |
|---------------|---------------------------------------------------------------------|
| `otlp-jsonl`  | to a file, one OTLP/JSON line per span (`otlp_jsonl_sink`)          |
| `cloud-trace` | to a project's Cloud Trace (`cloud_trace_sink`, the `gcp` extra)    |

**What a destination keeps.** A sink or an archive with `content: false` keeps of each span what
a measurement reads and what the program names (`telemetry.measured_only`), since a model's input
or a tool's arguments can be a customer's data. The destinations with `content: false` of one
`Spans` share a redaction key, so an event has one id in each. **What a failure leaves.** A span
a destination cannot take is logged and dropped there alone (`telemetry.isolated`), and a batch
the bucket does not keep is logged by `SpanBatches`; in each case the run goes on, since the call
the span describes has been made, and paid for.
"""

import io
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from secrets import token_bytes
from typing import Annotated, Any, Literal, TextIO

import httpx2
from pydantic import BaseModel, ConfigDict, Field

from effective.cloud_trace import CloudTraceSpans, UnfilterableTask, cloud_trace_sink
from effective.config import combinator
from effective.gcs_spans import NotABatchName, SpanBatches
from effective.layers import DomainLayer
from effective.markdown import plain
from effective.telemetry import (
    NotASpanFile,
    Sink,
    SpanSource,
    SpansUnread,
    isolated,
    measured_only,
    multi,
    otlp_jsonl_sink,
    span_measurements,
    traced,
)
from effective.viewing import is_viewing_body


class SinkConfig(BaseModel, ABC):
    """One sink's config, as a `kind` names it."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    content: bool
    """Whether spans keep their messages, fields, and error text."""

    @abstractmethod
    def sink(self) -> Sink:
        """The sink this config describes, unguarded."""

    @abstractmethod
    def read(self, task_id: str, *, http: httpx2.Client | None = None) -> str:
        """Every span of `task_id` the sink holds, as the text of one span file."""


class OtlpJsonlConfig(SinkConfig):
    """Spans appended to a file as OTLP/JSON lines."""

    kind: Literal["otlp-jsonl"]
    at: str

    def sink(self) -> Sink:
        return otlp_jsonl_sink(self.at)

    def read(self, task_id: str, *, http: httpx2.Client | None = None) -> str:
        return Path(self.at).read_text()


class CloudTraceConfig(SinkConfig):
    """Spans sent to a project's Cloud Trace, under the host's identity."""

    kind: Literal["cloud-trace"]
    project: str

    def sink(self) -> Sink:
        from effective.config import gcp  # the `gcp` extra, imported when a config names it

        return cloud_trace_sink(self.project, token=gcp.application_default())

    def read(self, task_id: str, *, http: httpx2.Client | None = None) -> str:
        from effective.config import gcp  # the `gcp` extra, imported when a config names it

        traces = CloudTraceSpans(self.project, token=gcp.application_default(), http=http)
        return traces.text(task_id)


type AnySinkConfig = Annotated[OtlpJsonlConfig | CloudTraceConfig, Field(discriminator="kind")]


class ArchiveConfig(BaseModel):
    """A bucket that keeps each claim's spans as one batch, read and written under the host's
    Application Default Credentials (the `gcp` extra)."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    bucket: str
    content: bool
    """Whether a batch keeps its spans' messages, fields, and error text."""

    def batches(
        self, *, stderr: TextIO | None = None, http: httpx2.Client | None = None
    ) -> SpanBatches:
        from effective.config import gcp  # the `gcp` extra, imported when a config names it

        return SpanBatches(self.bucket, token=gcp.application_default(), http=http, stderr=stderr)


_SOURCES = {
    ("otlp-jsonl", False): "the deployment's otlp-jsonl sink",
    ("otlp-jsonl", True): "the deployment's otlp-jsonl sink and its archive",
    ("cloud-trace", False): "the deployment's cloud-trace sink",
    ("cloud-trace", True): "the deployment's cloud-trace sink and its archive",
}
"""How a served page names a deployment's spans in a diagnostic: by the sink's kind and whether
an archive keeps them, never by a path, a project, or a bucket."""


class Telemetry(BaseModel):
    """Where a deployment's spans go: what `resolve` reads `telemetry` into."""

    model_config = ConfigDict(frozen=True, extra="forbid")
    sink: AnySinkConfig
    archive: ArchiveConfig | None
    """The bucket each claim's spans are kept in, or `None` (`archive: null`) for none."""

    def read(self, task_id: str, *, http: httpx2.Client | None = None) -> str:
        """Every span of `task_id` the deployment keeps, as the text of one span file: the
        sink's, then the archive's. A span both keep is counted once by the fold that measures
        them, which reads each span id once."""
        return _joined(reading(task_id) for _place, reading in self._places(http))

    def _places(self, http: httpx2.Client | None) -> list[tuple[str, Callable[[str], str]]]:
        """Each place the deployment keeps a task's spans, by name, with its reader, sink first."""
        sink = ("sink", partial(self.sink.read, http=http))
        if (archive := self.archive) is None:
            return [sink]
        return [sink, ("archive", lambda task_id: archive.batches(http=http).text(task_id))]

    def source(self, *, http: httpx2.Client | None = None) -> SpanSource:
        """The deployment's spans as a served page reads them, named by the sink's kind; a read
        that fails names its place, sink or archive, and only the type of its failure, since the
        failure's message can name a file, a project, or a bucket, and carries the spans the other
        place held (`SpansUnread.partial`).
        A place whose text is not a span file fails alone, so the other's spans are still read.
        A failure of another type is a defect, and is raised as it is."""

        def read(task_id: str) -> str:
            texts, failed = [], []
            for place, reading in self._places(http):
                try:
                    text = reading(task_id)
                    span_measurements(text, session_id=task_id)  # a torn place fails alone
                except (
                    OSError,
                    UnicodeDecodeError,
                    UnfilterableTask,
                    NotABatchName,
                    NotASpanFile,
                ) as unread:
                    failed.append(plain(t"{place}: {type(unread).__name__}"))
                else:
                    texts.append(text)
            if failed:
                raise SpansUnread(", ".join(failed), partial=_joined(texts))
            return _joined(texts)

        return SpanSource(
            where=_SOURCES[self.sink.kind, self.archive is not None], read=read, quotes=False
        )


def _joined(texts: Iterable[str]) -> str:
    """Span files' texts as one: a last line a sink left unfinished stays a line of its own."""
    joined = io.StringIO()
    for text in texts:
        joined.write(text)
        if text and not text.endswith("\n"):
            joined.write("\n")
    return joined.getvalue()


SINK = combinator.one_of(
    "kind",
    {
        "otlp-jsonl": combinator.record(at=combinator.STR, content=combinator.BOOL),
        "cloud-trace": combinator.record(project=combinator.STR, content=combinator.BOOL),
    },
)
"""One sink's config as a config declares it, a case for each kind; `SinkConfig` reads it."""

ARCHIVE = combinator.optional(combinator.record(bucket=combinator.STR, content=combinator.BOOL))
"""An archive's config as a config declares it, `null` for none; `ArchiveConfig` reads it."""


def opened(config: SinkConfig, *, stderr: TextIO | None = None) -> Sink:
    """The sink `config` describes, isolated, so a span it cannot send is logged on `stderr` and
    the run goes on, and stripped of content unless `config.content`, outside the isolation, so a
    warning names the span as it was sent."""
    kept = isolated(config.sink(), stderr=stderr)
    return kept if config.content else measured_only(kept)


class Spans:
    """An opened telemetry config. Each claim sends its spans to the sink, and writes its batch to
    the archive, if there is one, when it ends. The destinations with `content: false` share this
    instance's redaction key, so an event has one id in each; a destination logs a span it cannot
    take on `stderr` and drops it, and the claim keeps its outcome."""

    def __init__(
        self,
        *,
        sink: Sink,
        content: bool,
        batches: SpanBatches | None = None,
        archive_content: bool = False,
        stderr: TextIO | None = None,
    ) -> None:
        self.sink = sink
        self.content = content
        self.batches = batches
        self.archive_content = archive_content
        self.stderr = stderr
        self.key = token_bytes(32)

    @contextmanager
    def claimed(self, task_id: str) -> Iterator[Sink]:
        """The sink for one claim of `task_id`: the deployment's sink, and, with an archive, a
        batch of the claim's own, named by a time-ordered id and written when the `with` ends.
        A claim that parks and the claim that resumes it each keep a batch."""
        to_sink = _guarded(self.sink, self.content, self.key, self.stderr)
        if self.batches is None:
            yield to_sink
            return
        with self.batches.claimed(task_id) as kept:
            yield multi(to_sink, _guarded(kept, self.archive_content, self.key, self.stderr))


@contextmanager
def claim_traced(spans: Spans | None, task_id: str) -> Iterator[tuple[DomainLayer[Any], ...]]:
    """The domain layers one claim of `task_id` runs under: one that traces each op to the sink
    `spans` gives the claim, with the task's id as its session, or none when there are no
    `spans`. A claim that resumes the task traces under a layer of its own. A body run to
    view a run (`effective.viewing.viewing_body`) claims nothing, so it has none."""
    if spans is None or is_viewing_body():
        yield ()
        return
    with spans.claimed(task_id) as sink:
        yield (traced(sink, session_id=task_id),)


def _guarded(sink: Sink, content: bool, key: bytes, stderr: TextIO | None) -> Sink:
    kept = isolated(sink, stderr=stderr)
    return kept if content else measured_only(kept, key=key)


def spans_of(
    telemetry: Telemetry, *, stderr: TextIO | None = None, http: httpx2.Client | None = None
) -> Spans:
    """`telemetry` opened: its sink, and its archive's batches if it names one, sent through
    `http` when given."""
    archive = telemetry.archive
    return Spans(
        sink=telemetry.sink.sink(),
        content=telemetry.sink.content,
        batches=None if archive is None else archive.batches(stderr=stderr, http=http),
        archive_content=archive is not None and archive.content,
        stderr=stderr,
    )
