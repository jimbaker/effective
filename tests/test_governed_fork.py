"""A run is governed by what it recorded at admission.

A run's gate comes from its registration, which can change while the run is parked, and a fork
task is registered apart from its base, so it knows neither the base's policies nor the run its
gate's requests were written under. A run records both on its tape when it is admitted, or that it
was admitted ungoverned: its resume reads the record back, and a fork's seed carries it, so the
fork parks where its base did.

The fork runs on both engines, since the record crosses each engine's checkpoint serde and the
fork's park is delivered by name. The other cases are the handler's logic, so they run once, on
SQLite's in-memory store.
"""

from typing import Any
from uuid import uuid4

import pytest
from _conformance import PG_DSN, Fault, SqliteBackend

from effective.api import append_ledger, await_event, gather
from effective.checkpoints import Checkpoint
from effective.cost import FEATURES_PARAM, Feature, MeteredInterpreter, Usage
from effective.decision import decided_answer
from effective.engines import sqlite as sqlite_engine
from effective.engines.sqlite import SqliteLedger
from effective.fork import fork_seed, run_fork
from effective.handlers.durable import GOVERNED, fork_event_name
from effective.keys import Key, Name, Segment, compose_key
from effective.ops import GOVERNANCE_PARAM, ROOT_PARAM, LedgerRow
from effective.parked import answer, revoke
from effective.permission import ApprovalPolicy, Governance, bindings

WRITE_OFF = ApprovalPolicy(
    policy="approve-write-off",
    row="write-off",
    prompt="approve this write-off?",
    measure="amount",
    approvers={"controller": 1000},
    terms=("amount",),
)
OFFICE = Governance(gate="office", policies=(WRITE_OFF,))
CONTROLLER = Segment("controller")


def _domain() -> MeteredInterpreter:
    return MeteredInterpreter(llm=lambda _op: ("", Usage()), tools=lambda _op: "")


def _writes_off(_params: Any):
    row = LedgerRow(
        event_id=compose_key(t"write-off-row:{Name('w0')}"),
        kind="write-off",
        amount=500,
        proposed_by="office",
    )
    yield from append_ledger(row)
    return "written off"


def _approve(backend, task_id, effect: Segment, policy: str = "approve-write-off") -> None:
    (parked,) = backend.parked(task_id)
    resolution = {"answers": {policy: {"decision": "approve", "effect": effect}}}
    answer(backend.engine, parked, resolution, by=CONTROLLER)


def _hypothetical(backend, run_id: str) -> Any:
    if backend.name == "postgres":
        from effective.ledger import PostgresLedger

        return PostgresLedger(PG_DSN, workflow_run_id=run_id, hypothetical=True)
    return SqliteLedger(backend.app.conn, run_id, backend.app.write_lock, hypothetical=True)


@pytest.fixture
def in_process():
    """One engine for a case no engine difference reaches: SQLite, in memory."""
    store = SqliteBackend()
    yield store
    store.close()


def _fork_of_an_approved_run(backend, own: Governance | None, policy: str = "approve-write-off"):
    """A run that parked on its write-off and was approved, and a fork of it registered at the
    request; returns the fork's name, its run, and the approval's effect."""
    token = uuid4().hex[:8]
    base_run, child_run = f"run-{token}", f"fork-{token}"
    base = f"office-{token}"
    backend.register(base, _writes_off, _domain(), Fault(), (), governance=own)
    base_id = backend.spawn(base, base_run)
    backend.run_until_result(base_id)
    (asked,) = backend.parked(base_id)
    effect = bindings(backend.ledger_payloads(base_run), asked.wake_event)[policy]
    _approve(backend, base_id, effect, policy)
    assert backend.run_until_result(base_id).result == "written off"

    recorded = [
        Checkpoint(key, state) for key, state in backend.checkpoint_states(base_id).items()
    ]
    requested = next(c.key for c in recorded if "approval_requested" in str(c.state))
    seed = fork_seed(recorded, through=requested.stored())

    def forked(_params: dict[str, Any], ctx: Any) -> Any:
        ledger = _hypothetical(backend, child_run)
        try:
            return run_fork(
                ctx,
                lambda: _writes_off(None),
                child_run_id=child_run,
                seed=seed,
                hypothetical_ledger=ledger,
                domain=_domain(),
                forked_from=base_run,
                forked_at_event=requested.stored(),
                fork_point=Key.parse(asked.wake_event),
                delta=None,
                base_params=backend.params(base_id),
            )
        finally:
            if backend.name == "postgres":
                ledger.close()

    fork = f"fork-{token}"
    backend.register_body(fork, forked)
    return fork, child_run, effect


@pytest.mark.parametrize(
    ("held", "policy"),
    [("registration", "approve-write-off"), ("root", "root:approve-write-off")],
    ids=["registration", "root"],
)
def test_a_fork_of_a_governed_run_parks_where_its_base_did(rooted, held, policy):
    if held == "root":
        rooted.engine.set_root(OFFICE, by="operator")
    own = OFFICE if held == "registration" else None
    fork, child_run, effect = _fork_of_an_approved_run(rooted, own, policy)
    fork_id = rooted.spawn(fork, child_run)
    rooted.run_until_result(fork_id)
    _approve(rooted, fork_id, effect, policy)
    snap = rooted.run_until_result(fork_id)
    assert (snap.state, snap.result) == ("completed", "written off"), snap


def test_a_forks_prefix_park_is_bound_from_its_bases_rows(rooted):
    """A fork seeded through its base's request writes no request of its own, so an approver reads
    what its park binds from the base's rows. They name the park as the gate asked it, without the
    fork's rename of its wake event."""
    fork, child_run, effect = _fork_of_an_approved_run(rooted, OFFICE)
    fork_id = rooted.spawn(fork, child_run)
    rooted.run_until_result(fork_id)
    (parked,) = rooted.parked(fork_id)
    base_run = child_run.replace("fork-", "run-", 1)
    bound = bindings(rooted.ledger_payloads(base_run), parked.wake_event)
    assert bound == {"approve-write-off": effect}


def test_a_fork_whose_own_params_lack_its_stores_stamp_is_refused(in_process, monkeypatch):
    fork, child_run, _ = _fork_of_an_approved_run(in_process, OFFICE)
    admitted = sqlite_engine.admitted
    monkeypatch.setattr(
        sqlite_engine,
        "admitted",
        lambda params, *, root: {
            k: v for k, v in admitted(params, root=root).items() if k != ROOT_PARAM
        },
    )
    snap = in_process.run_until_result(in_process.spawn(fork, child_run))
    assert "Unrooted" in str(snap.failure), snap


def test_a_resumed_run_is_governed_by_what_it_recorded_at_admission(in_process):
    token = uuid4().hex[:8]
    run, name = f"run-{token}", f"office-{token}"
    in_process.register(name, _writes_off, _domain(), Fault(), (), governance=OFFICE)
    task_id = in_process.spawn(name, run)
    in_process.run_until_result(task_id)
    (asked,) = in_process.parked(task_id)
    effect = bindings(in_process.ledger_payloads(run), asked.wake_event)["approve-write-off"]
    audited = WRITE_OFF.model_copy(update={"approvers": {"auditor": 1000}})
    regoverned = Governance(gate="office", policies=(audited,))
    in_process.register(name, _writes_off, _domain(), Fault(), (), governance=regoverned)
    _approve(in_process, task_id, effect)
    assert in_process.run_until_result(task_id).result == "written off"


@pytest.mark.parametrize(
    ("decision", "heard"),
    [("approve", "written off"), ("reject", "Refused")],
    ids=["approve", "reject"],
)
def test_a_run_whose_gate_is_unregistered_while_it_waits_keeps_the_request(
    in_process, decision, heard
):
    token = uuid4().hex[:8]
    run, name = f"run-{token}", f"office-{token}"
    in_process.register(name, _writes_off, _domain(), Fault(), (), governance=OFFICE)
    task_id = in_process.spawn(name, run)
    in_process.run_until_result(task_id)
    (asked,) = in_process.parked(task_id)
    effect = bindings(in_process.ledger_payloads(run), asked.wake_event)["approve-write-off"]
    in_process.register(name, _writes_off, _domain(), Fault(), ())
    resolution = {"answers": {"approve-write-off": {"decision": decision, "effect": effect}}}
    answer(in_process.engine, asked, resolution, by=CONTROLLER)
    snap = in_process.run_until_result(task_id)
    assert heard in str(snap.result or snap.failure), snap


@pytest.fixture
def spawned_before_recording(monkeypatch):
    """Spawn as a release before recorded governance did: the params mark the other features."""
    admitted = sqlite_engine.admitted

    def earlier(params, *, root):
        features = admitted(params, root=root)[FEATURES_PARAM]
        held = {name: on for name, on in features.items() if name != Feature.RECORDED_GOVERNANCE}
        return {**admitted(params, root=root), FEATURES_PARAM: held}

    monkeypatch.setattr(sqlite_engine, "admitted", earlier)


@pytest.mark.usefixtures("spawned_before_recording")
def test_a_run_spawned_before_recording_is_governed_by_its_registration(in_process):
    token = uuid4().hex[:8]
    run, name = f"run-{token}", f"office-{token}"
    in_process.register(name, _writes_off, _domain(), Fault(), (), governance=OFFICE)
    task_id = in_process.spawn(name, run)
    in_process.run_until_result(task_id)
    assert in_process.parked(task_id)
    assert GOVERNED not in in_process.checkpoint_states(task_id)


def _reviews(_params: Any):
    yield from append_ledger(
        LedgerRow(event_id=compose_key(t"drafted:{Name('d0')}"), kind="drafted")
    )
    return (yield from await_event(REVIEW, dict))["decision"]


REVIEW = compose_key(t"review:{Name('d0')}")


def test_a_fork_of_an_ungoverned_run_is_ungoverned_whoever_spawned_it(in_process):
    token = uuid4().hex[:8]
    base_run, child_run = f"run-{token}", f"fork-{token}"
    base = f"drafter-{token}"
    in_process.register(base, _reviews, _domain(), Fault(), ())
    base_id = in_process.spawn(base, base_run)
    in_process.run_until_result(base_id)
    in_process.emit_event(base_id, REVIEW, {"decision": "kept"})
    assert in_process.run_until_result(base_id).result == "kept"
    recorded = [
        Checkpoint(key, state) for key, state in in_process.checkpoint_states(base_id).items()
    ]
    drafted = next(c for c in recorded if "drafted" in c.key.stored())

    def forked(params: dict[str, Any], ctx: Any) -> Any:
        return run_fork(
            ctx,
            lambda: _reviews(None),
            child_run_id=child_run,
            seed=fork_seed(recorded, through=drafted.key.stored()),
            hypothetical_ledger=SqliteLedger(
                in_process.app.conn, child_run, in_process.app.write_lock, hypothetical=True
            ),
            domain=_domain(),
            forked_from=base_run,
            forked_at_event=drafted.key.stored(),
            fork_point=REVIEW,
            delta={"decision": "redrafted"},
            base_params=in_process.params(base_id),
        )

    fork = f"fork-{token}"
    in_process.register_body(fork, forked)
    pinned = {GOVERNANCE_PARAM: OFFICE.model_dump(mode="json")}
    fork_id = in_process.spawn(fork, child_run, params=pinned)
    snap = in_process.run_until_result(fork_id)
    assert (snap.state, snap.result) == ("completed", "redrafted"), snap


DECISION = Key.parse("decision:d0")


def _writes_off_now():
    return (yield from _writes_off(None))


def _decides_then_writes_off_in_a_branch():
    yield from await_event(DECISION, dict)
    (written,) = yield from gather([_writes_off_now])
    return written


def _approve_its_park(backend, task_id, effects: dict[str, Any]) -> Any:
    """Approve the task's one park with `effects`, each policy's bound effect, and return it."""
    (parked,) = backend.parked(task_id)
    approval = {policy: {"decision": "approve", "effect": e} for policy, e in effects.items()}
    answer(backend.engine, parked, {"answers": approval}, by=CONTROLLER)
    return parked


def _effects(backend, run_id: str, task_id) -> dict[str, Any]:
    (parked,) = backend.parked(task_id)
    return dict(bindings(backend.ledger_payloads(run_id), parked.wake_event))


def _decides_an_amount_then_writes_it_off():
    decided = yield from await_event(DECISION, dict)

    def branch():
        row = LedgerRow(
            event_id=compose_key(t"write-off-row:{Name('w0')}"),
            kind="write-off",
            amount=decided.get("amount", 500),
            proposed_by="office",
        )
        yield from append_ledger(row)
        return "written off"

    (written,) = yield from gather([branch])
    return written


def test_a_forks_tail_park_is_bound_from_its_own_request_over_its_bases(rooted):
    """A fork's tail asks under the park name its base asked under, about its own effect: a
    write-off of 700 where the base wrote off 500. With the base's rows first and the fork's own
    after them, the latest request is the fork's, and a decision on what it binds completes the
    fork."""
    token = uuid4().hex[:8]
    base_run, child_run = f"run-{token}", f"fork-{token}"
    rooted.register(
        f"base-{token}",
        lambda _rid: _decides_an_amount_then_writes_it_off(),
        _domain(),
        Fault(),
        (),
        governance=OFFICE,
    )
    base_task = rooted.spawn(f"base-{token}", base_run)
    rooted.run_until_result(base_task)
    rooted.emit_event(base_task, DECISION, {})
    rooted.run_until_result(base_task)
    based = _effects(rooted, base_run, base_task)
    _approve_its_park(rooted, base_task, based)
    assert rooted.run_until_result(base_task).result == "written off"
    seed = {GOVERNED: rooted.checkpoint_states(base_task)[GOVERNED]}

    def forked(_params: dict[str, Any], ctx: Any) -> Any:
        ledger = _hypothetical(rooted, child_run)
        try:
            return run_fork(
                ctx,
                _decides_an_amount_then_writes_it_off,
                child_run_id=child_run,
                seed=seed,
                hypothetical_ledger=ledger,
                domain=_domain(),
                forked_from=base_run,
                forked_at_event=GOVERNED.stored(),
                fork_point=DECISION,
                delta={"amount": 700},
                base_params=rooted.params(base_task),
            )
        finally:
            if rooted.name == "postgres":
                ledger.close()

    rooted.register_body(f"fork-{token}", forked)
    fork = rooted.spawn(f"fork-{token}", child_run)
    rooted.run_until_result(fork)
    (parked,) = rooted.parked(fork)
    rows = [*rooted.ledger_payloads(base_run), *rooted.hypothetical_payloads(child_run)]
    own = dict(bindings(rows, parked.wake_event))
    assert own != based
    _approve_its_park(rooted, fork, own)
    snap = rooted.run_until_result(fork)
    assert (snap.state, snap.result) == ("completed", "written off"), snap


@pytest.mark.parametrize("revoked", [False, True], ids=["approved", "revoked"])
def test_a_forks_tail_checks_an_approval_given_in_a_gather_branch(in_process, revoked):
    """A fork's tail keeps its own record of a bounded wait, so the revocation check inside a
    gather branch runs there as in the base: the fork's approval posts, or a revocation emitted
    under the fork's name refuses it."""
    token = uuid4().hex[:8]
    base_run, child_run = f"run-{token}", f"fork-{token}"
    in_process.register(
        f"base-{token}",
        lambda _rid: _decides_then_writes_off_in_a_branch(),
        _domain(),
        Fault(),
        (),
        governance=OFFICE,
    )
    base_task = in_process.spawn(f"base-{token}", base_run)
    in_process.run_until_result(base_task)
    in_process.emit_event(base_task, DECISION, {})
    in_process.run_until_result(base_task)
    effects = _effects(in_process, base_run, base_task)
    _approve_its_park(in_process, base_task, effects)
    assert in_process.run_until_result(base_task).result == "written off"
    seed = {GOVERNED: in_process.checkpoint_states(base_task)[GOVERNED]}

    def forked(_params: dict[str, Any], ctx: Any) -> Any:
        return run_fork(
            ctx,
            _decides_then_writes_off_in_a_branch,
            child_run_id=child_run,
            seed=seed,
            hypothetical_ledger=_hypothetical(in_process, child_run),
            domain=_domain(),
            forked_from=base_run,
            forked_at_event=GOVERNED.stored(),
            fork_point=DECISION,
            delta={},
            base_params=in_process.params(base_task),
        )

    in_process.register_body(f"fork-{token}", forked)
    fork = in_process.spawn(f"fork-{token}", child_run)
    in_process.run_until_result(fork)
    park = _approve_its_park(in_process, fork, effects)  # the same write-off binds the same effect
    if revoked:
        revoke(in_process.engine, park, by=CONTROLLER, reason="fraud")
    snap = in_process.run_until_result(fork)
    if revoked:
        assert snap.failure is not None
        assert snap.failure.kind == "Revoked", snap
    else:
        assert (snap.state, snap.result) == ("completed", "written off"), snap


def _writes_off_then_decides():
    written = yield from _writes_off(None)
    yield from await_event(DECISION, dict)
    return written


def test_a_fork_past_an_approval_replays_its_bases_check(in_process):
    """A fork whose prefix holds an approved op replays the base's record of the gate's revocation
    check, as it replays a step, and consumes it from the seed."""
    token = uuid4().hex[:8]
    base_run, child_run = f"run-{token}", f"fork-{token}"
    in_process.register(
        f"base-{token}",
        lambda _rid: _writes_off_then_decides(),
        _domain(),
        Fault(),
        (),
        governance=OFFICE,
    )
    base_task = in_process.spawn(f"base-{token}", base_run)
    in_process.run_until_result(base_task)
    effects = _effects(in_process, base_run, base_task)
    parked = _approve_its_park(in_process, base_task, effects)
    in_process.run_until_result(base_task)
    recorded = [Checkpoint(k, s) for k, s in in_process.checkpoint_states(base_task).items()]
    written = compose_key(t"ledger;write-off-row:{Name('w0')}")
    seed = fork_seed(recorded, through=written.stored())
    park = Key.parse(parked.wake_event)
    child_park = fork_event_name(child_run, park)
    approval = {"answers": {p: {"decision": "approve", "effect": e} for p, e in effects.items()}}
    in_process.engine.emit_event(child_park, decided_answer(child_park, approval, by=CONTROLLER))

    def forked(_params: dict[str, Any], ctx: Any) -> Any:
        return run_fork(
            ctx,
            _writes_off_then_decides,
            child_run_id=child_run,
            seed=seed,
            hypothetical_ledger=_hypothetical(in_process, child_run),
            domain=_domain(),
            forked_from=base_run,
            forked_at_event=written.stored(),
            fork_point=DECISION,
            delta={},
            base_params=in_process.params(base_task),
            transplanted=frozenset({park}),
        )

    in_process.register_body(f"fork-{token}", forked)
    fork = in_process.spawn(f"fork-{token}", child_run)
    snap = in_process.run_until_result(fork)
    assert (snap.state, snap.result) == ("completed", "written off"), snap
