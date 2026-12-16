"""A decision's answers reach only the policies whose requests it answered, on both engines.

An operator surface posts whatever payload it is given (`parked.answer`), so a decision on one
policy's request can carry a key under another policy's name. A run spawned with
`cost.Feature.ROUTED_ANSWERS` drops that key; a run spawned before the feature replays as it was
written, with the key filed under the policy it names.
"""

from collections.abc import Iterator, Mapping
from typing import Any
from uuid import uuid4

import pytest
from _authority import settling
from _conformance import Fault
from _steps import called

from effective.api import await_event, step
from effective.cost import BEFORE, FORMAT_PARAM, NEWEST_FORMAT, holding
from effective.domain import CallTool
from effective.engines import absurd as absurd_engine
from effective.engines import sqlite as sqlite_engine
from effective.govern import (
    ApprovalRequest,
    GateState,
    Proceed,
    govern,
    park,
    refuse,
    run_answers_for,
)
from effective.handlers.recording import RecordingHandler, Suspended
from effective.keys import Segment
from effective.ops import Step, WorkflowOp
from effective.parked import answer

REVIEWER = Segment("reviewer")
ANSWERS = {"answers": {"approve": settling(called("charge", {"n": 1})), "stop": True}}
"""An approval of the first charge, beside an answer to a policy that asked nothing."""


class _Charges:
    def __init__(self) -> None:
        self.charged: list[int] = []

    def run(self, op: CallTool) -> str:
        self.charged.append(op.args["n"])
        return "charged"


def _two_charges(_run_id: str):
    yield from step("first", CallTool(name="charge", args={"n": 1}, result_schema=str))
    return (yield from step("second", CallTool(name="charge", args={"n": 2}, result_schema=str)))


def approve(op: WorkflowOp, state: GateState) -> Any:
    """Parks the first charge for approval; every other op proceeds."""
    if isinstance(op, Step) and op.name == "first" and not run_answers_for(state, "approve"):
        return park(ApprovalRequest("approve", "approve the first charge?"))
    return Proceed()


def stop(op: WorkflowOp, state: GateState) -> Any:
    """Asks nothing, and refuses every op once the run holds an answer under its name."""
    if run_answers_for(state, "stop"):
        return refuse("the run was stopped", policy="stop")
    return Proceed()


def _charged(backend) -> tuple[list[int], Any]:
    token = "t" + uuid4().hex[:8]
    charges = _Charges()
    gate = govern(approve, stop, gate="spend", run_id=f"run-{token}")
    backend.register(f"routed-{token}", _two_charges, charges, Fault(), (gate,))
    task_id = backend.spawn(f"routed-{token}", f"run-{token}")
    backend.run_until_result(task_id)
    (parked,) = backend.parked(task_id)
    answer(
        backend.engine,
        parked,
        ANSWERS,
        by=REVIEWER,
    )
    return charges.charged, backend.run_until_result(task_id)


@pytest.fixture
def spawned_before_routing(monkeypatch):
    """Spawn as a release before routed answers did: the params mark the format and no features."""
    for engine in (sqlite_engine, absurd_engine):
        monkeypatch.setattr(
            engine, "admitted", lambda params, root: {**params, FORMAT_PARAM: NEWEST_FORMAT.value}
        )


def test_an_answer_to_a_policy_that_did_not_ask_reaches_no_policy(backend):
    charged, snap = _charged(backend)
    assert (charged, snap.state) == ([1, 2], "completed")


@pytest.mark.usefixtures("spawned_before_routing")
def test_a_run_spawned_before_routing_files_every_answer_as_it_was_written(backend):
    """The `stop` answer is filed with the approval, so the re-asked first charge is refused."""
    charged, snap = _charged(backend)
    assert (charged, snap.state) == ([], "failed")
    assert "the run was stopped" in str(snap.failure)


class _ApprovingWithAStop(Mapping[str, Any]):
    """Answers each gate park with an approval and an unasked `stop`, and each charge with "ok"."""

    def __contains__(self, key: object) -> bool:
        return isinstance(key, str) and (key.startswith("govern:") or key in ("first", "second"))

    def __getitem__(self, key: str) -> Any:
        if key.startswith("govern:"):
            return ANSWERS
        return "ok"

    def __iter__(self) -> Iterator[str]:
        return iter(())

    def __len__(self) -> int:
        return 0


def _awaited_then_charged():
    yield from await_event("go", dict)
    yield from step("first", CallTool(name="charge", args={"n": 1}, result_schema=str))
    return (yield from step("second", CallTool(name="charge", args={"n": 2}, result_schema=str)))


def test_a_recorder_resumed_inside_an_older_run_routes_as_its_own_run():
    """A recorder is its own run, spawned with this release's features, whatever walk it is
    resumed from."""
    gate = govern(approve, stop, gate="spend", run_id="recorded")
    parked = RecordingHandler(responses=_ApprovingWithAStop(), op_layers=(gate,)).run(
        _awaited_then_charged
    )
    assert isinstance(parked, Suspended)
    with holding(BEFORE):
        assert parked.resume({}) == "ok"
