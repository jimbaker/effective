"""The AR firm's passes over its cases, read from each settlement's records, on both engines.
A settlement's records are keyed by its invoice and a credit's chain by its customer, so each
scenario settles cases of its own (`fresh`): its runs share them, and no other test's do.

| a case's settlement, before the pass   | what holds                                        |
|----------------------------------------|---------------------------------------------------|
| not opened                             | the pass settles it, closed with its obligation   |
| ended                                  | the pass reads the ending, calling nothing        |
| not opened, the invoice paid           | the pass closes it, asking no model               |
| denied, and the invoice paid since     | still denied: the records come before the books   |
| no usable decision                     | open, stopped; the next pass asks again           |
| the credit denied                      | open, denied, ended, with what the invoice owes   |
| an attempt another run holds           | open, in flight, calling no model and no ERP      |
| its credit's posting undone            | open, unposted; the next pass posts the same one  |
| its credit's posting another run holds | open, in flight, opening no attempt               |
| its chain held by other runs           | open, contended, until the bound ends it          |
| its period already credited            | closed, crediting nothing more                    |
| replayed                               | the pass reads what the run read                  |

| the firm over its books              | what holds                                              |
|--------------------------------------|---------------------------------------------------------|
| the canonical cases                  | settled in two passes, Bob's $18,000 left with AR       |
| a case stopped once                  | settled on the next pass                                |
| a case stopped at every attempt      | open, stopped, ended: the firm's dissent                |
| a case contended at every attempt    | open, contended, ended: the firm's dissent              |
| a case denied beside settling ones   | open, denied, and its siblings settle                   |
| a budget of one pass                 | `Unconverged`, holding that pass                        |
| a posting undone every pass          | `Unconverged`: the credit can still be posted           |

A second run of a converged firm credits nothing again and asks nobody; two runs of one case
gathered, in every schedule within one switch, and one run crashed at every op, each leave the
books as one run does.
"""

from collections import Counter
from collections.abc import Callable, Generator, Sequence
from decimal import Decimal
from functools import partial
from typing import Any
from uuid import uuid4

import pytest
from _cash import (
    driven,
    fresh,
    proposed,
    replayed,
    settlement,
    world,
)
from _conformance import Fault, FaultPosition
from _sweeps import crash_points
from _turns import Turns, gather_branches, schedules

from effective.api import Effect, claim_ledger, gather
from effective.combinators import Converged, Settled, Unconverged
from effective.layers import op_layer
from effective.ops import AppendLedgerRow, LedgerRow, WorkflowOp
from examples.agentfirm import settle as settle_module
from examples.agentfirm.cases import CASES, SLA_CAP, Case
from examples.agentfirm.engage import REPAIRS
from examples.agentfirm.erp.port import Apply
from examples.agentfirm.erp.scripted import ScriptedOdoo
from examples.agentfirm.firm import PASSES, Books, Closed, Last, Open, TwoCases, advance, firm
from examples.agentfirm.paper import AS_CLAIMED
from examples.agentfirm.qtc.obligation import State
from examples.agentfirm.settle import request_of
from examples.agentfirm.sla import posting
from examples.agentfirm.sla.claim import CREDIT, Credit, credit_of
from examples.agentfirm.world import World

BEYOND = AS_CLAIMED.model_copy(update={"credit": Decimal(40000)})
"""A proposal the shortfall cannot absorb, which the channel refuses."""
NOTHING = AS_CLAIMED.model_copy(update={"credit": Decimal(0)})
"""A proposal any shortfall absorbs."""


def canonical() -> list[Case]:
    """The canonical cases, fresh, under one tag."""
    tag = uuid4().hex[:8]
    return [fresh(case, tag) for case in CASES.values()]


@pytest.fixture
def engine(backend):
    """`backend`, with an obligation's supervisor registered as a task that does nothing: these
    suites read what the firm records, not what its supervisors collect."""
    backend.register_body("collect", lambda params, ctx: None)
    return backend


def advanced(
    case: Case, *, bound: int = 3, attempts: int = 4, critic: bool = True
) -> Callable[[str], Effect[Open | Closed]]:
    return lambda run: advance(case, critic=critic, settlement=settlement(run, bound, attempts))


def read(result: dict[str, Any]) -> Open | Closed:
    return Open.model_validate(result) if "last" in result else Closed.model_validate(result)


def calls(world: World, before: Counter[str]) -> Counter[str]:
    return world.calls - before


def credit_on(backend, case: Case, revision: int = 1) -> Credit | None:
    """The credit `case`'s chain holds at `revision`, if any."""
    assert case.terms is not None
    assert case.terms.sla is not None
    contract, period = case.terms.sla.contract, case.terms.sla.telemetry.period
    row = backend.ledger_read(credit_of(contract.customer, contract.service, period, revision))
    if row is None:
        return None
    return Credit.model_validate({k: v for k, v in row.items() if k in Credit.model_fields})


def test_a_case_not_opened_settles_in_one_pass_and_closes_with_its_obligation(engine):
    bob = fresh(SLA_CAP)
    scripted = world(engine, [bob])
    run = driven(engine, scripted, advanced(bob))
    closed = read(run.result)
    assert isinstance(closed, Closed)
    assert closed.collector is not None
    assert closed.model_dump(exclude={"collector"}) == {
        "case": bob.invoice.id,
        "attempt": 0,
        "revision": 1,
        "generation": 0,
        "obligation": State.OPEN,
        "owed": 1_800_000,
    }
    assert (run.parks, scripted.erp.residual(bob.invoice.id)) == (1, Decimal(18000))


def test_a_pass_over_an_ended_settlement_reads_its_ending_calling_nothing(engine):
    bob = fresh(SLA_CAP)
    scripted = world(engine, [bob])
    first = read(driven(engine, scripted, advanced(bob)).result)
    before = Counter(scripted.calls)
    again = driven(engine, scripted, advanced(bob))
    assert (read(again.result), again.parks, calls(scripted, before)) == (first, 0, Counter())


def paid_elsewhere(odoo: ScriptedOdoo, case: Case, applied: tuple[str, ...]) -> None:
    """The rest of `case`'s invoice paid by another payment, and each of `applied` applied."""
    customer = odoo.moves[odoo.documents[case.invoice.id]].partner
    rest = odoo.posted(
        "entry", customer, case.payment.received, f"{case.payment.id}-rest", case.gap
    )
    for entry in (*applied, str(rest)):
        odoo.erp().perform(Apply(entry=entry, invoice=case.invoice.id), f"paid by {entry}")


def test_a_case_whose_invoice_was_paid_closes_asking_no_model(engine):
    bob = fresh(SLA_CAP)
    odoo = ScriptedOdoo.seeded([bob])
    paid_elsewhere(odoo, bob, (bob.payment.id,))
    scripted = world(engine, [bob], odoo=odoo)
    closed = read(driven(engine, scripted, advanced(bob)).result)
    assert closed == Closed(
        case=bob.invoice.id, attempt=None, obligation=None, owed=0, collector=None
    )
    assert scripted.asked == Counter()


def test_a_settlement_its_records_hold_comes_before_an_invoice_paid_since(engine):
    bob = fresh(SLA_CAP)
    odoo = ScriptedOdoo.seeded([bob])
    scripted = world(engine, [bob], odoo=odoo)
    denied = read(driven(engine, scripted, advanced(bob), "reject").result)
    paid_elsewhere(odoo, bob, ())
    again = read(driven(engine, scripted, advanced(bob)).result)
    assert isinstance(denied, Open)
    assert (again, denied.last) == (denied, Last.DENIED)


def test_a_case_with_no_usable_decision_stays_open_and_the_next_pass_asks_again(engine):
    bob = fresh(SLA_CAP)
    scripted = world(engine, [bob], proposed(*[BEYOND] * (1 + REPAIRS)))
    stopped = read(driven(engine, scripted, advanced(bob)).result)
    assert isinstance(stopped, Open)
    assert (stopped.last, stopped.attempt, stopped.ended) == (Last.STOPPED, 0, False)
    closed = read(driven(engine, scripted, advanced(bob)).result)
    assert isinstance(closed, Closed)
    assert closed.attempt == 1


def test_a_denied_case_is_ended_with_what_its_invoice_owes_and_the_next_pass_asks_nobody(engine):
    bob = fresh(SLA_CAP)
    scripted = world(engine, [bob])
    denied = read(driven(engine, scripted, advanced(bob), "reject").result)
    assert isinstance(denied, Open)
    assert (denied.last, denied.ended, denied.obligation, denied.owed) == (
        Last.DENIED,
        True,
        State.OPEN,
        3_000_000,
    )
    assert denied.collector is not None
    before = Counter(scripted.calls)
    again = driven(engine, scripted, advanced(bob))
    assert (read(again.result), again.parks, calls(scripted, before)) == (denied, 0, Counter())


def test_an_attempt_another_run_holds_leaves_the_case_in_flight(engine):
    bob = fresh(SLA_CAP)
    scripted = world(engine, [bob])
    request = request_of(bob, "run-0")
    held = LedgerRow(
        event_id=settle_module._attempt_key(request, 0),
        kind=settle_module.ATTEMPT,
        executor="run-0",
        token="another-run",
    )

    def holding(run: str) -> Effect[Any]:
        yield from settle_module._opened(request, settlement("run-0"))
        return (yield from claim_ledger(held))

    driven(engine, scripted, holding)
    before = Counter(scripted.calls)
    in_flight = read(driven(engine, scripted, advanced(bob)).result)
    assert isinstance(in_flight, Open)
    assert (in_flight.last, in_flight.attempt) == (Last.IN_FLIGHT, 0)
    assert {"erp", "llm", "critic"} & set(calls(scripted, before)) == set()


def test_an_undone_posting_is_posted_by_the_next_pass(engine):
    bob = fresh(SLA_CAP)
    scripted = world(engine, [bob], refused=1)
    unposted = read(driven(engine, scripted, advanced(bob)).result)
    assert isinstance(unposted, Open)
    assert (unposted.last, unposted.generation) == (Last.UNPOSTED, 0)
    closed = read(driven(engine, scripted, advanced(bob)).result)
    assert isinstance(closed, Closed)
    assert (closed.attempt, closed.revision, closed.generation) == (1, 1, 1)
    assert scripted.erp.residual(bob.invoice.id) == Decimal(18000)


def test_a_posting_another_run_holds_leaves_the_case_in_flight_opening_no_attempt(engine):
    bob = fresh(SLA_CAP)
    scripted = world(engine, [bob], refused=1)
    driven(engine, scripted, advanced(bob))
    credit = credit_on(engine, bob)
    assert credit is not None
    holder = LedgerRow(
        event_id=posting.generation_of(credit, 1),
        kind=posting.GENERATION,
        credit=credit.digest,
        generation=1,
        executor="run-0",
        token="another-invocation",
    )
    driven(engine, scripted, lambda run: claim_ledger(holder))
    match settled_as(driven(engine, scripted, firmed([bob])).result):
        case Converged(value=Books(open={**open})):
            (held,) = open.values()
            assert held is not None
            assert (held.last, held.attempt, held.revision, held.generation) == (
                Last.IN_FLIGHT,
                0,
                1,
                1,
            )
            assert held.collector is not None
        case unexpected:
            raise AssertionError(unexpected)


def contending(claims: list[str]) -> Any:
    """An op layer that, before each credit revision the run claims, claims it first as another
    run would, with a credit of nothing whose posting completed, so the run's own claim finds the
    revision held and the chain's entitlement untouched; each claim's id is kept in `claims`."""

    @op_layer
    def first(op: WorkflowOp) -> Generator[WorkflowOp, Any, Any]:
        match op:
            case AppendLedgerRow(row=row) if row.kind == CREDIT:
                claims.append(row.event_id.stored())
                fields = {k: v for k, v in row.model_dump().items() if k in Credit.model_fields}
                other = Credit.model_validate(
                    fields | {"claimant": "another-run", "amount": 0, "granted": 0}
                )
                yield AppendLedgerRow(row=other.row(), claim=True)
                ended = LedgerRow(
                    event_id=posting.ended_of(other, 0),
                    kind=posting.POSTED,
                    credit=other.digest,
                    generation=0,
                    ending="completed",
                    memo="another-memo",
                )
                yield AppendLedgerRow(row=ended, claim=True)
            case _:
                pass
        return (yield op)

    return first


def test_a_chain_other_runs_hold_is_contended_until_the_bound_ends_the_settlement(engine):
    bob, claims = fresh(SLA_CAP), []
    scripted = world(engine, [bob])
    program = advanced(bob, bound=2, attempts=1)
    first = read(driven(engine, scripted, program, inner=(contending(claims),)).result)
    last = read(driven(engine, scripted, program, inner=(contending(claims),)).result)
    assert isinstance(first, Open)
    assert isinstance(last, Open)
    assert (first.last, first.ended, last.last, last.ended, last.attempt) == (
        Last.CONTENDED,
        False,
        Last.CONTENDED,
        True,
        1,
    )
    held = list(claims)
    before = Counter(scripted.calls)
    again = driven(engine, scripted, program, inner=(contending(claims),))
    assert (read(again.result), again.parks, claims, calls(scripted, before)) == (
        last,
        0,
        held,
        Counter(),
    )


@pytest.mark.parametrize(
    ("first", "second"),
    [(Decimal(30000), Decimal(30000)), (Decimal(5000), Decimal(3000))],
    ids=["the-entitlement-granted", "a-larger-claim-granted"],
)
def test_a_deduction_for_a_period_already_credited_closes_crediting_nothing_more(
    engine, first, second
):
    tag = uuid4().hex[:8]

    def short_by(gap: Decimal, suffix: str) -> Case:
        case = fresh(SLA_CAP, tag)
        invoice = case.invoice.model_copy(update={"id": f"{case.invoice.id}-{suffix}"})
        payment = case.payment.model_copy(
            update={"id": f"{case.payment.id}-{suffix}", "amount": case.invoice.amount - gap}
        )
        return case.model_copy(update={"invoice": invoice, "payment": payment})

    one, other = short_by(first, "a"), short_by(second, "b")
    scripted = world(engine, [one, other], proposed(then=NOTHING))
    driven(engine, scripted, advanced(one, critic=False))
    closed = read(driven(engine, scripted, advanced(other, critic=False)).result)
    assert isinstance(closed, Closed)
    assert (closed.attempt, closed.revision, closed.generation) == (0, None, None)
    assert (credit_on(engine, one) is not None, credit_on(engine, other, 2)) == (True, None)


def test_a_replayed_pass_reads_what_the_run_read(engine):
    bob = fresh(SLA_CAP)
    scripted = world(engine, [bob])
    program = advanced(bob)
    run = driven(engine, scripted, program)
    replay = replayed(engine, run, lambda: program(run.run_id))
    assert read(replay) == read(run.result)


def firmed(
    cases: Sequence[Case], *, bound: int = 3, attempts: int = 4, budget: int = PASSES
) -> Callable[[str], Effect[Settled[Books]]]:
    books = f"books-{uuid4().hex[:12]}"
    return lambda run: firm(
        books,
        list(cases),
        critic=True,
        settlement=settlement(run, bound, attempts),
        budget=budget,
    )


def settled_as(result: Any) -> Settled[Books]:
    match result:
        case {"value": value, "cause": cause}:
            return Unconverged(Books.model_validate(value), cause)
        case {"value": value}:
            return Converged(Books.model_validate(value))
        case unexpected:
            raise AssertionError(unexpected)


def owed(world: World, cases: Sequence[Case]) -> dict[str, Decimal]:
    return {case.name: world.erp.residual(case.invoice.id) for case in cases}


def test_the_firm_settles_the_canonical_cases_in_two_passes(engine):
    cases = canonical()
    scripted = world(engine, cases)
    run = driven(engine, scripted, firmed(cases))
    match settled_as(run.result):
        case Converged(value=Books(passes=2, open={}, closed=closed)):
            assert {id: (c.obligation, c.owed) for id, c in closed.items()} == {
                cases[0].invoice.id: (State.OPEN, 1_800_000),
                cases[1].invoice.id: (State.DISCHARGED, 0),
                cases[2].invoice.id: (State.DISCHARGED, 0),
            }
        case unexpected:
            raise AssertionError(unexpected)
    assert owed(scripted, cases) == {"sla-cap": 18000, "clean": 0, "discount": 0}
    assert run.parks == 1


def test_a_case_stopped_once_settles_on_the_next_pass(engine):
    cases = canonical()
    scripted = world(engine, cases, proposed(*[BEYOND] * (1 + REPAIRS)))
    settled = settled_as(driven(engine, scripted, firmed(cases)).result)
    assert (settled.value.passes, settled.value.open) == (3, {})


def test_a_case_stopped_at_every_attempt_ends_as_the_firms_dissent(engine):
    cases = canonical()
    scripted = world(engine, cases, proposed(*[BEYOND] * 2 * (1 + REPAIRS)))
    settled = settled_as(driven(engine, scripted, firmed(cases, bound=2)).result)
    assert isinstance(settled, Converged)
    (stopped,) = settled.value.open.values()
    assert stopped is not None
    assert (stopped.last, stopped.attempt, stopped.ended) == (Last.STOPPED, 1, True)
    assert owed(scripted, cases) == {"sla-cap": 30000, "clean": 0, "discount": 0}


def test_a_case_contended_at_every_attempt_ends_as_the_firms_dissent(engine):
    bob, claims = fresh(SLA_CAP), []
    scripted = world(engine, [bob])
    run = driven(engine, scripted, firmed([bob], bound=2, attempts=1), inner=(contending(claims),))
    settled = settled_as(run.result)
    assert isinstance(settled, Converged)
    (contended,) = settled.value.open.values()
    assert contended is not None
    assert (contended.last, contended.attempt, contended.ended) == (Last.CONTENDED, 1, True)
    assert owed(scripted, [bob]) == {"sla-cap": 30000}


def test_a_denied_case_stays_open_beside_its_settling_siblings(engine):
    cases = canonical()
    scripted = world(engine, cases)
    settled = settled_as(driven(engine, scripted, firmed(cases), "reject").result)
    assert isinstance(settled, Converged)
    (denied,) = settled.value.open.values()
    assert denied is not None
    assert (denied.last, denied.ended, denied.owed) == (Last.DENIED, True, 3_000_000)
    assert set(settled.value.closed) == {case.invoice.id for case in cases[1:]}
    assert owed(scripted, cases) == {"sla-cap": 30000, "clean": 0, "discount": 0}


def test_a_budget_of_one_pass_answers_unconverged_holding_it(engine):
    cases = canonical()
    scripted = world(engine, cases)
    settled = settled_as(driven(engine, scripted, firmed(cases, budget=1)).result)
    assert isinstance(settled, Unconverged)
    assert (settled.value.passes, settled.value.open, settled.cause) == (1, {}, "levels")


def test_a_posting_undone_every_pass_answers_unconverged(engine):
    bob = fresh(SLA_CAP)
    scripted = world(engine, [bob], refused=100)
    settled = settled_as(driven(engine, scripted, firmed([bob])).result)
    assert isinstance(settled, Unconverged)
    (case,) = settled.value.open.values()
    assert case is not None
    assert (case.last, case.ended) == (Last.UNPOSTED, False)


def effects(world: World, cases: Sequence[Case]) -> list[tuple[Any, ...]]:
    """Each invoice's entries and what it still owes."""
    return [
        (
            [(entry.kind, entry.amount) for entry in world.erp.entries(case.invoice.id)],
            world.erp.residual(case.invoice.id),
        )
        for case in cases
    ]


def test_a_converged_firm_run_again_credits_nothing_and_asks_nobody(engine):
    cases = canonical()
    scripted = world(engine, cases)
    driven(engine, scripted, firmed(cases))
    once = effects(scripted, cases)
    again = driven(engine, scripted, firmed(cases))
    assert (again.parks, effects(scripted, cases)) == (0, once)


def once(engine) -> list[tuple[Any, ...]]:
    """What one firm run over a fresh Bob's case does to the books."""
    bob = fresh(SLA_CAP)
    scripted = world(engine, [bob])
    driven(engine, scripted, firmed([bob]))
    return effects(scripted, [bob])


@pytest.mark.adversarial
def test_two_firm_runs_of_one_case_equal_one_in_every_schedule(engine):
    """Every schedule of the two runs' ops within one switch, across the approval park each can
    take: each run converges, one with Bob's case closed and the other closed or in flight while
    its sibling holds the attempt."""
    alone, ran = once(engine), 0
    for turns in schedules(gather_branches(2), switches=1):
        bob = fresh(SLA_CAP)
        scripted = world(engine, [bob])
        both = [firmed([bob]) for _ in range(2)]

        def program(run: str, both: list[Any] = both, turns: Turns = turns) -> Effect[Any]:
            return (yield from gather(turns.gathered([partial(f, run) for f in both])))

        run = driven(engine, scripted, program, turns=turns)
        turns.settle()
        ends: list[str] = []
        for result in run.result:
            settled = settled_as(result)
            assert isinstance(settled, Converged), turns.choices
            ends += [o.last for o in settled.value.open.values() if o is not None]
            ends += ["closed" for _ in settled.value.closed]
        assert "closed" in ends, turns.choices
        assert set(ends) <= {"closed", Last.IN_FLIGHT}, turns.choices
        assert effects(scripted, [bob]) == alone, turns.choices
        ran += 1
    assert ran > 1


@pytest.mark.adversarial
@pytest.mark.parametrize("position", list(FaultPosition))
def test_a_firm_run_equals_one_whatever_a_crash_interrupts(engine, position):
    alone, unarmed = once(engine), Fault(None, position=position)
    first = fresh(SLA_CAP)
    driven(engine, world(engine, [first]), firmed([first]), fault=unarmed)
    for k, fault in crash_points(engine, unarmed):
        bob = fresh(SLA_CAP)
        scripted = world(engine, [bob])
        run = driven(engine, scripted, firmed([bob]), fault=fault)
        assert isinstance(settled_as(run.result), Converged), k
        assert effects(scripted, [bob]) == alone, k


def test_a_book_with_two_cases_for_one_invoice_is_refused_before_any_pass():
    """A second case for Bob's invoice, his payment's second half say, would otherwise overwrite
    the first in the books: the firm names the invoice and settles neither."""
    second = SLA_CAP.model_copy(
        update={"payment": SLA_CAP.payment.model_copy(update={"id": "PAY-BOB-70-2"})}
    )
    run = firm("books", [SLA_CAP, second], critic=True, settlement=settlement("run-1", 3, 4))
    with pytest.raises(TwoCases) as refused:
        next(run)
    assert refused.value.invoice == SLA_CAP.invoice.id
