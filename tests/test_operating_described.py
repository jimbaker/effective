"""Records in a system's own terms: an approval says what it asks as the system describes it and
when it began to wait, and a person names it by the system's key, its run id, as well as by its
task id; on both engines."""

import io
import json
import sys
from pathlib import Path

import pytest
from _office import office_store, register_office, spawn_office, work

from effective import nouns, operating, runread
from effective.cli import group
from effective.command import run as run_command
from effective.runs import RunStatus


@pytest.fixture(params=["sqlite", "postgres"])
def store(request, tmp_path: Path):
    with office_store(request.param, tmp_path) as opened:
        yield opened


def described(asked: operating.ApprovalRecord | RunStatus) -> str | None:
    """How the office says what a write-off asks: its amount in dollars, from its terms in cents;
    and what a note is about, from its params. It says nothing of any other run."""
    if isinstance(asked, RunStatus):
        if asked.task_name != "note":
            return None
        return f"a note on {(asked.params or {})['run_id']}"
    (terms,) = asked.detail
    return f"write off ${int(terms['amount']) / 100:.2f} for {asked.run_id}"


def office(argv, capsys, monkeypatch, stdin: str = "") -> tuple[int, list[dict]]:
    """The office's command line, describing its requests, run on `argv` with `stdin`: the exit
    code, and the records written."""
    monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
    mounted = group("office", **nouns.commands(register_office, describe=described))
    code = run_command(mounted, argv)
    return code, [json.loads(line) for line in capsys.readouterr().out.split("\n") if line]


def test_an_approval_says_what_it_asks_as_the_system_describes_it(store, capsys, monkeypatch):
    engine, url, queue = store
    run_ids = spawn_office(engine)
    where = ["--store", url, "--queue", queue, "--format", "jsonl"]
    code, (asked,) = office(["approval", "list", *where], capsys, monkeypatch)
    assert (code, asked["summary"]) == (0, f"write off $5.00 for {run_ids['write-off']}")


def test_an_approval_lists_without_a_summary_where_the_system_describes_none(store):
    engine, url, queue = store
    spawn_office(engine)
    (asked,) = operating.approvals(url, queue=queue)
    assert asked.summary is None


def test_a_run_says_what_it_is_about_as_the_system_describes_it(store, capsys, monkeypatch):
    engine, url, queue = store
    run_ids = spawn_office(engine)
    where = ["--store", url, "--queue", queue, "--format", "jsonl"]
    code, listed = office(["run", "list", *where], capsys, monkeypatch)
    said = {run["workflow"]: run["summary"] for run in listed}
    assert (code, said) == (0, {"note": f"a note on {run_ids['note']}", "write-off": None})

    (note,) = [run["task_id"] for run in listed if run["workflow"] == "note"]
    code, (shown,) = office(["run", "show", note, *where], capsys, monkeypatch)
    assert (code, shown["summary"]) == (0, said["note"])


def test_a_run_the_list_leaves_out_is_not_described(store):
    """A describer that fails on one workflow's runs leaves every other list readable."""
    engine, url, queue = store
    spawn_office(engine)

    def notes_only(asked: operating.ApprovalRecord | RunStatus) -> str | None:
        assert isinstance(asked, RunStatus)
        assert asked.task_name == "note"
        return "a note"

    (listed,) = operating.runs(url, queue=queue, workflow="note", describe=notes_only)
    assert listed.summary == "a note"


def test_a_run_started_with_a_param_effective_names_otherwise_is_still_listed(store):
    _engine, url, queue = store
    params = {"run_id": "r", "__config__": "old"}
    operating.start(url, register_office, "note", params, queue=queue)
    (listed,) = operating.runs(url, queue=queue)
    assert listed.config is None


def test_an_approval_says_since_when_it_waits_where_the_store_records_it(store):
    engine, url, queue = store
    spawn_office(engine)
    (asked,) = operating.approvals(url, queue=queue)
    with runread.opened(url, queue=queue) as reads:
        (parked,) = reads.parks()
    assert asked.since == parked.parked_since
    assert (asked.since is None) == url.startswith("sqlite")


@pytest.mark.spine
def test_a_person_approves_by_the_system_s_key(store, capsys, monkeypatch):
    engine, url, queue = store
    run_ids = spawn_office(engine)
    where = ["--store", url, "--queue", queue, "--format", "jsonl"]
    approving = ["approval", "approve", run_ids["write-off"], "--by", "controller", *where]
    code, (decided,) = office(approving, capsys, monkeypatch)
    assert (code, decided["took_effect"]) == (0, True)
    assert operating.approvals(url, queue=queue) == []


def test_a_key_no_waiting_request_holds_is_refused(store, capsys, monkeypatch):
    engine, url, queue = store
    spawn_office(engine)
    where = ["--store", url, "--queue", queue]
    code, _ = office(
        ["approval", "approve", "r-none", "--by", "controller", *where], capsys, monkeypatch
    )
    assert code == 2


@pytest.mark.parametrize("verb", ["approve", "reject", "revoke"])
@pytest.mark.parametrize("shared", ["run id", "task id as another's run id"])
def test_a_name_that_matches_two_waiting_runs_is_refused_and_neither_is_decided(
    store, capsys, monkeypatch, verb, shared
):
    engine, url, queue = store
    register_office(engine)
    first = engine.spawn("write-off", {"run_id": "r-shared"})
    second_id = "r-shared" if shared == "run id" else str(first)
    engine.spawn("write-off", {"run_id": second_id})
    work(engine)
    before = operating.approvals(url, queue=queue)
    named = "r-shared" if shared == "run id" else str(first)
    argv = ["approval", verb, named, "--by", "controller", "--reason", "duplicate"]
    if verb != "revoke":
        argv = argv[:-2]
    code, _ = office([*argv, "--store", url, "--queue", queue], capsys, monkeypatch)
    assert code == 2
    work(engine)
    assert operating.approvals(url, queue=queue) == before
