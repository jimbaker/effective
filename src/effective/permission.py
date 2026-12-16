"""Permission as a composable cascade: the op-seam guard.

A *permission cascade* is an ``@op_layer`` that runs each op past an ordered list
of **tiers**; the first decisive verdict wins, and the cascade **fails closed**.
The three-valued ``Verdict`` is a *guard decision*. It rhymes with a channel's
``Resolution`` (Done / Repair) and is a **separate type**, because an
``Escalate`` can suspend and a ``Repair`` cannot:

| verdict      | action | effect                                       |
|--------------|--------|----------------------------------------------|
| ``Allow``    | settle | forward the op                               |
| ``Deny``     | block  | raise ``Refused``; the op never runs         |
| ``Escalate`` | defer  | fall through to the next tier                |

A **tier** is ``op -> Generator[WorkflowOp, Any, Verdict]``: it MAY yield ops
(the ``human`` tier injects an ``AwaitEvent`` and parks for a reviewer, proven to
survive crash/replay on the durable path) or just return
a verdict (the deterministic ``rules`` tier). The descent re-derives on replay
from recorded state, with no captured continuation.

``human`` takes the approval *schema* as a parameter and duck-types ``.decision`` /
``.rationale``, so a domain's event model stays in the domain.
"""

from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal, assert_never

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, field_validator
from pydantic_core import to_jsonable_python

from effective.govern import (
    Ask,
    GateState,
    Park,
    Policy,
    Proceed,
    Refused,
    answers_for,
    fuse_prompt,
    govern,
    park,
    refuse,
    ruler_of,
)
from effective.govern import Verdict as Gating
from effective.handlers.base import effect_digest, effect_of, placed_key
from effective.keys import (
    QUALIFYING_TAGS,
    AuthorityTag,
    Index,
    Key,
    Name,
    Run,
    Scope,
    Segment,
    compose_key,
)
from effective.keys.frame import split_frames
from effective.keys.grammar import KeySyntaxError, parse, render_terms
from effective.layers import OpLayer, layer_run_state, op_layer
from effective.ops import AppendLedgerRow, AwaitEvent, LedgerRow, WorkflowOp, current_generation
from effective.ruling import split_ruling

APPROVE = AuthorityTag("approve", scope=Scope.SETTLEMENT)
"""The human-tier approval namespace — its names ARE the authorization.

A **settlement**: one approval settles one gated op-occurrence, never the next call of the same
tool. The coordinate rides BELOW the grammar — `Key.occurrence`'s `#N` in `tier`, counted in a
per-run cell, rather than as a template field, which is why occurrence 1 is byte-identical to
the bare name."""

HUMAN_SCOPE = Name("human")
"""The `human` tier's slice of the run scope, where its per-op occurrence counts live.

A constant rather than a parameter because the tier has no gate/run identity of its own:
`layer_run_state` is already per-`run()`, so this only has to separate the tier from other
layers sharing that scope."""


def names_an_approval(wake_event: str) -> bool:
    """Does `wake_event` name a sign-off gate's park? — the READ side of `human`'s event name.

    Derived from the writer rather than spelled beside it, which is the property the pair exists
    for: a reader that re-implements a name is a reader that drifts out of it — silently, because
    a filter that matches nothing looks exactly like a queue with nothing in it. Its sibling one
    module over is `budget.names_a_budget_grant`, and it exists against the same failure.

    Takes a `str`, not a `Key`, because its callers sweep a STORE: a wake registration is text out
    of a column, and this is the door it re-enters the typed world through. TOTAL for the same
    reason — a row that is not in the language is not an approval, which is an answer rather than
    an error.

    **A tag comparison, not a prefix.** `approve:` and `approve;` are both well-formed openings and
    only one is a park; a prefix has to guess which delimiter follows the tag, and that guess is
    exactly what moved. Asking `parse` costs one call per row and cannot be wrong about it."""
    try:
        head, *_ = parse(wake_event).terms
    except KeySyntaxError, ValueError:
        return False
    return head.tag == APPROVE


@dataclass(frozen=True)
class Allow:
    """Settle — forward the op."""


@dataclass(frozen=True)
class Deny:
    """Block — refuse the op; it never runs."""

    reason: str = "denied"


@dataclass(frozen=True)
class Escalate:
    """Defer — fall through to the next tier."""

    reason: str = ""


type Verdict = Allow | Deny | Escalate
type Decision = Allow | Deny
"""A *settled* verdict — what `decide` always returns. `Escalate` is a request to keep
looking, never an answer, so the fold's codomain excludes it by construction."""

type Tier = Callable[[WorkflowOp], Generator[WorkflowOp, Any, Verdict]]

# The fail-closed verdict: if every tier escalates, the cascade denies.
FAIL_CLOSED = Deny("no tier allowed the op")

# A `default` that is itself an `Escalate` cannot settle anything — a misconfiguration,
# resolved fail-closed (the same reason string the driver has always raised).
MISCONFIGURED_DEFAULT = Deny("cascade default did not decide")


# `Refused` (imported above, re-exported here) is the GATE's exception, not permission's own:
# permission is one governor among several (budget, quota), and a refusal from any of them is the
# same event to a workflow. It lives in `effective.govern`, and both
# `from effective.permission import Refused` and `from effective import Refused` resolve to it.
# The refusal-name family: one exception per refusing verdict, one spelling per meaning.


def rules(policy: Callable[[WorkflowOp], Verdict]) -> Tier:
    """A deterministic tier from a pure ``op -> Verdict`` policy.

    MUST NOT read the clock / random / live state: replay re-runs it and the
    verdict must be identical (the op-layer determinism rule).
    """

    def tier(op: WorkflowOp) -> Generator[WorkflowOp, Any, Verdict]:
        yield from ()  # an empty generator: yields nothing, returns the verdict
        return policy(op)

    return tier


class PermitPolicy(BaseModel):
    """The **data twin** of a permission rule (the auto-mode allow-table): op keys whose ops
    auto-settle. As data it checkpoints, diffs, and is `improve`-optimizable, where `rules` takes
    a bare `Callable` an optimizer cannot read.

    An entry permits every key it covers (`Key.covers`): `tool:read_file` permits
    `tool:read_file,0`, `tool:read_file_secret` is another atom it leaves alone, and the bare tag
    `tool` permits every tool. The entries are held in canonical form, those no other entry
    covers, sorted by their stored text, so two allow-sets that permit the same keys are equal
    whatever order or redundancy they were written with. Frozen against assignment;
    `model_copy(update=...)` skips validation, so build a changed policy with the constructor."""

    model_config = ConfigDict(frozen=True)

    allow: tuple[Key, ...] = ()

    @field_validator("allow")
    @classmethod
    def _canonical(cls, allow: tuple[Key, ...]) -> tuple[Key, ...]:
        distinct = set(allow)
        uncovered = (e for e in distinct if not any(o != e and o.covers(e) for o in distinct))
        return tuple(sorted(uncovered, key=Key.stored))

    def permits(self, key: Key) -> bool:
        return any(entry.covers(key) for entry in self.allow)


def allow_table(policy: PermitPolicy) -> Tier:
    """A data-driven **Allow | Escalate** tier: auto-settle ops whose key matches ``policy``,
    escalate the rest. The data twin of ``rules`` — the policy is optimizable data, so a
    tuned or learned allow-set drops in here without a code change.

    **Never denies.** Denial stays with an explicit deny-rules tier and the ``human``, so a
    widened (or mis-tuned) allow-set can only auto-settle *more*, never *block* — the
    fail-safe direction. Deterministic (a pure function of the op key), so replay re-derives
    the same verdict (the op-layer rule)."""

    def tier(op: WorkflowOp) -> Generator[WorkflowOp, Any, Verdict]:
        yield from ()  # deterministic: no ops, just the data-driven verdict
        return Allow() if policy.permits(placed_key(op)) else Escalate()

    return tier


def approval_name(op: WorkflowOp) -> Key:
    """The default `approve` park name — `approve[:generation=N];{placed_key(op)}`.

    A named function, for two reasons that are the same reason. A template's hole *expressions*
    become the key registry's field names, so the generation is bound to a local called
    `generation`: `explain()` on the composed key names its fields, and `current_generation()` is
    not a field name. And a default worth reading is a default worth citing: the
    `tests/_authority.py` census calls the minter the substrate calls instead of spelling a
    second shape beside it.

    **`generation` is the CROSS-TASK coordinate**, and this namespace had the least protection of
    any: `approve;{op_key}` carries no run coordinate at all, so a caller keyed by message
    id relies on a run-unique id inside the op key (`processed:{message_id}`): see below. A
    `respawn` chain keeps `run_id` stable and each generation is a fresh task, so every within-run
    coordinate restarts, and without this coordinate generation 1 composes exactly what
    generation 0 parked on (both asking `approve;step;tool:charge_card`); end-to-end on real
    Absurd through `govern`, that is a $5,000,000 charge settled by a $5 approval.
    `budget.depth_grant_name` and `govern:` carry the same coordinate.

    Omitted at generation 0, so an unchained run composes the bytes it always did.

    **A CUSTOM `event_name` does not get this coordinate**, and the substrate cannot supply it:
    the generation is licensed as an identity source only because ordinary workflow code sets it
    from the task's own params, so a handler-applied version would be absent on the replay walk
    (`ops.CHAIN_GENERATION`'s docstring makes the argument). An author who both replaces this name
    and respawns must carry the generation themselves, the way `effective/voi.py` passes an
    explicit `generation=0` and says why."""
    # `generation` is bound to a NAME because a template's hole expressions become the registry's
    # field names, and `current_generation()` is not one. The op hole keeps its `placed_key(op)`
    # spelling, which two tests pin as the field name.
    generation = current_generation()
    return compose_key(
        t"{APPROVE}:generation={Index(generation):default=0};{placed_key(op):domain=identity}"
    )


def human(
    schema: type,
    event_name: Callable[[WorkflowOp], Key] = approval_name,
) -> Tier:
    """A human-approval tier: inject an ``AwaitEvent`` and park for a reviewer.

    ``schema`` is the approval event type; its value must expose
    ``.decision`` (``"approve"`` / ``"reject"``) and an optional ``.rationale``.
    The event name is deterministic (``op_key``-derived by default) so it re-binds
    by name on replay.

    **Run-scope the event name in any multi-run deployment.** Absurd events are global by
    *name*, and the default here is only op-shaped, so a persisted approval from an earlier run
    of a same-shaped workflow resumes the next run's park instantly.

    **A second `approve:` variant does NOT work.** The default variant is ``approval_name``'s,
    whose terminal hole absorbs the rest of the string, so no second `approve:` variant (say,
    one with a run id before the op key) can be separated from it; and reaching for the
    constant from another module leaves the namespace unresolvable to the scanner. One tag has
    one shape, because two variants under one tag means an authorization under one name could
    answer the other. Cite the shape as ``approval_name`` rather than spelling the template.

    So take one of these instead:

    - **put the run-unique component in the OP key**, which is what a caller keyed by message
      id does (``processed:{message_id}``): the default name then carries it for free and no
      second variant exists; or
    - **declare your own namespace**, ``AuthorityTag("approve-<yours>", scope=Scope.SETTLEMENT)``
      at the composition site, reserved in `RESERVED_AUTHORITY_TAGS`, if the run id genuinely has
      no home inside the op key.

    **Run-uniqueness is NECESSARY and insufficient.** A run-unique id separates *runs*, and two
    occurrences of one gated op inside a single run still share it: ``ledger:processed:{id}``
    meets the condition and would alias two appends of the same row. That second axis is closed
    BELOW, by the per-run occurrence counter in ``tier``; the condition here covers the first
    axis only.

    **Compose it with `compose_key`.** An f-string here is wrong twice over: a `Key` has no
    ``__str__``, so it interpolates the *repr* into the park name, and the result is a
    hand-rolled identity outside the composer either way. `compose_key` refuses a
    delimiter-bearing `run_id` and puts the name in the registry the lint can see.

    **Inside a gather branch** the event an emitter must send is additionally
    gather-qualified (``gather:{g},{i};`` from the ctx prefix, invisible here)
    — compose it with ``effective.api.qualified_event_name``; run-scoping applies
    on top, the same two-rule contract as ``descend`` grants.
    """

    def tier(op: WorkflowOp) -> Generator[WorkflowOp, Any, Verdict]:
        # The OCCURRENCE coordinate. `op_key` is not occurrence-injective: a `Step` carries the
        # author's bare name, so an agent that calls one tool twice yields two ops with one key.
        # On the checkpoint axis the walk restores the missing coordinate by placing `name#k`;
        # on the AUTHORITY axis this counter does, so one approval cannot settle a later
        # occurrence (a `$5` approval authorizing a `$5,000,000` charge of the same tool).
        # `govern` does the same with `GateState.occurrence`.
        #
        # Counted in the handler's per-attempt run scope, never in this factory's closure, for the
        # same reason `govern` gives: a closure outlives `human()`'s result, so a tier built once
        # at registration would carry task A's count into task B. `layer_run_state` is per `run()`,
        # so the count is re-derived from the replayed op stream on every attempt and the name a
        # replay computes is the name the original parked on.
        scope = layer_run_state(compose_key(t"{APPROVE}:{HUMAN_SCOPE}"))
        occurrences: dict[str, int] = scope.setdefault("occurrences", {})
        base = event_name(op)
        occurrences[base.stored()] = occurrences.get(base.stored(), 0) + 1
        # `Key.occurrence` returns `self` at 1, so a name that occurs once is BYTE-IDENTICAL to
        # the bare name and no recorded run is orphaned; only a repeat gains `#k`.
        name = base.occurrence(occurrences[base.stored()])
        # No `.stored()`: `AwaitEvent.name` is a `Key`, so the composed identity travels as
        # itself instead of unwrapping to satisfy a `str` field.
        approval = yield AwaitEvent(name=name, schema=schema)
        if getattr(approval, "decision", None) == "approve":
            return Allow()
        return Deny(getattr(approval, "rationale", "") or "denied by reviewer")

    return tier


# --- the cascade decision transition ------------------------------------------------------
#
# The cascade's *decision* lifted out of the driver that realizes it, as budget's
# `enforce_measured` is: ONE definition, pure and total, that every driver is
# conformance-tested against. What stays in the driver is the part that
# cannot be pure: running a tier (it may yield ops) and realizing the verdict (forward or raise).
# Formalized in `formal/lean/Effective/Decide.lean`; conformance-pinned by
# `tests/test_decide_conformance.py`.


def decisive(verdict: Verdict) -> bool:
    """True when `verdict` settles the cascade — the driver's stop condition.

    Split from `decide` because the driver must stop running tiers *eagerly*: a later tier
    may park a human, and a settled cascade must never pay for an approval it does not need.
    `decide` is then a fold over the prefix the driver actually collected — sound precisely
    because a decisive verdict absorbs everything after it (`suffix_absorbed` in `Decide.lean`)."""
    return not isinstance(verdict, Escalate)


def decide(verdicts: Iterable[Verdict], default: Verdict = FAIL_CLOSED) -> Decision:
    """The cascade as ONE explicit transition: an ordered fold — first decisive verdict wins,
    an `Escalate` defers, and an all-escalate run falls to `default` (fail-closed: `Deny`).

    **Total** (always a `Decision`, never an `Escalate` — a misconfigured `Escalate` default
    resolves to `MISCONFIGURED_DEFAULT`), **deterministic** (a pure function of the verdict
    sequence and the default), and **fail-closed** (nothing here can turn silence into an
    `Allow`). Pure: the `human` park is *not* in here — the driver realizes an `Escalate`
    reaching a human tier as an `AwaitEvent`, exactly as `enforce_measured`'s `Parked` is."""
    for verdict in verdicts:
        # lint: totality(guard) — the wildcard REJECTS, it is not an unnamed arm. A tier is
        # called dynamically, so `Iterable[Verdict]` is what the signature promises rather
        # than what arrives: the case this catches is a tier that returned a GENERATOR
        # instead of a verdict, and its message tells the author to use `yield from`.
        # `assert_never` would be statically equivalent and would delete a check that
        # catches a real mistake the type system cannot see.
        match verdict:
            case Allow() | Deny():
                return verdict
            case Escalate():
                continue
            case _:  # not silently a deferral: a non-Verdict would fail closed INVISIBLY
                raise TypeError(
                    f"a cascade tier must return Allow / Deny / Escalate; got "
                    f"{type(verdict).__name__}. A `rules(...)`/`allow_table(...)` tier is a "
                    f"GENERATOR — call it with `yield from`, or pass its bare "
                    f"`op -> Verdict` function to `as_policy`."
                )
    match default:
        case Allow() | Deny():
            return default
        case Escalate():
            return MISCONFIGURED_DEFAULT
        case unreachable:
            assert_never(unreachable)  # pragma: no cover - `ty` proves this arm dead


# --- permission as a `govern` policy ------------------------------------------------------

type RuleTier = Callable[[WorkflowOp], Verdict]
"""A **pure** tier — `op -> Verdict`, no yields. Under `govern` a tier never parks: the gate owns
the single park, so the human tier stops being a special kind of tier. `rules`/`allow_table` bodies
are already this shape; only `human` was not, and it is exactly what `govern` absorbs."""


def _verdict_of(tier: Tier | RuleTier, op: WorkflowOp) -> Verdict:
    """Run one tier for its verdict, accepting either shape a caller has on hand: a bare
    `op -> Verdict`, or an existing `rules(...)` / `allow_table(...)` generator tier (which yields
    nothing and returns the verdict, so it drives to completion immediately).

    A tier that *does* yield — `human` — is rejected by name, because under `govern` the gate owns
    the single park. That rejection is the migration message: escalation IS the park now."""
    match tier(op):
        case Allow() | Deny() | Escalate() as verdict:
            return verdict  # a bare `op -> Verdict` tier
        case Generator() as tier_generator:
            try:
                yielded = next(tier_generator)
            except StopIteration as done:
                return done.value
        case other:
            raise TypeError(
                f"a govern policy tier must return Allow / Deny / Escalate (or be a "
                f"deterministic `rules`/`allow_table` tier); got {type(other).__name__}."
            )
    raise TypeError(
        f"a govern policy tier must not yield ops — the gate owns the single park, so drop the "
        f"`human(...)` tier and let escalation BE the park (it yielded {type(yielded).__name__}). "
        f"Deterministic tiers (`rules`, `allow_table`) are fine as-is."
    )


def as_policy(
    tiers: Sequence[Tier | RuleTier],
    *,
    default: Verdict = FAIL_CLOSED,
    on_escalate: Literal["park", "deny"] = "park",
    name: str = "permission",
    prompt: Callable[[WorkflowOp], str] = lambda op: f"approve {placed_key(op)}?",
) -> Policy:
    """Permission as a `govern` policy — the classifier half of the unified gate.

    **Escalation IS the park.** The tiers fold by `decide`; if every tier defers, the policy asks
    the gate to park (`on_escalate="park"`, the default) instead of falling to `default`. That is
    safe here in a way a fail-open default never would be, because parking cannot let the op
    through: nothing proceeds until an answer arrives and says `approve`. On an unattended surface
    that cannot park, pass `on_escalate="deny"` and the fold's fail-closed `default` rules.

    The shared default is a named parameter: budget's is park, permission's is
    park-when-attended, and neither is baked into `govern`, which only combines.

    On resume, the answer under `name` is read as an approval: duck-typed `.decision` /
    `.rationale`, the same schema-free contract `human` uses. The LATEST answer settles:
    an approval is a settlement, not an accrual (contrast budget, which folds the whole
    history)."""

    def policy(op: WorkflowOp, state: GateState) -> Any:
        if history := answers_for(state, name):
            answer = history[-1]
            if _approved(answer):
                return Proceed()
            reason = _rationale(answer) or "denied by reviewer"
            return refuse(reason, policy=name, by=ruler_of(state, name))
        verdicts = [_verdict_of(tier, op) for tier in tiers]
        if on_escalate == "park" and not any(map(decisive, verdicts)):
            detail = {"op_key": placed_key(op).stored(), "effect": effect_of(op)}
            return park(Ask(name, prompt(op), detail))
        match decide(verdicts, default):
            case Allow():
                return Proceed()
            case Deny(reason=reason):
                return refuse(reason, policy=name)
            case unreachable:
                assert_never(unreachable)  # pragma: no cover - `ty` proves this arm dead

    return policy


def _approved(answer: Any) -> bool:
    """Duck-typed approval — `.decision == "approve"`, or the same key in a posted mapping."""
    match answer:
        case {"decision": decision}:
            return decision == "approve"
        case _:
            return getattr(answer, "decision", None) == "approve"


def _rationale(answer: Any) -> str:
    match answer:
        case {"rationale": str() as rationale}:
            return rationale
        case _:
            return getattr(answer, "rationale", "") or ""


def cascade(tiers: list[Tier], default: Verdict = FAIL_CLOSED) -> OpLayer[Any]:
    """Compose ``tiers`` into an ``@op_layer``.

    Runs each tier in order; the first ``Allow`` / ``Deny`` decides, an
    ``Escalate`` defers to the next tier. If every tier escalates, ``default``
    decides (fail-closed: ``Deny``). ``Allow`` forwards the op; ``Deny`` raises
    ``Refused``.

    The **driver**: it runs tiers (they may yield ops — the impure half), stops at
    the first decisive verdict, and realizes `decide`'s verdict. The *decision* is
    `decide` — one pure transition, shared and conformance-tested.
    """

    @op_layer
    def gate(op: WorkflowOp) -> Generator[WorkflowOp, Any, Any]:
        verdicts: list[Verdict] = []
        for tier in tiers:
            verdicts.append((yield from tier(op)))
            if decisive(verdicts[-1]):
                break  # a later tier may park a human — never pay for an unneeded approval
        match decide(verdicts, default):
            case Allow():
                return (yield op)
            case Deny(reason=reason):
                raise Refused(op, reason)
            case unreachable:
                assert_never(unreachable)  # pragma: no cover - `ty` proves this arm dead

    return gate


# --- mandates: who may rule on a ledger row, up to how much ---------------------------------
#
# A mandate is an approval policy over ledger rows of one kind: who proposed a row, how much it
# measures, and each ruler's limit. A row measured at most `unasked`, which `within` admits,
# proceeds unasked. Any other row that no ruler's limit covers is refused unasked, so a mandate
# with no rulers never parks. The rest are ruled on:
#
# | the latest answer | its ruler               | the row                      |
# |-------------------|-------------------------|------------------------------|
# | none              |                         | parks                        |
# | any               | the row's proposer      | parks again                  |
# | any               | unnamed                 | parks again                  |
# | any               | whose limit is below it | parks again                  |
# | approve           | whose limit covers it   | proceeds                     |
# | any other         | whose limit covers it   | is refused, naming the ruler |
#
# A park again says why in its ask's `detail["because"]`. The ruler is the name the host asserts;
# authenticating it, and granting or withdrawing a mandate, are the host's. A ruling binds the
# digest of the row it rules on, so it cannot approve another.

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


class NotARulerTable(TypeError):
    """A mandate's rulers given as something other than a mapping of ruler to limit, such as one
    name, whose `in` would match any part of it."""

    def __init__(self, given: str) -> None:
        super().__init__(given)
        self.given = given

    def __str__(self) -> str:
        return f"a mandate's rulers must map each ruler to a limit, not a {self.given}"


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
    proposer: Callable[[Mapping[str, object]], str] = lambda row: str(row.get("proposed_by", "")),
) -> Policy:
    """A policy over ledger rows of `kind`: a row whose `measure` is at most `unasked` and which
    `within` admits proceeds; otherwise it parks for a ruler other than its `proposer`, by
    default the row's `proposed_by`, whose limit in `rulers` covers the measure. A measure no
    ruler's limit covers is refused unasked."""
    if not isinstance(rulers, Mapping):
        raise NotARulerTable(type(rulers).__name__)

    def decide(op: WorkflowOp, state: GateState) -> Gating:
        match op:
            case AppendLedgerRow(row=row) if row.kind == kind:
                pass
            case _:
                return Proceed()
        fields = row.model_dump(mode="json")
        measured, proposed = measure(fields), proposer(fields)
        if measured <= unasked and within(fields):
            return Proceed()
        if not any(limit >= measured for limit in rulers.values()):
            return refuse(BEYOND_EVERY_MANDATE, policy=policy)
        ask = Ask(policy, prompt, terms(fields) | {"proposer": proposed}, effect_digest(op))
        return _ruled(policy, ask, state, rulers, measured, proposed)

    return decide


# --- governance as data: what a run pins, and a spawned child rebuilds ---------------------


def _named_apart(name: str) -> str:
    """`name`, when it is one key segment that names a policy in the root's scope as well."""
    policy = Name(name)
    compose_key(t"root:{policy}")
    return name


type PolicyName = Annotated[str, AfterValidator(_named_apart)]
"""A policy's name: one key segment, so it holds no `:`, which sets the root's policies apart
(`conjoined`)."""


class MandateConfig(BaseModel):
    """A `mandate` as data, so a run can pin it and a child it spawns rebuild the same policy. It
    is the policy: a gate calls it on each op."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["mandate"] = "mandate"
    policy: PolicyName
    row: str
    """The kind of ledger row the mandate gates."""
    prompt: str
    measure: str | None = None
    """The row's field whose whole number the rulers' limits cover; `None` measures a row as 1."""
    rulers: dict[str, int]
    unasked: int = 0
    terms: tuple[str, ...]
    """The row's fields the ruler is shown."""
    evidence: tuple[str, ...] = ()
    """The row's fields the ruler is shown when the row holds them."""
    proposer: str | None = None
    """Who proposed every row it gates; `None` reads each row's `proposed_by`."""

    def __call__(self, op: WorkflowOp, state: GateState) -> Gating:
        decide = mandate(
            self.policy,
            self.row,
            prompt=self.prompt,
            measure=self._measured,
            rulers=self.rulers,
            unasked=self.unasked,
            terms=self._shown,
            proposer=self._proposed_by,
        )
        return decide(op, state)

    def _measured(self, row: Mapping[str, object]) -> int:
        return 1 if self.measure is None else int(str(row[self.measure]))

    def _proposed_by(self, row: Mapping[str, object]) -> str:
        return str(row.get("proposed_by", "")) if self.proposer is None else self.proposer

    def _shown(self, row: Mapping[str, object]) -> dict[str, str]:
        held = (k for k in self.evidence if k in row)
        return {k: str(row[k]) for k in self.terms} | {k: str(row[k]) for k in held}


class PositiveConfig(BaseModel):
    """A policy refusing a row of one of `rows` whose `field` is zero or less, as data; a gate
    calls it on each op."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["positive"] = "positive"
    policy: PolicyName
    rows: frozenset[str]
    field: str = "amount"
    reason: str

    def __call__(self, op: WorkflowOp, state: GateState) -> Gating:
        match op:
            case AppendLedgerRow(row=row) if row.kind in self.rows and (
                int(row.get(self.field, 0)) <= 0
            ):
                return refuse(self.reason, policy=self.policy)
            case _:
                return Proceed()


type PolicyConfig = Annotated[MandateConfig | PositiveConfig, Field(discriminator="kind")]


class NamedTwice(ValueError):
    """Two of one gate's policies under one name, so one ruling would answer both."""

    def __init__(self, names: list[str]) -> None:
        super().__init__(names)
        self.names = names

    def __str__(self) -> str:
        return f"a gate's policies are each named once; named twice: {self.names}"


def _gated(config: PolicyConfig) -> frozenset[tuple[str, str]]:
    """`config`'s name beside each kind of ledger row it gates."""
    match config:
        case MandateConfig(policy=policy, row=row):
            return frozenset({(policy, row)})
        case PositiveConfig(policy=policy, rows=rows):
            return frozenset((policy, row) for row in rows)
        case unreachable:
            assert_never(unreachable)


class Governance(BaseModel):
    """The gate a run's ops pass, as data: its name and its policies. A durable handler given it
    builds the gate, and pins it in the params of each child it spawns, so the child's handler
    builds the same gate."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    gate: str
    policies: tuple[PolicyConfig, ...] = Field(min_length=1)

    @field_validator("policies")
    @classmethod
    def _each_named_once(cls, policies: tuple[PolicyConfig, ...]) -> tuple[PolicyConfig, ...]:
        names = [config.policy for config in policies]
        if twice := sorted({name for name in names if names.count(name) > 1}):
            raise NamedTwice(twice)
        return policies

    def names(self) -> frozenset[str]:
        return frozenset(config.policy for config in self.policies)

    def gates(self) -> frozenset[tuple[str, str]]:
        """Each policy's name beside each kind of ledger row it gates."""
        return frozenset().union(*map(_gated, self.policies))

    def rulers(self) -> frozenset[str]:
        """Everyone its mandates' ruler tables name."""
        return frozenset().union(
            *(config.rulers for config in self.policies if isinstance(config, MandateConfig))
        )

    def layer(self, run_id: str) -> OpLayer[Any]:
        """The gate for `run_id`, writing each ask and ruling as an approval's rows."""
        return govern(
            *self.policies,
            gate=self.gate,
            run_id=run_id,
            announce=announced,
            ruled=ruled,
            revocable=True,
        )


class RootScope(BaseModel):
    """The governance a store holds over every run it admits, at one revision of the store's
    append-only history of it. The store stamps the revision in force into each task it inserts
    (`ROOT_PARAM`), and `None` when it holds none."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    revision: int
    governance: Governance


class RootRevision(RootScope):
    """One revision of a store's root, as its history keeps it: who put it in force, and when."""

    set_by: str
    set_at: datetime


class Unregistered(PermissionError):
    """A ruling from outside a run by someone the ruler tables of its store's root, at the
    revision in force, do not name."""

    def __init__(self, by: str, revision: int) -> None:
        super().__init__(by, revision)
        self.by, self.revision = by, revision

    def __str__(self) -> str:
        return f"{self.by} is in no ruler table of the root at revision {self.revision}"


def refuse_an_unregistered_ruler(root: RootScope | None, payload: object) -> None:
    """Raise `Unregistered` when `payload` is a ruling by someone outside `root`'s register: the
    rulers its ruler tables name. A store with no root registers no one, and refuses no one."""
    match root, split_ruling(payload):
        case RootScope(governance=governance, revision=revision), (Segment() as by, _) if (
            by not in governance.rulers()
        ):
            raise Unregistered(by, revision)
        case _:
            return


def _rooted(root: Governance) -> tuple[PolicyConfig, ...]:
    """`root`'s policies, each named in the root's scope: the root's `approve-write-off` asks, and
    is answered, as `root:approve-write-off`. A policy's own name is one key segment, so it holds
    no `:`, and the root's names are apart from every run's."""

    def scoped(config: PolicyConfig) -> PolicyConfig:
        policy = Name(config.policy)
        return config.model_copy(update={"policy": compose_key(t"root:{policy}").stored()})

    return tuple(map(scoped, root.policies))


def conjoined(root: Governance | None, own: Governance | None) -> Governance | None:
    """The one gate that holds `root`'s policies, named in the root's scope, and the run's `own`,
    under the run's gate name, else the root's. Each scope's policies ask, and are answered, apart,
    so the root and the run may each hold a policy of one name under rulers of their own."""
    match root, own:
        case Governance() as held, Governance() as given:
            return given.model_copy(update={"policies": (*_rooted(held), *given.policies)})
        case Governance() as held, None:
            return held.model_copy(update={"policies": _rooted(held)})
        case None, _:
            return own


class RecordedGovernance(BaseModel):
    """What governs a run, as it records it on its tape when it is admitted: its own governance,
    `None` for a run its root alone governs, and the run its gate's asks are written under. The
    run's replay and a fork of it are governed by this record, whatever their registration says."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    governance: Governance | None
    gate_run: str


# --- the rows an approval writes: its ask before it parks, and who ruled -----------------------

ASKED = "approval_asked"
"""The kind of the ledger row that carries a park's ask to whoever answers it."""

RULED = "approval_ruled"
"""The kind of the ledger row that records who answered a park, and what."""


def _approval_row(row: Literal["asked", "ruled"], state: GateState) -> Key:
    """Where an approval's rows live: the gate, the run, its generation, the pass, and where the
    gated op runs, its gather branch included; a gate no walk places names it by the park."""
    gate, run, generation = Name(state.gate), Run(state.run_id), Index(state.generation)
    passed = Index(state.pass_n)
    where = state.park_name if state.placement is None else state.placement
    match row:
        case "asked":
            return compose_key(
                t"approval-asked:{gate},{run},generation={generation:default=0},"
                t"pass-n={passed:default=0};{where:domain=any}"
            )
        case "ruled":
            return compose_key(
                t"approval-ruled:{gate},{run},generation={generation:default=0},"
                t"pass-n={passed:default=0};{where:domain=any}"
            )
        case unreachable:
            assert_never(unreachable)


def announced(parked: Park, state: GateState) -> WorkflowOp:
    """The park's ask as a ledger row, written before the run parks: the prompt, each ask's
    detail and the effect it binds, so whoever answers reads the terms before ruling on them;
    and the park, by its name and its frames.

    A ledger's ids are unique across runs, so the row is named by the gate, the run, its
    generation and the pass, and by where the gated op runs: two resolutions gathered in one run
    write two rows, and two gates on one op a row each."""
    return AppendLedgerRow(
        row=LedgerRow(
            event_id=_approval_row("asked", state),
            kind=ASKED,
            ask=fuse_prompt(parked),
            detail=[dict(ask.detail) for ask in parked.asks],
            binds={ask.policy: ask.binds for ask in parked.asks if ask.binds is not None},
            park=state.park_name.stored(),
            frames=[] if state.placement is None else split_frames(state.placement.stored())[0],
        )
    )


def _asked(rows: Iterable[Mapping[str, Any]], wake_event: str) -> Mapping[str, Any]:
    """The ask row of the park registered as `wake_event`, read from `rows`: the latest row naming
    that park under the same frames. A fork's rename of the park is dropped first, since the ask
    row holds the name the gate asked under, which the fork's wake event renames."""
    parked = split_frames(_as_asked(wake_event))

    def here(row: Mapping[str, Any]) -> bool:
        frames, identity = split_frames(row["park"])
        return parked == ((*row["frames"], *frames), identity)

    (*_, row) = [row for row in rows if row["kind"] == ASKED and here(row)]
    return row


def _as_asked(wake_event: str) -> str:
    """`wake_event` with a fork's leading rename (a term tagged by `QUALIFYING_TAGS`) dropped: the
    park's name as its gate asked it. A name that opens with no such tag is returned as it is,
    unparsed."""
    if wake_event.partition(":")[0] not in QUALIFYING_TAGS:
        return wake_event
    key = Key.parse(wake_event)
    terms = key.terms()
    at = next((i for i, term in enumerate(terms) if term.tag not in QUALIFYING_TAGS), len(terms))
    return render_terms(terms[at:], key.structure().occurrence) if at else wake_event


def bindings(rows: Iterable[Mapping[str, Any]], wake_event: str) -> Mapping[str, Segment]:
    """The digest each ask binds at the park registered as `wake_event`, by policy, read from the
    ask rows in `rows`, the latest that names the park.

    For a fork's park, pass its base's rows and then the fork's own, in that order: a fork asks in
    its tail under the park name its base asked under, so its own ask must come last to be the
    one read, and an ask in its prefix is found among the base's."""
    row = _asked(rows, wake_event)
    return {policy: Segment(digest) for policy, digest in row["binds"].items()}


def ruled(parked: Park, state: GateState, by: Segment | None, answer: Any) -> WorkflowOp:
    """Who ruled on a park, and what, as a ledger row under its ask's coordinates."""
    return AppendLedgerRow(
        row=LedgerRow(
            event_id=_approval_row("ruled", state),
            kind=RULED,
            ruler=by,
            answer=to_jsonable_python(answer),
        )
    )
