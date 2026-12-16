"""A gather branch's gate starts with no run-scoped answers, on both engines.

An answer the run holds before a gather stays with the frame that took it: a policy that reads
run-scoped answers asks again inside the branches, and the run parks inside the gather.
"""

from uuid import uuid4

from _authority import answering
from _conformance import Fault
from _gate import grants_once_for_the_run
from _steps import called

from effective.api import gather, step
from effective.domain import CallTool
from effective.govern import govern
from effective.keys import Segment
from effective.parked import answer


class _Charges:
    def __init__(self) -> None:
        self.charged: list[int] = []

    def run(self, op: CallTool) -> str:
        self.charged.append(op.args["n"])
        return "charged"


def _charge(name: str, n: int):
    return step(name, CallTool(name="charge", args={"n": n}, result_schema=str))


def _charge_then_gather(_run_id: str):
    yield from _charge("before", 0)
    return (yield from gather([lambda: _charge("left", 1), lambda: _charge("right", 2)]))


def test_an_answer_held_before_a_gather_is_asked_again_in_each_branch(backend):
    token = "t" + uuid4().hex[:8]
    charges = _Charges()
    gate = govern(grants_once_for_the_run, gate="spend", run_id=f"run-{token}")
    backend.register(f"branches-{token}", _charge_then_gather, charges, Fault(), (gate,))
    task_id = backend.spawn(f"branches-{token}", f"run-{token}")
    backend.run_until_result(task_id)
    (parked,) = backend.parked(task_id)
    granted = answering(called("charge", {"n": 0}), add_dollars=1)
    answer(backend.engine, parked, {"answers": {"budget": granted}}, by=Segment("operator"))
    snap = backend.run_until_result(task_id)
    assert (charges.charged, snap.state, snap.failure) == ([0], "waiting", None)
    (inside,) = backend.parked(task_id)
    assert inside.wake_event.startswith("gather:")
