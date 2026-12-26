"""A task's spans kept in a Cloud Storage bucket: one gzip OTLP/JSONL object for each claim of the
task, kept past a trace store's retention, so a run parked for weeks keeps its spans. It reads the
service's JSON API over REST (lint: public-prose: the vendor service this archive writes to) with
a token for the host's identity, such as `effective.config.gcp.application_default`'s, which needs
the `gcp` extra.

    batches = SpanBatches("acme-runs", token=application_default())
    with batches.claimed(str(ctx.task_id)) as sink:      # one claim of one task
        ...                                             # spans sent to `sink` while it runs
    measured = span_measurements(batches.text(task_id), session_id=task_id)

A claim's spans are held while the claim runs and written when it ends, as it ends: returned,
parked, or failed, its failure raised after the write. Its object,
`spans/<task id>/<claim>/spans.jsonl.gz`, holds one OTLP line a span, as
`effective.telemetry.otlp_jsonl_sink` writes a span file, so the span file's reader reads the
task's batches joined. The write is create-only (`ifGenerationMatch=0`): a batch the bucket already
holds under that name answers 412, and the batch first written stands.
A claim that sent no span writes nothing.

A task id and a claim name each name one folder: `claimed` and `text` raise `NotABatchName` for
one that is empty, `.` or `..`, or holds a `/`, before the claim runs.

A batch that is not kept (the token cannot be had, the bucket refuses it or cannot be reached) is
logged on `stderr` as a warning naming the task and the failure's status or type, and the claim's
own outcome stands, since the calls its spans describe have been made. A claim's spans are held
in memory until it ends, so a worker killed before then loses that claim's batch.

A read the bucket refuses or that cannot reach it raises `SpanBatchesUnread`, which holds neither
the request nor the token: it is raised outside the handler of the failure it reports. A failure
to get the token propagates from the `token` callable.

Writing needs `storage.objects.create` (`roles/storage.objectCreator`), and reading
`storage.objects.list` and `storage.objects.get` (`roles/storage.objectViewer`).
"""

import gzip
import io
import json
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from pathlib import PurePosixPath
from typing import TextIO
from urllib.parse import quote

import httpx2
from pydantic import BaseModel, Field, ValidationError

from effective.gcp_rest import answered
from effective.telemetry import Sink, Span, event, log_sink, otlp_line

STORAGE = httpx2.URL("https://storage.googleapis.com")
BATCH = "spans.jsonl.gz"
"""The name of a claim's batch, under its task's and its claim's folders."""


class SpanBatchesUnread(OSError):
    """A failed read of a task's batches, named by the HTTP status the bucket answered, the type
    of the failure that reached no answer, or `unreadable` for a listing of another shape."""

    def __init__(self, bucket: str, task_id: str, status: int | str) -> None:
        super().__init__(bucket, task_id, status)
        self.bucket = bucket
        self.task_id = task_id
        self.status = status

    def __str__(self) -> str:
        return (
            f"the batches of {self.task_id} in gs://{self.bucket} could not be read: {self.status}"
        )


class _Object(BaseModel):
    name: str


class _ObjectsPage(BaseModel):
    """One page of the bucket's answer to a listing of objects."""

    items: list[_Object] = []
    next_page_token: str | None = Field(default=None, alias="nextPageToken")


class NotABatchName(ValueError):
    """A task id or a claim name that would not name exactly one folder of the bucket."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name

    def __str__(self) -> str:
        return f"{self.name!r} names no single folder: a task id or claim is one path part"


def _one_part(name: str) -> str:
    if name in {"", ".", ".."} or "/" in name:
        raise NotABatchName(name)
    return name


class SpanBatches:
    """The spans of each claim of a task, kept in `bucket` under `prefix`, read and written with
    a bearer `token` for the host's identity."""

    def __init__(
        self,
        bucket: str,
        *,
        token: Callable[[], str],
        prefix: str = "spans",
        http: httpx2.Client | None = None,
        stderr: TextIO | None = None,
        clock: Callable[[], int] = time.time_ns,
        service_name: str = "effective",
    ) -> None:
        self.bucket = bucket
        self.token = token
        self.prefix = prefix
        self.http = http or httpx2.Client(timeout=30)
        self.stderr = stderr
        self.clock = clock
        self.service_name = service_name

    @contextmanager
    def claimed(self, task_id: str, *, claim: str | None = None) -> Iterator[Sink]:
        """A sink for one claim of `task_id`, written as one batch when the claim ends. `claim`
        names the batch, such as an engine's own claim id; without one, a time-ordered id."""
        claimed = _one_part(str(uuid.uuid7()) if claim is None else claim)
        folder = PurePosixPath(self.prefix, _one_part(task_id), claimed)
        lines: list[str] = []

        def emit(span: Span) -> None:
            line = otlp_line(span, now_ns=self.clock(), service_name=self.service_name)
            lines.append(json.dumps(line, default=str))

        try:
            yield emit
        finally:
            if lines:
                self._written(task_id, folder / BATCH, lines)

    def text(self, task_id: str) -> str:
        """Every batch of `task_id`, joined as the text of one span file. Raises
        `SpanBatchesUnread` for a listing or an object the bucket does not give."""
        folder = PurePosixPath(self.prefix, _one_part(task_id))
        objects = self._at("/storage/v1/b", self.bucket, "o")
        joined, page = io.StringIO(), None
        while True:
            params = {"prefix": folder.as_posix(), **({"pageToken": page} if page else {})}
            try:
                found = _ObjectsPage.model_validate_json(self._got(task_id, objects, params))
            except ValidationError:
                raise SpanBatchesUnread(self.bucket, task_id, "unreadable") from None
            for item in found.items:
                stored = PurePosixPath(item.name)
                if (stored.parent.parent, stored.name) != (folder, BATCH):
                    continue  # another task whose id begins with this one's, or no batch
                at = self._at("/storage/v1/b", self.bucket, "o", quote(item.name, safe=""))
                joined.write(self._got(task_id, at, {"alt": "media"}))
            if not (page := found.next_page_token):
                return joined.getvalue()

    @staticmethod
    def _at(*parts: str) -> httpx2.URL:
        return STORAGE.copy_with(path=PurePosixPath(*parts).as_posix())

    def _got(self, task_id: str, url: httpx2.URL, params: dict[str, str]) -> str:
        failure, text = answered(self.http, "GET", url, self.token(), params=params)
        if failure is not None:
            raise SpanBatchesUnread(self.bucket, task_id, failure)
        return text

    def _written(self, task_id: str, name: PurePosixPath, lines: list[str]) -> None:
        status = _kept(lambda: self._post(name, lines))
        if status is not None:
            with suppress(Exception):
                event(
                    t"the spans of {task_id} were not kept in gs://{self.bucket}: {status}",
                    sink=log_sink(self.stderr),
                    session_id=task_id,
                    level="warning",
                )

    def _post(self, name: PurePosixPath, lines: list[str]) -> int | str | None:
        """The status of a refused upload of `lines` as `name`, or `None` once it is kept: written
        now, or already there (412)."""
        packed = io.BytesIO()
        with gzip.GzipFile(fileobj=packed, mode="wb") as compressed:
            for line in lines:
                compressed.write(line.encode())
                compressed.write(b"\n")
        params = {
            "uploadType": "media",
            "name": name.as_posix(),
            "ifGenerationMatch": "0",
            "contentEncoding": "gzip",
        }
        failure, _ = answered(
            self.http,
            "POST",
            self._at("/upload/storage/v1/b", self.bucket, "o"),
            self.token(),
            params=params,
            content=packed.getvalue(),
            content_type="text/plain",
            accepted=frozenset({httpx2.codes.PRECONDITION_FAILED}),
        )
        return failure


def _kept(post: Callable[[], int | str | None]) -> int | str | None:
    """`post`'s refused status, the type of its failure, or `None` once the batch is kept. The
    failure stays in this frame, since it may hold the token."""
    try:
        return post()
    except Exception as failed:
        return type(failed).__name__
