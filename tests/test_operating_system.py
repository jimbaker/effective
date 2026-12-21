"""The operating commands a system's registration adds: `workflow list`, `workflow show`,
`run start`, and `worker start`, with `queue show` beside them, on both engines."""

import io
import json
import signal
import subprocess
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest
from _office import office_store, register_office

from effective import nouns, operating, runread
from effective.cli import group
from effective.command import run as run_command


@pytest.fixture(params=["sqlite", "postgres"])
def store(request, tmp_path: Path):
    """An engine to write with, and the URL and queue the verbs name the same store by."""
    with office_store(request.param, tmp_path) as opened:
        yield opened


def office(argv, capsys) -> tuple[int, list[dict]]:
    """The office's command line run on `argv`: its exit code, and the records it wrote."""
    code = run_command(group("office", **nouns.commands(register_office)), argv)
    out = capsys.readouterr().out
    return code, [json.loads(line) for line in out.split("\n") if line]


def test_workflow_list_names_what_the_registration_registers(capsys):
    code, listed = office(["workflow", "list", "--format", "jsonl"], capsys)
    assert (code, [found["name"] for found in listed]) == (0, ["write-off", "note"])


@pytest.mark.spine
def test_a_started_run_is_worked_until_it_waits_or_ends(store, capsys):
    _, url, queue = store
    where = ["--store", url, "--queue", queue, "--format", "jsonl"]
    for workflow in ("write-off", "note"):
        params = json.dumps({"run_id": f"r-{workflow}"})
        code, (started,) = office(["run", "start", workflow, "--params", params, *where], capsys)
        assert (code, started["state"]) == (0, "ready")
    code, (worked,) = office(["worker", "start", "--until-empty", *where], capsys)
    assert code == 0
    assert worked["batches"] > 0
    code, (counted,) = office(["queue", "show", *where], capsys)
    assert counted["runs"] == {"completed": 1, "waiting": 1}


def test_a_second_start_under_one_key_returns_the_first_run(store):
    _, url, queue = store
    first, second = (
        operating.start(url, register_office, "note", {"run_id": "r"}, key="k", queue=queue)
        for _ in range(2)
    )
    assert second.task_id == first.task_id
    assert operating.queue_counts(url, queue=queue).runs == {"ready": 1}


@pytest.mark.parametrize(
    "argv",
    [
        ["run", "start", "audit"],
        ["run", "start", "note", "--params", "not json"],
        ["run", "start", "note", "--params", "[1]"],
    ],
    ids=["a workflow the system does not register", "params not JSON", "params not an object"],
)
def test_a_start_the_system_cannot_make_is_refused_and_starts_nothing(store, capsys, argv):
    _, url, queue = store
    code, _ = office([*argv, "--store", url, "--queue", queue], capsys)
    assert code == 2
    assert operating.queue_counts(url, queue=queue).runs == {}


def test_a_start_makes_the_sqlite_store_it_names(tmp_path):
    url = f"sqlite:///{tmp_path / 'new.db'}"
    started = operating.start(url, register_office, "note", {"run_id": "r"})
    assert operating.run(url, started.task_id) == started


def test_a_worker_with_no_end_runs_until_it_is_stopped(store):
    _, url, queue = store
    stop = operating.Stop()

    def register(engine):
        register_office(engine)

        @engine.register_task("stop")
        def stopping(params, ctx):
            stop.request()
            return {"stopped": params["run_id"]}

    operating.start(url, register, "stop", {"run_id": "r"}, queue=queue)
    assert operating.work(url, register, queue=queue, stop=stop).batches == 1
    assert operating.queue_counts(url, queue=queue).runs == {"completed": 1}


@pytest.mark.parametrize(
    ("name", "said"),
    [("note", (0, ["note"])), ("audit", (2, []))],
    ids=["a registered workflow", "one the system does not register"],
)
def test_workflow_show_finds_one_workflow_or_refuses(capsys, name, said):
    code, shown = office(["workflow", "show", name, "--format", "jsonl"], capsys)
    assert (code, [found["name"] for found in shown]) == said


def test_a_signal_stops_the_worker_once_its_batch_ends_and_it_writes_its_record(store, capsys):
    _, url, queue = store

    def register(engine):
        register_office(engine)

        @engine.register_task("interrupted")
        def interrupted(params, ctx):
            signal.raise_signal(signal.SIGINT)
            return {"interrupted": params["run_id"]}

    operating.start(url, register, "interrupted", {"run_id": "r"}, queue=queue)
    operating.start(url, register, "note", {"run_id": "s"}, queue=queue)
    mounted = group("office", **nouns.commands(register))
    code = run_command(mounted, ["worker", "start", "--store", url, "--queue", queue])
    assert (code, signal.getsignal(signal.SIGINT)) == (0, signal.default_int_handler)
    assert json.loads(capsys.readouterr().out) == {"kind": "worker", "batches": 1}
    assert operating.queue_counts(url, queue=queue).runs == {"completed": 1, "ready": 1}


STOPPED_WHILE_WAITING = """
import threading
from effective.operating import Stop

stop = Stop()
with stop._woken._cond:  # the lock a waiting worker holds between its steps
    stop.request()
assert stop.requested
assert stop._woken.wait(10)
"""


def test_a_signal_during_the_worker_s_wait_stops_it_without_a_deadlock():
    subprocess.run([sys.executable, "-c", STOPPED_WHILE_WAITING], check=True, timeout=60)


def _requests(*wanted: tuple[str, str], keyed: bool = True) -> str:
    """A stream of run requests, one for each workflow and run, keyed by the run when `keyed`."""
    return "".join(
        operating.RunRequestRecord(
            workflow=w, params={"run_id": r}, key=r if keyed else None
        ).model_dump_json()
        + "\n"
        for w, r in wanted
    )


@pytest.mark.spine
def test_a_stream_of_run_requests_starts_each_run_once(store, capsys, monkeypatch):
    _, url, queue = store
    where = ["--store", url, "--queue", queue, "--format", "jsonl"]
    stream = _requests(("write-off", "m1"), ("note", "m2\u2028second line"))
    monkeypatch.setattr(sys, "stdin", io.StringIO(stream))
    code, first = office(["run", "start", "-", *where], capsys)
    assert code == 0
    assert [(found["workflow"], found["run_id"]) for found in first] == [
        ("write-off", "m1"),
        ("note", "m2\u2028second line"),
    ]
    monkeypatch.setattr(sys, "stdin", io.StringIO(stream))
    code, again = office(["run", "start", "-", *where], capsys)
    assert (code, again) == (0, first)
    assert operating.queue_counts(url, queue=queue).runs == {"ready": 2}


@pytest.mark.parametrize(
    ("stream", "flags"),
    [
        (_requests(("note", "m1"), ("audit", "m2")), []),
        (_requests(("note", "m1")) + '{"kind": "approval"}\n', []),
        (_requests(("note", "m1"), keyed=False), []),
        (_requests(("note", "m1")), ["--key", "k"]),
        (_requests(("note", "m1")), ["--params", '{"run_id": "other"}']),
    ],
    ids=[
        "a workflow the system does not register",
        "a record that is no run request",
        "a request with no key",
        "a key beside the stream",
        "params beside the stream",
    ],
)
def test_a_stream_the_system_cannot_start_as_sent_starts_nothing(
    store, capsys, monkeypatch, stream, flags
):
    _, url, queue = store
    monkeypatch.setattr(sys, "stdin", io.StringIO(stream))
    code, _ = office(["run", "start", "-", *flags, "--store", url, "--queue", queue], capsys)
    assert code == 2
    assert operating.queue_counts(url, queue=queue).runs == {}


@pytest.mark.parametrize("readable", [True, False], ids=["store readable", "store down"])
def test_a_failure_partway_through_a_stream_names_the_runs_it_started(
    store, capsys, monkeypatch, readable
):
    _, url, queue = store
    opened = operating.opened

    @contextmanager
    def failing_second(*args, **kwargs):
        with opened(*args, **kwargs) as engine:
            spawn, calls = engine.spawn, []

            def spawning(*a, **k):
                calls.append(a)
                if len(calls) == 2:
                    if not readable:
                        monkeypatch.setattr(runread, "opened", _down)
                    raise RuntimeError("the store went away")
                return spawn(*a, **k)

            with pytest.MonkeyPatch.context() as patched:
                patched.setattr(engine, "spawn", spawning)
                yield engine

    monkeypatch.setattr(operating, "opened", failing_second)
    monkeypatch.setattr(sys, "stdin", io.StringIO(_requests(("note", "m1"), ("note", "m2"))))
    where = ["--store", url, "--queue", queue, "--format", "jsonl"]
    code = run_command(
        group("office", **nouns.commands(register_office)), ["run", "start", "-", *where]
    )
    said = capsys.readouterr()
    started = [json.loads(line) for line in said.out.split("\n") if line]
    assert (code, [found["run_id"] for found in started]) == (1, ["m1"] if readable else [])
    monkeypatch.undo()
    (begun,) = operating.runs(url, queue=queue)
    assert str(begun.task_id) in said.err


def _down(*args, **kwargs):
    raise RuntimeError("the store is down")
