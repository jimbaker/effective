"""The laws of `approval list | approval approve -`, on both engines.

A list writes approval records; an act reads them back and decides each. Between the two, the store
moves on: another approver decides, a worker resumes the run, someone cancels it. The laws state
what holds, each under the conditions that make it true:

| law | stated as                                                                                |
|-----|------------------------------------------------------------------------------------------|
| L1  | a stream decided once and piped again is refused, and the store keeps the first decision |
| L2  | when concurrent submissions with distinct approver-and-answer pairs all read one         |
|     | approval's park before delivery, and each returns a record, exactly one record says      |
|     | its decision took effect                                                                 |
| L3  | an approval whose park is gone when the command reads the store is refused before        |
|     | any decision is delivered                                                                |
| L4  | a revocation recorded before the gate's check refuses the op, whether the approval       |
|     | comes before or after the revocation                                                     |
| L5  | a stream holding an approval that fails the waiting or policy check is refused before    |
|     | any decision is delivered                                                                |

Every command that reads another's records keeps three properties, each tested where its records
are made:

| records                         | taken as written   | stale                  | one bad of many |
|---------------------------------|--------------------|------------------------|-----------------|
| `approval list` to approve,     | L1                 | L1, L3                 | L5, `_queues`   |
| reject                          |                    |                        |                 |
| `approval list` to revoke       | L4                 | taken: a revocation    | `_queues`       |
|                                 |                    | stands when it comes   |                 |
| `budget show` to `budget grant` | `_budget`          | `_budget`              | `_budget`,      |
|                                 |                    |                        | `_queues`       |
| `run list` to `run graph`,      | `_graph`,          | taken: it reads what   | `_graph`,       |
| `run compare`                   | `test_run_compare` | the run holds now      | `_queues`       |
| run requests to `run start`     | `_system`          | its key starts one run | `_system`       |

(`_budget` names `tests/test_operating_budget.py`, and so on.)
"""

import queue
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Literal

import _itf as itf
import _replay
import pytest
from _office import OUTCOME, office_store, spawn_office, work

from effective import operating, runread
from effective.decision import answer_of

pytestmark = pytest.mark.conformance


@pytest.fixture(params=["sqlite", "postgres"])
def store(request, tmp_path: Path):
    """An engine to write with, and the URL and queue the verbs name the same store by."""
    with office_store(request.param, tmp_path) as opened:
        yield opened


def _decided(url, queue, asked, decision="approve", by="controller"):
    return operating.decide(url, asked, decision, by=by, queue=queue)


@pytest.mark.parametrize("worked", [False, True], ids=["before a worker", "after a worker"])
def test_l1_a_stream_piped_again_is_refused_and_the_first_decision_stands(store, worked):
    engine, url, queue = store
    spawn_office(engine)
    stream = operating.approvals(url, queue=queue)
    _decided(url, queue, stream, "reject")
    if worked:
        work(engine)
    with pytest.raises(operating.NotWaiting):
        _decided(url, queue, stream, "approve")
    work(engine)
    (asked,) = stream
    settled = operating.run(url, asked.task_id, queue=queue)
    assert settled is not None
    assert settled.state == "failed"


def test_l2_of_three_approvers_at_once_one_decision_takes_effect(store, monkeypatch):
    engine, url, queue = store
    spawn_office(engine)
    stream = operating.approvals(url, queue=queue)
    approvers = [("approve", "controller"), ("reject", "controller"), ("approve", "auditor")]
    all_read = threading.Barrier(len(approvers), timeout=30)
    waiting = operating._waiting

    def read_then_meet(engine, asked):
        parks = waiting(engine, asked)
        all_read.wait()
        return parks

    monkeypatch.setattr(operating, "_waiting", read_then_meet)
    with ThreadPoolExecutor(len(approvers)) as pool:
        submitted = [
            pool.submit(_decided, url, queue, stream, *decision) for decision in approvers
        ]
        records = [record for future in submitted for record in future.result()]
    assert sorted((r.decision, r.by) for r in records) == sorted(approvers)
    assert sorted(record.took_effect for record in records) == [False, False, True]
    (stood,) = [record for record in records if record.took_effect]
    work(engine)
    settled = operating.run(url, stood.task_id, queue=queue)
    assert settled is not None
    assert settled.state == OUTCOME[stood.decision, stood.by]


@pytest.mark.parametrize("moved", ["cancelled", "decided and resumed"])
def test_l3_an_approval_whose_run_moved_on_is_refused(store, moved):
    engine, url, queue = store
    spawn_office(engine)
    stream = operating.approvals(url, queue=queue)
    (asked,) = stream
    if moved == "cancelled":
        operating.cancel(url, asked.task_id, queue=queue)
    else:
        _decided(url, queue, stream)
        work(engine)
    before = operating.run(url, asked.task_id, queue=queue)
    with pytest.raises(operating.NotWaiting):
        _decided(url, queue, stream, "reject")
    work(engine)
    assert operating.run(url, asked.task_id, queue=queue) == before


@pytest.mark.parametrize("approved", ["before", "after"])
def test_l4_a_revocation_stands_whenever_the_approval_comes(store, approved):
    engine, url, queue = store
    spawn_office(engine)
    stream = operating.approvals(url, queue=queue)
    if approved == "before":
        _decided(url, queue, stream)
    operating.revoke(url, stream, by="controller", reason="duplicate claim", queue=queue)
    if approved == "after":
        _decided(url, queue, stream)
    work(engine)
    (asked,) = stream
    settled = operating.run(url, asked.task_id, queue=queue)
    assert settled is not None
    assert settled.state == "failed"


@pytest.mark.parametrize("refused", ["a run no longer waits", "no request under the policy"])
def test_l5_a_stream_with_one_refusal_is_refused_whole(store, refused):
    engine, url, queue = store
    spawn_office(engine)
    spawn_office(engine)
    live, other = operating.approvals(url, queue=queue)
    if refused == "a run no longer waits":
        operating.cancel(url, other.task_id, queue=queue)
        with pytest.raises(operating.NotWaiting):
            _decided(url, queue, [live, other])
    else:
        narrowed = other.model_copy(update={"binds": {"approve-credit": {}}})
        with pytest.raises(operating.NotRequested):
            operating.decide(
                url,
                [live, narrowed],
                "approve",
                by="controller",
                queue=queue,
                policy="approve-write-off",
            )
    assert live in operating.approvals(url, queue=queue)


DECISIONS: dict[int, Literal["approve", "reject"]] = {1: "approve", 2: "reject"}
"""What each of the model's approvers decides: approver 1 approves and approver 2 rejects."""


class _Approver:
    """One approver's `decide`, on a thread of its own, paused after it reads the parks and after
    it delivers, so a step of the model moves it to its next pause."""

    def __init__(self, decision: Literal["approve", "reject"]) -> None:
        self.decision = decision
        self.reached: queue.Queue[str] = queue.Queue()
        self.go = threading.Semaphore(0)
        self.records: list[operating.DecisionRecord] = []
        self.pc = "idle"
        self.thread: threading.Thread | None = None

    def pause(self, place: str) -> None:
        self.reached.put(place)
        assert self.go.acquire(timeout=30), f"the approver at {place} was never moved on"

    def advance(self) -> None:
        self.pc = self.reached.get(timeout=30)


class OperatingRun:
    """The code under a run of `formal/quint/operating_pipe.qnt`: one approval, two approvers, a
    cancel, and a worker."""

    def __init__(self, store: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        self.engine, self.url, self.queue = store
        spawn_office(self.engine)
        self.stream = operating.approvals(self.url, queue=self.queue)
        (self.asked,) = self.stream
        self.approvers = {r: _Approver(decision) for r, decision in DECISIONS.items()}
        threads: dict[threading.Thread, _Approver] = {}
        self.threads = threads
        waiting, answer = operating._waiting, operating.answer

        def read_then_pause(engine, asked):
            parks = waiting(engine, asked)
            threads[threading.current_thread()].pause("read")
            return parks

        def deliver_then_pause(app, park, payload, *, by):
            name = answer(app, park, payload, by=by)
            threads[threading.current_thread()].pause("delivered")
            return name

        monkeypatch.setattr(operating, "_waiting", read_then_pause)
        monkeypatch.setattr(operating, "answer", deliver_then_pause)

    def _decides(self, approver: _Approver) -> None:
        try:
            approver.records = operating.decide(
                self.url, self.stream, approver.decision, by="controller", queue=self.queue
            )
        except operating.NotWaiting:
            approver.reached.put("refused")
        else:
            approver.reached.put("done")

    def step(self, step: _replay.Step) -> None:
        match step.action:
            case ("read", r):
                approver = self.approvers[r]
                approver.thread = threading.Thread(target=self._decides, args=(approver,))
                self.threads[approver.thread] = approver
                approver.thread.start()
                approver.advance()
            case ("deliver" | "readBack", r):
                self.approvers[r].go.release()
                self.approvers[r].advance()
            case ("cancel", _):
                operating.cancel(self.url, self.asked.task_id, queue=self.queue)
            case ("work", _):
                work(self.engine)
            case unknown:
                raise AssertionError(f"the model took a step the replay does not know: {unknown}")

    def observe(self) -> tuple[Any, ...]:
        run = operating.run(self.url, self.asked.task_id, queue=self.queue)
        assert run is not None
        raw = runread.delivered(self.url, self.asked.event, queue=self.queue)
        decided = (
            0
            if raw is None
            else {"approve": 1, "reject": 2}[
                answer_of(self.asked.event, raw)["answers"]["approve-write-off"]["decision"]
            ]
        )
        return (
            self.asked in operating.approvals(self.url, queue=self.queue),
            decided,
            run.state,
            {r: approver.pc for r, approver in self.approvers.items()},
            {
                r: any(record.took_effect for record in approver.records)
                for r, approver in self.approvers.items()
            },
        )

    def expect(self, state: _replay.State) -> tuple[Any, ...]:
        return (
            state["parked"],
            state["delivered"],
            state["runState"],
            dict(state["pc"]),
            dict(state["tookEffect"]),
        )


@pytest.mark.parametrize(
    "trace",
    itf.replays(
        "tests/test_operating_laws.py::"
        "test_each_run_of_the_operating_model_decides_as_the_model_on_both_engines"
    ),
    ids=lambda trace: trace.name,
)
def test_each_run_of_the_operating_model_decides_as_the_model_on_both_engines(
    trace, store, monkeypatch
):
    """A run of the operating model (`just formal-traces` writes them from its witnesses), taken
    step by step on the code: after each step the store lists the park, holds the decision, and
    gives the run the state the model's does, and each approver's record says what the model's
    says."""
    adapter = OperatingRun(store, monkeypatch)
    _replay.replay(itf.states(trace.file), adapter)
