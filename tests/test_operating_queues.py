"""The operating verbs over a store with several queues, on both engines: each record names its
run's queue, a verb refuses piped records of runs on a queue other than the one it acts on, and
`queue show` counts every queue the store holds."""

import io
import json
import re
import sys
from collections.abc import Callable, Iterator
from contextlib import closing
from pathlib import Path
from uuid import uuid4

import pytest
from _office import register_office
from test_operating_budget import register_spending
from test_queues import REVIEW, WRITE_OFF

from effective import engines, nouns, operating, runread
from effective.budget import Grant
from effective.cli import group
from effective.command import run as run_command
from effective.engines.absurd import AbsurdEngine
from effective.govern import NoGatePark, revocation_of
from effective.keys import Key
from effective.permission import REQUESTED


def register(engine) -> None:
    """The office's workflows, and one that waits on a grant of dollars."""
    register_office(engine)
    register_spending(engine)


@pytest.fixture(params=["sqlite", "postgres"])
def store(request, tmp_path: Path) -> Iterator[tuple[str, Callable[[str], str]]]:
    """A store's URL, and how to name a queue on it: by a stem on SQLite, and by a fresh name
    made from the stem on Postgres, which creates the queue and drops it after the test."""
    made: list[AbsurdEngine] = []
    if request.param == "sqlite":
        url = f"sqlite:///{tmp_path / 'runs.db'}"

        def queue(stem: str) -> str:
            return stem

    else:
        from _durable import DSN, pg_ready

        if not pg_ready():
            pytest.skip("needs Postgres/Absurd (just pgt-up)")
        url = DSN

        def queue(stem: str) -> str:
            named = stem + "_" + uuid4().hex[:12]
            engine = engines.open(url, queue=named)
            assert isinstance(engine, AbsurdEngine)
            engine.app.create_queue()
            made.append(engine)
            return named

    try:
        yield url, queue
    finally:
        for engine in made:
            engine.app.drop_queue()
            engine.close()


def waiting(url: str, queue: str) -> None:
    """A run of the office's write-off waiting on an approval on `queue`, and a run waiting on a
    grant of dollars."""
    operating.start(url, register, "write-off", {"run_id": "r-" + queue}, queue=queue)
    operating.start(url, register, "spend", {"run_id": "s-" + queue}, queue=queue)
    operating.work(url, register, queue=queue, until_empty=True)


def office(argv, capsys, monkeypatch, stdin: str = "") -> tuple[int, list[dict], str]:
    """The command line run on `argv` with `stdin`: the exit code, the records it wrote, and what
    it wrote to stderr, unescaped as a markdown renderer would."""
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    code = run_command(group("office", **nouns.commands(register)), argv)
    said = capsys.readouterr()
    records = [json.loads(line) for line in said.out.splitlines() if line]
    return code, records, re.sub(r"\\(.)", r"\1", said.err)


PIPES = [
    (["approval", "list"], ["approval", "approve", "-", "--by", "controller"]),
    (["approval", "list"], ["approval", "reject", "-", "--by", "controller"]),
    (["budget", "show"], ["budget", "grant", "-", "--by", "cfo", "--add-dollars", "1"]),
    (["run", "list"], ["run", "graph", "-"]),
    (["approval", "list"], ["approval", "revoke", "-", "--by", "manager", "--reason", "x"]),
    (["run", "list"], ["run", "compare", "-"]),
]
"""Each listing, and a command that reads its records from the stream."""

piped = pytest.mark.parametrize(
    ("listing", "acting"), PIPES, ids=[acting[1] for _, acting in PIPES]
)


@piped
def test_records_of_a_run_on_another_queue_are_refused_by_the_verb_they_are_piped_to(
    store, capsys, monkeypatch, listing, acting
):
    url, queue = store
    paid, held = queue("paid"), queue("held")
    waiting(url, paid)
    waiting(url, held)
    streamed = []
    for listed_on in (held, paid):  # a record of the acting queue, then one of another
        _, listed, _ = office(
            [*listing, "--store", url, "--queue", listed_on, "--format", "jsonl"],
            capsys,
            monkeypatch,
        )
        assert {record["queue"] for record in listed} == {listed_on}
        streamed += listed[:1]
    stream = "".join(json.dumps(record) + "\n" for record in streamed)

    code, _, said = office([*acting, "--store", url, "--queue", held], capsys, monkeypatch, stream)

    assert code == 2
    assert "on " + paid + ", and this command acts on " + held in said
    for one in (paid, held):
        assert {run.state for run in operating.runs(url, queue=one)} == {"waiting"}


@piped
def test_a_stream_with_one_line_of_another_kind_is_refused_whole(
    store, capsys, monkeypatch, listing, acting
):
    url, queue = store
    held = queue("held")
    waiting(url, held)
    where = ["--store", url, "--queue", held]
    _, (listed, *_), _ = office([*listing, *where, "--format", "jsonl"], capsys, monkeypatch)
    stream = "".join(json.dumps(line) + "\n" for line in (listed, {"kind": "other"}))
    before = operating.approvals(url, queue=held), operating.budget_requests(url, queue=held)

    code, written, said = office([*acting, *where], capsys, monkeypatch, stream)

    assert (code, written) == (2, [])
    assert f"a record that is no {listed['kind']}" in said
    operating.work(url, register, queue=held, until_empty=True)
    after = operating.approvals(url, queue=held), operating.budget_requests(url, queue=held)
    assert after == before
    for asked in before[0]:
        revocation = revocation_of(Key.parse(asked.event)).stored()
        assert runread.delivered(url, revocation, queue=held) is None


@pytest.mark.parametrize(
    "event",
    [
        "review:r1",
        "govern",
        "govern:g,r;step;tool:missing",
        "bad name",
        "govern:;x",
        "fork:c;fork;x",
    ],
)
def test_a_batch_naming_one_event_no_approval_was_asked_at_revokes_nothing(
    store, capsys, monkeypatch, event
):
    url, queue = store
    held = queue("held")
    waiting(url, held)
    where = ["--store", url, "--queue", held]
    _, (asked, *_), _ = office(
        ["approval", "list", *where, "--format", "jsonl"], capsys, monkeypatch
    )
    stream = "".join(json.dumps(line) + "\n" for line in (asked, asked | {"event": event}))

    argv = ["approval", "revoke", "-", *where, "--by", "manager", "--reason", "x"]
    code, _, said = office(argv, capsys, monkeypatch, stream)

    assert code == 2
    assert event in said
    revocation = revocation_of(Key.parse(asked["event"])).stored()
    assert runread.delivered(url, revocation, queue=held) is None


@pytest.mark.parametrize("wrong", ["task", "queue"])
def test_an_approval_under_another_task_or_queue_is_not_revoked(store, wrong):
    url, queue = store
    held, other = queue("held"), queue("other")
    waiting(url, held)
    waiting(url, other)
    (asked,) = operating.approvals(url, queue=held)
    spend = next(run for run in operating.runs(url, queue=held) if run.task_id != asked.task_id)
    on, named = (
        (held, asked.model_copy(update={"task_id": spend.task_id}))
        if wrong == "task"
        else (other, asked.model_copy(update={"queue": other}))
    )
    with pytest.raises(NoGatePark):
        operating.revoke(url, [named], by="manager", reason="x", queue=on)
    revocation = revocation_of(Key.parse(asked.event)).stored()
    assert runread.delivered(url, revocation, queue=on) is None


def test_a_task_that_read_a_request_did_not_ask_for_it(store, monkeypatch):
    url, queue = store
    held = queue("held")
    waiting(url, held)
    (asked,) = operating.approvals(url, queue=held)
    with runread.opened(url, queue=held) as reads:
        (row,) = [e.row for e in reads.of_kind(REQUESTED) if e.row["park"] == asked.event]

    reader = uuid4()
    tape = {reader: (Key.parse("ledger-read;" + row["event_id"]),)}
    monkeypatch.setattr(type(reads), "keys", lambda _self: tape)
    named = asked.model_copy(update={"task_id": reader})
    with pytest.raises(NoGatePark):
        operating.revoke(url, [named], by="manager", reason="x", queue=held)


def test_queue_show_counts_the_runs_on_each_queue_the_store_holds(store, capsys, monkeypatch):
    url, queue = store
    runs, events, policies = queue("runs"), queue("events"), queue("policies")
    operating.start(url, register, "note", {"run_id": "r-1"}, queue=runs)
    with closing(engines.open(url, queue=events)) as engine:
        engine.emit_event(REVIEW, {"by": "controller"})
    operating.set_policy(url, WRITE_OFF, by="cfo", queue=policies)

    _, counted, _ = office(
        ["queue", "show", "--store", url, "--format", "jsonl"], capsys, monkeypatch
    )

    by_queue = {record["queue"]: record["runs"] for record in counted}
    assert {one: by_queue.get(one) for one in (runs, events, policies)} == {
        runs: {"ready": 1},
        events: {},
        policies: {},
    }


def test_queue_show_counts_a_queue_created_and_empty(store, capsys, monkeypatch):
    url, queue = store
    if not url.startswith("postgresql"):
        pytest.skip("a SQLite store makes a queue only by writing on it")
    empty = queue("empty")

    _, counted, _ = office(
        ["queue", "show", "--store", url, "--format", "jsonl"], capsys, monkeypatch
    )

    assert {record["queue"]: record["runs"] for record in counted}[empty] == {}


@pytest.mark.parametrize("acting", ["approve", "grant", "revoke"])
def test_a_python_caller_s_records_of_another_queue_are_refused_before_any_is_acted_on(
    store, acting
):
    """`decide`, `grant`, and `revoke` take their records apart from their queue; a batch holding a
    record of another queue is refused whole, before the first record is acted on."""
    url, queue = store
    paid, held = queue("paid"), queue("held")
    waiting(url, paid)
    waiting(url, held)
    act: dict[str, Callable[[list], object]] = {
        "approve": lambda asked: operating.decide(
            url, asked, "approve", by="controller", queue=held
        ),
        "grant": lambda asked: operating.grant(
            url, asked, Grant(add_dollars=1.0), by="cfo", queue=held
        ),
        "revoke": lambda asked: operating.revoke(url, asked, by="manager", reason="x", queue=held),
    }
    listed = operating.budget_requests if acting == "grant" else operating.approvals
    batch = [*listed(url, queue=held)[:1], *listed(url, queue=paid)[:1]]
    before = {one: listed(url, queue=one) for one in (paid, held)}

    with pytest.raises(operating.OfAnotherQueue):
        act[acting](batch)

    for one in (paid, held):
        assert {run.state for run in operating.runs(url, queue=one)} == {"waiting"}
        assert listed(url, queue=one) == before[one]
    if acting == "revoke":  # a revocation leaves the requests listed, so read its event
        revocations = [revocation_of(Key.parse(record.event)).stored() for record in batch]
        delivered = {
            (name, one): runread.delivered(url, name, queue=one)
            for name in revocations
            for one in (paid, held)
        }
        assert set(delivered.values()) == {None}
