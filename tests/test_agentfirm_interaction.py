"""Knowledge and a critic, two by two, as an instrument check on both engines: four runs, one per
combination of snapshot (with the SLA rule or without) and critic (present or absent), each in a
world and books of its own. The interaction is how much more the critic moves the outcome with the
rule held than without. The outcome is the models' decision, scored against the contract's credit:
the contract credits $12,000 in every arm, so the books tell no two arms apart.

The worlds are scripted, so any interaction is what a script put there: these pins test the
instrument, never complementarity.

| property                     | what holds                                                    |
|------------------------------|---------------------------------------------------------------|
| no interaction               | a null world, where no model reads the rule, measures none    |
| additive effects             | the rule and the critic each taking $6,000 off measures none  |
| swapped labels flip the sign | labeling the snapshot without the rule treated flips the sign |
| a missing outcome is refused | a dropped, doubled or stray outcome is refused, and named     |
| read off the decision        | an interaction reads $18,000 there, and 0 off the books       |
"""

from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import uuid4

import pytest
from _cash import admission, admitted, briefed, fresh

from effective.cost import Usage
from examples.agentfirm.cases import SLA_CAP
from examples.agentfirm.engage import CritiqueWire, Proposal
from examples.agentfirm.factors import interaction
from examples.agentfirm.knowledge import NO_RULES, WITH_SLA_RULE, Pinned
from examples.agentfirm.manifest import Manifest
from examples.agentfirm.score import decided, scored

KNOWN, DECIDED = (
    Pinned(height=0, digest=NO_RULES.digest),
    Pinned(height=1, digest=WITH_SLA_RULE.digest),
)
"""The firm's founding, `NO_RULES`, and the snapshot holding the SLA rule."""

type Credit = Callable[[bool], int]
"""What a model answers, by whether its brief holds the SLA rule."""


@pytest.fixture
def engine(backend):
    """`backend`, with an obligation's supervisor registered as a task that does nothing."""
    backend.register_body("collect", lambda params, ctx: None)
    return backend


def _world(engine, case, proposes: Credit, critiques: Credit):
    world = briefed(engine, [case]).world

    def proposer(op: Any) -> Any:
        credit = proposes("POL-SLA-1" in str(op.messages))
        return Proposal(credit=Decimal(credit), rationale="r", cites=("CRM-BOB-0926",))

    def critic(op: Any) -> tuple[Any, Usage]:
        credit = critiques("POL-SLA-1" in str(op.messages))
        critique = {"verdict": "revise", "credit": str(credit), "cites": ["MSA-BOB"]}
        return CritiqueWire.model_validate(critique | {"reason": "r"}), Usage()

    world.llm, world.critic = proposer, critic
    return world


WORLDS: dict[str, tuple[Credit, Credit]] = {
    "null": (lambda decided: 30000, lambda decided: 12000),
    "additive": (
        lambda decided: 24000 if decided else 30000,
        lambda decided: 18000 if decided else 24000,
    ),
    "interacting": (lambda decided: 30000, lambda decided: 12000 if decided else 30000),
}
"""Each world's proposer and critic, as the credit each answers with the rule in hand or not."""


@dataclass(frozen=True)
class Arm:
    """One combination's manifest, and its two scores as dollars from the right credit, negated:
    the more, the better."""

    manifest: Manifest
    decision: Decimal
    books: Decimal


def _arms(engine, world: str) -> list[Arm]:
    books, arms = f"x-{uuid4().hex[:8]}", []
    for pinned in (KNOWN, DECIDED):
        for critic in (False, True):
            bob = fresh(SLA_CAP)
            firm = _world(engine, bob, *WORLDS[world])

            def admit(run, bob=bob, pinned=pinned, critic=critic) -> Manifest:
                held = admission(bob, f"{books}-{pinned.height}", pinned, run, critic=critic)
                return held.model_copy(update={"arm": f"k{pinned.height}a{int(critic)}"})

            run = admitted(engine, firm, admit, hypothetical=True)
            chosen = decided(bob, engine.hypothetical_payloads(run.run_id))
            assert chosen is not None
            manifest = Manifest.admitted(run.params)
            arms.append(Arm(manifest, -chosen.error, -scored(bob, firm.erp).error))
    return arms


@pytest.mark.parametrize("world", ["null", "additive"])
def test_a_world_without_interaction_measures_none(engine, world):
    arms = _arms(engine, world)
    assert interaction([(arm.manifest, arm.decision) for arm in arms], KNOWN, DECIDED) == 0


def test_an_interacting_world(engine):
    arms = _arms(engine, "interacting")
    decisions = [(arm.manifest, arm.decision) for arm in arms]
    books = [(arm.manifest, arm.books) for arm in arms]
    assert interaction(decisions, KNOWN, DECIDED) == Decimal(18000)
    assert interaction(decisions, DECIDED, KNOWN) == Decimal(-18000)
    assert interaction(books, KNOWN, DECIDED) == 0
    with pytest.raises(ValueError, match="no outcome"):
        interaction(decisions[1:], KNOWN, DECIDED)
    with pytest.raises(ValueError, match="two outcomes"):
        interaction([*decisions, decisions[0]], KNOWN, DECIDED)
    stray = Pinned(height=2, digest="another-snapshot")
    strays = [(admitted.model_copy(update={"knowledge": stray}), y) for admitted, y in decisions]
    with pytest.raises(ValueError, match="neither arm"):
        interaction(decisions[2:] + strays[:2], KNOWN, DECIDED)
