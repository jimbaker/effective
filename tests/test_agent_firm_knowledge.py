"""The firm's knowledge as a stock: a snapshot each run reads at a recorded step, advanced by an
adoption claimed on the ledger, on both engines.

| property                          | what holds                                                 |
|-----------------------------------|------------------------------------------------------------|
| old runs replay                   | an old run's replay holds after the head advances          |
| a no-op change briefs the same    | a no-op delta leaves both briefs byte-identical            |
| an adopted rule reaches the brief | a rule the adoption adds reaches both briefs               |
| one adoption wins                 | two adopters of one parent leave one row; one is outrun    |
| a tampered snapshot is refused    | a snapshot not matching the manifest's digest is refused   |
| a critique may cite a held rule   | a critique citing a rule the firm holds is held            |
| what-if books stay apart          | arms in hypothetical books leave the canonical books alone |
"""

from decimal import Decimal
from functools import partial
from typing import Any
from uuid import uuid4

import pytest
from _cash import CAPPED, admission, briefed, driven, fresh, replayed
from _conformance import Fault

from examples.agent_firm.assembly import resolution
from examples.agent_firm.cases import SLA_CAP, Case
from examples.agent_firm.erp.port import Kind
from examples.agent_firm.knowledge import (
    ADOPTED,
    NO_RULES,
    WITH_SLA_RULE,
    Adopted,
    Adopting,
    Knowledge,
    Mismatched,
    Outrun,
    Pinned,
    Rule,
    Unlinked,
    adopted,
    adoption_of,
)
from examples.agent_firm.manifest import head
from examples.agent_firm.settle import DECISION

WRONG = Knowledge(rules=(Rule(id="POL-SLA-2", text="Credit whatever the customer deducted."),))
"""A rule the firm should not adopt."""


def _adopt(
    backend, adopting: Adopting, run_id: str | None = None, *, hypothetical: bool = False
) -> Any:
    run_id = run_id or f"a-{uuid4().hex[:8]}"

    def program(params: dict[str, Any]):
        return (yield from adopted(Adopting.admitted(params), params["run_id"]))

    backend.register(
        run_id, program, None, Fault(None), (), admitted=True, hypothetical=hypothetical
    )
    snapshot = backend.run_until_result(backend.spawn(run_id, run_id, params=adopting.params()))
    assert snapshot.state == "completed", snapshot
    return snapshot.result


@pytest.fixture
def engine(backend):
    """`backend`, with an obligation's supervisor registered as a task that does nothing."""
    backend.register_body("collect", lambda params, ctx: None)
    return backend


def _books() -> str:
    return f"k-{uuid4().hex[:8]}"


@pytest.mark.adversarial
def test_two_adopters_from_one_parent_leave_one_row(backend):
    books = _books()
    founding = head(backend.ledger_read, books)
    adopter = f"a-{uuid4().hex[:8]}"
    first = _adopt(backend, Adopting(books=books, parent=founding, child=WITH_SLA_RULE), adopter)
    rival = _adopt(backend, Adopting(books=books, parent=founding, child=WRONG))
    again = _adopt(backend, Adopting(books=books, parent=founding, child=WITH_SLA_RULE))
    assert Adopted.model_validate(first) == Adopted.model_validate(again)
    assert Outrun.model_validate(rival) == Outrun(height=1, held=WITH_SLA_RULE.digest)
    row = backend.ledger_read(adoption_of(books, 1))
    assert (row["kind"], row["child"], row["adopter"]) == (ADOPTED, WITH_SLA_RULE.digest, adopter)
    assert backend.ledger_read(adoption_of(books, 2)) is None


@pytest.mark.adversarial
def test_an_adoption_from_a_parent_off_the_chain_is_unlinked(backend):
    books = _books()
    founding = head(backend.ledger_read, books)
    forged = Pinned(height=0, digest=WRONG.digest)
    assert Unlinked.model_validate(
        _adopt(backend, Adopting(books=books, parent=forged, child=WITH_SLA_RULE))
    )
    _adopt(backend, Adopting(books=books, parent=founding, child=WITH_SLA_RULE))
    stale = Pinned(height=1, digest=WRONG.digest)
    assert Unlinked.model_validate(
        _adopt(backend, Adopting(books=books, parent=stale, child=NO_RULES))
    )
    assert head(backend.ledger_read, books) == Pinned(height=1, digest=WITH_SLA_RULE.digest)


def test_the_head_refuses_a_height_that_does_not_adopt_from_the_one_below():
    rows = {adoption_of("b", 1): {"parent": WRONG.digest, "child": WITH_SLA_RULE.digest}}
    with pytest.raises(Mismatched, match="height 1"):
        head(rows.get, "b")


@pytest.mark.adversarial
def test_a_hypothetical_adoption_leaves_the_canonical_head(backend):
    books = _books()
    founding = head(backend.ledger_read, books)
    _adopt(backend, Adopting(books=books, parent=founding, child=WITH_SLA_RULE), hypothetical=True)
    assert head(backend.ledger_read, books) == founding


@pytest.mark.adversarial
def test_a_canonical_adoption_of_a_height_a_hypothetical_one_holds_is_refused(backend):
    """The canonical books hold nothing at that height, so the adopter is not told it adopted."""
    books = _books()
    founding = head(backend.ledger_read, books)
    _adopt(backend, Adopting(books=books, parent=founding, child=WITH_SLA_RULE), hypothetical=True)
    run_id = f"a-{uuid4().hex[:8]}"

    def program(params: dict[str, Any]):
        return (yield from adopted(Adopting.admitted(params), params["run_id"]))

    backend.register(run_id, program, None, Fault(None), (), admitted=True)
    adopting = Adopting(books=books, parent=founding, child=WITH_SLA_RULE)
    snapshot = backend.run_until_result(backend.spawn(run_id, run_id, params=adopting.params()))
    assert (snapshot.state, backend.failure_kind(snapshot)) == ("failed", "LineageCollision")
    assert head(backend.ledger_read, books) == founding


def resolving(case: Case, books: str, pinned: Pinned, *, critic: bool = True):
    """`case` resolved by the run through the firm's tasks, at the snapshot `pinned` of the
    knowledge kept in `books`."""
    return lambda run: resolution(admission(case, books, pinned, run, critic=critic))()


def scrubbed(briefs: list[str], case: Case) -> list[str]:
    """`briefs` with `case`'s fresh ids put back to the module case's, so two cases compare."""
    return [
        brief.replace(case.invoice.id, SLA_CAP.invoice.id)
        .replace(case.payment.id, SLA_CAP.payment.id)
        .replace(case.invoice.customer, SLA_CAP.invoice.customer)
        for brief in briefs
    ]


def test_an_old_runs_replay_holds_after_the_head_advances(engine):
    books, bob = _books(), fresh(SLA_CAP)
    founding = head(engine.ledger_read, books)
    program = resolving(bob, books, founding)
    run = driven(engine, briefed(engine, [bob]).world, program)
    assert Adopted.model_validate(
        _adopt(engine, Adopting(books=books, parent=founding, child=WITH_SLA_RULE))
    )
    assert head(engine.ledger_read, books) == Pinned(height=1, digest=WITH_SLA_RULE.digest)
    assert replayed(engine, run, partial(program, run.run_id)) == run.result


def test_a_no_op_delta_leaves_both_briefs_byte_identical(engine):
    books = _books()
    founding = head(engine.ledger_read, books)
    _adopt(engine, Adopting(books=books, parent=founding, child=NO_RULES))
    noop = head(engine.ledger_read, books)
    assert (noop.height, noop.digest) == (1, founding.digest)
    briefs = []
    for pinned in (founding, noop):
        bob = fresh(SLA_CAP)
        firm = briefed(engine, [bob])
        driven(engine, firm.world, resolving(bob, books, pinned))
        briefs.append((scrubbed(firm.proposals, bob), scrubbed(firm.critiques, bob)))
    before, after = briefs
    assert before == after
    assert len(before[0]) == len(before[1]) == 1


def test_a_rule_the_adoption_adds_reaches_both_briefs(engine):
    books, bob = _books(), fresh(SLA_CAP)
    _adopt(
        engine,
        Adopting(books=books, parent=head(engine.ledger_read, books), child=WITH_SLA_RULE),
    )
    firm = briefed(engine, [bob])
    driven(engine, firm.world, resolving(bob, books, head(engine.ledger_read, books)))
    ((proposal,), (critique,)) = firm.proposals, firm.critiques
    assert "POL-SLA-1" in proposal
    assert "POL-SLA-1" in critique


def test_a_snapshot_that_does_not_match_its_digest_is_refused(engine):
    edited = Knowledge(
        rules=(WITH_SLA_RULE.rules[0].model_copy(update={"text": "Credit nothing."}),)
    )
    bob = fresh(SLA_CAP)
    firm = briefed(engine, [bob], knowledge={WITH_SLA_RULE.digest: edited})
    pinned = Pinned(height=1, digest=WITH_SLA_RULE.digest)
    run = driven(engine, firm.world, resolving(bob, _books(), pinned), finished=False)
    assert run.snapshot.state == "failed", run.snapshot
    assert firm.proposals == []


@pytest.mark.parametrize(
    ("knowledge", "result", "posted"),
    [(WITH_SLA_RULE, "settled", [Decimal(12000)]), (NO_RULES, "stopped", [])],
)
def test_a_critique_citing_a_rule_the_firm_holds_is_held(engine, knowledge, result, posted):
    """A critique citing `POL-SLA-1` is a decision when the firm holds the rule; when it does
    not, the citation is never held, and the settlement stops with no credit posted."""
    books, bob = _books(), fresh(SLA_CAP)
    _adopt(engine, Adopting(books=books, parent=head(engine.ledger_read, books), child=knowledge))
    firm = briefed(engine, [bob], critique=CAPPED | {"cites": ["POL-SLA-1"]})
    run = driven(engine, firm.world, resolving(bob, books, head(engine.ledger_read, books)))
    assert run.result["result"] == result
    (decision,) = [row for row in engine.ledger_payloads(run.run_id) if row["kind"] == DECISION]
    assert ("POL-SLA-1" in decision.get("cites", ())) is (result == "settled")
    entries = firm.world.erp.entries(bob.invoice.id)
    assert [entry.amount for entry in entries if entry.kind is Kind.CREDIT_MEMO] == posted


@pytest.mark.adversarial
def test_two_hypothetical_arms_leave_the_canonical_books_untouched(engine):
    """Each arm settles under a hypothetical ledger; the canonical run then settles its own case
    at the contract's credit."""
    books = _books()
    founding = head(engine.ledger_read, books)
    arms = []
    for _ in ("a", "b"):
        bob = fresh(SLA_CAP)
        program = resolving(bob, books, founding, critic=False)
        arms.append(driven(engine, briefed(engine, [bob]).world, program, hypothetical=True))
    assert [engine.ledger_payloads(arm.run_id) for arm in arms] == [[], []]
    bob = fresh(SLA_CAP)
    canonical = driven(engine, briefed(engine, [bob]).world, resolving(bob, books, founding))
    assert canonical.result["result"] == "settled"
