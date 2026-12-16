"""The substrate's authority park names, as MINTERS — one row per namespace.

**Why a table rather than literals at each call site.** Several tests ask the same question of
different surfaces — *does this reader/page/query see a park in EVERY authority namespace, not just
`govern`?* — and each spelled its own park names by hand:

    _await_wf(Key.parse("govern:spend:r3:0"))        # a FLAT-grammar literal, long stale
    _await_wf(Key.parse(f"budget-grant:{run_id},0")) # an f-string building an identity

Both are the same defect in two costumes. `Key.parse(f"…")` is an **f-string composing a key**,
which this repo's standing posture makes a finding by default — the `Template` is the AST, so
there is no reason to flatten a name into text and parse it back. A hand-spelled literal drifts,
and the drift is INVISIBLE: a test that creates the park from the same literal it asserts is an
instrument agreeing with itself, so it stays green while the real minter produces something else
entirely.

**The rule is POSITIONAL, exactly like the f-string one**: parse flattened strings only when
testing the parser itself. `Key.parse("govern:…")` is correct in
`test_grammar.py`, where the parser IS the subject and a literal is the input under test. It is a
shortcut here, where the subject is a reader or a page and the key is scaffolding — the same call,
legitimate in one position and a finding in the other.

So: **compose through the declared `AuthorityTag`, and let the expected value come from the
minter.** A test that both mints and asserts through one function cannot drift, and adding a
namespace is one row here rather than an edit in every file that enumerates them.

The rows are also what makes `event_name`'s fence testable at all: it refuses a
reserved-authority `Key` carrying no `Scope` — the mark of a PARSED key rather than a composed one
— so `Key.parse("govern:…")` cannot stand in for a substrate park. That refusal is the point,
and these minters are how a test says "I am the substrate" honestly.
"""

from collections.abc import Callable
from typing import Any

from _steps import called_step

from effective.budget import (
    GENERATION_GRANT,
    budget_grant_name,
    chain_grant_name,
    depth_grant_name,
    round_grant_name,
)
from effective.decision import ApprovalDecision
from effective.domain import CallTool
from effective.govern import GateState, govern
from effective.handlers.base import effect_digest
from effective.keys import Key, Segment, compose_key
from effective.ops import Step, WorkflowOp
from effective.permission import Allow, Escalate, Verdict, as_policy

type Minter = Callable[..., Key]
"""`(run_id, *, generation) -> Key`, spelled loosely because the rows are lambdas.

**`generation` is REQUIRED of every row, including the rows that ignore it**, and that is the
census doing its job rather than a courtesy. A `respawn` chain keeps `run_id` stable across
generations while each generation is a fresh task, so a namespace whose minter cannot ACCEPT a
generation is a namespace whose name cannot separate one. Making the parameter mandatory means
the signature surfaces that hole for every minter."""


def decided(answer: Any, by: str = "test") -> ApprovalDecision:
    """`answer` as a principal's decision, the only payload an authority park accepts."""
    return ApprovalDecision(Segment(by), answer)


def answering(op: WorkflowOp, **said: Any) -> dict[str, Any]:
    """An answer to a request about `op`: what is said, and the effect it is on."""
    return {**said, "effect": effect_digest(op)}


def settling(op: WorkflowOp, decision: str = "approve") -> dict[str, Any]:
    """An approval or a rejection of `op`."""
    return answering(op, decision=decision)


def approving(op: WorkflowOp) -> ApprovalDecision:
    """The decision that lets `op` through `escalating`'s gate."""
    return decided({"answers": {"permission": settling(op)}})


def escalating(tool: str, run_id: str, held: list[WorkflowOp]) -> Any:
    """A gate that parks each call of `tool` for an approval, filing the op it held in `held`."""

    def rule(op: WorkflowOp) -> Verdict:
        match op:
            case Step(op=CallTool(name=name)) if name == tool:
                held.append(op)
                return Escalate("needs a decision")
            case _:
                return Allow()

    return govern(as_policy([rule]), gate="approval", run_id=run_id)


def approval_park(run_id: str) -> Key:
    """The park a gate asks for an approval at, over a tool call of `run_id`."""
    return GateState(gate="approval", run_id=run_id, op_key=called_step("act")).park_name


AUTHORITY_PARKS: list[tuple[str, Minter]] = [
    ("budget-grant", lambda run_id, *, generation: budget_grant_name(run_id, 0)),
    ("chain-grant", lambda run_id, *, generation: chain_grant_name(run_id, generation)),
    (
        "depth-grant",
        lambda run_id, *, generation: depth_grant_name(run_id, generation=generation, depth=0),
    ),
    (
        "generation-grant",
        # The one namespace the coverage pin FOUND missing when it was written — three coordinates
        # (run, generation, ask), composed inline because `combinators` mints it behind a closure.
        lambda run_id, *, generation: compose_key(
            t"{GENERATION_GRANT}:{Segment(run_id)},{generation},{1}"
        ),
    ),
    (
        "govern",
        lambda run_id, *, generation: (
            GateState(
                gate="spend", run_id=run_id, op_key="step;tool:x", generation=generation
            ).park_name
        ),
    ),
    (
        "round-grant",
        lambda run_id, *, generation: round_grant_name(run_id, generation=generation, rounds=1),
    ),
]
"""(namespace, minter) for every namespace a park can sit in — the parameterization for
"does this surface see them all?".

Derived from `RESERVED_AUTHORITY_TAGS` by hand and pinned against it below, so a namespace added
there without a row here fails rather than silently reducing coverage: the two `gate-state`/`fork`/
`hyp` tags are excluded WITH A REASON in that test rather than quietly missing.

The two rows that DROP `generation` are the two `Scope.ACCRUAL` ones, and nothing here says so:
the property test reads `Key.scope` off the minted key instead, so which namespaces owe generation
separation is derived from the `AuthorityTag` declarations rather than restated in a list one edit
away from disagreeing with them."""
