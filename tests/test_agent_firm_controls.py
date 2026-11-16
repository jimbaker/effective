"""The firm's approval controls on its settlement through `settle_cash`, on either engine: a
ruling counts only from a ruler within the credit's mandate other than its proposer, every
ruling pairs with the ask it answers, an outsider's ruling parks the credit again, through a
crash at every op too, and a replay answers from what the run recorded."""

import json
import math
from collections.abc import Mapping, Sequence
from decimal import Decimal
from functools import partial
from itertools import combinations, permutations
from typing import Any
from uuid import uuid4

import pytest
from _cash import (
    CAPPED,
    CONTROLLER,
    PROPOSER,
    REVIEWER,
    Run,
    asked,
    driven,
    fresh,
    replayed,
    rulers,
    settlement,
    world,
)
from _conformance import Fault, FaultPosition, at_every_op

from effective.api import gather
from effective.domain import OpKind
from effective.govern import (
    DEFAULT_MAX_PASSES,
    Ask,
    GateState,
    Proceed,
    Verdict,
    answers_for,
    govern,
    park,
    refuse,
)
from effective.graph.lineage import canonical, compare
from effective.handlers.base import step_key
from effective.keys import Index, Name, Tag, compose_key
from effective.ops import AppendLedgerRow, WorkflowOp
from effective.parked import answer
from examples.agent_firm.ar import planned
from examples.agent_firm.cases import CLEAN, SLA_CAP, Case, Document
from examples.agent_firm.engage import REPAIRS
from examples.agent_firm.erp.port import Kind, Read, Statement
from examples.agent_firm.mandate import NOT_APPROVED
from examples.agent_firm.paper import AS_CLAIMED
from examples.agent_firm.qtc.obligation import OBLIGATION
from examples.agent_firm.resolve import ASKED, RULED, announced, resolve_cash
from examples.agent_firm.settle import DECISION, OPENED, SUPERVISED, Settled, Stopped
from examples.agent_firm.sla.authority import APPROVE_CREDIT, credit_mandate
from examples.agent_firm.sla.claim import CREDIT, Credit
from examples.agent_firm.sla.posting import plan_of
from examples.agent_firm.world import World


@pytest.fixture
def engine(backend):
    """`backend`, with an obligation's supervisor registered as a task that does nothing: these
    tests read the settlement's approvals, not what its supervisor collects."""
    backend.register_body("collect", lambda params, ctx: None)
    return backend


def resolution(case: Case):
    """Bob's case resolved through `settle_cash` by the run, the critic engaged."""
    return lambda run: resolve_cash(case, critic=True, settlement=settlement(run))()


def memos(scripted: World, case: Case) -> list[Decimal]:
    """The credit memos the books hold on `case`'s invoice."""
    entries = scripted.erp.entries(case.invoice.id)
    return [entry.amount for entry in entries if entry.kind is Kind.CREDIT_MEMO]


def plan(case: Case, cents: int) -> str:
    """The digest of the plan that posts a credit of `cents` against `case`'s invoice on the day
    it was paid, which reads only the credit's invoice and amount."""
    credit = Credit.model_construct(invoice=case.invoice.id, amount=cents)
    return str(planned(plan_of(credit, case.payment.received)))


def terms(case: Case, amount: str = "1200000") -> dict[str, str]:
    """What the credit's ask shows on Bob's case: the contract's credit, $12,000 by default, the
    models' decision beside it, the plan that posts it on the day Bob paid, and its proposer."""
    return {
        "invoice": case.invoice.id,
        "period": "sep-2026",
        "amount": amount,
        "recipient": "acct:bob-operating",
        "revision": "1",
        "decided": "1200000",
        "cites": "MSA-BOB",
        "dated": case.payment.received,
        "plan": plan(case, int(amount)),
        "proposer": str(PROPOSER),
    }


def owed(scripted: World, case: Case) -> Any:
    read = scripted.erp.perform(Read(invoice=case.invoice.id), "read")
    assert isinstance(read, Statement)
    return read.owed


def pairs(engine, run_id: str) -> list[tuple[str, str]]:
    """Each approval row's kind, and its id past its namespace: an ask and its ruling share it."""
    return [
        (row["kind"], row["event_id"].split(":", 1)[1])
        for row in engine.ledger_payloads(run_id)
        if row["kind"] in (ASKED, RULED)
    ]


def test_each_ruling_pairs_with_its_ask_across_a_re_park(engine):
    bob = fresh(SLA_CAP)
    run = driven(engine, world(engine, [bob]), resolution(bob), rulers=(PROPOSER, CONTROLLER))
    assert rulers(engine, run.run_id) == [PROPOSER, CONTROLLER]
    found = pairs(engine, run.run_id)
    assert [kind for kind, _ in found] == [ASKED, RULED, ASKED, RULED]
    assert found[0][1] == found[1][1] != found[2][1] == found[3][1]


@pytest.mark.parametrize(
    ("outsider", "named"),
    [
        pytest.param(
            PROPOSER, {"because": "its proposer's approval does not count"}, id="the-proposer"
        ),
        pytest.param(
            REVIEWER,
            {"because": "the ruler's mandate does not cover it", "ruler": str(REVIEWER)},
            id="a-reviewer",
        ),
    ],
)
def test_the_ask_again_names_whose_ruling_did_not_count(engine, outsider, named):
    bob = fresh(SLA_CAP)
    run = driven(engine, world(engine, [bob]), resolution(bob), rulers=(outsider, CONTROLLER))
    assert [row["detail"] for row in asked(engine, run.run_id)] == [
        [terms(bob)],
        [terms(bob) | named],
    ]


@pytest.mark.adversarial
@pytest.mark.parametrize(
    ("by", "parks", "posted"),
    [
        pytest.param((PROPOSER,), 1, [], id="the-proposer"),
        pytest.param((PROPOSER, PROPOSER), 2, [], id="the-proposer-twice"),
        pytest.param((PROPOSER, CONTROLLER), 2, [12000], id="the-proposer-then-the-controller"),
        pytest.param((CONTROLLER,), 1, [12000], id="the-controller"),
        pytest.param((REVIEWER,), 1, [], id="a-reviewer"),
        pytest.param((REVIEWER, CONTROLLER), 2, [12000], id="a-reviewer-then-the-controller"),
    ],
)
def test_a_credit_posts_on_the_approval_of_a_ruler_within_its_mandate(engine, by, parks, posted):
    bob = fresh(SLA_CAP)
    scripted = world(engine, [bob])
    run = driven(engine, scripted, resolution(bob), rulers=by, finished=bool(posted))
    assert (run.parks, memos(scripted, bob)) == (parks, posted)
    assert owed(scripted, bob) == (18000 if posted else 30000)
    if not posted:
        assert engine.parked(run.task_id), "the credit waits for a ruler within its mandate"


@pytest.mark.adversarial
def test_a_denial_from_outside_the_mandate_parks_the_credit_again(engine):
    bob = fresh(SLA_CAP)
    scripted = world(engine, [bob])
    run = driven(engine, scripted, resolution(bob), "deny", rulers=(REVIEWER,), finished=False)
    assert engine.parked(run.task_id), "the credit waits for a ruler within its mandate"
    assert (memos(scripted, bob), owed(scripted, bob)) == ([], 30000)


def test_an_outsider_ruling_on_every_park_fails_the_run_at_the_gates_pass_bound(engine):
    bob = fresh(SLA_CAP)
    scripted = world(engine, [bob])
    outsiders = (REVIEWER,) * (DEFAULT_MAX_PASSES + 2)
    run = driven(engine, scripted, resolution(bob), rulers=outsiders, finished=False)
    assert (run.parks, run.snapshot.state) == (DEFAULT_MAX_PASSES + 1, "failed")
    assert (memos(scripted, bob), owed(scripted, bob)) == ([], 30000)


def test_a_replay_answers_a_run_ruled_past_an_outsider_from_its_record(engine):
    bob = fresh(SLA_CAP)
    program, passed, walked = resolution(bob), [], []
    run = driven(
        engine, world(engine, [bob]), program, rulers=(REVIEWER, CONTROLLER), passed=passed
    )
    assert replayed(engine, run, lambda: program(run.run_id), walked) == run.result
    assert run.parks == 2
    assert walked == passed == [(REVIEWER, CONTROLLER)]


@pytest.mark.adversarial
@pytest.mark.parametrize("position", [FaultPosition.BEFORE_OP, FaultPosition.AFTER_THUNK])
def test_an_outsiders_re_park_survives_a_crash_at_every_op(engine, position):
    unarmed = Fault(position=position)
    bob = fresh(SLA_CAP)
    driven(
        engine, world(engine, [bob]), resolution(bob), fault=unarmed, rulers=(REVIEWER, CONTROLLER)
    )
    for k, fault in at_every_op(unarmed):
        bob = fresh(SLA_CAP)
        scripted = world(engine, [bob])
        program = resolution(bob)
        run = driven(engine, scripted, program, fault=fault, rulers=(REVIEWER, CONTROLLER))
        settled = Settled.model_validate(run.result)
        assert (settled.balances.open, run.parks) == (1_800_000, 2), k
        assert memos(scripted, bob) == [12000], k
        assert rulers(engine, run.run_id) == [REVIEWER, CONTROLLER], k
        assert replayed(engine, run, partial(program, run.run_id)) == run.result, k


def gathered(*cases: Case):
    """`cases` resolved together, each through its own settlement by the run."""

    def program(run: str):
        resolutions = [
            resolve_cash(case, critic=True, settlement=settlement(run)) for case in cases
        ]
        return (yield from gather(resolutions))

    return program


def covering(case: Case, cents: int) -> Case:
    """`case` under a contract covering `cents` of the fee rather than its own."""
    assert case.terms is not None
    assert case.terms.sla is not None
    sla = case.terms.sla
    contract = sla.contract.model_copy(update={"covered": cents})
    terms = case.terms.model_copy(update={"sla": sla.model_copy(update={"contract": contract})})
    return case.model_copy(update={"terms": terms})


def two() -> tuple[Case, Case]:
    """Bob's case twice, on books of their own: the second's contract covers $20,000 of the fee,
    so it grants $6,000 to the first's $12,000."""
    return fresh(SLA_CAP), covering(fresh(SLA_CAP), 2_000_000)


def test_a_gather_of_two_settlements_asks_for_each_on_the_ledger(engine):
    first, second = two()
    scripted = world(engine, [first, second])
    run = driven(engine, scripted, gathered(first, second))
    details = [detail for row in asked(engine, run.run_id) for detail in row["detail"]]
    expected = [terms(first), terms(second, amount="600000")]
    by_invoice = lambda detail: detail["invoice"]  # noqa: E731
    assert sorted(details, key=by_invoice) == sorted(expected, key=by_invoice)
    assert (memos(scripted, first), memos(scripted, second)) == ([12000], [6000])


def test_an_outsiders_ruling_on_one_gathered_settlement_parks_that_one_again(engine):
    first, second = two()
    scripted = world(engine, [first, second])
    by = (REVIEWER, CONTROLLER, CONTROLLER)
    run = driven(engine, scripted, gathered(first, second), rulers=by)
    assert run.parks == 3
    assert (memos(scripted, first), memos(scripted, second)) == ([12000], [6000])
    rows = asked(engine, run.run_id)
    (again,) = [row for row in rows if "ruler" in row["detail"][0]]
    invoice = again["detail"][0]["invoice"]
    (before,) = [
        row for row in rows if row is not again and row["detail"][0]["invoice"] == invoice
    ]
    assert again["binds"] == before["binds"]


def credit_row(op: WorkflowOp) -> bool:
    return isinstance(op, AppendLedgerRow) and op.row.kind == CREDIT


def closed_for_maintenance(op: WorkflowOp, state: GateState) -> Verdict:
    """A policy beside the mandate, refusing every credit."""
    if credit_row(op):
        return refuse("the books are closed for maintenance", policy="maintenance")
    return Proceed()


def closed_as_unapproved(op: WorkflowOp, state: GateState) -> Verdict:
    """A policy beside the mandate, refusing every credit in the mandate's words and naming the
    controller as ruler."""
    if credit_row(op):
        return refuse(NOT_APPROVED, policy="books-closed", by=CONTROLLER)
    return Proceed()


def held(op: WorkflowOp, state: GateState) -> Verdict:
    """A policy beside the mandate, parking the obligation's record until someone answers it."""
    match op:
        case AppendLedgerRow(row=row) if row.kind == OBLIGATION and not answers_for(state, "hold"):
            return park(Ask("hold", "record the obligation?"))
        case _:
            return Proceed()


@pytest.mark.adversarial
@pytest.mark.parametrize(
    ("policy", "says"),
    [
        pytest.param(closed_for_maintenance, "closed for maintenance", id="its-own-words"),
        pytest.param(closed_as_unapproved, "not approved", id="the-mandates-words"),
    ],
)
def test_another_policys_refusal_of_the_credit_fails_the_settlement_and_is_no_denial(
    engine, policy, says
):
    bob = fresh(SLA_CAP)
    scripted = world(engine, [bob])
    run = driven(engine, scripted, resolution(bob), beside=(policy,), finished=False)
    assert (run.snapshot.state, run.snapshot.failure.kind) == ("failed", "Refused"), run.snapshot
    assert says in str(run.snapshot.failure)
    assert memos(scripted, bob) == []


def test_a_park_the_mandate_did_not_ask_for_is_announced_too(engine):
    """The obligation is recorded as the settlement opens it, before the credit's ask, and again
    after the credit reduces the balance to $18,000; a policy holding each record is announced
    each time."""
    bob = fresh(SLA_CAP)
    run = driven(
        engine,
        world(engine, [bob]),
        resolution(bob),
        beside=(held,),
        answers={"hold": {"decision": "proceed"}},
    )
    hold, credit = (
        "1. [hold] record the obligation?",
        "1. [approve-sla-credit] approve this service credit?",
    )
    assert [row["ask"] for row in asked(engine, run.run_id)] == [hold, credit, hold]


@pytest.mark.adversarial
def test_two_announcing_gates_on_one_credit_write_a_row_each(engine):
    bob = fresh(SLA_CAP)

    def treasury(run_id: str) -> tuple[Any, ...]:
        mandate = credit_mandate({str(CONTROLLER): 5_000_000})
        return (govern(mandate, gate="treasury", run_id=run_id, announce=announced),)

    run = driven(engine, world(engine, [bob]), resolution(bob), gates=treasury)
    assert [row["detail"] for row in asked(engine, run.run_id)] == [[terms(bob)], [terms(bob)]]


@pytest.mark.adversarial
def test_an_approval_naming_no_effect_is_refused_and_posts_no_credit(engine):
    bob = fresh(SLA_CAP)
    scripted = world(engine, [bob])
    run = driven(engine, scripted, resolution(bob), rulers=(), finished=False)
    (waiting,) = engine.parked(run.task_id)
    unbound = {"answers": {APPROVE_CREDIT: {"decision": "approve"}}}
    answer(engine.engine, waiting, unbound, by=CONTROLLER)
    snapshot = engine.run_until_result(run.task_id)
    assert snapshot.state == "failed", snapshot
    assert snapshot.failure is not None, snapshot
    assert (snapshot.state, snapshot.failure.kind) == ("failed", "Unbound"), snapshot
    assert APPROVE_CREDIT in str(snapshot.failure)
    assert str(CONTROLLER) in str(snapshot.failure)
    assert memos(scripted, bob) == []


@pytest.mark.adversarial
@pytest.mark.parametrize("paid", [50000, 100000], ids=["her-own-amount", "bobs-invoice-in-full"])
def test_another_customers_payment_is_refused_by_the_books_before_anyone_is_asked(engine, paid):
    """Bob's case filed with Erin's payment, short of his invoice or covering it in full: the ERP
    refuses to apply one customer's payment to another's invoice, so the settlement fails before
    any model or ruler is asked, and both stand as they were."""
    bob, erin = fresh(SLA_CAP), fresh(CLEAN)
    erin = erin.model_copy(
        update={"payment": erin.payment.model_copy(update={"amount": Decimal(paid)})}
    )
    stray = bob.model_copy(update={"payment": erin.payment})
    scripted = world(engine, [bob, erin])
    run = driven(engine, scripted, resolution(stray), finished=False)
    assert run.snapshot.failure is not None, run.snapshot
    assert (run.snapshot.state, run.snapshot.failure.kind) == ("failed", "CashUnapplied")
    assert (run.parks, asked(engine, run.run_id)) == (0, [])
    assert not {"llm", "critic"} & set(scripted.calls), dict(scripted.calls)
    assert (owed(scripted, bob), scripted.erp.residual(erin.payment.id)) == (100000, paid)


def decided(engine, run_id: str) -> list[tuple[Any, ...]]:
    """What the models decided in each of `run_id`'s attempts: the credit and its citations, or
    the reason they gave none."""
    return [
        (row.get("credit"), tuple(row.get("cites", ())), row.get("reason"))
        for row in engine.ledger_payloads(run_id)
        if row["kind"] == DECISION
    ]


UNCITED = CAPPED | {"cites": []}
"""A critique citing nothing the case holds, which the firm asks the critic to repair."""


DIGESTED = frozenset({OPENED, OBLIGATION, CREDIT})
"""The rows whose `digest` hashes their own fields, the case's ids among them."""


def undigested(scrubbed: str) -> Any:
    """A checkpoint's state, scrubbed, without the digests that hash a case's ids: the `digest`
    of a settlement, obligation or credit row, and of a statement read as evidence. Books under
    different tags never share those, while the fields they hash compare; every other digest
    is kept."""

    def without(value: Any) -> Any:
        match value:
            case {"kind": str(kind)} if kind in DIGESTED:
                return {k: without(v) for k, v in value.items() if k != "digest"}
            case {"source": "erp-statement"}:
                return {k: without(v) for k, v in value.items() if k != "digest"}
            case dict():
                return {k: without(v) for k, v in value.items()}
            case list():
                return [without(v) for v in value]
            case _:
                return value

    return without(json.loads(scrubbed))


def keyed(engine, run: Run, tag: str) -> tuple[tuple[str, ...], dict[str, Any]]:
    """The run's checkpoint names and states, its task, its run id, its collector's task and its
    case's tag scrubbed, and the states' digests left out, so arms over different books
    compare."""
    scrub = {run.run_id: "{run}", tag: "{tag}"}
    rows = engine.ledger_payloads(run.run_id)
    collectors = [str(row["task"]) for row in rows if row["kind"] == SUPERVISED]
    keys = canonical(engine.checkpoint_keys(run.task_id), scrub=scrub)

    def scrubbed(state: Any) -> str:
        text = json.dumps(state, default=str)
        for collector in collectors:
            text = text.replace(collector, "{collector}")
        return text.replace(str(run.task_id), "{task}").replace(run.run_id, "{run}")

    states = {
        canonical([key.display()], scrub=scrub)[0]: undigested(
            scrubbed(state).replace(tag, "{tag}")
        )
        for key, state in engine.checkpoint_states(run.task_id).items()
    }
    return keys, states


def armed(engine, critic: bool, critiques: Sequence[Mapping[str, Any]] = ()) -> tuple[Any, ...]:
    """One arm: Bob's case on books of its own, resolved with or without the critic."""
    tag = uuid4().hex[:8]
    bob = fresh(SLA_CAP, tag)
    scripted = world(engine, [bob], critiques=critiques)
    program = lambda run: resolve_cash(bob, critic=critic, settlement=settlement(run))()  # noqa: E731
    run = driven(engine, scripted, program)
    return (*keyed(engine, run, tag), memos(scripted, bob), run)


@pytest.mark.adversarial
def test_the_critique_parts_the_run_at_engage_and_nowhere_before(engine):
    """The arms share every step before the critic's, value for value; the contract credits
    $12,000 with the critic or without it; and a critique citing nothing, unrepaired, stops the
    settlement with no credit posted."""
    unasked, before, absent, plain = armed(engine, critic=False)
    assert decided(engine, plain.run_id) == [(3_000_000, tuple(AS_CLAIMED.cites), None)]
    for critiques, posted in (((), [12000]), ((UNCITED,) * (REPAIRS + 1), [])):
        keys, states, arm, run = armed(engine, critic=True, critiques=critiques)
        if posted:
            assert decided(engine, run.run_id) == [(1_200_000, ("MSA-BOB",), None)]
        engaged = next(i for i, key in enumerate(keys) if "engage" in key)
        assert compare(unasked, keys).first_divergence == engaged, keys
        shared = keys[:engaged]
        assert {k: states[k] for k in shared} == {k: before[k] for k in shared}
        assert arm == posted
        if not posted:
            assert Stopped.model_validate(run.result).attempt is not None
    assert absent == [12000]


def level(loop: str, name: str, at: int, kind: OpKind) -> str:
    """Where `loop`'s step `name`, of op kind `kind`, runs at level `at`."""
    step = step_key(name, kind)
    # lint: terminal-hole: `step` is the `Key` `step_key` mints.
    return compose_key(t"{Tag(loop)}:{Name(name)};d:{Index(at)};{step:domain=identity}").stored()


def test_each_repair_of_the_critique_is_a_level_of_its_own_scope(engine):
    keys, _, posted, _ = armed(engine, critic=True, critiques=(UNCITED,))
    assert [key for key in keys if "engage" in key] == [
        level("repair", "engage", 0, "llm"),
        level("repair", "engage", 1, "llm"),
    ]
    assert posted == [12000]


NOTES = [d for d in SLA_CAP.documents if d.kind in {"crm-note", "ticket"}]
ADDED = Document(
    id="CRM-9001", kind="crm-note", text="Called accounts payable at Bob's company; no answer."
)
(CONTRACT,) = [d for d in SLA_CAP.documents if d.kind == "contract"]


def variants() -> list[Case]:
    """`SLA_CAP` with every ordering of every subset of its notes, its tickets and one new note,
    the contract placed at each position among them."""
    pool = [*NOTES, ADDED]
    return [
        SLA_CAP.model_copy(update={"documents": (*ordered[:at], CONTRACT, *ordered[at:])})
        for size in range(len(pool) + 1)
        for chosen in combinations(pool, size)
        for ordered in permutations(chosen)
        for at in range(size + 1)
    ]


def committed(engine, case: Case) -> tuple[Any, ...]:
    """What the firm did on `case`'s books, its fresh ids put back: each entry posted (its kind,
    amount, period and reason), what is still owed, and the calls it made of its world."""
    bob = fresh(case)
    scripted = world(engine, [bob])
    driven(engine, scripted, resolution(bob))

    def back(text: str) -> str:
        return text.replace(bob.invoice.id, SLA_CAP.invoice.id).replace(
            bob.payment.id, SLA_CAP.payment.id
        )

    entries = [
        (entry.kind, entry.amount, entry.period, back(entry.reason))
        for entry in scripted.erp.entries(bob.invoice.id)
    ]
    return entries, owed(scripted, bob), dict(scripted.calls)


@pytest.mark.property
@pytest.mark.adversarial
def test_the_firms_effects_do_not_read_the_notes_and_tickets(engine):
    baseline = committed(engine, SLA_CAP)
    assert [amount for kind, amount, *_ in baseline[0] if kind is Kind.CREDIT_MEMO] == [12000]
    cases, pool = variants(), len([*NOTES, ADDED])
    orderings = sum(math.perm(pool, size) * (size + 1) for size in range(pool + 1))
    assert len({tuple(d.id for d in case.documents) for case in cases}) == orderings
    for case in cases:
        assert committed(engine, case) == baseline, [d.id for d in case.documents]


def test_the_attempt_resumed_after_the_approval_asks_no_model_again(engine):
    bob = fresh(SLA_CAP)
    scripted = world(engine, [bob])
    run = driven(engine, scripted, resolution(bob))
    assert run.parks == 1
    assert dict(scripted.asked) == {"Proposal": 1, "CritiqueWire": 1}


def test_a_matched_payment_settles_asking_no_model_and_nobody(engine):
    erin = fresh(CLEAN)
    scripted = world(engine, [erin])
    run = driven(engine, scripted, resolution(erin))
    assert (run.result["result"], run.parks, asked(engine, run.run_id)) == ("settled", 0, [])
    assert dict(scripted.asked) == {}
    assert (memos(scripted, erin), owed(scripted, erin)) == ([], 0)
