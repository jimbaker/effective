"""Mandates: approval policies that read the proposer from the row and give each ruler a limit.

`resolve.approval` takes its proposer and its approvers when the gate is built, so every
settlement in a run has one proposer and any approver may approve any credit. A firm's
delegation of authority is finer: the row names who proposed it, and a controller may approve a
$2,500 write-off where only the owner may approve $25,000. A mandate reads the proposer and the
measure from the row it gates, so from what the ruling's digest binds, and each ruler's limit from
the mandate's `rulers`.

A row measured at most `unasked`, which `within` admits, proceeds unasked. Any other row that no
ruler's limit covers is refused unasked, so a mandate with no rulers never parks. The rest are
ruled on:

| the latest answer | its ruler               | the row                      |
|-------------------|-------------------------|------------------------------|
| none              |                         | parks                        |
| any               | the row's proposer      | parks again                  |
| any               | unnamed                 | parks again                  |
| any               | whose limit is below it | parks again                  |
| approve           | whose limit covers it   | proceeds                     |
| any other         | whose limit covers it   | is refused, naming the ruler |

A park again says why in its ask's `detail["because"]`. The ruler is the name the host asserts;
authenticating it, and granting or withdrawing a mandate, are the host's.
"""

from collections.abc import Callable, Mapping

from effective.govern import Ask, GateState, Policy, Proceed, answers_for, park, refuse, ruler_of
from effective.govern import Verdict as Gating
from effective.handlers.base import effect_digest
from effective.keys import Segment
from effective.ops import AppendLedgerRow, WorkflowOp

NOT_APPROVED = "not approved"
BEYOND_EVERY_MANDATE = "no ruler's mandate covers this amount"

PROPOSERS_RULING = "its proposer's approval does not count"
UNNAMED_RULING = "an unnamed ruling does not count"
BEYOND_THE_RULERS = "the ruler's mandate does not cover it"
"""Why a mandate parks again, as its ask's `detail["because"]`."""


def _ruled(
    policy: str,
    ask: Ask,
    state: GateState,
    rulers: Mapping[str, int],
    measured: int,
    proposer: str,
) -> Gating:
    """The verdict on a ruled row whose `ask` names it: by the latest answer and its ruler."""

    def again(because: str, **more: str) -> Gating:
        detail = {**ask.detail, "because": because, **more}
        return park(Ask(ask.policy, ask.prompt, detail, ask.binds))

    match answers_for(state, policy), ruler_of(state, policy):
        case [], _:
            return park(ask)
        case _, Segment() as ruler if ruler == proposer:
            return again(PROPOSERS_RULING)
        case _, None:
            return again(UNNAMED_RULING)
        case _, Segment() as ruler if ruler not in rulers or rulers[ruler] < measured:
            held = {"limit": str(rulers[ruler])} if ruler in rulers else {}
            return again(BEYOND_THE_RULERS, ruler=ruler, **held)
        case [*_, {"decision": "approve"}], _:
            return Proceed()
        case _, ruler:
            return refuse(NOT_APPROVED, policy=policy, by=ruler)


def mandate(
    policy: str,
    kind: str,
    *,
    prompt: str,
    measure: Callable[[Mapping[str, object]], int],
    rulers: Mapping[str, int],
    unasked: int,
    terms: Callable[[Mapping[str, object]], dict[str, str]],
    within: Callable[[Mapping[str, object]], bool] = lambda row: True,
) -> Policy:
    """A policy over ledger rows of `kind`: a row whose `measure` is at most `unasked` and which
    `within` admits proceeds; otherwise it parks for a ruler other than its `proposed_by` whose
    limit in `rulers` covers the measure. A measure no ruler's limit covers is refused unasked."""

    def decide(op: WorkflowOp, state: GateState) -> Gating:
        match op:
            case AppendLedgerRow(row=row) if row.kind == kind:
                pass
            case _:
                return Proceed()
        fields = row.model_dump(mode="json")
        measured, proposer = measure(fields), str(fields.get("proposed_by", ""))
        if measured <= unasked and within(fields):
            return Proceed()
        if not any(limit >= measured for limit in rulers.values()):
            return refuse(BEYOND_EVERY_MANDATE, policy=policy)
        ask = Ask(policy, prompt, terms(fields) | {"proposer": proposer}, effect_digest(op))
        return _ruled(policy, ask, state, rulers, measured, proposer)

    return decide
