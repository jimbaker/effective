"""`govern`: the control gate, a council of policies with a single fused park.

A governed boundary is an op-seam layer that asks every **policy** the same question about one
op (*may this proceed?*) and combines their answers into **one** verdict:

    Proceed | Park | Refuse

A policy is a **classifier** (permission folds its tiers into a verdict) or an **accumulator**
(it folds the answers it was given across the run). `govern` is that shared control shape, built
once, so a new gate (a quota, a rate limit) is *enrolled* in it. The measured budget has the same
`Proceed | Park | Refuse` shape and is driven by the durable handler instead, before each
metered model call (`budget.enforce_measured`).

**Policies are peers.** Any `Refuse` refuses; else any `Park` parks; else
`Proceed`. There is no `rules → escalate → human` fall-through here: tiered escalation inside a
single policy is that policy's own business (`permission.as_policy`), and `govern` adds no
escalation axis of its own. The verdict is therefore **order-free** (a permutation of the policies
gives the same constructor), while the fused payload keeps argument order so it stays
deterministic and legible.

**One park, fused.** Several policies wanting to block do NOT park in sequence. Their
`ApprovalRequest`s fuse into one `Park`, the gate yields exactly one `AwaitEvent`, and one
`Resolution` carries the combined payload (a grant *and* an approval) keyed by the policy that
asked. This is the single point where value-of-information prices the whole gate-bundle's
counterfactual at once; two sequential parks would price two unrelated questions and make a human
answer twice for one decision.

**The resolution payload is policy-body, not control-shape.** `GateState.answers` maps a policy
name to the *history* of answers delivered to it, in pass order; each policy folds that history as
its own semantics require (an accumulator folds the whole history; permission takes the latest
approval). The gate checks the effect an answer names; each policy interprets the rest of it.

**A policy must be pure** in the same sense a `rules` tier is: a function of the op, the gate
state, and replay-derived handler state, with no clock, random or live I/O. Replay re-runs it and
the verdict must be identical.

The refusal names: a *verdict* names a state and an *exception* names the raise.
`Refuse` raises `Refused`: a gate blocked the op. A `Refuse` carrying `Exceeded` raises
`BudgetRefused`: spend reached its ceiling and no grant raised it. `cost.BudgetExceeded` is the
domain meter's own cap, raised inside a checkpoint thunk with no verdict. `Refused` lives here, in
the gate's own vocabulary, and `permission` re-exports it.
"""

from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from itertools import chain
from typing import Any, Protocol, assert_never, runtime_checkable

from pydantic import BaseModel, Field, model_validator

from effective.cost import Feature, has, held, under
from effective.decision import decision_schema, split_decision
from effective.keys import AuthorityTag, Index, Key, Name, Run, Scope, Segment, compose_key
from effective.keys.grammar import render_terms
from effective.layers import (
    OpLayer,
    current_placement,
    layer_run_state,
    op_layer,
)
from effective.ops import (
    ON_RECORD,
    Arrived,
    AwaitEvent,
    CompositionRefused,
    Expired,
    WaitOutcome,
    WorkflowOp,
    current_generation,
    leaves,
)

GOVERN = AuthorityTag("govern", scope=Scope.SETTLEMENT)
"""A gate's fused-park namespace — its names ARE the authorization.

A **settlement**, and the reference implementation of one: `GateState.park_name` carries the
occurrence as an interior template FIELD, so the coordinate is visible in the registered shape
rather than below the grammar. That is the other of the two forms `Scope.SETTLEMENT` accepts."""

REVOKE = AuthorityTag("revoke", scope=Scope.SETTLEMENT)
"""The namespace that revokes an approval: one `revoke:` name per park, the park's own coordinates
under this tag (`GateState.revocation_name`). Reserved, so an author cannot wait on one, and its
payload is a decision, so on a store with a root its emitter must be an approver the root
registers."""


class NoGatePark(ValueError):
    """A name with no gate park in it, so no approval to revoke."""


def revocation_of(park: Key) -> Key:
    """The revocation of the approval given at `park`, a park's name as it was registered: its own
    `govern:` term, the first after its frames, retagged `revoke:`, with the frames and every
    coordinate kept. The name the gate waits on from inside the frames
    (`GateState.revocation_name`), named from outside them."""
    terms = park.terms()
    at = next((i for i, term in enumerate(terms) if term.tag == GOVERN), None)
    if at is None:
        raise NoGatePark(park.display())
    swapped = (*terms[:at], replace(terms[at], tag=str(REVOKE)), *terms[at + 1 :])
    return Key.parse(render_terms(swapped, park.structure().occurrence))


GATE_STATE = AuthorityTag("gate-state", scope=Scope.ACCRUAL)
"""A gate's per-run STATE cell (`layer_run_state`), distinct from `GOVERN`'s park namespace.

One tag names one shape: the park name and this 2-field cell address are different shapes, and
under one tag they collide (`gate='a', run_id='b:c'` and `gate='a:b', run_id='c'` would address
the same cell).

The cell lives in a `ContextVar` and is re-derived on every replay, so nothing durable carries
this name and no stored row depends on its spelling."""

# --- the gate's vocabulary --------------------------------------------------------------

WRAPPER = "answers"
"""The key a posted mapping wraps its answers under, so no policy asks under it."""


@dataclass(frozen=True)
class ApprovalRequest:
    """One policy's share of a fused park — what it needs answered to let the op through.

    `policy` is the key the answer comes back under (`Resolution.answers[policy]`), so it is
    identity, not decoration. `detail` is the machine-readable half a pricing surface reads (the
    dollars-marginal, the op being approved); `prompt` is the human-readable half.

    A request is about the op its gate holds, so the gate binds it to that op's effect, and an
    answer names the effect's digest under `effect`. A policy that lets one answer cover later ops
    reads `run_answers_for`; that answer names the op it was asked at."""

    policy: str
    prompt: str
    detail: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.policy == WRAPPER:
            raise CompositionRefused(
                f"no policy asks under {WRAPPER!r}, the key that wraps the answers"
            )


@dataclass(frozen=True)
class Proceed:
    """Verdict: no policy objects, so the op is forwarded."""


@dataclass(frozen=True)
class Park:
    """Verdict: at least one policy wants to suspend. `requests` is the FUSED question: one entry
    per parking policy, in policy order. The gate parks once, whatever the length."""

    requests: tuple[ApprovalRequest, ...]


@dataclass(frozen=True)
class Exceeded:
    """Spend reached `ceiling`, the limit plus every grant, with no recourse taken: the fail
    budget, a `stop`, or a zero grant."""

    spent: float
    ceiling: float
    branch: bool = False
    """Whether `spent` and `ceiling` are a gather or race branch's: its own spend and its `Share`
    of the budget."""

    @property
    def reason(self) -> str:
        whose = "a branch's share of the " if self.branch else ""
        return whose + f"measured budget exceeded: spent ${self.spent:.4f} >= ${self.ceiling:.4f}"


@dataclass(frozen=True)
class Share:
    """What a gather or race branch may spend of the measured budget, and what it has spent.

    A structure of `n` branches gives each an equal `1/n` of what its frame had left when the
    structure began: `fraction` is the product of those `1/n` down the nesting, and `base` is the
    frame's spend then, counted as the run's. A branch may spend `fraction * (ceiling - base)`.
    Each number re-derives on replay from the branch's own record and the spend before the
    structure, so a refusal does not depend on how the branches interleave. A branch checks before
    each of its own model calls, so its own calls exceed its share by at most one, and each branch
    of a structure nested in it may do the same; a share it leaves unspent returns to the run at
    the barrier, which folds what each branch actually spent. A run holds its branches to shares
    when it was spawned with `cost.Feature.BUDGET_SHARES`.

    The run itself holds `WHOLE`, `Share(1.0, 0.0)`, so its `allowed(ceiling)` is the ceiling."""

    fraction: float
    base: float
    spent: float = 0.0

    def allowed(self, ceiling: float) -> float:
        """The dollars this branch may spend under `ceiling`, the limit plus every grant."""
        return self.fraction * (ceiling - self.base)

    def split(self, n: int) -> Share:
        """The share of each of `n` branches this frame starts now."""
        return Share(self.fraction / n, self.base + self.spent / self.fraction)

    def exceeded(self, ceiling: float) -> Exceeded | None:
        """`Exceeded` when this branch's spend is not `under` its part of `ceiling`."""
        allowed = self.allowed(ceiling)
        return (
            Exceeded(self.spent, allowed, branch=True) if not under(self.spent, allowed) else None
        )


WHOLE = Share(1.0, 0.0)
"""A task root's share: the whole budget, from nothing spent."""


@dataclass(frozen=True)
class Refusal:
    """Why `policy`'s part of a gate refused an op, and who decided when a decision caused it."""

    policy: str
    reason: str
    by: Segment | None = None


@dataclass(frozen=True)
class Refuse:
    """Verdict: at least one policy blocks. Every refusing policy's reason is kept, so a gate that
    refuses for three reasons says all three.
    `exceeded` is set when a budget policy refused."""

    refusals: tuple[Refusal, ...]
    exceeded: Exceeded | None = None

    @property
    def reasons(self) -> tuple[str, ...]:
        return tuple(refusal.reason for refusal in self.refusals)

    @property
    def reason(self) -> str:
        return "; ".join(self.reasons)


type Verdict = Proceed | Park | Refuse


def park(*requests: ApprovalRequest) -> Park:
    """A policy's park verdict (`park(ApprovalRequest(...))`): the lowercase verb builds the value,
    and the capitalized noun is the type, as with `refuse` and `Refuse`."""
    return Park(requests)


def refuse(
    reason: str, *, policy: str, by: Segment | None = None, exceeded: Exceeded | None = None
) -> Refuse:
    """A policy's refusal verdict, naming the policy, who decided when a decision caused it, and
    the spend when a budget refused."""
    return Refuse((Refusal(policy, reason, by),), exceeded)


class Refused(Exception):
    """A governed boundary blocked this op — recourse existed and was denied (or was never
    offered). Distinct from `cost.BudgetExceeded`, the domain seam's no-recourse hard cap."""

    def __init__(self, op: WorkflowOp, reason: str, refusals: tuple[Refusal, ...] = ()) -> None:
        super().__init__(reason)
        self.op = op
        self.reason = reason
        self.refusals = refusals
        """Each policy's refusal, when a gate's policies refused the op."""


class ChildRefused(Exception):
    """A joined child stopped at a refusal. Raised in its parent, and itself a refusal, so it
    climbs a spawn tree to the root."""


REFUSALS: tuple[type[Exception], ...] = (Refused, ChildRefused)
"""The runtime refusals. A refusal is stable by contract: for a fixed program and task record, an
op refused once is refused again on every later attempt of its task, as the same type with the
same reason and fields, so a failure of refusals alone fails the task at once
(`handlers.base.failing_leaf`). A gate keeps the contract by construction, since its refusal
re-derives from what the record holds. A domain whose refusal rests on state the record does not
hold, such as a service's token cap, is asked again on a later attempt and owes the same answer;
a condition meant to clear within a task's retries parks or raises a retryable error instead. In
a race branch, a domain's `Refused` is recorded and served again without a call, while a subclass
of it is recorded and asked again (`handlers.base.refusal_record`)."""


def all_refusals(raised: BaseException) -> bool:
    """Whether every leaf of `raised` is a refusal, which a spawned child answers its parent
    with."""
    return all(isinstance(leaf, REFUSALS) for leaf in leaves(raised))


def delivered(raised: Exception) -> Exception:
    """`raised`, for a handler to throw into the workflow that yielded the op or structure it came
    out of, when every leaf is a refusal. Anything else is raised again, task-level."""
    if not all_refusals(raised):
        raise raised
    return raised


class BudgetRefused(Refused):
    """Spend reached its ceiling at this op. Every later metered op is refused the same way, so a
    loop that turns a `Refused` into an observation re-raises this one."""

    def __init__(
        self,
        op: WorkflowOp,
        exceeded: Exceeded,
        reason: str | None = None,
        refusals: tuple[Refusal, ...] = (),
    ) -> None:
        super().__init__(op, exceeded.reason if reason is None else reason, refusals)
        self.exceeded = exceeded


class Unbound(Refused):
    """A decision named another effect than the op's, or none: the op changed under the decision,
    so no policy reads it. Each refusal gives `ANOTHER_EFFECT` as its reason; the message names the
    approver and both effects."""


ANOTHER_EFFECT = "the decision is on an effect other than the op's"
"""Why a gate refuses an op whose decision names an effect other than the op's."""


def refuse_an_unbound_decision(
    op: WorkflowOp, parked: Park, effect: Segment, resolution: Resolution, by: Segment | None
) -> None:
    """Raise `Unbound` at `op` when the decision on `parked` names another effect than `effect`,
    the op's, naming each such policy, the approver, and both effects. In a run with
    `Feature.PENDING_REQUESTS`, a request the decision leaves unanswered waits for its own
    approver; in one spawned before it, an unanswered request is refused too."""
    pending = has(held(), Feature.PENDING_REQUESTS)
    unbound = [
        (request, named)
        for request in parked.requests
        if not (pending and request.policy not in resolution.answers)
        and (named := effect_named(resolution.answers.get(request.policy))) != effect
    ]
    if unbound:
        raise Unbound(
            op,
            "; ".join(
                f"{request.policy}: the decision by {by or 'nobody'} is on "
                f"{named or 'no effect'}, and the effect is {effect}"
                for request, named in unbound
            ),
            tuple(Refusal(request.policy, ANOTHER_EFFECT, by) for request, _ in unbound),
        )


class Revoked(Refused):
    """An op whose approval was revoked before the op was dispatched. Its reason, and each
    refusal's, is the revoker's, and each refusal names the revoker as its approver."""


REVOKED = "the approval was revoked before the op ran"
"""Why a gate refuses an op whose approval was revoked, when the revoker gave no reason."""


def refuse_a_revoked_approval(op: WorkflowOp, parked: Park, revocation: Any) -> None:
    """Raise `Revoked` at `op` for the revocation of `parked`'s approval, a decision: naming each
    policy that asked, the revoker and their reason."""
    by, answer = split_decision(revocation)
    reason = str(answer.get("reason", REVOKED)) if isinstance(answer, Mapping) else REVOKED
    raise Revoked(
        op, reason, tuple(Refusal(request.policy, reason, by) for request in parked.requests)
    )


def _unrevoked(
    op: WorkflowOp, settled: Sequence[tuple[Park, GateState]], revocable: bool
) -> Generator[WorkflowOp, Any]:
    """Wait, with the deadline `ON_RECORD`, on the revocation of each approval `op` was let
    through on, and refuse a revoked one, in a run with `Feature.REVOCATION`. The wait is the
    engine's own bounded wait, so it is recorded: a gather branch answers it at once, and outside
    a gather either engine answers it on the next claim, so a revocation emitted after it was
    answered changes nothing, even one emitted before the op runs."""
    if not revocable or not has(held(), Feature.REVOCATION):
        return
    for parked, asked in settled:
        check = AwaitEvent(
            name=asked.revocation_name, schema=decision_schema(dict), deadline=ON_RECORD
        )
        outcome: WaitOutcome[Any] = yield check
        match outcome:
            case Arrived(payload=revocation):
                refuse_a_revoked_approval(op, parked, revocation)
            case Expired():
                pass
            case unreachable:
                assert_never(unreachable)


def effect_named(answer: object) -> str | None:
    """The effect a decision's answer names under `effect`."""
    match answer:
        case {"effect": str(digest)}:
            return digest
        case _:
            return None


def routable(refusal: Refused) -> Refused:
    """`refusal`, when a loop may route around it. A `BudgetRefused` is raised again instead,
    since every later metered op is refused the same way."""
    match refusal:
        case BudgetRefused():
            raise refusal
        case Refused():
            return refusal
        case unreachable:
            assert_never(unreachable)


def refused(op: WorkflowOp, refusal: Refuse) -> Refused:
    """The exception a `Refuse` verdict raises at `op`."""
    match refusal.exceeded:
        case None:
            return Refused(op, refusal.reason, refusal.refusals)
        case Exceeded() as exceeded:
            return BudgetRefused(op, exceeded, refusal.reason, refusal.refusals)
        case unreachable:
            assert_never(unreachable)


class Resolution(BaseModel):
    """One answer to a fused park: a per-policy payload keyed by the asking policy's name.

    Deliberately an open mapping over the known payload types (a grant, an approval). The
    control shape is "an answer arrived for this gate"; what an answer *means* belongs to the
    policy that asked, so a new policy adds a key and the shared type gains no variant.

    The durable await and `as_resolution` both read a posted mapping here:

    | the mapping holds                                  | it reads as             |
    |----------------------------------------------------|-------------------------|
    | `answers` alone                                    | the answers, wrapped    |
    | no `answers` key                                   | the answers themselves  |
    | `answers` beside another key                       | refused                 |
    """

    answers: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="before")
    @classmethod
    def _wrapped(cls, payload: Any) -> Any:
        match payload:
            case Mapping() if WRAPPER not in payload:
                return {WRAPPER: dict(payload)}
            case Mapping() if len(payload) > 1:
                beside = sorted(k for k in payload if k != WRAPPER)
                raise ValueError(
                    "a govern resolution holds `answers` alone or the answers themselves; "
                    f"got `answers` beside {beside}"
                )
            case _:
                return payload


@dataclass(frozen=True)
class GateState:
    """What a policy may read: the gate's identity and every answer delivered so far.

    `answers` is a *history* per policy (pass order), not a latest-wins slot: an accumulator
    folds the whole list, so collapsing to the latest would lose what it accrued. A policy that
    only wants the latest takes the last element."""

    run_id: str
    gate: str
    op_key: str
    """WHICH op this gate is deciding. Required, so it sits above the defaulted fields: Python's
    "no non-default after a default" is the same rule the key grammar adopts for coordinates.

    A default on an identity coordinate would make a park name with an empty terminal
    coordinate (`govern:spend:run-g:0:0:`) mintable through `park_name`."""

    generation: int = 0
    """WHICH generation of a `respawn` chain is asking — the CROSS-TASK coordinate.

    `run_id` is stable across a chain's generations by construction, and each generation is a
    fresh task, so every other coordinate here restarts: `occurrence` counts in the handler's
    per-`run()` scope and `pass_n` starts a new gate. Generation 1 therefore composed the
    byte-identical name generation 0 had parked on, and a broadcast engine answered it instantly
    from the earlier approval — measured on real Absurd as a $5,000,000 charge settled by a $5
    approval, with no second park.

    `budget.depth_grant_name` carries the same coordinate for the same reason. An engine whose
    events table is keyed `(task_id, name)` hides the collision, because the addressee separates
    what the name does not.

    Supplied by `ops.current_generation()` at the single construction site, never by a caller —
    the same "a call site cannot forget it" discipline `combinators.respawn` applies to `descend`.

    **Defaulted, unlike `depth_grant_name`'s, and the difference is the caller set**.
    That one refuses a default because `effective/voi.py` composes it from OUTSIDE the
    substrate and silently got 0; the danger there is real and unowned. This field has exactly one
    non-test construction site, inside `govern` itself, which reads the ambient — so a default
    cannot be silently taken by anyone who matters. It also sits beside `pass_n` and `occurrence`,
    which are identity coordinates on this same record, default to a correct 0, and are likewise
    always supplied here. Requiring one of the three and not the others would be a rule about
    which coordinate was found last rather than about how they behave.

    The requirement lives where it does work instead: `tests/_authority.py`'s census makes
    `generation` mandatory of every minter, so a namespace that cannot accept one is visible in
    its signature."""

    pass_n: int = 0
    answers: Mapping[str, tuple[Any, ...]] = field(default_factory=dict)
    occurrence: int = 0
    run_answers: Mapping[str, tuple[Any, ...]] = field(default_factory=dict)
    approvers: Mapping[str, tuple[Segment | None, ...]] = field(default_factory=dict)
    """Who decided each of `answers`, position for position; `None` where an answer came with no
    decision, which only an in-process recorder delivers."""
    run_approvers: Mapping[str, tuple[Segment | None, ...]] = field(default_factory=dict)
    """Who decided each of `run_answers`, position for position."""
    placement: Key | None = None
    """Where the gated op runs: its frames, its key and its occurrence. Two gather branches gating
    one op share a `park_name`, which the handler frames, and differ here. `None` where no walk
    places the op."""

    @property
    def park_name(self) -> Key:
        """The gate's park event name —
        `govern:{gate},{run_id}[,generation=N][,pass-n=N][,occurrence=N];{op_key}` — composed
        through the single audited key producer so an interpolated value carrying a `:` cannot
        forge a delimiter (`Keys.lean`'s injectivity, by construction). Deterministic in all six
        components, so it re-derives on replay and re-binds by name; run-scoped because Absurd
        events are global per queue.

        **Why `op_key` AND `occurrence`.** The op component alone is not enough, because `op_key`
        is not *occurrence*-injective: a `Step` carries the author's bare name, so an agent that
        calls one tool twice yields two ops with the same key. The walk already knows this and
        places duplicate *checkpoints* `name#2` (`DurableHandler._place`).
        Without the same for **authority** names, one approval settles every later occurrence:
        a `$5` approval authorizes a `$5,000,000` charge of the same tool, on both engines.
        `occurrence` is the same discipline for the authority namespace: a per-`(gate, op_key)`
        counter over the gated ops of this run.

        **And why `generation` on top of both.** `occurrence` counts within one `run()` and
        `pass_n` within one gate, so neither crosses a task — and a `respawn` chain's generations
        are different tasks sharing a `run_id`. The field's own docstring carries the measurement.

        Each defaulted coordinate is OMITTED at its default, so a gate outside a chain, on its
        first pass, at occurrence 0 composes the bytes of a name without the three coordinates.

        `op_key` stays LAST because it contains delimiters, which a key permits only in its
        terminal hole; the three interior coordinates are `int`, delimiter-free by type."""
        gate, run_id = Name(self.gate), Run(self.run_id)
        # Bound to NAMES, because a template's hole expressions become the registry's field
        # names: `explain()` reported `Key.parse(self.op_key)` as a field until this line existed.
        generation, pass_n = Index(self.generation), Index(self.pass_n)
        occurrence, op_key = Index(self.occurrence), Key.parse(self.op_key)
        return compose_key(
            t"{GOVERN}:{gate},{run_id},generation={generation:default=0},"
            t"pass-n={pass_n:default=0},"
            t"occurrence={occurrence:default=0};{op_key:domain=identity}"
        )

    @property
    def revocation_name(self) -> Key:
        """The event that revokes the approval given at this state's park: the park's coordinates
        under `revoke:` (`revocation_of` names it from the park as registered)."""
        gate, run_id = Name(self.gate), Run(self.run_id)
        generation, pass_n = Index(self.generation), Index(self.pass_n)
        occurrence, op_key = Index(self.occurrence), Key.parse(self.op_key)
        return compose_key(
            t"{REVOKE}:{gate},{run_id},generation={generation:default=0},"
            t"pass-n={pass_n:default=0},"
            t"occurrence={occurrence:default=0};{op_key:domain=identity}"
        )

    def absorb(self, resolution: Resolution, *, by: Segment | None = None) -> GateState:
        """Fold one resolution, decided `by`, in: each policy's answer is APPENDED to its history
        with `by` beside it, and the pass advances (so the next park gets a fresh, deterministic
        name). An answer held with no approver beside it reads as undecided, so the two stay
        position for position."""
        merged, merged_run = dict(self.answers), dict(self.run_answers)
        approvers, run_approvers = dict(self.approvers), dict(self.run_approvers)
        for policy_name, answer in resolution.answers.items():
            merged[policy_name] = (*merged.get(policy_name, ()), answer)
            merged_run[policy_name] = (*merged_run.get(policy_name, ()), answer)
            approvers[policy_name] = _aligned(
                approvers.get(policy_name, ()), merged[policy_name], by
            )
            run_approvers[policy_name] = _aligned(
                run_approvers.get(policy_name, ()), merged_run[policy_name], by
            )
        return replace(
            self,
            pass_n=self.pass_n + 1,
            answers=merged,
            run_answers=merged_run,
            approvers=approvers,
            run_approvers=run_approvers,
        )


def _aligned(
    approvers: tuple[Segment | None, ...], answers: tuple[Any, ...], by: Segment | None
) -> tuple[Segment | None, ...]:
    """`approvers` with `by` for the newest of `answers`, each earlier answer without an approver
    read as undecided."""
    return (*(None,) * (len(answers) - 1 - len(approvers)), *approvers, by)


@runtime_checkable
class Policy(Protocol):
    """A governor: `(op, state) -> Verdict`.

    A real `Protocol` rather than a bare alias (as `Service` is): it has a `Verdict` return to
    constrain, so the type pays rent in annotations and in the diagnostics an agent gets pointed
    at."""

    def __call__(self, op: WorkflowOp, state: GateState) -> Verdict: ...


# --- the transition ---------------------------------------------------------------------
#
# The pure half, lifted out of the driver exactly as `permission.decide` and
# `budget.enforce_measured` are — one definition, formalized in
# `formal/lean/Effective/Govern.lean` and conformance-pinned by
# `tests/test_govern_conformance.py`.


def combine(verdicts: Iterable[Verdict]) -> Verdict:
    """The council's conjunctive fold — `govern`'s decision, as ONE explicit transition.

    Any `Refuse` refuses (carrying every refusing reason, and the first spend given); else any
    `Park` parks (fusing every request into one park); else `Proceed`. Total and deterministic. The
    verdict is order-free: permuting the input preserves the constructor, and whether a refusal
    carries a spend, so the gate raises the same exception. Reasons and requests keep the input's
    order, and a refusal carries the first spend given.

    Refuse dominating Park is the fail-closed direction: a gate never asks a human to grant past
    a policy that has already said no.

    Classification is by CONSTRUCTOR, not by payload: a `Refuse(())` that forgot to say why still
    refuses. Deciding on "did any reason string arrive?" would let an under-populated verdict fall
    through to a park — a guard must not be silenceable by an empty tuple."""
    collected = list(verdicts)
    if refusals := [v for v in collected if isinstance(v, Refuse)]:
        exceeded = next((v.exceeded for v in refusals if v.exceeded is not None), None)
        return Refuse(tuple(chain.from_iterable(v.refusals for v in refusals)), exceeded)
    if parks := [v for v in collected if isinstance(v, Park)]:
        return Park(tuple(chain.from_iterable(v.requests for v in parks)))
    return Proceed()


# --- the driver -------------------------------------------------------------------------

DEFAULT_MAX_PASSES = 8
"""How many resolutions one gate will absorb before giving up on settling. A policy that parks
forever (a grantor that keeps granting too little) would otherwise park-resume-park without end;
this bounds the protocol so the Quint model has a finite reachability question and an operator
gets a legible refusal instead of a run that never finishes."""


def _occurrence(scope: dict[str, Any], key: str, placement: Key | None) -> int:
    """Which occurrence of `key` this pass through the gate is: one per placement in the walk.

    A layer that forwards an op again (`retry`) reaches the gate under the placement the walk
    already gave it, so it is asked under the name it was first asked under. Without a walk above
    the gate, each pass through is a new occurrence."""
    occurrences: dict[str, int] = scope.setdefault("occurrences", {})
    placed: dict[tuple[str, Key], int] = scope.setdefault("placed", {})
    if placement is not None and (key, placement) in placed:
        return placed[(key, placement)]
    occurrences[key] = occurrences.get(key, -1) + 1
    if placement is not None:
        placed[(key, placement)] = occurrences[key]
    return occurrences[key]


def govern(
    *policies: Policy,
    gate: str,
    run_id: str,
    schema: type = Resolution,
    announce: Callable[[Park, GateState, Segment], WorkflowOp] | None = None,
    decided: Callable[[Park, GateState, Segment | None, Any], WorkflowOp] | None = None,
    revocable: bool = False,
    max_passes: int = DEFAULT_MAX_PASSES,
) -> OpLayer[Any]:
    """Compose `policies` into one op-seam gate.

    Per op: ask every policy, combine, then realize the verdict: forward, raise `Refused`, or park
    ONCE on `state.park_name` and re-ask with the answer folded in. `gate` names the boundary (it
    is part of the park name, so it must be stable across replay); `run_id` scopes the event.

    `announce` is the seam an operator surface hangs off: a pure `(park, state, effect) ->
    WorkflowOp` that the gate yields *before* suspending, with the digest of the gated op's
    effect. The fused request and the effect it binds so reach the recorded stream (a ledger row,
    an artifact), and `effective approval list` can show what is asked rather than a bare
    "approve?". Without it the fused requests would be a field nothing can read.

    `decided` is its counterpart once the answer arrives: a pure `(park, state, by, answer) ->
    WorkflowOp` the gate yields before folding the answer in, with the state the park was asked
    under, so a record of who decided pairs with the request it answers. It receives the decision
    as it was submitted, answers to policies that did not ask included, so the record holds the
    whole submission while only the asking policies file their answers.

    `revocable` lets an approval be revoked before its op runs. In a run with
    `Feature.REVOCATION`, an op the gate let through after parking is refused as `Revoked` when
    the park's revocation (`GateState.revocation_name`) was on record when the gate checked; on
    Absurd, outside a gather, that is one claim before the op runs. The check is a recorded wait,
    so a replay reaches the verdict the first check did.

    **At least one policy is required.** `serve()` with no services is a defensible bypass; a
    *gate* with no policies is a gate that permits everything, which is a misconfiguration, not a
    default. Fail at assembly, loudly."""
    if not policies:
        raise ValueError(
            f"govern(gate={gate!r}) needs at least one Policy — a gate with no policies "
            "permits every op. Pass a policy (e.g. permission.as_policy(...)), or do not "
            "install the gate."
        )

    @op_layer
    def gate_layer(op: WorkflowOp) -> Generator[WorkflowOp, Any, Any]:
        # Imported in-function, not at module scope: `handlers.base` lives under the `handlers`
        # PACKAGE, whose `__init__` pulls in `recording` -> `permission` -> back to this module,
        # so a module-level import cycles. (`compose_key` above needs no such dance — it lives in
        # the leaf `effective.keys`.)
        from effective.handlers.base import placed_key

        # The park name is OP-scoped, so one settlement cannot authorize a later op — which needs
        # the op's real identity, including for the arms that have none of their own until the
        # walk places them. `placed_key` supplies both. A `Gather` still has neither (it is not a
        # gated decision — its BRANCHES are), so it falls back to the type name.
        try:
            key = placed_key(op).stored()
        except TypeError, ValueError:
            key = type(op).__name__
        # Cross-op state lives in the HANDLER's per-attempt run scope, never in this factory's
        # closure: a closure survives as long as `govern()`'s result does, and a gate constructed
        # once at registration would let task B proceed on task A's grant with zero events in B's
        # own durable record. `layer_run_state` is per `run()` (one attempt), so the answers
        # below are re-derived from the durable event store on every replay rather than carried
        # in process memory.
        scope = layer_run_state(compose_key(t"{GATE_STATE}:{Segment(gate)},{Segment(run_id)}"))
        run_answers: dict[str, tuple[Any, ...]] = scope.setdefault("answers", {})
        run_approvers: dict[str, tuple[Segment | None, ...]] = scope.setdefault("approvers", {})
        placement = current_placement()
        occurrence = _occurrence(scope, key, placement)
        state = GateState(
            run_id=run_id,
            gate=gate,
            op_key=key,
            # The one coordinate NOT derived from this run's own bookkeeping: it says which
            # generation of a respawn chain is asking, which no per-run counter can see.
            generation=current_generation(),
            occurrence=occurrence,
            run_answers=dict(run_answers),
            run_approvers=dict(run_approvers),
            placement=placement,
        )
        settled: list[tuple[Park, GateState]] = []
        while True:
            match combine([policy(op, state) for policy in policies]):
                case Proceed():
                    yield from _unrevoked(op, settled, revocable)
                    return (yield op)
                case Refuse() as refusal:
                    raise refused(op, refusal)
                case Park() if len(settled) == max_passes:
                    break
                case Park() as parked:
                    by, resolution = yield from _decision(
                        op, parked, state, schema, announce, decided
                    )
                    settled.append((parked, state))
                    state = state.absorb(resolution, by=by)
                    run_answers.update(state.run_answers)  # accrual outlives this op
                    run_approvers.update(state.run_approvers)
                case unreachable:
                    assert_never(unreachable)  # pragma: no cover - `ty` proves this arm dead
        raise Refused(op, f"gate {gate!r} did not settle after {max_passes} resolutions")

    return gate_layer


def _decision(
    op: WorkflowOp,
    parked: Park,
    state: GateState,
    schema: type,
    announce: Callable[[Park, GateState, Segment], WorkflowOp] | None,
    decided: Callable[[Park, GateState, Segment | None, Any], WorkflowOp] | None,
) -> Generator[WorkflowOp, Any, tuple[Segment | None, Resolution]]:
    """Ask for a decision on `parked`, recording the request and the decision when the gate is
    given `announce` and `decided`, and return who decided and the answers the asking policies
    file. The decision binds the op's effect, which the gate reads here, once, and writes into each
    request whose `detail` names an `effect`."""
    # In-function, as in `gate_layer`.
    from effective.handlers.base import digest_atom, effect_of

    shown = effect_of(op)
    effect = digest_atom(shown)
    parked = Park(
        tuple(
            replace(asked, detail={**asked.detail, "effect": shown})
            if "effect" in asked.detail
            else asked
            for asked in parked.requests
        )
    )
    if announce is not None:
        yield announce(parked, state, effect)
    asked = AwaitEvent(name=state.park_name, schema=decision_schema(schema))
    by, answer = split_decision((yield asked))
    resolution = as_resolution(answer)
    refuse_an_unbound_decision(op, parked, effect, resolution, by)
    resolution = _answered(resolution, parked)
    if decided is not None:
        yield decided(parked, state, by, answer)
    return by, resolution


def _answered(resolution: Resolution, parked: Park) -> Resolution:
    """`resolution` holding only the answers to `parked`'s requests when the run's
    `Feature.ROUTED_ANSWERS` flag is set: an answer under the name of a policy that did not ask is
    dropped, so it can grant or stop nothing. With the flag unset, as in a run spawned before it,
    every answer is filed, as it was written."""
    if not has(held(), Feature.ROUTED_ANSWERS):
        return resolution
    asked = {request.policy for request in parked.requests}
    return Resolution(answers={k: v for k, v in resolution.answers.items() if k in asked})


def as_resolution(answer: Any) -> Resolution:
    """A delivered park answer as a `Resolution`: the instance itself, or a mapping read by
    `Resolution.model_validate`, as the durable await reads it."""
    match answer:
        case Resolution():
            return answer
        case Mapping():
            return Resolution.model_validate(answer)
        case _:
            raise TypeError(
                f"a govern park resolution must be a Resolution or a mapping of "
                f"policy-name -> answer; got {type(answer).__name__}. If a policy needs a "
                f"custom payload type, put it UNDER its own key: {{'<policy>': payload}}."
            )


def fuse_prompt(parked: Park) -> str:
    """The fused park rendered for a human — one numbered line per asking policy.

    The whole point of a fused park at the reading end: an operator sees the *bundle* ("this run
    wants $2 more AND a manager's approval") and answers it once."""
    return "\n".join(
        f"{i}. [{request.policy}] {request.prompt}" for i, request in enumerate(parked.requests, 1)
    )


def answers_for(state: GateState, policy_name: str) -> Sequence[Any]:
    """This policy's answers **for the op being gated**, oldest first — a SETTLEMENT view.

    Empty at each new op, which is what a per-decision policy wants: `permission` must not treat
    an approval given for one op as settling another. Contrast
    `run_answers_for`."""
    return state.answers.get(policy_name, ())


def approvers_for(state: GateState, policy_name: str) -> Sequence[Segment | None]:
    """Who decided each of `answers_for(state, policy_name)`, position for position."""
    return state.approvers.get(policy_name, ())


def approver_of(state: GateState, policy_name: str) -> Segment | None:
    """Who decided this policy's latest answer **for the op being gated**. `None` before this op's
    first answer, and for an answer delivered without a decision. An answer from an earlier op
    has its approver in `run_approvers_for`."""
    match approvers_for(state, policy_name):
        case [*_, latest]:
            return latest
        case _:
            return None


def run_answers_for(state: GateState, policy_name: str) -> Sequence[Any]:
    """This policy's answers **across the whole run**, oldest first — an ACCUMULATOR view.

    The scope an accumulating policy wants: an answer delivered while gating op1, such as an
    allowance, is still in force at op2 and must not be re-requested.

    **The two scopes exist because the two policy KINDS differ.** With one per-op answer map and
    a run-scoped *park name*, every gated op would mint the same name and op2 would re-absorb
    op1's delivered event: accrual for an accumulator, and an approval bypass for `permission`,
    since one approval would satisfy every later gated op in the run. Separate scopes let the
    park name be op-scoped (correct for settlement) while accrual rides state (correct for
    accumulation).
    """
    return state.run_answers.get(policy_name, ())


def run_approvers_for(state: GateState, policy_name: str) -> Sequence[Segment | None]:
    """Who decided each of `run_answers_for(state, policy_name)`, position for position."""
    return state.run_approvers.get(policy_name, ())


__all__ = [
    "DEFAULT_MAX_PASSES",
    "ApprovalRequest",
    "GateState",
    "Park",
    "Policy",
    "Proceed",
    "Refuse",
    "Refused",
    "Resolution",
    "answers_for",
    "approver_of",
    "approvers_for",
    "as_resolution",
    "combine",
    "fuse_prompt",
    "govern",
    "park",
    "refuse",
    "run_approvers_for",
]
