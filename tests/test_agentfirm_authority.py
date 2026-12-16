"""Approval policies: who may approve a credit or a refund, up to how much, and which refunds a
delegation lets through unasked. The policies are read on rows and decisions built here, on
approvers other than the paper's; the spine test parks a credit behind the gate and approves it."""

import json
from collections.abc import Callable
from datetime import date
from typing import Any

import pytest
from _paper import ENTITLED, OUTAGE, PAPER

from effective.api import Effect, claim_ledger
from effective.engines.sqlite import SqliteApp, SqliteLedger
from effective.govern import ApprovalRequest, GateState, Park, Proceed, Refuse, govern
from effective.handlers.base import effect_digest
from effective.handlers.durable import DurableHandler
from effective.keys import Segment, Subject, compose_key
from effective.ledgerread import sqlite_payloads
from effective.ops import AppendLedgerRow, LedgerRow, ReadLedgerRow
from effective.parked import answer
from effective.permission import (
    BEYOND_EVERY_LIMIT,
    BEYOND_THE_APPROVERS,
    NOT_APPROVED,
    PROPOSERS_DECISION,
    UNNAMED_DECISION,
    announced,
    bindings,
    decided,
)
from examples.agentfirm.sla.authority import (
    APPROVE_CREDIT,
    APPROVE_REFUND,
    credit_policy,
    positive,
    refund_policy,
)
from examples.agentfirm.sla.claim import CREDIT, Claim, Credit, admitted, credit_of
from examples.agentfirm.sla.delegation import DELEGATION, Delegation, drawn, issued

AGENT, ALICE, CONTROLLER = "claims-agent", "alice", "controller"
APPROVERS = {CONTROLLER: 250_000, ALICE: 2_500_000}
"""A firm where the controller approves up to $2,500 and the owner up to $25,000."""
REFUND, SALE, CARD = "refund", "PAY-ERIN-20", "card:erin"
ON = date(2026, 9, 1)


def credit(amount: int) -> AppendLedgerRow:
    return AppendLedgerRow(
        row=LedgerRow(
            event_id=credit_of(PAPER.customer, PAPER.service, OUTAGE.period, 1),
            kind=CREDIT,
            invoice="INV-BOB-2026-09",
            period=OUTAGE.period,
            amount=amount,
            recipient="acct:bob-operating",
            revision=1,
            proposed_by=AGENT,
        ),
        claim=True,
    )


def answered(policy: str, decision: str | None, approver: str | None) -> GateState:
    answers = {} if decision is None else {policy: ({"decision": decision},)}
    approvers = (
        {} if decision is None else {policy: (None if approver is None else Segment(approver),)}
    )
    return GateState(
        run_id="r", gate="firm", op_key="credit", answers=answers, approvers=approvers
    )


def because(verdict: Any) -> str | None:
    match verdict:
        case Park(requests=(ApprovalRequest(detail=detail),)):
            return detail.get("because")
        case Refuse(refusals=(refusal,)):
            return refusal.reason
        case _:
            return None


CREDIT_DECISIONS = {
    "unanswered": (1_200_000, None, None, Park, None),
    "a-cent-unanswered": (1, None, None, Park, None),
    "the-owner-approves": (1_200_000, "approve", ALICE, Proceed, None),
    "the-owner-rejects": (1_200_000, "reject", ALICE, Refuse, NOT_APPROVED),
    "the-controller-within-their-limit": (200_000, "approve", CONTROLLER, Proceed, None),
    "the-controller-at-their-limit": (250_000, "approve", CONTROLLER, Proceed, None),
    "the-controller-a-cent-above": (250_001, "approve", CONTROLLER, Park, BEYOND_THE_APPROVERS),
    "an-approver-with-no-limit": (
        200_000,
        "approve",
        "mallory",
        Park,
        BEYOND_THE_APPROVERS,
    ),
    "the-proposer-approves": (200_000, "approve", AGENT, Park, PROPOSERS_DECISION),
    "nobody-named-approves": (200_000, "approve", None, Park, UNNAMED_DECISION),
    "the-owner-at-the-top-limit": (2_500_000, "approve", ALICE, Proceed, None),
    "above-every-limit": (2_500_001, None, None, Refuse, BEYOND_EVERY_LIMIT),
}
"""A credit's amount, the latest decision on it and its approver, and the verdict and why."""


@pytest.mark.parametrize("case", CREDIT_DECISIONS)
def test_a_credit_proceeds_on_the_approval_of_an_approver_whose_limit_covers_it(case):
    amount, decision, approver, verdict, reason = CREDIT_DECISIONS[case]
    found = credit_policy(APPROVERS)(credit(amount), answered(APPROVE_CREDIT, decision, approver))
    assert (type(found), because(found)) == (verdict, reason)


def test_a_refusal_names_who_decided():
    denied = credit_policy(APPROVERS)(credit(1_200_000), answered(APPROVE_CREDIT, "reject", ALICE))
    assert isinstance(denied, Refuse)
    assert [refusal.by for refusal in denied.refusals] == [ALICE]


def test_the_proposers_approval_does_not_count_within_its_own_limit():
    policy = credit_policy(APPROVERS | {AGENT: 5_000_000})
    found = policy(credit(200_000), answered(APPROVE_CREDIT, "approve", AGENT))
    assert because(found) == PROPOSERS_DECISION


def test_the_request_shows_the_credit_and_binds_it():
    op, asked = credit(1_200_000), []

    def announce(parked, state, effect):
        asked.append((parked.requests, effect))
        return op

    gated = govern(credit_policy(APPROVERS), gate="credit", run_id="r", announce=announce)
    gated(op).send(None)
    (((request,), effect),) = asked
    assert (request.detail["amount"], request.detail["proposer"]) == ("1200000", AGENT)
    assert effect == effect_digest(op)


def test_a_park_beyond_the_approvers_limit_names_their_limit():
    decision = answered(APPROVE_CREDIT, "approve", CONTROLLER)
    match credit_policy(APPROVERS)(credit(1_200_000), decision):
        case Park(requests=(ApprovalRequest(detail=detail),)):
            assert (detail["approver"], detail["limit"]) == (CONTROLLER, "250000")
        case other:
            pytest.fail(repr(other))


@pytest.mark.parametrize(
    "op",
    [
        AppendLedgerRow(
            row=LedgerRow(event_id=compose_key(t"note:{Subject('x')}"), kind="note", amount=1)
        ),
        ReadLedgerRow(event_id=credit_of(PAPER.customer, PAPER.service, OUTAGE.period, 1)),
    ],
    ids=["a-row-of-another-kind", "a-read"],
)
def test_a_policy_lets_through_what_it_does_not_gate(op):
    assert isinstance(credit_policy(APPROVERS)(op, answered(APPROVE_CREDIT, None, None)), Proceed)


GRANT = Delegation(
    id="claims-refunds",
    holder=AGENT,
    grantor=ALICE,
    limit=2000,
    expires=date(2026, 10, 1),
    by=ALICE,
    note="consumer refunds up to $20",
)


def used(grant: Delegation = GRANT, amount: int = 2000, payment: str = SALE) -> Delegation:
    found = grant.used(AGENT, payment, amount, ON)
    assert isinstance(found, Delegation), found
    return found


def refund(
    amount: int,
    use: Delegation | None,
    delegated: str | None = None,
    proposed_by: str = AGENT,
) -> AppendLedgerRow:
    """A refund row citing `use` by its delegation, revision and digest, or `delegated`."""
    cites = {} if use is None else {"delegation": use.id, "drew": use.revision}
    return AppendLedgerRow(
        row=LedgerRow(
            event_id=compose_key(t"refund:{Subject(SALE)}"),
            kind=REFUND,
            payment=SALE,
            amount=amount,
            recipient=CARD,
            proposed_by=proposed_by,
            delegated=delegated if delegated is not None or use is None else use.digest,
            **cites,
        ),
        claim=True,
    )


def chain(*revisions: Delegation) -> Callable[[str, int], Delegation | None]:
    """A host's reader of a chain whose committed revisions are `revisions`."""
    held = {(d.id, d.revision): d for d in revisions}
    return lambda id, revision: held.get((id, revision))


def refunding(
    committed: Callable[[str, int], Delegation | None],
    threshold: int,
    approvers: dict[str, int] | None = None,
) -> Callable[..., Any]:
    held = {ALICE: 5_000_000} if approvers is None else approvers
    return refund_policy(REFUND, held, committed, threshold=threshold)


UNANSWERED = answered(APPROVE_REFUND, None, None)


def test_a_refund_citing_its_committed_use_proceeds_unasked():
    policy = refunding(chain(GRANT, used()), threshold=2001)
    assert isinstance(policy(refund(2000, used()), UNANSWERED), Proceed)


def test_a_use_committed_before_the_revocation_still_covers_its_refund():
    revoked = used().revoked(ALICE, "revoked")
    assert isinstance(revoked, Delegation)
    policy = refunding(chain(GRANT, used(), revoked), threshold=2001)
    assert isinstance(policy(refund(2000, used()), UNANSWERED), Proceed)


def _revoked_first() -> Delegation:
    found = GRANT.revoked(ALICE, "revoked")
    assert isinstance(found, Delegation)
    return found


def _at(revision: int, **changes: Any) -> Delegation:
    """A revision of the grant's chain, written in as the host's chain would hold it."""
    return GRANT.model_copy(update={"revision": revision, "by": AGENT, "note": "use"} | changes)


ABOVE = _at(1, used_for=SALE, used_amount=2500)
DRESSED = GRANT.model_copy(update={"used_for": SALE, "used_amount": 2000})
LARGER = used(GRANT.model_copy(update={"limit": 9000}))
FRANK = used(payment="PAY-FRANK-5", amount=500)
SMALLER = used(amount=500)


def _revoked_after_a_use() -> Delegation:
    """The revocation after a use, which carries the use's payment and amount forward."""
    found = used().revoked(ALICE, "revoked")
    assert isinstance(found, Delegation)
    return found


REVOKED = _revoked_after_a_use()

FORGED = {
    "no-citation": (chain(GRANT, used()), lambda: refund(2000, None, "x")),
    "a-use-never-committed": (chain(GRANT), lambda: refund(2000, used())),
    "a-use-where-the-revocation-is": (
        chain(GRANT, _revoked_first()),
        lambda: refund(2000, used()),
    ),
    "a-revocation-after-a-use": (chain(GRANT, used(), REVOKED), lambda: refund(2000, REVOKED)),
    "a-digest-other-than-the-committed-uses": (
        chain(GRANT, used()),
        lambda: refund(2000, used(), "x"),
    ),
    "a-committed-use-for-another-payment": (chain(GRANT, FRANK), lambda: refund(500, FRANK)),
    "a-committed-use-of-a-smaller-amount": (chain(GRANT, SMALLER), lambda: refund(2000, SMALLER)),
    "a-committed-use-of-another-grants-terms": (
        chain(GRANT, LARGER),
        lambda: refund(2000, LARGER),
    ),
    "a-committed-use-above-the-grants-limit": (chain(GRANT, ABOVE), lambda: refund(2500, ABOVE)),
    "a-row-proposed-by-another-than-the-holder": (
        chain(GRANT, used()),
        lambda: refund(2000, used(), proposed_by="mallory"),
    ),
    "the-grant-dressed-as-a-use": (chain(DRESSED), lambda: refund(2000, DRESSED)),
    "a-use-of-a-delegation-never-issued": (chain(used()), lambda: refund(2000, used())),
}
"""The chain the host holds, and a refund row that cites no use of it covering the refund."""


@pytest.mark.parametrize("forged", FORGED)
def test_a_refund_citing_no_committed_covering_use_is_asked(forged):
    committed, row = FORGED[forged]
    assert isinstance(refunding(committed, threshold=5000)(row(), UNANSWERED), Park)


@pytest.mark.parametrize(
    ("threshold", "amount", "verdict"),
    [(2000, 2500, Park), (50_000, 49_999, Proceed), (50_000, 50_000, Park)],
    ids=["above-the-firms-threshold", "under-a-wider-threshold", "at-a-wider-threshold"],
)
def test_the_firms_threshold_bounds_a_delegation_of_more(threshold, amount, verdict):
    """A delegation of $500: a refund within it proceeds only under the firm's threshold."""
    wide = GRANT.model_copy(update={"limit": 50_000})
    use = used(wide, amount)
    found = refunding(chain(wide, use), threshold=threshold)(refund(amount, use), UNANSWERED)
    assert type(found) is verdict


def test_a_refund_above_every_limit_is_refused_unasked():
    found = refunding(chain(GRANT), 2000)(refund(5_000_001, None), UNANSWERED)
    assert because(found) == BEYOND_EVERY_LIMIT


def test_a_firm_with_no_refund_approvers_refuses_what_it_would_ask_and_keeps_its_delegation():
    policy = refunding(chain(GRANT, used()), threshold=2001, approvers={})
    assert because(policy(refund(500, None), UNANSWERED)) == BEYOND_EVERY_LIMIT
    assert isinstance(policy(refund(2000, used()), UNANSWERED), Proceed)


def test_an_approver_with_no_policy_approves_nothing_whatever_the_measure():
    """A refund of -1 that cites nothing, approved by someone the firm gave no limit: the
    policy parks it again, and `positive-amount` refuses it besides."""
    policy = refunding(chain(GRANT), threshold=-1)
    found = policy(refund(-1, None), answered(APPROVE_REFUND, "approve", "mallory"))
    assert because(found) == BEYOND_THE_APPROVERS


class Untouched:
    """A world these tasks must not reach."""

    def run(self, op: Any) -> Any:
        raise AssertionError("the credit reached the world", op)


def test_a_credit_waits_for_the_owner_and_lands_on_her_approval(sqlite_app):
    """The paper's $12,000 credit behind the paper's policy: the claims agent's own
    approval parks it again, and Alice's lands it."""
    app: SqliteApp = sqlite_app(":memory:")
    gate = govern(
        credit_policy({ALICE: 5_000_000}),
        gate="firm",
        run_id="run-1",
        announce=announced,
        decided=decided,
    )
    filed = Claim(
        customer=PAPER.customer,
        service=PAPER.service,
        period=OUTAGE.period,
        invoice="INV-BOB-2026-09",
        channel="deduction",
        claimed=3_000_000,
    )

    def program() -> Effect[Any]:
        return admitted(filed, ENTITLED, "acct:bob-operating", AGENT, "run-1", attempts=4)

    def task(params: dict[str, Any], ctx: Any) -> Any:
        ledger = SqliteLedger(app.conn, str(ctx.task_id), app.write_lock)
        handler = DurableHandler(ctx, Untouched(), ledger=ledger, op_layers=(gate,))
        return handler.run(program)

    app.register_task("admit")(task)
    spawned = app.spawn("admit", {})
    for approver in (AGENT, ALICE):
        app.run_until_result(spawned)
        (park,) = app.parked()
        effect = bindings(sqlite_payloads(app.conn, str(spawned)), park.wake_event)
        approval = {"decision": "approve", "effect": effect[APPROVE_CREDIT]}
        answer(app, park, {"answers": {APPROVE_CREDIT: approval}}, by=Segment(approver))
    done = app.run_until_result(spawned)
    assert done is not None
    assert done.state == "completed", done
    assert Credit.model_validate(done.result).amount == 1_200_000
    found = app.conn.execute("SELECT payload FROM ledger WHERE kind = ?", (CREDIT,))
    assert [json.loads(row[0])["amount"] for row in found] == [1_200_000]


def ledger_chain(app: SqliteApp) -> Callable[[str, int], Delegation | None]:
    """The host's reader of a delegation chain on the engine's ledger."""

    def committed(id: str, revision: int) -> Delegation | None:
        rows = app.conn.execute("SELECT payload FROM ledger WHERE kind = ?", (DELEGATION,))
        for (payload,) in rows:
            held = json.loads(payload)
            if (held["id"], held["revision"]) == (id, revision):
                fields = Delegation.model_fields
                return Delegation.model_validate({k: v for k, v in held.items() if k in fields})
        return None

    return committed


@pytest.mark.parametrize("draws", [True, False], ids=["a-drawn-use", "a-fabricated-use"])
def test_a_refund_lands_unasked_only_on_a_use_the_chain_holds(draws, sqlite_app):
    """The workflow issues the grant, draws its use or fabricates one, and records the refund
    behind the gate: the drawn use lands it unasked, the fabricated one is asked."""
    app: SqliteApp = sqlite_app(":memory:")
    gate = govern(
        refund_policy(REFUND, {ALICE: 5_000_000}, ledger_chain(app), threshold=2001),
        positive(frozenset({REFUND})),
        gate="firm",
        run_id="run-1",
        announce=announced,
        decided=decided,
    )

    def program() -> Effect[Any]:
        yield from issued(GRANT.id, AGENT, ALICE, GRANT.limit, GRANT.expires, GRANT.note)
        if draws:
            use = yield from drawn(GRANT.id, AGENT, SALE, 2000, ON, draws=4)
        else:
            use = used()
        assert isinstance(use, Delegation)
        return (yield from claim_ledger(refund(2000, use).row))

    def task(params: dict[str, Any], ctx: Any) -> Any:
        ledger = SqliteLedger(app.conn, str(ctx.task_id), app.write_lock)
        handler = DurableHandler(ctx, Untouched(), ledger=ledger, op_layers=(gate,))
        return handler.run(program)

    app.register_task("refund")(task)
    done = app.run_until_result(app.spawn("refund", {}))
    assert done is not None
    assert (done.state, len(app.parked())) == (("completed", 0) if draws else ("waiting", 1))
    found = app.conn.execute("SELECT payload FROM ledger WHERE kind = ?", (REFUND,))
    assert [json.loads(row[0])["amount"] for row in found] == ([2000] if draws else [])
