"""A run-scoped accumulator policy, for tests that pin what `govern` does with a policy whose
answers outlive the op they were given for, without a budget's arithmetic."""

from effective.govern import ApprovalRequest, GateState, Park, Proceed, park, run_answers_for
from effective.ops import WorkflowOp


def grants_once_for_the_run(op: WorkflowOp, state: GateState) -> Proceed | Park:
    """Parks for a `budget` grant until the run holds one, then proceeds at every later op."""
    if run_answers_for(state, "budget"):
        return Proceed()
    return park(ApprovalRequest("budget", "grant more?"))
