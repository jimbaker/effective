"""`effective.gcs_spans`: a task's spans kept in a Cloud Storage bucket, one gzip OTLP/JSONL object
for each claim of the task, written once when the claim ends and read back as one span file."""

import gzip
import io
import json
import traceback
from dataclasses import replace
from pathlib import PurePosixPath
from urllib.parse import unquote

import httpx2
import pytest

from effective.gcs_spans import NotABatchName, SpanBatches, SpanBatchesUnread
from effective.keys import Key
from effective.telemetry import Span, otlp_jsonl_sink, span_measurements

TASK = "01a24d45-0a3f-7905-ae3b-a2571f4fae51"


class Bucket:
    """A bucket as the Cloud Storage JSON API answers for it: media uploads, refused with 412 when
    `ifGenerationMatch=0` meets an object already there; a listing by prefix in pages of `page`
    objects, the first page empty when `blank_first`; and a gzip object served as stored when the
    request accepts gzip, decompressed otherwise."""

    def __init__(
        self, *, page: int = 1000, failing: int | None = None, blank_first: bool = False
    ) -> None:
        self.objects: dict[str, bytes] = {}
        self.encodings: dict[str, str] = {}
        self.page = page
        self.failing = failing
        self.uploads: list[httpx2.Request] = []
        self.blank_first = blank_first

    def __call__(self, request: httpx2.Request) -> httpx2.Response:
        assert request.headers["authorization"] == "Bearer token"
        path = request.url.raw_path.decode().split("?")[0]
        if request.method == "POST" and path == "/upload/storage/v1/b/runs/o":
            self.uploads.append(request)
            if self.failing is not None:
                return httpx2.Response(self.failing)
            name = request.url.params["name"]
            if name in self.objects and request.url.params.get("ifGenerationMatch") == "0":
                return httpx2.Response(412)
            self.objects[name] = request.read()
            self.encodings[name] = request.url.params.get("contentEncoding", "")
            return httpx2.Response(200, json={"name": name, "generation": "1"})
        if request.method == "GET" and path == "/storage/v1/b/runs/o":
            if self.blank_first and "pageToken" not in request.url.params:
                return httpx2.Response(200, json={"nextPageToken": "0"})
            named = sorted(n for n in self.objects if n.startswith(request.url.params["prefix"]))
            start = int(request.url.params.get("pageToken", "0"))
            shown = named[start : start + self.page]
            listed = {"items": [{"name": name} for name in shown]}
            if start + self.page < len(named):
                listed["nextPageToken"] = str(start + self.page)
            return httpx2.Response(200, json=listed)
        if request.method == "GET" and path.startswith("/storage/v1/b/runs/o/"):
            assert request.url.params["alt"] == "media"
            name = unquote(path.removeprefix("/storage/v1/b/runs/o/"))
            assert "/" not in path.removeprefix("/storage/v1/b/runs/o/")
            stored = self.objects[name]
            if self.encodings[name] != "gzip":
                return httpx2.Response(200, content=stored)
            if "gzip" in request.headers.get("accept-encoding", ""):
                return httpx2.Response(200, content=stored, headers={"content-encoding": "gzip"})
            return httpx2.Response(200, content=gzip.decompress(stored))  # transcoded
        return httpx2.Response(404)


def _batches(bucket: Bucket) -> SpanBatches:
    return SpanBatches(
        "runs", token=lambda: "token", http=httpx2.Client(transport=httpx2.MockTransport(bucket))
    )


def _span(iteration: int, *, cost: float = 0.01) -> Span:
    return Span(
        name="LM.0",
        kind="LLM",
        session_id=TASK,
        iteration=iteration,
        attempt=1,
        key=Key.parse(("read", "read#2")[iteration]),
        usage_attributes={"effective.cost.usd": cost},
    )


def test_a_claim_s_spans_are_one_object_read_back_as_its_span_file_reads(tmp_path):
    bucket = Bucket()
    spans = [_span(0), _span(1)]
    with _batches(bucket).claimed(TASK) as sink:
        for span in spans:
            sink(span)
    file = tmp_path / "spans.jsonl"
    for span in spans:
        otlp_jsonl_sink(file)(span)

    (name,) = bucket.objects
    (upload,) = bucket.uploads
    stored = PurePosixPath(name)
    assert (stored.parent.parent, stored.name) == (PurePosixPath("spans", TASK), "spans.jsonl.gz")
    assert (upload.url.params["ifGenerationMatch"], bucket.encodings[name]) == ("0", "gzip")
    assert json.loads(gzip.decompress(bucket.objects[name]).splitlines()[0])["resourceSpans"]
    read = span_measurements(_batches(bucket).text(TASK), session_id=TASK)
    assert read == span_measurements(file.read_text(), session_id=TASK)


def test_each_claim_is_an_object_of_its_own_and_a_span_in_two_counts_once():
    bucket = Bucket(page=1)
    batches = _batches(bucket)
    first, again, second = _span(0), _span(0), _span(1)
    with batches.claimed(TASK) as sink:
        sink(first)
    with batches.claimed(TASK) as sink:
        sink(again)
        sink(second)

    assert len(bucket.objects) == 2
    measured = span_measurements(batches.text(TASK), session_id=TASK)
    assert {key: cost for key, (cost, _ns) in measured.items()} == {
        "read": pytest.approx(0.01),
        "read#2": pytest.approx(0.01),
    }


def test_a_claim_that_sent_no_span_writes_nothing():
    bucket = Bucket()
    with _batches(bucket).claimed(TASK):
        pass
    assert (bucket.objects, _batches(bucket).text(TASK)) == ({}, "")


def test_a_claim_that_fails_still_keeps_its_spans_and_raises_its_failure():
    bucket = Bucket()

    def claim() -> None:
        with _batches(bucket).claimed(TASK) as sink:
            sink(_span(0))
            raise LookupError("the mail is gone")

    with pytest.raises(LookupError):
        claim()
    assert span_measurements(_batches(bucket).text(TASK), session_id=TASK)


@pytest.mark.parametrize("status", [403, 503])
def test_a_batch_the_bucket_refuses_is_logged_and_the_claim_goes_on(status):
    bucket, said = Bucket(failing=status), io.StringIO()
    batches = SpanBatches(
        "runs",
        token=lambda: "token",
        http=httpx2.Client(transport=httpx2.MockTransport(bucket)),
        stderr=said,
    )
    with batches.claimed(TASK) as sink:
        sink(_span(0))
    assert bucket.objects == {}
    assert str(status) in said.getvalue()
    assert TASK in said.getvalue()


def test_a_claim_written_again_keeps_the_batch_first_written_and_warns_of_nothing():
    bucket, said = Bucket(), io.StringIO()
    batches = SpanBatches(
        "runs",
        token=lambda: "token",
        http=httpx2.Client(transport=httpx2.MockTransport(bucket)),
        stderr=said,
    )
    for cost in (0.01, 0.02):
        with batches.claimed(TASK, claim="claim-1") as sink:
            sink(_span(0, cost=cost))

    assert list(bucket.objects) == [f"spans/{TASK}/claim-1/spans.jsonl.gz"]
    measured = span_measurements(batches.text(TASK), session_id=TASK)
    assert measured["read"][0] == pytest.approx(0.01)
    assert said.getvalue() == ""


def test_a_task_s_batches_are_read_apart_from_another_task_whose_id_begins_with_its():
    bucket = Bucket()
    batches = _batches(bucket)
    with batches.claimed(TASK) as sink:
        sink(_span(0))
    other = TASK + "0"
    with batches.claimed(other) as sink:
        sink(replace(_span(1), session_id=other))
    (own,) = (name for name in bucket.objects if PurePosixPath(name).parts[1] == TASK)
    assert batches.text(TASK) == gzip.decompress(bucket.objects[own]).decode()


def _broken() -> str:
    raise OSError("no metadata server")


def test_a_claim_whose_token_cannot_be_had_keeps_its_own_outcome_and_warns():
    bucket, said = Bucket(), io.StringIO()
    batches = SpanBatches(
        "runs",
        token=_broken,
        http=httpx2.Client(transport=httpx2.MockTransport(bucket)),
        stderr=said,
    )
    with batches.claimed(TASK) as sink:
        sink(_span(0))

    def failed_claim() -> None:
        with batches.claimed(TASK) as sink:
            sink(_span(0))
            raise LookupError("the mail is gone")

    with pytest.raises(LookupError):
        failed_claim()
    assert bucket.uploads == []
    assert "OSError" in said.getvalue()


@pytest.mark.parametrize("answer", ["listing", "object"])
@pytest.mark.parametrize("failure", ["ConnectError", 403])
def test_a_read_that_fails_raises_holding_no_request_or_token(answer, failure):
    bucket = Bucket()
    with _batches(bucket).claimed(TASK) as sink:
        sink(_span(0))

    def refused(request: httpx2.Request) -> httpx2.Response:
        if answer == "listing" or request.url.params.get("alt") == "media":
            if failure == "ConnectError":
                raise httpx2.ConnectError("down", request=request)
            return httpx2.Response(failure)
        return bucket(request)

    batches = SpanBatches(
        "runs", token=lambda: "token", http=httpx2.Client(transport=httpx2.MockTransport(refused))
    )
    with pytest.raises(SpanBatchesUnread) as raised:
        batches.text(TASK)
    unread = raised.value
    assert (unread.status, unread.__context__, unread.__cause__) == (failure, None, None)
    held = [
        value
        for frame, _line in traceback.walk_tb(unread.__traceback__)
        for value in frame.f_locals.values()
        if isinstance(value, httpx2.Request | httpx2.Response)
    ]
    assert held == []


@pytest.mark.parametrize("claim", ["/claim-1", "a/b", "..", ""])
def test_a_claim_or_task_that_names_no_single_folder_is_refused_before_it_runs(claim):
    ran = []

    def claimed() -> None:
        with _batches(Bucket()).claimed(TASK, claim=claim):
            ran.append(claim)

    with pytest.raises(NotABatchName):
        claimed()
    assert ran == []


def test_a_listing_whose_first_page_is_empty_still_reads_the_pages_after_it():
    bucket = Bucket(blank_first=True)
    with _batches(bucket).claimed(TASK) as sink:
        sink(_span(0))
    assert set(span_measurements(_batches(bucket).text(TASK), session_id=TASK)) == {"read"}


@pytest.mark.parametrize(
    "listing",
    [b"[]", b'{"items": [{"id": 1}]}', b"<html>busy</html>"],
    ids=["a list", "an item with no name", "no JSON"],
)
def test_a_listing_of_another_shape_is_refused_as_unread(listing):
    answering = httpx2.Client(
        transport=httpx2.MockTransport(lambda _request: httpx2.Response(200, content=listing))
    )
    batches = SpanBatches("runs", token=lambda: "token", http=answering)

    with pytest.raises(SpanBatchesUnread) as unread:
        batches.text(TASK)

    assert unread.value.status == "unreadable"
