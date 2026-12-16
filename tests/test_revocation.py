"""A revoked approval: an op the gate let through on an approval is refused when the park's
revocation (`govern.revocation_of`, emitted by `parked.revoke`) was on record when the gate
checked. The gate checks with a wait on `ops.ON_RECORD`, the engine's own bounded wait, so it is
recorded: a gather branch answers it at once, and outside a gather the engine answers it on the
next claim.

| the revocation                                        | the op                               |
|-------------------------------------------------------|--------------------------------------|
| none                                                  | runs                                 |
| emitted after the decision, before the gate checked   | is refused as `Revoked`, with reason |
| emitted before the park was approved                  | is refused once it is approved       |
| emitted after the gate checked, before the op ran     | runs: the check answered on the      |
|                                                       | claim before                         |
| emitted after the op ran                              | its result stands                    |
| emitted for an approval given inside a gather branch  | is refused as `Revoked`              |
| emitted for either of two parks an op was let through | is refused as `Revoked`              |
| on                                                    |                                      |
| emitted by someone the root does not register         | is refused at the emit; the op runs  |

The rows that need no root run on both engines, since both suspend on the check and answer it on
the next claim. The register, a run with no ledger, a run spawned before the
feature, the refusal's contents and the revocation's name are the gate's logic, so they run once,
on SQLite in memory.
"""

import threading
from typing import Any, ClassVar
from uuid import uuid4

import _itf as itf
import _replay
import pytest
from _conformance import Fault, FaultInjected, SqliteBackend
from test_conformance import _drain_past_reparks

from effective.api import append_ledger, await_event, gather
from effective.checkpoints import is_engine_internal
from effective.cost import MeteredInterpreter, Usage
from effective.decision import ApprovalDecision
from effective.engines import sqlite as sqlite_engine
from effective.govern import (
    REVOKED,
    ApprovalRequest,
    GateState,
    NoGatePark,
    Park,
    Revoked,
    refuse_a_revoked_approval,
    revocation_of,
)
from effective.handlers.base import effect_digest, op_key
from effective.handlers.durable import GOVERNED, DurableHandler, gather_prefix
from effective.interpreters.tools import make_tool_runner
from effective.keys import Key, Name, Segment, compose_key
from effective.ops import FEATURES_PARAM, AppendLedgerRow, LedgerRow
from effective.parked import ParkedTask, answer, decided_answer, revoke
from effective.permission import ApprovalPolicy, Governance, Unregistered, _approval_row, bindings

WRITE_OFF = ApprovalPolicy(
    policy="approve-write-off",
    row="write-off",
    prompt="approve this write-off?",
    measure="amount",
    approvers={"controller": 1000, "cfo": 1000},
    terms=("amount",),
)
OFFICE = Governance(gate="office", policies=(WRITE_OFF,))
CONTROLLER, CFO = Segment("controller"), Segment("cfo")


def _domain() -> MeteredInterpreter:
    return MeteredInterpreter(llm=lambda _op: ("", Usage()), tools=make_tool_runner({}))


def _writes_off():
    row = LedgerRow(
        event_id=compose_key(t"write-off-row:{Name('w0')}"),
        kind="write-off",
        amount=500,
        proposed_by="office",
    )
    yield from append_ledger(row)
    return "written off"


def _writes_off_then_waits(release: Key):
    def wf():
        written = yield from _writes_off()
        yield from await_event(release, dict)
        return written

    return wf


def _writes_off_in_a_branch():
    (written,) = yield from gather([_writes_off])
    return written


def _approve(backend, run: str, task) -> ParkedTask:
    """Answer the run's one park with an approval of what it binds; return the park."""
    (asked,) = backend.parked(task)
    bound = bindings(backend.ledger_payloads(run), asked.wake_event)
    approval = {
        policy: {"decision": "approve", "effect": effect} for policy, effect in bound.items()
    }
    answer(backend.engine, asked, {"answers": approval}, by=CONTROLLER)
    return asked


def _parked_for_approval(backend, program, *, governance=OFFICE):
    token = uuid4().hex[:8]
    name, run = f"office-{token}", f"r-{token}"
    backend.register(name, lambda _rid: program(), _domain(), Fault(), (), governance=governance)
    task = backend.spawn(name, run)
    backend.run_until_result(task)
    return task, run


@pytest.mark.parametrize(
    ("in_a_branch", "revoked_when", "ends"),
    [
        (False, None, "written off"),
        (False, "before the op ran", "Revoked"),
        (False, "before the approval", "Revoked"),
        (False, "after the op ran", "written off"),
        (True, "before the op ran", "Revoked"),
    ],
    ids=[
        "none",
        "before the op ran",
        "before the approval",
        "after the op ran",
        "in a gather branch",
    ],
)
def test_an_approved_op_is_refused_when_its_approval_is_revoked_before_it_runs(
    held_backend, in_a_branch, revoked_when, ends
):
    backend, clock = held_backend
    release = compose_key(t"release:{Segment('r' + uuid4().hex[:8])}")
    if in_a_branch:
        program = _writes_off_in_a_branch
    elif revoked_when == "after the op ran":
        program = _writes_off_then_waits(release)
    else:
        program = _writes_off
    task, run = _parked_for_approval(backend, program)
    if revoked_when == "before the approval":
        (asked,) = backend.parked(task)
        revoke(backend.engine, asked, by=CFO, reason="fraud")
    park = _approve(backend, run, task)
    if revoked_when == "before the op ran":
        revoke(backend.engine, park, by=CFO, reason="fraud")
    snap = _drain_past_reparks(backend, clock, task)
    if revoked_when == "after the op ran":
        revoke(backend.engine, park, by=CFO, reason="fraud")
        backend.emit_event(task, release, {})
        snap = _drain_past_reparks(backend, clock, task)
    assert snap is not None
    assert ends in f"{snap.result} {snap.failure}", snap
    if ends == "Revoked":
        assert snap.failure is not None
        assert (snap.failure.kind, "fraud" in snap.failure.text) == ("Revoked", True), snap


@pytest.fixture
def in_process():
    store = SqliteBackend()
    yield store
    store.close()


@pytest.mark.parametrize(("revoker", "ends"), [("cfo", "Revoked"), ("auditor", "written off")])
def test_only_an_approver_the_root_registers_can_revoke(in_process, revoker, ends):
    """A revocation is a decision, so on a store with a root its emitter must be an approver the
    root in force registers, as for any decision (`refuse_an_unregistered_approver`)."""
    in_process.engine.set_root(OFFICE, by="operator")
    task, run = _parked_for_approval(in_process, _writes_off, governance=None)
    park = _approve(in_process, run, task)
    if revoker == "auditor":
        with pytest.raises(Unregistered):
            revoke(in_process.engine, park, by=Segment(revoker), reason="fraud")
    else:
        revoke(in_process.engine, park, by=Segment(revoker), reason="fraud")
    snap = in_process.run_until_result(task)
    assert ends in f"{snap.result} {snap.failure}", snap


def test_a_run_whose_handler_holds_no_ledger_runs_its_approved_op(in_process):
    """The check reads no ledger, so a handler in the durable no-commit mode gets its answer."""
    name = f"no-ledger-{uuid4().hex[:8]}"

    def body(params, ctx):
        handler = DurableHandler(
            ctx, _domain(), ledger=None, governance=OFFICE, gate_run=params["run_id"]
        )
        return handler.run(_writes_off)

    in_process.register_body(name, body)
    task = in_process.spawn(name, "r-no-ledger")
    in_process.run_until_result(task)
    (asked,) = in_process.parked(task)
    states = in_process.checkpoint_states(task)
    (request,) = [state for key, state in states.items() if "approval-requested" in key.stored()]
    approval = {pol: {"decision": "approve", "effect": d} for pol, d in request["binds"].items()}
    answer(in_process.engine, asked, {"answers": approval}, by=CONTROLLER)
    snap = in_process.run_until_result(task)
    assert (snap.state, snap.result) == ("completed", "written off"), snap


def test_a_run_spawned_before_the_feature_records_no_check(in_process, monkeypatch):
    """A run whose record holds no `Feature.REVOCATION` replays as it was written: no wait on a
    revocation, so a revocation emitted for it changes nothing."""
    admitted = sqlite_engine.admitted

    def before(params, *, root):
        stamped = admitted(params, root=root)
        features = {
            k: v for k, v in stamped[FEATURES_PARAM].items() if k != "governance.revocation"
        }
        return {**stamped, FEATURES_PARAM: features}

    monkeypatch.setattr(sqlite_engine, "admitted", before)
    task, run = _parked_for_approval(in_process, _writes_off)
    monkeypatch.setattr(sqlite_engine, "admitted", admitted)
    park = _approve(in_process, run, task)
    revoke(in_process.engine, park, by=CFO, reason="fraud")
    snap = in_process.run_until_result(task)
    assert (snap.state, snap.result) == ("completed", "written off"), snap
    recorded = [key.stored() for key in in_process.checkpoint_states(task)]
    assert not any("revoke:" in key for key in recorded), recorded


def test_a_revocation_emitted_after_the_gate_checked_is_too_late(held_backend):
    """Outside a gather, the check is answered on the claim after the approval, and the op runs
    on that claim: a revocation emitted in between is after the check."""
    backend, clock = held_backend
    task, run = _parked_for_approval(backend, _writes_off)
    park = _approve(backend, run, task)
    backend.app.work_batch()  # the decision is read and the check suspends
    snap = backend.engine.fetch_task_result(task)
    assert snap is not None
    assert snap.state != "completed", snap
    revoke(backend.engine, park, by=CFO, reason="too late")
    snap = _drain_past_reparks(backend, clock, task)
    assert snap is not None
    assert (snap.state, snap.result) == ("completed", "written off"), snap


@pytest.mark.parametrize("revoked", ["first", "second"])
def test_a_revocation_of_either_of_two_parks_refuses_the_op(in_process, revoked):
    """The gate checks once for each park the op was let through on: an approval beyond its
    approver's limit parks again for another approver, and revoking either park refuses the op."""
    limited = ApprovalPolicy(
        policy="approve-write-off",
        row="write-off",
        prompt="approve this write-off?",
        measure="amount",
        approvers={"controller": 100, "cfo": 1000},
        terms=("amount",),
    )
    task, run = _parked_for_approval(
        in_process, _writes_off, governance=Governance(gate="office", policies=(limited,))
    )
    first = _approve(in_process, run, task)  # 500 is beyond the controller's 100: it parks again
    in_process.run_until_result(task)
    (second,) = in_process.parked(task)
    assert second.wake_event != first.wake_event
    bound = bindings(in_process.ledger_payloads(run), second.wake_event)
    approval = {p: {"decision": "approve", "effect": e} for p, e in bound.items()}
    answer(in_process.engine, second, {"answers": approval}, by=CFO)
    revoke(in_process.engine, first if revoked == "first" else second, by=CFO, reason="fraud")
    snap = in_process.run_until_result(task)
    assert snap.failure is not None
    assert snap.failure.kind == "Revoked", snap


@pytest.mark.parametrize(
    ("answer_given", "reason"), [({"reason": "fraud"}, "fraud"), ({}, REVOKED)]
)
def test_a_revoked_refusal_names_each_policy_that_asked_and_the_revoker(answer_given, reason):
    op = AppendLedgerRow(row=LedgerRow(event_id=Key.parse("write-off-row:w0"), kind="write-off"))
    parked = Park(
        requests=(
            ApprovalRequest("approve-write-off", "?"),
            ApprovalRequest("budget", "?"),
        )
    )
    with pytest.raises(Revoked) as raised:
        refuse_a_revoked_approval(op, parked, ApprovalDecision(CFO, answer_given))
    assert [(r.policy, r.reason, r.by) for r in raised.value.refusals] == [
        ("approve-write-off", reason, CFO),
        ("budget", reason, CFO),
    ]


@pytest.mark.parametrize(
    "state",
    [
        GateState(run_id="r-1", gate="office", op_key="ledger;write-off-row:w0"),
        GateState(
            run_id="r-1",
            gate="office",
            op_key="ledger;write-off-row:w0",
            generation=2,
            occurrence=1,
            pass_n=3,
        ),
        GateState(run_id="r-1", gate="office", op_key="ledger;govern:external"),
    ],
    ids=["first pass", "every coordinate", "a govern term in the op key"],
)
def test_the_gate_and_revoke_name_one_revocation(state):
    """The gate composes the name it waits on; `revoke` retags the park's own `govern:` term, the
    first after its frames, whatever the op key holds."""
    assert revocation_of(state.park_name) == state.revocation_name
    framed = state.park_name.prefixed("gather:0,1;")
    assert revocation_of(framed) == state.revocation_name.prefixed("gather:0,1;")


def test_a_name_with_no_gate_park_has_nothing_to_revoke():
    with pytest.raises(NoGatePark):
        revocation_of(Key.parse("budget-grant:r-1,2"))


# --- the revocation model's runs, replayed on the code ---------------------------------------


class Conductor:
    """Holds the walk's threads at the ctx calls a model step takes, so the replay can take one
    step at a time from outside: each hold waits for its release, and a release may carry a
    death, raised in the held thread as a crash before the call.

    The walk is settled when each of its live threads is held, or its claim has ended: a thread
    is live until its op's body returns. Outside a gather the claim's thread is the walk's one;
    in a gather, each branch's."""

    TIMEOUT = 10.0
    """Seconds a settle waits before the replay reads the code where it stopped."""

    def __init__(self, in_branch: bool) -> None:
        self.in_branch = in_branch
        self.cond = threading.Condition()
        self.held: dict[tuple[str, int], threading.Event] = {}
        self.dying: set[tuple[str, int]] = set()
        self.finished: set[int] = set()
        self.claiming: threading.Thread | None = None
        self.passing = False
        self.die_first = False

    def hold(self, label: tuple[str, int]) -> None:
        with self.cond:
            if self.passing:
                return
            if self.die_first:
                self.die_first = False
                raise FaultInjected(f"death at {label}, inside the claim")
            gate = self.held[label] = threading.Event()
            self.cond.notify_all()
        if not gate.wait(self.TIMEOUT):
            raise AssertionError(f"{label} was never released")
        with self.cond:
            if label in self.dying:
                self.dying.discard(label)
                raise FaultInjected(f"death at {label}")

    def finish(self, op: int) -> None:
        with self.cond:
            self.finished.add(op)
            self.cond.notify_all()

    def release(self, label: tuple[str, int], *, die: bool = False) -> None:
        with self.cond:
            if label not in self.held:
                return  # the code is not held where the model steps: the settle shows where
            if die:
                self.dying.add(label)
            self.held.pop(label).set()

    def kill(self) -> None:
        """A death of the worker: every held thread dies."""
        for label in list(self.held):
            self.release(label, die=True)

    def claim(self, engine: Any, *, passing: bool = False) -> None:
        """Start one claim of the task on its own thread; `passing` lets it through every hold."""
        with self.cond:
            self.finished, self.passing = set(), passing
        self.claiming = threading.Thread(target=self._claim, args=(engine,), daemon=True)
        self.claiming.start()

    def _claim(self, engine: Any) -> None:
        try:
            engine.work_batch()
        finally:
            with self.cond:
                self.cond.notify_all()

    def claim_ended(self) -> bool:
        return self.claiming is None or not self.claiming.is_alive()

    def settled(self) -> bool:
        if self.claim_ended():
            return True
        ops = {op for _, op in self.held}
        if self.in_branch:
            live = {0, 1} - self.finished
            return bool(live) and live <= ops
        return bool(ops)

    def settle(self) -> None:
        with self.cond:
            self.cond.wait_for(self.settled, self.TIMEOUT)
        if self.claim_ended() and self.claiming is not None:
            self.claiming.join()

    def close(self) -> None:
        with self.cond:
            self.passing = True
        for gate in list(self.held.values()):
            gate.set()
        if self.claiming is not None:
            self.claiming.join(self.TIMEOUT)


class HeldCtx:
    """A ctx that holds the walk where a model step of `revocation.qnt` begins: a check (the
    engine's wait outside a gather, a branch's read of its record inside one), a branch's record
    of its answer, and the approved op."""

    def __init__(self, ctx: Any, conductor: Conductor, points: dict[str, tuple[str, int]]) -> None:
        self._ctx, self._conductor, self._points = ctx, conductor, points

    def _at(self, call: str, key: Any) -> None:
        text = key if isinstance(key, str) else key.stored()
        if (label := self._points.get(f"{call} {text}")) is not None:
            self._conductor.hold(label)

    def await_until(self, key, deadline, decided):
        self._at("await_until", key)
        inner: Any = self._ctx
        return inner.await_until(key, deadline, decided)

    def peek_step(self, key):
        self._at("peek_step", key)
        return self._ctx.peek_step(key)

    def settle(self, key, value):
        self._at("settle", key)
        return self._ctx.settle(key, value)

    def step(self, key, thunk):
        self._at("step", key)
        return self._ctx.step(key, thunk)

    def __getattr__(self, attr: str) -> Any:
        return getattr(self._ctx, attr)


def written_off(i: int) -> LedgerRow:
    return LedgerRow(
        event_id=compose_key(t"write-off-row:{Name(('w0', 'w1')[i])}"),
        kind="write-off",
        amount=500,
        proposed_by="office",
    )


class RevocationRun:
    """The adapter for `revocation.qnt`: its two approved ops, each a write-off under the office's
    approval policy, outside a gather or as a gather's two branches, on an engine whose ctx holds
    the walk at each step's call. Both approvals are emitted before the first claim, so neither op
    parks for its approval, and the model's start is that claim, held at the checks its walk
    reaches.

    - `emit(i)`: op i's revocation is emitted. An event is the engine's: the tape gains nothing.
    - `check(i)`, `record(i)`, `runOp(i)`: the held call is released, and the walk runs to its next
      holds. A check outside a gather that finds no revocation parks, and the claim ends.
    - `claim(i)`: one claim, which the deadline's wake answers `Expired` when op i's wait is
      reached.
    - `dieInResume(i)`: one claim that dies at its first hold, before op i's wait records, then
      the retry: held as the model's walk is when the revocation is there, and let through to
      its park otherwise, the model's one step for the next run that asks the store.
    - `crash`: every held thread dies, and the retry's claim is held at its checks.

    The tape is projected by what each checkpoint is, named exactly: the admission, each op's
    approval request and decision, each check's recorded answer, and each op's write-off; any other
    is itself, so it fails the comparison. The approvals land on the first claim's walk to the op,
    which the model leaves out. Off the tape: the engine's attempt count, one more than the model's
    deaths, since a death that lands before anything is recorded shows nowhere else; where the walk
    is held; and the task's state, `completed` with each op's answer once the walk is over. A check
    outside a gather that parks leaves the task waiting, though no reader lists it parked: its
    deadline is past, so the task is claimable at once."""

    MODEL: ClassVar[str]
    IN_BRANCH: ClassVar[bool]
    OBSERVATIONS: ClassVar[tuple[str, ...]]

    def __init__(self, backend: Any, clock: Any) -> None:
        self.backend, self.clock = backend, clock
        self.conductor = Conductor(self.IN_BRANCH)
        self.reached: set[int] = set()
        self.checked: set[int] = set()
        self.wrote: set[int] = set()
        token = uuid4().hex[:8]
        name, self.run_id = f"revocation-{token}", f"r-{token}"
        ops = [AppendLedgerRow(row=written_off(i)) for i in (0, 1)]
        frame = [gather_prefix(0, i) if self.IN_BRANCH else "" for i in (0, 1)]
        bare = [
            GateState(run_id=self.run_id, gate="office", op_key=op_key(o).stored()).park_name
            for o in ops
        ]
        parks = [p.prefixed(f) for p, f in zip(bare, frame, strict=True)]
        self.revocations = [revocation_of(p) for p in parks]
        steps = [op_key(o).prefixed(f) for o, f in zip(ops, frame, strict=True)]
        records = [
            # lint: terminal-hole -- `r` is a `Key`, the revocation's event name
            compose_key(t"event;{revocation_of(p):domain=any}").prefixed(f).stored()
            for p, f in zip(bare, frame, strict=True)
        ]
        self.kinds = self._kinds(ops, steps, records, frame)
        """Each checkpoint the run writes, by name, as what it is."""
        points: dict[str, tuple[str, int]] = {}
        for i in (0, 1):
            points[f"step {steps[i].stored()}"] = ("runOp", i)
            if self.IN_BRANCH:
                points[f"peek_step {records[i]}"] = ("check", i)
                points[f"settle {records[i]}"] = ("record", i)
            else:
                points[f"await_until {self.revocations[i].stored()}"] = ("check", i)
        conductor = self.conductor

        def body(i: int) -> Any:
            def op():
                try:
                    yield from append_ledger(written_off(i))
                except Revoked:
                    answer = "refused"
                else:
                    answer = "done"
                conductor.finish(i)
                return answer

            return op

        def wf(_run_id: str):
            if self.IN_BRANCH:
                return (yield from gather([body(0), body(1)]))
            return [(yield from body(0)()), (yield from body(1)())]

        backend.register(
            name,
            wf,
            _domain(),
            Fault(),
            (),
            lambda ctx: HeldCtx(ctx, conductor, points),
            governance=OFFICE,
        )
        self.task = backend.spawn(name, self.run_id)
        for o, park in zip(ops, parks, strict=True):
            approval = {"approve-write-off": {"decision": "approve", "effect": effect_digest(o)}}
            backend.emit_event(
                self.task,
                park,
                decided_answer(park.stored(), {"answers": approval}, by=CONTROLLER),
            )
        self._claim()

    def _kinds(
        self, ops: list[Any], steps: list[Key], records: list[str], frame: list[str]
    ) -> dict[str, Any]:
        kinds: dict[str, Any] = {GOVERNED.stored(): ("governed",)}
        for i, (step, record, frame_i) in enumerate(zip(steps, records, frame, strict=True)):
            placed = GateState(
                run_id=self.run_id, gate="office", op_key=op_key(ops[i]).stored(), placement=step
            )
            kinds[step.stored()] = ("wrote off", i)
            kinds[record] = ("checked", i)
            for kind in ("requested", "decided"):
                row = _approval_row(kind, placed)
                # lint: terminal-hole -- `row` is a `Key`, the approval row's event id
                kinds[compose_key(t"ledger;{row:domain=address}").prefixed(frame_i).stored()] = (
                    kind,
                    i,
                )
        return kinds

    def _claim(self, *, passing: bool = False) -> None:
        self.conductor.claim(self.backend.engine, passing=passing)
        self.conductor.settle()

    def step(self, step: _replay.Step) -> None:
        action, i = step.action
        match action:
            case "emit":
                event = self.revocations[i]
                self.backend.emit_event(
                    self.task, event, decided_answer(event.stored(), {"reason": "fraud"}, by=CFO)
                )
            case "check" | "record" | "runOp":
                self.conductor.release((action, i))
                self.conductor.settle()
            case "claim":
                self._claim()
            case "dieInResume":
                self.conductor.die_first = True
                self._claim()
                self._claim(passing=not step.state["alive"])
            case "crash":
                self.conductor.kill()
                self.conductor.settle()
                self._claim()

    def tape(self) -> dict[Any, Any]:
        """Each checkpoint by what it is; a check's record holds its answer, and the others
        hold nothing the model compares."""
        tape: dict[Any, Any] = {}
        for key, value in self.backend.checkpoint_states(self.task).items():
            if not is_engine_internal(name := key.stored()):
                kind = self.kinds.get(name, name)
                tape[kind] = value[0] if kind[0] == "checked" else None
        return tape

    def _walked(self, state: _replay.State, i: int) -> bool:
        """Whether the walk has reached op i's gate: in a branch from the start, outside one
        once op 0 has ended."""
        return self.IN_BRANCH or i == 0 or state["pc"][0] in ("done", "refused")

    def segment(self, step: _replay.Step) -> dict[Any, Any]:
        state, segment = step.state, {}
        if step.index == 0:
            segment[("governed",)] = None
        for i in (0, 1):
            if i not in self.reached and self._walked(state, i):
                self.reached.add(i)
                segment[("requested", i)] = segment[("decided", i)] = None
            recorded = state["slot"][i] in ("arrived", "expired")
            if step.action in {("check", i), ("record", i)} and recorded and i not in self.checked:
                self.checked.add(i)
                segment[("checked", i)] = state["slot"][i]
            if step.action == ("runOp", i) and i not in self.wrote:
                self.wrote.add(i)
                segment[("wrote off", i)] = None
        return segment

    def observe(self) -> tuple[int, tuple[tuple[str, int], ...], str, Any]:
        snap = self.backend.engine.fetch_task_result(self.task)
        done = snap.state == "completed"
        held = tuple(sorted(self.conductor.held))
        return (
            self.backend.task_attempts(self.task),
            held,
            snap.state,
            snap.result if done else None,
        )

    def expect(self, state: _replay.State) -> tuple[int, tuple[tuple[str, int], ...], str, Any]:
        return (1 + state["crashes"], *self._walk(state))

    def _walk(self, state: _replay.State) -> tuple[tuple[tuple[str, int], ...], str, Any]:
        pc = state["pc"]
        if not state["alive"]:
            return ((), "waiting", None)
        if all(pc[i] in ("done", "refused") for i in (0, 1)):
            return ((), "completed", [pc[i] for i in (0, 1)])
        held = [
            (self.HELD_AT[pc[i]], i)
            for i in (0, 1)
            if pc[i] in self.HELD_AT and self._walked(state, i)
        ]
        return (tuple(sorted(held)), "running", None)

    HELD_AT: ClassVar[dict[str, str]] = {"check": "check", "record": "record", "run": "runOp"}
    """Where a walk at each of the model's places is held."""

    def close(self) -> None:
        self.conductor.close()


class SequentialRevocation(RevocationRun):
    MODEL = "revocation_seq"
    IN_BRANCH = False
    OBSERVATIONS = (
        "reachedArrivedOnRecord",
        "reachedRevokedFirst",
        "reachedDone",
        "reachedLateRefusal",
    )


class BranchRevocation(RevocationRun):
    MODEL = "revocation_branch"
    IN_BRANCH = True
    OBSERVATIONS = (
        "reachedArrivedOnRecord",
        "reachedRevokedFirst",
        "reachedDone",
        "reachedRefusedAfterLostRead",
    )


@pytest.mark.parametrize(
    "trace",
    itf.replays(
        "tests/test_revocation.py::"
        "test_each_run_of_the_revocation_model_checks_as_the_model_on_both_engines"
    ),
    ids=lambda trace: trace.name,
)
def test_each_run_of_the_revocation_model_checks_as_the_model_on_both_engines(trace, held_backend):
    """A run of `revocation.qnt` ending with the walk over, replayed on an engine step by step: at
    each step the tape gains what the step records, the walk is held where the model's is, and
    once it is over the task has completed with each op's answer."""
    adapter = (BranchRevocation if trace.main == "revocation_branch" else SequentialRevocation)(
        *held_backend
    )
    try:
        _replay.replay_taped(itf.states(trace.file), adapter)
    finally:
        adapter.close()
