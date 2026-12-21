"""Infra-free unit tests for the permission cascade logic (no Postgres).

Proves the cascade's control flow directly through `drive_through`, with `rules`
tiers only (`test_replay_permission.py` has the durable suspend/resume proof of a wait a layer
injects). Covers: Allow
forwards, Deny raises `Refused`, Escalate defers to the next tier, all-Escalate
fails closed via the default, and first-decisive-wins short-circuits.
"""

import json
from decimal import Decimal
from typing import Any

import pytest
from _authority import escalating
from pydantic import BaseModel, TypeAdapter, ValidationError
from pydantic_core import to_jsonable_python

from effective import RecordingHandler, call_tool
from effective.api import await_event
from effective.govern import GateState, Proceed, Refuse, govern
from effective.govern import Park as GatePark
from effective.handlers.durable import DurableHandler, fork_event_name
from effective.keys import RECORDED, Key, Name, Segment, Subject, compose_key
from effective.layers import drive_through
from effective.ops import AppendLedgerRow, LedgerRow
from effective.permission import (
    REQUESTED,
    Allow,
    ApprovalPolicy,
    Deny,
    Escalate,
    Governance,
    NoRequest,
    NotAMeasure,
    NotAnApproverTable,
    PositiveConfig,
    Refused,
    approval_policy,
    as_policy,
    bindings,
    cascade,
    rules,
)

OP = AppendLedgerRow(row=LedgerRow(event_id=Key.parse("e1"), kind="commitment"))


def _base(op):
    return "forwarded"


def test_allow_forwards_the_op():
    gate = cascade([rules(lambda op: Allow())])
    assert drive_through([gate], OP, _base) == "forwarded"


def test_deny_raises_refused_with_op_and_reason():
    gate = cascade([rules(lambda op: Deny("nope"))])
    with pytest.raises(Refused) as ei:
        drive_through([gate], OP, _base)
    assert ei.value.reason == "nope"
    assert ei.value.op is OP


def test_escalate_defers_to_the_next_tier():
    gate = cascade([rules(lambda op: Escalate()), rules(lambda op: Allow())])
    assert drive_through([gate], OP, _base) == "forwarded"


def test_all_escalate_fails_closed_via_default():
    gate = cascade([rules(lambda op: Escalate())])  # default = Deny
    with pytest.raises(Refused):
        drive_through([gate], OP, _base)


@pytest.mark.parametrize(
    "gated",
    [cascade, lambda tiers: govern(as_policy(tiers), gate="g", run_id="r")],
    ids=["cascade", "as_policy"],
)
def test_first_decisive_verdict_short_circuits(gated):
    seen: list[object] = []

    def tier2(op):
        seen.append(op)
        return Allow()

    gate = gated([rules(lambda op: Deny("blocked")), rules(tier2)])
    with pytest.raises(Refused):
        drive_through([gate], OP, _base)
    assert seen == []  # tier 2 never consulted


# --- a gate's wait in memory ---


def _act_workflow():
    return (yield from call_tool("act", {}, dict))


def test_recording_handler_gives_a_clear_error_when_it_cannot_park_a_layer_await():
    handler = RecordingHandler(
        responses={"tool:act": {"ok": True}},
        op_layers=[escalating("act", "r1", [])],
    )
    with pytest.raises(NotImplementedError, match="cannot suspend"):
        handler.run(_act_workflow)


# --- allow_table: the data-driven Allow|Escalate tier (B-V0) ----------------

from effective.handlers.base import op_key  # noqa: E402
from effective.permission import PermitPolicy, allow_table  # noqa: E402


def test_allow_table_settles_a_matching_op():
    permit = allow_table(PermitPolicy(allow=(op_key(OP),)))  # a key covers itself
    assert drive_through([cascade([permit])], OP, _base) == "forwarded"


def test_allow_table_escalates_a_miss_and_fails_closed_alone():
    # a miss -> Escalate; with no next tier the cascade default (FAIL_CLOSED) denies
    miss = allow_table(PermitPolicy(allow=(Key.parse("no-such-prefix"),)))
    with pytest.raises(Refused):
        drive_through([cascade([miss])], OP, _base)


def test_allow_table_escalates_to_the_next_tier():
    # allow_table never denies: a miss defers to the following tier (here, an Allow rule)
    miss = allow_table(PermitPolicy(allow=(Key.parse("no-such-prefix"),)))
    gate = cascade([miss, rules(lambda op: Allow())])
    assert drive_through([gate], OP, _base) == "forwarded"


def test_permit_policy_is_data_that_round_trips():
    p = PermitPolicy(allow=(Key.parse("tool:read_file"), Key.parse("tool:run_tests")))
    recorded = to_jsonable_python(p)  # the checkpoint's shape
    assert TypeAdapter(PermitPolicy).validate_python(recorded, context={RECORDED: True}) == p
    assert PermitPolicy.model_validate_json(p.model_dump_json()) == p
    assert p.permits(Key.parse("tool:read_file,0"))
    assert not p.permits(Key.parse("tool:apply_edit,0"))


def test_a_writer_handing_a_policy_text_is_refused():
    with pytest.raises(ValidationError, match="takes a Key, not str"):
        PermitPolicy.model_validate({"allow": ["tool:read_file"]})


class _Go(BaseModel):
    ok: bool


def test_a_policy_a_step_returned_survives_its_checkpoint_and_a_resume(sqlite_app):
    app = sqlite_app(":memory:")

    def wf():
        policy = yield from call_tool("pick_policy", {}, PermitPolicy)
        yield from await_event(compose_key(t"go:{Subject('x')}"), _Go)
        return [entry.stored() for entry in policy.allow]

    class _Picks:
        def run(self, op):
            return PermitPolicy(allow=(Key.parse("tool:read_file"),))

    @app.register_task("pick")
    def task(params, ctx):
        return DurableHandler(ctx, _Picks()).run(wf)

    task_id = app.spawn("pick", {"run_id": "r1"})
    assert app.run_until_result(task_id).state == "waiting"
    app.emit_event(compose_key(t"go:{Subject('x')}"), {"ok": True})
    snap = app.run_until_result(task_id)
    assert (snap.state, snap.result) == ("completed", ["tool:read_file"])


@pytest.mark.adversarial
@pytest.mark.parametrize(
    ("entry", "key", "covered"),
    [
        ("tool:a", "tool:a", True),
        ("tool:a", "tool:a,1", True),
        ("tool:a", "tool:ab", False),
        ("step;tool:charge", "step;tool:charge-card", False),
        ("tool", "tool:anything", True),
        ("tool", "toolbox:x", False),
        ("tool:a", "tool:a#2", True),
        ("tool:a#2", "tool:a", False),
    ],
)
def test_an_allow_entry_permits_only_the_keys_it_covers(entry, key, covered):
    assert PermitPolicy(allow=(Key.parse(entry),)).permits(Key.parse(key)) is covered


def test_an_allow_entry_outside_the_key_grammar_is_refused():
    with pytest.raises(ValidationError, match="no coordinates"):
        PermitPolicy.model_validate_json('{"allow": ["tool:"]}')


def test_a_policys_approvers_are_a_table_and_a_name_is_refused():
    """One name in place of the table would admit any approver whose name it contains."""
    name: Any = "controller"
    with pytest.raises(NotAnApproverTable):
        approval_policy(
            "approve", "credit", prompt="?", measure=len, approvers=name, threshold=0, terms=dict
        )


# --- governance as data ----------------------------------------------------------------

CREDIT_POLICY = ApprovalPolicy(
    policy="approve-credit",
    row="credit",
    prompt="approve this credit?",
    measure="amount",
    approvers={"controller": 1000, "clerk": 100},
    terms=("amount",),
    evidence=("cites",),
)


def _credit(amount: int | str, **more: object) -> AppendLedgerRow:
    row = LedgerRow(
        event_id=compose_key(t"governed-row:{Name('c')}"),
        kind="credit",
        amount=amount,
        proposed_by="clerk",
        **more,
    )
    return AppendLedgerRow(row=row)


def _decided(answer: str | None, by: str | None) -> GateState:
    held = {} if answer is None else {"approve-credit": ({"decision": answer},)}
    approvers = (
        {} if answer is None else {"approve-credit": (None if by is None else Segment(by),)}
    )
    return GateState(run_id="r", gate="firm", op_key="credit", answers=held, approvers=approvers)


@pytest.mark.parametrize(
    ("amount", "answer", "by", "verdict"),
    [
        (500, None, None, GatePark),
        (500, "approve", "controller", Proceed),
        (500, "approve", "clerk", GatePark),
        (5000, None, None, Refuse),
    ],
    ids=["asked", "an approver whose limit covers it", "its proposer", "beyond every limit"],
)
def test_a_policy_as_data_gates_as_the_policy_it_describes(amount, answer, by, verdict):
    assert type(CREDIT_POLICY(_credit(amount), _decided(answer, by))) is verdict


def _rejected(name: str, by: str, reason: str | None) -> GateState:
    answer = {"decision": "reject"} | ({} if reason is None else {"reason": reason})
    return GateState(
        run_id="r", gate="firm", op_key="credit",
        answers={name: (answer,)}, approvers={name: (Segment(by),)},
    )  # fmt: skip


@pytest.mark.parametrize(
    ("policy", "name"),
    [(CREDIT_POLICY, "approve-credit"), (as_policy(()), "permission")],
    ids=["an approval policy", "a permission policy"],
)
@pytest.mark.parametrize(
    ("reason", "said"),
    [("no receipt attached", "no receipt attached"), (None, "not approved"), ("", "not approved")],
    ids=["a reason", "no reason", "an empty reason"],
)
def test_a_rejection_gives_the_approver_s_reason(policy, name, reason, said):
    match policy(_credit(500), _rejected(name, "controller", reason)):
        case Refuse(refusals=refusals):
            assert [(one.reason, one.by) for one in refusals] == [(said, Segment("controller"))]
        case other:
            pytest.fail(repr(other))


def test_a_policy_as_data_shows_its_terms_and_the_evidence_a_row_holds():
    match CREDIT_POLICY(_credit(500, cites="MSA-5.1"), _decided(None, None)):
        case GatePark(requests=(request,)):
            assert request.detail == {"amount": "500", "cites": "MSA-5.1", "proposer": "clerk"}
        case verdict:
            pytest.fail(f"expected a park, got {verdict!r}")


RECEIPT_POLICY = CREDIT_POLICY.model_copy(
    update={"threshold": Decimal("100.00"), "within": {"status": ("OK",), "agree": (True,)}}
)


@pytest.mark.parametrize(
    ("amount", "more", "verdict"),
    [
        ("12.34", {}, Proceed),
        ("99.99", {}, Proceed),
        ("100.00", {}, GatePark),
        ("100.01", {}, GatePark),
        ("0", {"status": "EXTRACTION_FAILED"}, GatePark),
        ("12.34", {"agree": False}, GatePark),
        ("12.34", {"agree": 1}, GatePark),
    ],
    ids=[
        "a decimal under the threshold",
        "a cent under it",
        "at it",
        "over it",
        "a status outside",
        "a disagreement",
        "a number in place of a boolean",
    ],
)
def test_a_policy_as_data_lets_a_decimal_measure_proceed_only_within_its_values(
    amount, more, verdict
):
    row = {"status": "OK", "agree": True} | more
    assert type(RECEIPT_POLICY(_credit(amount, **row), _decided(None, None))) is verdict


def test_a_policy_that_sets_no_threshold_asks_about_every_amount_from_zero_up():
    assert type(CREDIT_POLICY(_credit(0), _decided(None, None))) is GatePark


def test_a_row_lacking_a_field_within_names_asks():
    requires_note = RECEIPT_POLICY.model_copy(
        update={"within": {"status": ("OK",), "note": ("",)}}
    )
    assert type(requires_note(_credit("1", status="OK"), _decided(None, None))) is GatePark


@pytest.mark.parametrize("value", [None, [True], {"flag": True}, 1.5])
def test_within_holds_strings_whole_numbers_and_booleans_alone(value):
    with pytest.raises(ValidationError):
        ApprovalPolicy.model_validate(
            CREDIT_POLICY.model_dump(mode="json") | {"within": {"status": [value]}}
        )


@pytest.mark.parametrize("amount", ["-Infinity", "NaN", "Infinity", "abc"])
def test_a_measure_that_is_no_finite_number_is_refused_rather_than_compared(amount):
    with pytest.raises(NotAMeasure):
        RECEIPT_POLICY(_credit(amount), _decided(None, None))


def test_a_policy_without_within_keeps_its_pinned_bytes():
    assert "within" not in CREDIT_POLICY.model_dump(mode="json")
    assert CREDIT_POLICY.model_dump(mode="json")["threshold"] == 0


def test_a_fixed_proposer_is_who_proposed_every_row():
    fixed = CREDIT_POLICY.model_copy(update={"proposer": "controller"})
    assert type(fixed(_credit(500), _decided("approve", "controller"))) is GatePark


@pytest.mark.parametrize(("amount", "verdict"), [(0, Refuse), (1, Proceed)])
def test_a_positive_policy_refuses_a_row_that_moves_no_money(amount, verdict):
    positive = PositiveConfig(policy="positive", rows=frozenset({"credit"}), reason="no money")
    assert type(positive(_credit(amount), _decided(None, None))) is verdict


def test_governance_reads_back_from_the_params_it_is_pinned_in():
    governance = Governance(
        gate="firm",
        policies=(CREDIT_POLICY, PositiveConfig(policy="p", rows=frozenset({"x"}), reason="r")),
    )
    pinned = json.loads(json.dumps(governance.model_dump(mode="json")))
    assert Governance.model_validate(pinned) == governance


PARK = "govern:office,r1;ledger;write-off-row:w0"


def _request(binds: str) -> dict[str, object]:
    return {"kind": REQUESTED, "park": PARK, "frames": [], "binds": {"approve-write-off": binds}}


@pytest.mark.parametrize(
    "wake_event",
    [PARK, fork_event_name("fork-1", Key.parse(PARK)).stored()],
    ids=["the park as asked", "a fork's rename of it"],
)
def test_a_park_is_bound_by_the_latest_request_that_names_it(wake_event):
    rows = [_request("sha256-base"), _request("sha256-fork")]
    assert bindings(rows, wake_event) == {"approve-write-off": "sha256-fork"}


def test_a_name_no_request_holds_binds_nothing_however_it_is_spelled():
    """A name that is no key is looked for among the requests as it is, and found in none."""
    with pytest.raises(NoRequest):
        bindings([_request("sha256-base")], "not a key at all")


def test_a_policy_gates_each_row_kind_it_names():
    config = PositiveConfig(
        policy="positive", rows=frozenset({"write-off", "refund"}), reason="moves money"
    )
    gates = Governance(gate="g", policies=(config,)).gates()
    assert gates == {("positive", "write-off"), ("positive", "refund")}
