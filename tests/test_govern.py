"""`govern` — the control gate: the council fold, the single fused park, the two adapters.

Infra-free: the gate is driven directly through `drive_through` (the same instrument
`test_permission.py` uses), with a hand-driven generator where a park's suspend/resume has to be
observed op by op. The durable park, its ruling read back by name on replay, is the Quint
model's half (`formal/quint/govern_park.qnt`, replayed on both engines by
`test_govern_replay.py`) plus `test_govern_durable.py` on the pg-test container.

The central case here is the **fused park**: two heterogeneous policies (a run-scoped accumulator
and an approval classifier) blocking the same op must produce ONE `AwaitEvent` carrying BOTH
asks, and ONE resolution must answer both. Two sequential parks would price two unrelated
questions and make a human answer twice for one decision.
"""

from functools import partial
from typing import Any

import pytest
from _gate import grants_once_for_the_run
from _steps import called_step, placed_step

from effective import permission
from effective.cost import BEFORE, RELEASE, holding
from effective.govern import (
    ANOTHER_EFFECT,
    Ask,
    BudgetRefused,
    Exceeded,
    GateState,
    Park,
    Policy,
    Proceed,
    Refusal,
    Refuse,
    Refused,
    Resolution,
    Unbound,
    Verdict,
    answers_for,
    as_resolution,
    combine,
    fuse_prompt,
    govern,
    park,
    refuse,
    routable,
)
from effective.handlers.durable import _load
from effective.keys import Index, Key, Segment, compose_key
from effective.layers import drive_through, placement_scope
from effective.ops import AppendLedgerRow, AwaitEvent, CompositionRefused, LedgerRow, WorkflowOp
from effective.permission import Allow, Deny, Escalate
from effective.ruling import AuthorityRuling

OP = AppendLedgerRow(row=LedgerRow(event_id=Key.parse("e1"), kind="commitment"))
RUN = "run-g"


def _base(op):
    return "forwarded"


def _always(verdict) -> Policy:
    return lambda op, state: verdict


# --- the transition: `combine` ------------------------------------------------------------


def test_no_objection_proceeds():
    assert combine([Proceed(), Proceed()]) == Proceed()


def test_an_empty_council_proceeds():
    """The fold's unit. (The DRIVER refuses to be built with no policies — see below; this is
    the algebraic identity, not the assembly rule.)"""
    assert combine([]) == Proceed()


def test_any_park_parks_and_the_asks_fuse():
    a, b = Ask("budget", "more?"), Ask("permission", "ok?")
    assert combine([park(a), Proceed(), park(b)]) == Park((a, b))


def _refusals(verdict: Verdict) -> tuple[tuple[Refusal, ...], Exceeded | None]:
    """Each policy's refusal in `verdict`, and the spend when a budget refused."""
    match verdict:
        case Refuse(refusals=refusals, exceeded=exceeded):
            return refusals, exceeded
        case _:
            pytest.fail(f"{verdict} is not a refusal")


def test_any_refuse_refuses_and_every_reason_is_kept():
    ruling = combine(
        [refuse("broke", policy="a"), park(Ask("p", "?")), refuse("denied", policy="b")]
    )
    assert _refusals(ruling) == ((Refusal("a", "broke"), Refusal("b", "denied")), None)


def test_refuse_dominates_park():
    """Fail-closed direction: a gate never asks a human to grant past a policy that said no."""
    assert isinstance(combine([park(Ask("b", "?")), refuse("no", policy="p")]), Refuse)


@pytest.mark.parametrize(
    "verdicts",
    [
        [Proceed(), park(Ask("a", "?")), refuse("no", policy="p")],
        [refuse("no", policy="p"), Proceed(), park(Ask("a", "?"))],
        [park(Ask("a", "?")), refuse("no", policy="p"), Proceed()],
    ],
)
def test_the_ruling_is_order_free(verdicts):
    """`govern` is a council of peers, not a queue: a permutation changes the payload order,
    never which constructor comes out."""
    assert type(combine(verdicts)) is Refuse


def test_the_fused_payload_keeps_argument_order():
    a, b = Ask("first", "?"), Ask("second", "?")
    assert combine([park(a), park(b)]) == Park((a, b))
    assert combine([park(b), park(a)]) == Park((b, a))


# --- gate state: park naming and answer history -------------------------------------------


def test_the_park_name_is_deterministic_gate_run_pass_occurrence_and_OP_scoped():
    state = GateState(run_id=RUN, gate="spend", op_key=called_step("charge_card"))
    # OP-scoped: without the op component one approval would settle every later gated op in the
    # run. Five components: `occurrence` separates a repeated op_key, which the op component alone
    # cannot (see `test_govern_op_scope.py`).
    assert state.park_name.stored() == f"govern:spend,{RUN};step;tool:charge_card"
    assert (
        state.absorb(Resolution()).park_name.stored()
        == f"govern:spend,{RUN},pass-n=1;step;tool:charge_card"
    )
    # The SAME op at a later occurrence, the only thing that differs between these two names, so
    # the comparison reads one coordinate at a time.
    keyed = GateState(run_id=RUN, gate="spend", op_key=called_step("charge_card"), occurrence=2)
    assert keyed.park_name.stored() == f"govern:spend,{RUN},occurrence=2;step;tool:charge_card"


def test_park_names_are_injective_across_gate_run_pass_and_op():
    """Injective in all FOUR components. The op component is what makes an approval settle exactly
    one op."""
    combos = [
        (g, r, n, k)
        for g in ("spend", "approve")
        for r in ("a", "b")
        for n in range(3)
        for k in (called_step("charge_card"), called_step("wire_transfer"))
    ]
    names = {GateState(run_id=r, gate=g, pass_n=n, op_key=k).park_name for g, r, n, k in combos}
    assert len(names) == len(combos) == 24


def test_absorb_appends_per_policy_history():
    state = GateState(run_id=RUN, gate="g", op_key=called_step("x"))
    state = state.absorb(Resolution(answers={"budget": 1, "permission": "yes"}))
    state = state.absorb(Resolution(answers={"budget": 2}))
    assert state.answers["budget"] == (1, 2)  # accrual
    assert state.answers["permission"] == ("yes",)  # untouched by the second pass
    assert state.pass_n == 2


def test_as_resolution_accepts_the_shapes_a_handler_can_deliver():
    assert as_resolution(Resolution(answers={"b": 1})).answers == {"b": 1}
    assert as_resolution({"answers": {"b": 1}}).answers == {"b": 1}
    assert as_resolution({"b": 1}).answers == {"b": 1}
    with pytest.raises(TypeError, match="policy-name -> answer"):
        as_resolution(object())


@pytest.mark.parametrize(
    ("payload", "answers"),
    [
        ({"answers": {"b": 1}}, {"b": 1}),
        ({"b": 1}, {"b": 1}),
        ({}, {}),
        ({"answers": {"b": 1}, "c": 2}, None),
        ({"answers": 1}, None),
    ],
    ids=["wrapper", "bare", "empty", "wrapper-beside-a-key", "answers-not-a-mapping"],
)
def test_the_durable_and_in_process_decoders_read_one_payload_alike(payload, answers):
    def decoded(decode: Any) -> dict[str, Any] | None:
        try:
            return decode(payload).answers
        except ValueError:
            return None

    assert (decoded(partial(_load, Resolution)), decoded(as_resolution)) == (answers, answers)


def test_no_policy_asks_under_the_key_that_wraps_the_answers():
    with pytest.raises(CompositionRefused, match="answers"):
        Ask("answers", "approve the charge?")


# --- the driver ---------------------------------------------------------------------------


def test_a_gate_with_no_policies_is_a_misconfiguration_not_a_default():
    """`serve()` with no services is a defensible bypass; a GATE with none permits everything."""
    with pytest.raises(ValueError, match="at least one Policy"):
        govern(gate="g", run_id=RUN)


def test_proceed_forwards_the_op():
    gate = govern(_always(Proceed()), gate="g", run_id=RUN)
    assert drive_through([gate], OP, _base) == "forwarded"


def test_refuse_raises_refused_carrying_every_reason():
    gate = govern(
        _always(refuse("a", policy="p")), _always(refuse("b", policy="p")), gate="g", run_id=RUN
    )
    with pytest.raises(Refused) as ei:
        drive_through([gate], OP, _base)
    assert ei.value.reason == "a; b"
    assert ei.value.op is OP


def _drive_until_await(gate, op):
    """Advance the gate by hand to its first yielded op (the harness a park needs)."""
    generator = gate(op)
    return generator, generator.send(None)


def test_a_park_yields_exactly_one_await_then_re_asks_with_the_answer():
    seen: list[GateState] = []

    def policy(op, state):
        seen.append(state)
        return Proceed() if state.pass_n else park(Ask("p", "may I?"))

    gate = govern(policy, gate="g", run_id=RUN)
    generator, first = _drive_until_await(gate, OP)
    assert first.name.stored().startswith(f"govern:g,{RUN};")

    forwarded = generator.send(Resolution(answers={"p": "yes"}))
    assert forwarded is OP  # the second pass proceeds -> the op itself is yielded
    assert [s.pass_n for s in seen] == [0, 1]
    assert seen[1].answers["p"] == ("yes",)


MAX_PASSES = 3
"""The `max_passes` the bound's tests give a gate."""


def test_a_gate_that_settles_on_its_last_allowed_ruling_proceeds():
    """The bound counts rulings asked for: one that settles the gate on the last of them counts,
    as `govern_park.qnt` checks a settled gate before its bound."""

    def settles_on_the_last(op, state):
        return Proceed() if state.pass_n == MAX_PASSES else park(Ask("p", "?"))

    gate = govern(settles_on_the_last, gate="g", run_id=RUN, max_passes=MAX_PASSES)
    generator = gate(OP)
    sent, parks = generator.send(None), []
    for _ in range(MAX_PASSES + 1):
        if sent is OP:
            break
        parks.append(sent)
        sent = generator.send(Resolution(answers={"p": "not yet"}))
    assert (sent, len(parks)) == (OP, MAX_PASSES)


def test_a_gate_that_never_settles_refuses_rather_than_parking_forever():
    gate = govern(_always(park(Ask("p", "?"))), gate="g", run_id=RUN, max_passes=MAX_PASSES)
    generator = gate(OP)
    parks = [generator.send(None)]

    def _keep_answering():
        while True:
            parks.append(generator.send(Resolution()))

    with pytest.raises(Refused, match=f"did not settle after {MAX_PASSES}"):
        _keep_answering()
    # One park per ruling the gate may absorb, as `govern_park.qnt` refuses at `MAX_PASSES`.
    assert all(isinstance(op, AwaitEvent) for op in parks)
    assert len(parks) == MAX_PASSES


def test_announce_puts_the_fused_ask_in_the_recorded_stream_before_suspending():
    """The `announce` seam: without it, `Park.asks` would be a field nothing can read."""
    gate = govern(
        _always(park(Ask("p", "may I?"))),
        gate="g",
        run_id=RUN,
        announce=lambda parked, state: AppendLedgerRow(
            row=LedgerRow(
                # lint: terminal-hole — `GovernState.pass_n: int` (`govern.py:159`).
                event_id=compose_key(t"ask:{state.pass_n}"),
                kind="gate_park",
                ask=fuse_prompt(parked),
            )
        ),
    )
    generator = gate(OP)
    announced = generator.send(None)
    assert isinstance(announced, AppendLedgerRow)
    assert announced.row.get("ask") == "1. [p] may I?"
    assert isinstance(generator.send(None), AwaitEvent)  # then, and only then, the park


def _ruling(op: WorkflowOp) -> tuple[str, Any]:
    match op:
        case AppendLedgerRow(row=row):
            return row.event_id.stored(), row.get("by")
    raise AssertionError(f"not a ruling's row: {op!r}")


def test_ruled_records_each_answer_under_the_state_its_park_was_asked_under():
    """A policy that parks until it holds two answers: each ruling pairs with its ask by pass."""

    def twice(op, state):
        return Proceed() if len(answers_for(state, "p")) == 2 else park(Ask("p", "may I?"))

    def ruled(parked, state, by, answer):
        return AppendLedgerRow(
            row=LedgerRow(
                event_id=compose_key(t"ruled:{Index(state.pass_n)}"),
                kind="ruled",
                by=by,
                answer=answer,
            )
        )

    generator = govern(twice, gate="g", run_id=RUN, ruled=ruled)(OP)
    yielded = [generator.send(None)]
    for ruler in ("ann", "bo"):
        ruling = AuthorityRuling(by=Segment(ruler), answer={"p": ruler})
        yielded += [generator.send(ruling), generator.send(None)]
    asks, rulings = yielded[0::2], yielded[1::2]
    assert [type(op) for op in asks] == [AwaitEvent, AwaitEvent, AppendLedgerRow]
    assert [_ruling(op) for op in rulings] == [
        ("ruled:0", "ann"),
        ("ruled:1", "bo"),
    ]


BOUND, OTHER = Segment("sha256-0000000000000001"), Segment("sha256-0000000000000002")
BINDING, UNBINDING = Ask("p", "approve?", binds=BOUND), Ask("p", "approve?")

RULINGS = {
    "the-bound-effect": (BINDING, {"p": {"effect": BOUND}}, RELEASE, "reaches"),
    "another-effect": (BINDING, {"p": {"effect": OTHER}}, RELEASE, "refused"),
    "no-effect": (BINDING, {"p": {"decision": "approve"}}, RELEASE, "refused"),
    "no-answer": (BINDING, {}, RELEASE, "waits"),
    "no-answer-before-pending-asks": (BINDING, {}, BEFORE, "refused"),
    "an-ask-binding-nothing": (UNBINDING, {"p": {"effect": OTHER}}, RELEASE, "reaches"),
}
"""A ruling on an ask under a run's features, and whether it reaches the policy that asked, is
refused, or leaves the ask waiting for its own ruler."""


@pytest.mark.parametrize(
    ("ask", "answer", "features", "ends"), RULINGS.values(), ids=RULINGS.keys()
)
def test_a_ruling_reaches_its_policy_only_naming_the_effect_its_ask_binds(
    ask, answer, features, ends
):
    """A ruling on another effect is refused before the gate records who ruled and before the
    policy reads it. A ruling that leaves an ask unanswered parks it again, for its own ruler."""
    read, recorded = [], []

    def policy(op, state):
        match answers_for(state, "p"):
            case [*_, latest]:
                read.append(latest)
                return Proceed()
            case _:
                return park(ask)

    def ruled(parked, state, by, answer):
        recorded.append(by)
        return AppendLedgerRow(row=LedgerRow(event_id=Key.parse("ruled"), kind="ruled"))

    with holding(features):
        generator = govern(policy, gate="g", run_id=RUN, ruled=ruled)(OP)
        first = generator.send(None)
        ruling = AuthorityRuling(by=Segment("ann"), answer=answer)
        match ends:
            case "reaches":
                assert isinstance(generator.send(ruling), AppendLedgerRow)
                assert generator.send(None) == OP
                assert (read, recorded) == ([answer["p"]], ["ann"])
            case "waits":
                assert isinstance(generator.send(ruling), AppendLedgerRow)
                match first, generator.send(None):
                    case AwaitEvent(name=asked), AwaitEvent(name=again):
                        assert (again != asked, read, recorded) == (True, [], ["ann"])
                    case unexpected:
                        pytest.fail(f"parked again: {unexpected}")
            case "refused":
                with pytest.raises(Unbound) as refused:
                    generator.send(ruling)
                assert refused.value.refusals == (Refusal("p", ANOTHER_EFFECT, Segment("ann")),)
                assert (read, recorded) == ([], [])


@pytest.mark.parametrize(
    "placed",
    [placed_step("memo", "tool", "gather:0,0;"), placed_step("memo", "tool", "gather:0,1;"), None],
)
def test_a_policy_reads_where_the_gated_op_runs(placed):
    """Two gather branches gating one op differ in placement alone."""
    seen = []

    def policy(op, state):
        seen.append(state.placement)
        return Proceed()

    generator = govern(policy, gate="g", run_id=RUN)(OP)
    if placed is None:
        generator.send(None)
    else:
        with placement_scope(Key.parse(placed)):
            generator.send(None)
    assert seen == [None if placed is None else Key.parse(placed)]


# --- fused park: the reason `govern` exists -----------------------------------------------


def test_two_heterogeneous_policies_fuse_into_ONE_park_answered_ONCE():
    """A run-scoped accumulator and an approval classifier both block the same op. One
    `AwaitEvent`, both asks in it, one resolution settling both."""
    gate = govern(
        grants_once_for_the_run,
        permission.as_policy([permission.rules(lambda op: Escalate())]),
        gate="spend",
        run_id=RUN,
    )

    generator = gate(OP)
    awaited = generator.send(None)
    assert isinstance(awaited, AwaitEvent)
    assert awaited.name.stored().startswith(f"govern:spend,{RUN};")

    forwarded = generator.send(
        Resolution(
            answers={
                "budget": {"add_dollars": 0.010},
                "permission": {"decision": "approve"},
            }
        )
    )
    assert forwarded is OP  # BOTH policies satisfied by the ONE answer


def test_the_fused_prompt_shows_the_operator_the_whole_bundle():
    parked = Park((Ask("budget", "grant $0.01 more?"), Ask("permission", "approve ledger;e1?")))
    assert combine([park(parked.asks[0]), park(parked.asks[1])]) == parked
    assert fuse_prompt(parked) == (
        "1. [budget] grant $0.01 more?\n2. [permission] approve ledger;e1?"
    )


def test_one_policy_refusing_blocks_the_other_policys_park():
    """A fused park is conjunctive, not a race: an op one policy would park for approval is still
    refused when another refuses it — and the human is never asked."""
    gate = govern(
        _always(refuse("over the ceiling", policy="budget")),
        permission.as_policy([permission.rules(lambda op: Escalate())]),
        gate="spend",
        run_id=RUN,
    )
    with pytest.raises(Refused, match="over the ceiling"):
        drive_through([gate], OP, _base)


# --- the adapters ---------------------------------------------------------------------------


def test_permission_policy_folds_pure_tiers_by_decide():
    allow = permission.as_policy([permission.rules(lambda op: Allow())])
    deny = permission.as_policy([permission.rules(lambda op: Deny("nope"))])
    state = GateState(run_id=RUN, gate="g", op_key=called_step("x"))
    assert allow(OP, state) == Proceed()
    assert _refusals(deny(OP, state)) == ((Refusal("permission", "nope"),), None)


def test_permission_policy_escalation_becomes_the_gates_park():
    """The human tier stops being a special tier: escalation IS the park."""
    policy = permission.as_policy([permission.rules(lambda op: Escalate())])
    ruling = policy(OP, GateState(run_id=RUN, gate="g", op_key=called_step("x")))
    assert isinstance(ruling, Park)
    assert ruling.asks[0].policy == "permission"


def test_permission_policy_can_fail_closed_where_no_park_is_possible():
    policy = permission.as_policy([permission.rules(lambda op: Escalate())], on_escalate="deny")
    verdict = policy(OP, GateState(run_id=RUN, gate="g", op_key=called_step("x")))
    assert _refusals(verdict) == ((Refusal("permission", permission.FAIL_CLOSED.reason),), None)


def test_permission_policy_reads_the_latest_answer_not_the_history():
    policy = permission.as_policy([permission.rules(lambda op: Escalate())])
    state = GateState(run_id=RUN, gate="g", op_key=called_step("x")).absorb(
        Resolution(answers={"permission": {}})
    )
    assert isinstance(policy(OP, state), Refuse)  # a non-approval settles as a refusal
    state = state.absorb(Resolution(answers={"permission": {"decision": "approve"}}))
    assert policy(OP, state) == Proceed()


def test_a_refusal_keeps_the_budget_policys_exceeded_whatever_its_position():
    over = Exceeded(spent=0.010, ceiling=0.005)
    budget = refuse(over.reason, policy="budget", exceeded=over)
    ruling = combine([refuse("denied", policy="p"), budget, refuse("also", policy="p")])
    expected = (Refusal("p", "denied"), Refusal("budget", over.reason), Refusal("p", "also"))
    assert _refusals(ruling) == (expected, over)


def test_a_denial_is_routable_and_a_budget_refusal_is_raised_again():
    denial = Refused(OP, "denied")
    assert routable(denial) is denial
    over = BudgetRefused(OP, Exceeded(spent=0.010, ceiling=0.005))
    with pytest.raises(BudgetRefused) as ei:
        routable(over)
    assert ei.value is over


def test_a_yielding_tier_is_rejected_with_the_migration_message():
    """`human(...)` under `govern` is a category error, and the error says why: the gate owns
    the single park, so escalation IS the park now."""

    class _Approval:
        decision = "approve"

    policy = permission.as_policy([permission.human(_Approval)])
    with pytest.raises(TypeError, match="the gate owns the single park"):
        policy(OP, GateState(run_id=RUN, gate="g", op_key=called_step("x")))


def test_a_non_verdict_tier_fails_loudly_rather_than_closed_and_silent():
    """A tier returning the WRONG type is refused by name: read as a deferral, it would fail
    closed invisibly. The error names the culprit and the fix."""
    with pytest.raises(TypeError, match="must return Allow / Deny / Escalate"):
        # deliberately the wrong type — that is the case under test
        permission.decide(["not-a-verdict"])  # ty: ignore[invalid-argument-type]


def test_a_refusal_with_no_stated_reason_still_refuses():
    """Classification is by constructor, not payload: a guard must not be silenceable by an
    empty tuple. (The Lean model characterizes the ruling the same way.)"""
    assert combine([Refuse(()), park(Ask("p", "?"))]) == Refuse(())
    assert combine([Park(()), Proceed()]) == Park(())
