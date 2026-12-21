"""`effective.operating`: the operating verbs read a store by URL, on either engine, as records in
the operator's words, and the `effective` command line writes them as the stream needs."""

import io
import json
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from functools import partial
from pathlib import Path
from uuid import uuid4

import pytest
from _office import (
    OFFICE,
    OUTCOME,
    WRITE_OFF,
    ledger_of,
    office_store,
    spawn_office,
    work,
    writes_off,
)
from pydantic import ValidationError

from effective import Ordinal, Subject, nouns, operating, runread
from effective.api import await_event, call_tool, compose_key, gather
from effective.cost import MeteredInterpreter, Usage
from effective.engines import open
from effective.engines.sqlite import SqliteApp, SqliteLedger
from effective.fork import fork_seed, run_fork
from effective.govern import ApprovalRequest, GateState, Park, Policy, combine, govern, park
from effective.handlers.durable import GOVERNED, DurableHandler
from effective.keys import Key, Segment
from effective.keys.grammar import KeySyntaxError
from effective.operating import PolicyRecord
from effective.ops import AppendLedgerRow, WorkflowOp
from effective.parked import answer
from effective.permission import (
    DECIDED,
    REQUESTED,
    Escalate,
    Governance,
    Unregistered,
    announced,
    as_policy,
    decided,
    request_row,
    rooted,
    rules,
)
from effective.runread import StoreNotFound


@pytest.fixture(params=["sqlite", "postgres"])
def store(request, tmp_path: Path):
    """An engine to write with, and the URL and queue the verbs name the same store by."""
    with office_store(request.param, tmp_path) as opened:
        yield opened


def test_runs_read_in_the_operators_words_and_narrowed_by_state_or_workflow(store):
    engine, url, queue = store
    run_ids = spawn_office(engine)
    note, write_off = operating.runs(url, queue=queue)
    assert (note.kind, note.workflow, note.state, note.run_id) == (
        "run",
        "note",
        "completed",
        run_ids["note"],
    )
    assert (write_off.workflow, write_off.state) == ("write-off", "waiting")
    assert operating.runs(url, queue=queue, state="waiting") == [write_off]
    assert operating.runs(url, queue=queue, workflow="note") == [note]
    assert operating.run(url, write_off.task_id, queue=queue) == write_off
    assert operating.run(url, uuid4(), queue=queue) is None
    assert operating.history(url, note.task_id, queue=queue)


def test_an_approval_shows_its_request_and_the_effect_a_decision_binds(store):
    engine, url, queue = store
    run_ids = spawn_office(engine)
    (asked,) = operating.approvals(url, queue=queue)
    assert (asked.kind, asked.workflow, asked.run_id, asked.request) == (
        "approval",
        "write-off",
        run_ids["write-off"],
        "1. [approve-write-off] approve this write-off?",
    )
    assert asked.binds.keys() == {"approve-write-off"}
    assert asked.run_id == run_ids["write-off"]
    assert operating.approvals(url, queue=queue, policy="approve-write-off") == [asked]
    assert operating.approvals(url, queue=queue, policy="approve-credit") == []
    (request_row,) = operating.ledger_rows(url, run_ids["write-off"], queue=queue, kind=REQUESTED)
    assert request_row.row["binds"] == asked.binds

    (park,) = engine.parked()
    effect = asked.binds["approve-write-off"]
    decision = {"answers": {"approve-write-off": {"decision": "approve", "effect": effect}}}
    answer(engine, park, decision, by=Segment("controller"))
    work(engine)
    assert operating.approvals(url, queue=queue) == []
    settled = operating.run(url, asked.task_id, queue=queue)
    assert settled is not None
    assert settled.state == "completed"


def _unreached(op):
    """What a workflow that only waits on people reaches: nothing."""
    raise AssertionError(op)


def _reviews(run_id: str):
    return (yield from await_event(compose_key(t"review:{Segment(run_id)}"), dict))


def test_a_run_waiting_on_its_own_await_is_waiting_and_no_approval(store):
    engine, url, queue = store

    @engine.register_task("review")
    def reviewed(params, ctx):
        return DurableHandler(ctx, MeteredInterpreter(llm=_unreached, tools=_unreached)).run(
            lambda: _reviews(params["run_id"])
        )

    engine.spawn("review", {"run_id": "r-review"})
    work(engine)
    (waiting,) = operating.runs(url, queue=queue, state="waiting")
    assert waiting.workflow == "review"
    assert operating.approvals(url, queue=queue) == []


def test_the_policies_in_force_and_every_revision_of_them(store):
    engine, url, queue = store
    assert operating.policies(url, queue=queue) == []
    engine.set_root(OFFICE, by="cfo")
    credit = WRITE_OFF.model_copy(update={"policy": "approve-credit", "row": "credit"})
    firm = Governance(gate="firm", policies=(WRITE_OFF, credit))
    engine.set_root(firm, by="controller")
    held = operating.policies(url, queue=queue)
    assert [(p.kind, p.name, p.gate, p.revision) for p in held] == [
        ("policy", "root:approve-write-off", "firm", 2),
        ("policy", "root:approve-credit", "firm", 2),
    ]
    assert [p.config for p in held] == list(firm.policies)
    assert [p.name for p in held] == [c.policy for c in rooted(firm)]
    assert [PolicyRecord.model_validate_json(p.model_dump_json()) for p in held] == held
    raised = WRITE_OFF.model_copy(update={"approvers": {"controller": 5000}})
    engine.set_root(Governance(gate="firm", policies=(raised,)), by="cfo")
    *_, before, after = operating.policy_history(url, queue=queue)
    assert (before.kind, before.set_by, after.set_by) == ("policy-revision", "controller", "cfo")
    assert after.governance.policies == (raised,)


def test_a_store_policy_lists_by_the_name_its_requests_are_filtered_by(store):
    engine, url, queue = store
    engine.set_root(OFFICE, by="cfo")
    run_id = f"r-rooted-{uuid4().hex[:8]}"

    @engine.register_task("rooted")
    def written_off_under_the_root(params, ctx):
        return DurableHandler(
            ctx,
            MeteredInterpreter(llm=_unreached, tools=_unreached),
            ledger=ledger_of(engine, run_id),
        ).run(lambda: writes_off(run_id, 500))

    engine.spawn("rooted", {"run_id": run_id})
    work(engine)
    (policy,) = operating.policies(url, queue=queue)
    (asked,) = operating.approvals(url, queue=queue, policy=policy.name)
    assert asked.binds.keys() == {policy.name}


def test_an_approval_is_found_whatever_ledger_id_its_run_writes_under(store):
    engine, url, queue = store
    ledger_id = f"r-claim-{uuid4().hex[:8]}"

    @engine.register_task("claim")
    def claimed(params, ctx):
        return DurableHandler(
            ctx,
            MeteredInterpreter(llm=_unreached, tools=_unreached),
            ledger=ledger_of(engine, ledger_id),
            governance=OFFICE,
        ).run(lambda: writes_off(ledger_id, 500))

    engine.spawn("claim", {"claim": ledger_id})
    work(engine)
    (park,) = engine.parked()
    (asked,) = operating.approvals(url, queue=queue)
    assert (asked.event, asked.run_id) == (park.wake_event, ledger_id)


def test_a_fork_waiting_on_its_bases_approval_is_listed(store):
    engine, url, queue = store
    run_ids = spawn_office(engine)
    (base,) = operating.runs(url, queue=queue, workflow="write-off")
    (base_park,) = runread.parks(url, base.task_id, queue=queue)
    status = runread.status(url, base.task_id, queue=queue)
    assert status is not None
    tape = runread.tape(url, base.task_id, queue=queue)
    seed = fork_seed(tape, through=tape[-1].key.stored())
    child = f"r-fork-{uuid4().hex[:8]}"

    @engine.register_task("fork")
    def forked(params, ctx):
        match engine:
            case SqliteApp():
                ledger = SqliteLedger(engine.conn, child, engine.write_lock, hypothetical=True)
            case _:
                from _durable import pg_ledger

                ledger = pg_ledger(child, dsn=engine.dsn, hypothetical=True)
        return run_fork(
            ctx,
            lambda: writes_off(run_ids["write-off"], 500),
            child_run_id=child,
            seed=seed,
            fork_point=Key.parse(base_park.wake_event),
            hypothetical_ledger=ledger,
            domain=MeteredInterpreter(llm=_unreached, tools=_unreached),
            forked_from=base.run_id,
            forked_at_event="fork",
            base_params=status.params or {},
        )

    fork_task = engine.spawn("fork", {"child_run_id": child})
    work(engine)
    (fork_park,) = runread.parks(url, fork_task, queue=queue)
    assert fork_park.wake_event in {a.event for a in operating.approvals(url, queue=queue)}


def test_a_request_in_a_ledger_that_names_no_run_is_listed_with_none(store):
    engine, url, queue = store

    @engine.register_task("unnamed")
    def unnamed(params, ctx):
        return DurableHandler(
            ctx,
            MeteredInterpreter(llm=_unreached, tools=_unreached),
            ledger=ledger_of(engine, None),
            governance=OFFICE,
        ).run(lambda: writes_off(params["claim"], 500))

    engine.spawn("unnamed", {"claim": f"c-{uuid4().hex[:8]}"})
    work(engine)
    (asked,) = operating.approvals(url, queue=queue)
    assert (asked.workflow, asked.run_id) == ("unnamed", None)


def test_a_forks_own_request_never_replaces_its_bases(store):
    """A fork that asks again in its tail, for a different amount, waits on its own request; the
    base still waits on the one it asked. The fork writes under a ledger id of its own choosing,
    apart from its child run id, as a fork may."""
    engine, url, queue = store
    run_id, review = f"r-base-{uuid4().hex[:8]}", Key.parse(f"review-{uuid4().hex[:8]}")

    def reviewed_then_written_off():
        choice = yield from await_event(review, dict)
        return (yield from writes_off(run_id, choice["amount"]))

    def domain():
        return MeteredInterpreter(llm=_unreached, tools=_unreached)

    @engine.register_task("write-off")
    def base_task(params, ctx):
        return DurableHandler(
            ctx, domain(), ledger=ledger_of(engine, run_id), governance=OFFICE
        ).run(reviewed_then_written_off)

    engine.spawn("write-off", {"run_id": run_id})
    work(engine)
    engine.emit_event(review, {"amount": 500})
    work(engine)
    (base_asked,) = operating.approvals(url, queue=queue)
    (base,) = operating.runs(url, queue=queue, workflow="write-off")
    status = runread.status(url, base.task_id, queue=queue)
    assert status is not None
    seed = fork_seed(runread.tape(url, base.task_id, queue=queue), through=GOVERNED.stored())
    child = f"r-fork-{uuid4().hex[:8]}"
    fork_ledger = f"{child}-ledger"

    @engine.register_task("fork")
    def forked(params, ctx):
        match engine:
            case SqliteApp():
                ledger = SqliteLedger(
                    engine.conn, fork_ledger, engine.write_lock, hypothetical=True
                )
            case _:
                from _durable import pg_ledger

                ledger = pg_ledger(fork_ledger, dsn=engine.dsn, hypothetical=True)
        return run_fork(
            ctx,
            reviewed_then_written_off,
            child_run_id=child,
            seed=seed,
            fork_point=review,
            delta={"amount": 900},
            hypothetical_ledger=ledger,
            domain=domain(),
            forked_from=base.run_id,
            forked_at_event="fork",
            base_params=status.params or {},
        )

    fork_task = engine.spawn("fork", {"child_run_id": child})
    work(engine)
    by_task = {a.task_id: a for a in operating.approvals(url, queue=queue)}
    assert by_task[base.task_id] == base_asked
    fork_asked = by_task[fork_task]
    assert (fork_asked.run_id, fork_asked.detail[0]["amount"]) == (fork_ledger, "900")
    assert fork_asked.binds != base_asked.binds


def test_a_park_no_request_names_is_absent_and_a_name_the_grammar_refuses_is_an_error():
    assert request_row([], "govern:office;write-off:r1") is None
    with pytest.raises(KeySyntaxError):
        request_row([], "fork:a,,b;govern:office")


@pytest.fixture
def office(tmp_path: Path) -> str:
    url = f"sqlite:///{tmp_path / 'runs.db'}"
    engine = open(url)
    spawn_office(engine)
    engine.set_root(OFFICE, by="cfo")
    engine.close()
    return url


def _lines(text: str) -> list[dict]:
    return [json.loads(line) for line in text.splitlines()]


def test_the_command_line_writes_a_line_of_json_for_each_record_to_a_pipe(office, capsys):
    assert nouns.main(["run", "list", "--store", office]) == 0
    listed = _lines(capsys.readouterr().out)
    assert [(r["kind"], r["workflow"], r["state"]) for r in listed] == [
        ("run", "note", "completed"),
        ("run", "write-off", "waiting"),
    ]
    assert nouns.main(["run", "list", "--store", office, "--state", "waiting"]) == 0
    assert [r["workflow"] for r in _lines(capsys.readouterr().out)] == ["write-off"]
    assert nouns.main(["approval", "list", "--store", office]) == 0
    (asked,) = _lines(capsys.readouterr().out)
    assert asked["binds"].keys() == {"approve-write-off"}
    assert nouns.main(["run", "show", asked["task_id"], "--store", office]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "waiting"
    assert nouns.main(["policy", "show", "root:approve-write-off", "--store", office]) == 0
    assert json.loads(capsys.readouterr().out)["config"]["approvers"] == {"controller": 1000}
    assert nouns.main(["ledger", "show", asked["run_id"], "--store", office]) == 0
    assert {r["row"]["kind"] for r in _lines(capsys.readouterr().out)} == {REQUESTED}
    (note, _) = listed
    assert nouns.main(["run", "history", note["task_id"], "--store", office]) == 0
    assert {r["kind"] for r in _lines(capsys.readouterr().out)} == {"checkpoint"}
    assert nouns.main(["policy", "list", "--store", office]) == 0
    assert [r["name"] for r in _lines(capsys.readouterr().out)] == ["root:approve-write-off"]
    assert nouns.main(["policy", "history", "--store", office]) == 0
    assert [r["set_by"] for r in _lines(capsys.readouterr().out)] == ["cfo"]


@pytest.mark.parametrize(
    "argv",
    [
        ["run", "list"],
        ["run", "list", "--store", "sqlite:///no/such/store.db"],
        ["run", "list", "--store", "mysql://host/db"],
        ["run", "list", "--store", "{office}", "--state", "parked"],
        ["run", "show", str(uuid4()), "--store", "{office}"],
        ["run", "show", "not-a-task", "--store", "{office}"],
        ["run", "history", "not-a-task", "--store", "{office}"],
        ["policy", "show", "approve-credit", "--store", "{office}"],
    ],
    ids=[
        "no store",
        "a missing file",
        "no reader",
        "the engine's word",
        "no run",
        "no task id",
        "no task id to read",
        "no policy",
    ],
)
def test_a_command_the_store_cannot_answer_is_refused_on_stderr(office, capsys, argv):
    assert nouns.main([word.format(office=office) for word in argv]) == 2
    said = capsys.readouterr()
    assert (said.out, bool(said.err)) == ("", True)


# ── the acting verbs ─────────────────────────────────────────────────────────


def test_an_approved_write_off_completes_and_a_rejected_one_is_refused(store):
    engine, url, queue = store
    spawn_office(engine)
    (asked,) = operating.approvals(url, queue=queue)
    (decided,) = operating.decide(url, [asked], "approve", by="controller", queue=queue)
    assert (decided.kind, decided.decision, decided.policies, decided.took_effect) == (
        "decision",
        "approve",
        ["approve-write-off"],
        True,
    )
    work(engine)
    settled = operating.run(url, asked.task_id, queue=queue)
    assert settled is not None
    assert settled.state == "completed"
    with pytest.raises(operating.NotWaiting):
        operating.decide(url, [asked], "reject", by="controller", queue=queue)

    spawn_office(engine)
    (again,) = operating.approvals(url, queue=queue)
    operating.decide(url, [again], "reject", by="controller", queue=queue)
    work(engine)
    rejected = operating.run(url, again.task_id, queue=queue)
    assert rejected is not None
    assert rejected.state == "failed"


def test_a_word_that_is_no_decision_is_refused_before_anything_is_submitted(store):
    """The first answer delivered stands, so a refused word must leave the run waiting."""
    engine, url, queue = store
    spawn_office(engine)
    asked = operating.approvals(url, queue=queue)
    with pytest.raises(ValidationError):
        operating.decide(url, asked, "deny", by="controller", queue=queue)  # ty: ignore[invalid-argument-type]
    assert operating.approvals(url, queue=queue) == asked


def test_a_decision_names_a_policy_the_request_holds_and_an_approver_the_store_registers(store):
    engine, url, queue = store
    engine.set_root(OFFICE, by="cfo")
    spawn_office(engine)
    (asked,) = operating.approvals(url, queue=queue)
    with pytest.raises(operating.NotRequested):
        operating.decide(
            url, [asked], "approve", by="controller", queue=queue, policy="approve-credit"
        )
    with pytest.raises(Unregistered):
        operating.decide(url, [asked], "approve", by="intern", queue=queue)
    assert operating.approvals(url, queue=queue) == [asked]


def test_a_rejection_reaches_the_policy_as_reject(store):
    engine, url, queue = store
    run_ids = spawn_office(engine)
    (asked,) = operating.approvals(url, queue=queue)
    operating.decide(url, [asked], "reject", by="controller", queue=queue)
    work(engine)
    (decided,) = operating.ledger_rows(url, run_ids["write-off"], queue=queue, kind=DECIDED)
    assert decided.row["answer"]["answers"]["approve-write-off"]["decision"] == "reject"


def test_a_batch_refused_partway_names_the_decisions_that_stand(store, monkeypatch):
    engine, url, queue = store
    spawn_office(engine)
    spawn_office(engine)
    first, second = operating.approvals(url, queue=queue)
    delivered = []

    def refusing_the_second(app, park, payload, *, by):
        if delivered:
            raise Unregistered(str(by), 1)
        delivered.append(park.wake_event)
        return answer(app, park, payload, by=by)

    monkeypatch.setattr(operating, "answer", refusing_the_second)
    with pytest.raises(operating.PartlyDecided) as partly:
        operating.decide(url, [first, second], "approve", by="controller", queue=queue)
    assert [r.task_id for r in partly.value.given] == [first.task_id]
    assert str(first.task_id) in str(partly.value)
    assert operating.approvals(url, queue=queue) == [second]


@pytest.mark.adversarial
@pytest.mark.parametrize(
    "decisions",
    [
        (("approve", "controller"), ("reject", "controller")),
        (("approve", "controller"), ("approve", "auditor")),
    ],
    ids=["one approver, two answers", "two approvers, one answer"],
)
def test_two_approvers_at_once_deliver_one_decision_and_each_record_says_whether_it_stood(
    store, monkeypatch, decisions
):
    engine, url, queue = store
    spawn_office(engine)
    (asked,) = operating.approvals(url, queue=queue)
    both_read = threading.Barrier(len(decisions), timeout=30)
    waiting = operating._waiting

    def read_then_meet(engine, asked):
        parks = waiting(engine, asked)
        both_read.wait()
        return parks

    monkeypatch.setattr(operating, "_waiting", read_then_meet)
    with ThreadPoolExecutor(len(decisions)) as pool:
        submitted = [
            pool.submit(operating.decide, url, [asked], decision, by=by, queue=queue)
            for decision, by in decisions
        ]
        records = [record for future in submitted for record in future.result()]
    assert sorted(record.took_effect for record in records) == [False, True]
    (stood,) = [record for record in records if record.took_effect]
    work(engine)
    settled = operating.run(url, asked.task_id, queue=queue)
    assert settled is not None
    assert settled.state == OUTCOME[stood.decision, stood.by]


def test_a_batch_refused_partway_writes_the_decisions_submitted_and_fails(
    tmp_path, capsys, monkeypatch
):
    url = f"sqlite:///{tmp_path / 'runs.db'}"
    engine = open(url)
    spawn_office(engine)
    spawn_office(engine)
    engine.close()
    assert nouns.main(["approval", "list", "--store", url]) == 0
    listed = capsys.readouterr().out
    first = json.loads(listed.splitlines()[0])
    delivered = []

    def refusing_the_second(app, park, payload, *, by):
        if delivered:
            raise Unregistered(str(by), 1)
        delivered.append(park.wake_event)
        return answer(app, park, payload, by=by)

    monkeypatch.setattr(operating, "answer", refusing_the_second)
    monkeypatch.setattr("sys.stdin", io.StringIO(listed))
    argv = ["approval", "approve", "-", "--store", url, "--by", "controller"]
    assert nouns.main(argv) == 1
    said = capsys.readouterr()
    (stood,) = _lines(said.out)
    assert (stood["task_id"], stood["took_effect"]) == (first["task_id"], True)
    assert "controller" in said.err


def test_a_policy_set_returns_its_own_revision_when_another_follows_it(store, monkeypatch):
    engine, url, queue = store
    reading = operating.policy_history

    def another_set_first(store, *, queue):
        engine.set_root(Governance(gate="firm", policies=(WRITE_OFF,)), by="other")
        return reading(store, queue=queue)

    monkeypatch.setattr(operating, "policy_history", another_set_first)
    newest = operating.set_policy(url, OFFICE, by="cfo", queue=queue)
    assert (newest.revision, newest.set_by) == (1, "cfo")


def test_an_event_sent_resumes_the_run_that_waits_on_it(store):
    engine, url, queue = store

    @engine.register_task("review")
    def reviewed(params, ctx):
        return DurableHandler(ctx, MeteredInterpreter(llm=_unreached, tools=_unreached)).run(
            lambda: _reviews(params["run_id"])
        )

    engine.spawn("review", {"run_id": "r-review"})
    work(engine)
    (waiting,) = operating.runs(url, queue=queue, state="waiting")
    sent = operating.send(url, "review:r-review", {"verdict": "fine"}, queue=queue)
    assert (sent.kind, sent.name) == ("event", "review:r-review")
    work(engine)
    done = operating.run(url, waiting.task_id, queue=queue)
    assert done is not None
    assert done.state == "completed"


def _typed(run_id: str):
    """Two readings a person types, each awaited in a branch of its own."""

    def typed(index: int):
        asked = yield from await_event(_reading(run_id, index), dict)
        return asked["by"]

    return (yield from gather([partial(typed, 0), partial(typed, 1)]))


def _reading(run_id: str, index: int) -> Key:
    return compose_key(t"typed:{Subject(run_id)},{Ordinal(index)}")


def test_an_event_sent_to_a_run_reaches_the_wait_its_workflow_named_in_a_gather(store):
    engine, url, queue = store

    @engine.register_task("typing")
    def typing(params, ctx):
        return DurableHandler(ctx, MeteredInterpreter(llm=_unreached, tools=_unreached)).run(
            lambda: _typed(params["run_id"])
        )

    engine.spawn("typing", {"run_id": "r-typing"})
    engine.spawn("typing", {"run_id": "r-other"})
    work(engine)
    (waiting,) = (r for r in operating.runs(url, queue=queue) if r.run_id == "r-typing")
    first, second = (_reading("r-typing", index).stored() for index in (0, 1))
    with pytest.raises(operating.NotWaiting):
        operating.send(url, first, {"by": "owner"}, queue=queue, run="r-other")
    sent = operating.send(url, first, {"by": "owner"}, queue=queue, run="r-typing")
    assert sent.name == waiting.waiting_on
    work(engine)
    operating.send(url, second, {"by": "clerk"}, queue=queue, run=str(waiting.task_id))
    work(engine)
    with runread.opened(url, queue=queue) as reads:
        assert reads.results([waiting.task_id]) == {waiting.task_id: ["owner", "clerk"]}


def test_an_event_sent_by_a_run_id_two_waiting_tasks_carry_is_refused(store):
    engine, url, queue = store

    @engine.register_task("typing")
    def typing(params, ctx):
        return DurableHandler(ctx, MeteredInterpreter(llm=_unreached, tools=_unreached)).run(
            lambda: _typed(params["run_id"])
        )

    for _ in range(2):
        engine.spawn("typing", {"run_id": "r-twice"})
    work(engine)
    with pytest.raises(operating.SeveralWaiting):
        operating.send(url, _reading("r-twice", 0).stored(), {}, queue=queue, run="r-twice")


def test_a_cancelled_run_stays_cancelled_and_a_finished_one_is_left_alone(store):
    engine, url, queue = store
    spawn_office(engine)
    note, write_off = operating.runs(url, queue=queue)
    cancelled = operating.cancel(url, write_off.task_id, queue=queue)
    assert cancelled is not None
    assert cancelled.state == "cancelled"
    assert operating.approvals(url, queue=queue) == []
    assert operating.cancel(url, note.task_id, queue=queue) == note
    assert operating.cancel(url, uuid4(), queue=queue) is None


def test_a_policy_set_governs_the_runs_admitted_after_it(store):
    engine, url, queue = store
    spawn_office(engine)
    (before,) = operating.approvals(url, queue=queue)
    newest = operating.set_policy(url, OFFICE, by="cfo", queue=queue)
    assert (newest.kind, newest.revision, newest.set_by) == ("policy-revision", 1, "cfo")
    spawn_office(engine)
    after = {a.task_id: a for a in operating.approvals(url, queue=queue)}
    assert after[before.task_id] == before
    (admitted,) = (a for task_id, a in after.items() if task_id != before.task_id)
    assert admitted.binds.keys() == {"root:approve-write-off", "approve-write-off"}


def test_a_decision_s_reason_is_kept_with_its_answer_in_the_ledger(store):
    engine, url, queue = store
    run_ids = spawn_office(engine)
    (asked,) = operating.approvals(url, queue=queue)
    reason = "the vendor is not on contract"
    (decided,) = operating.decide(
        url, [asked], "reject", by="controller", queue=queue, reason=reason
    )
    assert (decided.reason, decided.took_effect) == (reason, True)
    work(engine)
    (row,) = operating.ledger_rows(url, run_ids["write-off"], queue=queue, kind=DECIDED)
    assert row.row["answer"]["answers"]["approve-write-off"]["reason"] == reason
    refused = operating.run(url, asked.task_id, queue=queue)
    assert refused is not None
    assert reason in (refused.failure or "")


def test_a_decision_without_a_reason_answers_as_before(store):
    engine, url, queue = store
    run_ids = spawn_office(engine)
    (asked,) = operating.approvals(url, queue=queue)
    (decided,) = operating.decide(url, [asked], "approve", by="controller", queue=queue)
    assert decided.reason is None
    work(engine)
    (row,) = operating.ledger_rows(url, run_ids["write-off"], queue=queue, kind=DECIDED)
    assert set(row.row["answer"]["answers"]["approve-write-off"]) == {"decision", "effect"}


def test_the_command_line_approves_the_records_piped_to_it(office, capsys, monkeypatch):
    assert nouns.main(["approval", "list", "--store", office]) == 0
    listed = capsys.readouterr().out
    monkeypatch.setattr("sys.stdin", io.StringIO(listed))
    argv = ["approval", "approve", "-", "--store", office, "--by", "controller"]
    assert nouns.main([*argv, "--reason", "within budget"]) == 0
    (decided,) = _lines(capsys.readouterr().out)
    assert (decided["kind"], decided["decision"], decided["by"], decided["reason"]) == (
        "decision",
        "approve",
        "controller",
        "within budget",
    )
    assert nouns.main(["approval", "list", "--store", office]) == 0
    assert capsys.readouterr().out == ""


def test_the_command_line_sends_cancels_revokes_and_sets_policy(office, capsys, tmp_path):
    assert nouns.main(["approval", "list", "--store", office]) == 0
    (asked,) = _lines(capsys.readouterr().out)
    argv = ["approval", "revoke", asked["task_id"], "--store", office, "--by", "controller"]
    assert nouns.main([*argv, "--reason", "duplicate claim"]) == 0
    (revoked,) = _lines(capsys.readouterr().out)
    assert (revoked["kind"], revoked["reason"]) == ("revocation", "duplicate claim")
    assert (
        nouns.main(["event", "send", "review:r9", "--store", office, "--payload", '{"ok": 1}'])
        == 0
    )
    assert json.loads(capsys.readouterr().out)["payload"] == {"ok": 1}
    assert nouns.main(["run", "cancel", asked["task_id"], "--store", office]) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "cancelled"
    held = tmp_path / "firm.json"
    held.write_text(Governance(gate="firm", policies=(WRITE_OFF,)).model_dump_json())
    assert nouns.main(["policy", "set", str(held), "--store", office, "--by", "controller"]) == 0
    assert json.loads(capsys.readouterr().out)["governance"]["gate"] == "firm"


def test_an_act_on_a_store_that_is_not_there_creates_none(tmp_path):
    missing = tmp_path / "typo.db"
    with pytest.raises(StoreNotFound):
        operating.send(missing, "review:r1", {})
    assert not missing.exists()


def _filled(text: str, words: dict[str, str]) -> str:
    """`text` with each placeholder replaced, leaving every other brace as it is."""
    for placeholder, word in words.items():
        text = text.replace(placeholder, word)
    return text


@pytest.mark.parametrize(
    ("argv", "stdin"),
    [
        (["approval", "approve", "-", "--store", "{office}"], ""),
        (
            ["approval", "approve", "-", "--store", "{office}", "--by", "controller"],
            '{"kind": "run"}\n',
        ),
        (["approval", "approve", "not-a-task", "--store", "{office}", "--by", "controller"], ""),
        (["approval", "reject", "{task}", "--store", "{office}", "--by", "controller"], ""),
        (["approval", "approve", "-", "--store", "{office}", "--by", "intern"], "{asked}"),
        (["approval", "approve", "-", "--store", "{office}", "--by", "controller"], "{stale}"),
        (
            [
                *("approval", "reject", "-", "--store", "{office}"),
                *("--by", "controller", "--policy", "approve-credit"),
            ],
            "{asked}",
        ),
        (["event", "send", "no;;key", "--store", "{office}"], ""),
        (["event", "send", "{event}", "--store", "{office}"], ""),
        (["approval", "approve", "-", "--store", "{office}", "--by", "a:b"], "{asked}"),
        (["event", "send", "review:r9", "--store", "{office}", "--payload", "{"], ""),
        (["event", "send", "review:r9", "--store", "{office}", "--run", "{task}"], ""),
        (["policy", "set", "{office}", "--store", "{office}", "--by", "cfo"], ""),
        (["run", "cancel", "{task}", "--store", "{office}"], ""),
        (["run", "cancel", str(uuid4()), "--store", "sqlite:///no/such/store.db"], ""),
    ],
    ids=[
        "no one acts",
        "a record that is no approval",
        "no task id",
        "no approval waits",
        "an unregistered approver",
        "no run waits on it",
        "no request under the policy",
        "no event name",
        "an approval's own event",
        "an approver named by no segment",
        "no JSON payload",
        "no wait of the run's on it",
        "no governance",
        "no run",
        "no store to write",
    ],
)
def test_an_act_the_store_refuses_is_refused_on_stderr(office, capsys, monkeypatch, argv, stdin):
    assert nouns.main(["approval", "list", "--store", office]) == 0
    asked = capsys.readouterr().out
    stale = asked.replace('"event":"', '"event":"stale-', 1)
    event = json.loads(asked)["event"]
    words = {
        "{office}": office,
        "{task}": str(uuid4()),
        "{asked}": asked,
        "{stale}": stale,
        "{event}": event,
    }
    monkeypatch.setattr("sys.stdin", io.StringIO(_filled(stdin, words)))
    assert nouns.main([_filled(word, words) for word in argv]) == 2
    said = capsys.readouterr()
    assert (said.out, bool(said.err)) == ("", True)


def _announced_before_every_request_bound(
    policy: str,
) -> Callable[[Park, GateState, Segment], WorkflowOp]:
    """`announced`, as a release that let `policy`'s request bind nothing recorded it."""

    def announce(parked, state, effect):
        match announced(parked, state, effect):
            case AppendLedgerRow(row=row):
                bound = row.get("binds") or {}
                binds = {name: digest for name, digest in bound.items() if name != policy}
                return AppendLedgerRow(row.model_copy(update={"binds": binds}))
            case unexpected:
                pytest.fail(f"a request writes a ledger row, not {unexpected}")

    return announce


def _sends_by_rule(engine, gate_policy: Policy, announce=announced) -> None:
    """A workflow whose one tool call passes a gate of `gate_policy`, announced by `announce` and
    recorded as the store's own gates are."""

    @engine.register_task("wire")
    def wired(params, ctx):
        gate = govern(
            gate_policy,
            gate="desk",
            run_id=params["run_id"],
            announce=announce,
            decided=decided,
        )
        return DurableHandler(
            ctx,
            MeteredInterpreter(llm=lambda _op: ({}, Usage()), tools=lambda _op: "sent"),
            ledger=ledger_of(engine, params["run_id"]),
            op_layers=(gate,),
        ).run(lambda: call_tool("wire", {"to": "vendor"}, str))

    engine.spawn("wire", {"run_id": f"r-wire-{uuid4().hex[:8]}"})
    work(engine)


@pytest.mark.parametrize(
    ("decision", "ends", "says"),
    [("approve", "completed", None), ("reject", "failed", "Refused: wrong vendor")],
)
def test_an_approval_a_rule_defers_to_a_person_is_settled_by_one_decision(
    store, decision, ends, says
):
    """`as_policy` asks when its rules defer: the request names its op as text, the decision ends
    the wait, and a rejected run gives the approver's reason."""
    engine, url, queue = store
    _sends_by_rule(engine, as_policy([rules(lambda _op: Escalate())]))
    (asked,) = operating.approvals(url, queue=queue)
    assert asked.request == "1. [permission] approve step;tool:wire?"

    (record,) = operating.decide(
        url, [asked], decision, by="controller", queue=queue, reason="wrong vendor"
    )
    assert (record.policies, record.took_effect) == (["permission"], True)
    work(engine)
    settled = operating.run(url, asked.task_id, queue=queue)
    assert settled is not None
    assert settled.state == ends
    match says:
        case None:
            assert settled.failure is None
        case str():
            assert says in (settled.failure or "")


def test_a_decision_on_a_recorded_request_that_bound_no_effect_is_refused(store):
    """It would answer no policy, so it would report success and leave the run asking."""
    engine, url, queue = store
    deferring = as_policy([rules(lambda _op: Escalate())])
    _sends_by_rule(engine, deferring, _announced_before_every_request_bound("permission"))
    asked = operating.approvals(url, queue=queue)
    assert [approval.binds for approval in asked] == [{}]
    with pytest.raises(operating.NotRequested):
        operating.decide(url, asked, "approve", by="controller", queue=queue)
    assert operating.approvals(url, queue=queue) == asked


def test_a_decision_leaves_a_fused_request_recorded_with_no_effect_waiting(store):
    """`approve` answers the policy whose recorded request names an effect; the other still
    asks."""
    engine, url, queue = store
    deferring = as_policy([rules(lambda _op: Escalate())])

    def fused(op, state):
        return combine([deferring(op, state), park(ApprovalRequest("allowance", "more?"))])

    _sends_by_rule(engine, fused, _announced_before_every_request_bound("allowance"))
    asked = operating.approvals(url, queue=queue)
    with pytest.raises(operating.NotRequested):
        operating.decide(url, asked, "approve", by="controller", queue=queue, policy="allowance")
    (record,) = operating.decide(url, asked, "approve", by="controller", queue=queue)
    assert record.policies == ["permission"]
    work(engine)
    (again,) = operating.approvals(url, queue=queue)
    assert again.request == "1. [allowance] more?"
