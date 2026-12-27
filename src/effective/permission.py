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

A **tier** is ``op -> Generator[WorkflowOp, Any, Verdict]``: it may yield ops, as one that reads
the ledger does, or return a verdict at once, as ``rules`` does. The descent re-derives on replay
from recorded state, with no captured continuation.

A person is asked by a gate: ``govern(as_policy([...]))`` folds the same tiers and parks when they
all defer, for an approval that names the op's effect.
"""

from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal, InvalidOperation
from enum import Enum
from itertools import takewhile
from typing import Annotated, Any, Literal, assert_never

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    field_validator,
)
from pydantic_core import to_jsonable_python

from effective.decision import split_decision
from effective.govern import (
    ApprovalRequest,
    GateState,
    Park,
    Policy,
    Proceed,
    Refused,
    answers_for,
    approver_of,
    fuse_prompt,
    govern,
    park,
    refuse,
)
from effective.govern import Verdict as Gating
from effective.handlers.base import placed_key
from effective.keys import (
    QUALIFYING_TAGS,
    Index,
    Key,
    Name,
    Run,
    Segment,
    compose_key,
)
from effective.keys.frame import split_frames
from effective.keys.grammar import render_terms
from effective.layers import OpLayer, op_layer
from effective.ops import (
    GOVERNANCE_PARAM,
    AppendLedgerRow,
    LedgerRow,
    WorkflowOp,
)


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

    **Never denies.** Denial stays with an explicit deny-rules tier and the person an
    escalation asks, so a widened (or mis-tuned) allow-set can only auto-settle
    *more*, never *block* — the fail-safe direction. Deterministic (a pure function of the op
    key), so replay re-derives the same verdict (the op-layer rule)."""

    def tier(op: WorkflowOp) -> Generator[WorkflowOp, Any, Verdict]:
        yield from ()  # deterministic: no ops, just the data-driven verdict
        return Allow() if policy.permits(placed_key(op)) else Escalate()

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
    may yield ops, and a settled cascade must never pay for one it does not need.
    `decide` is then a fold over the prefix the driver actually collected — sound precisely
    because a decisive verdict absorbs everything after it (`suffix_absorbed` in `Decide.lean`)."""
    return not isinstance(verdict, Escalate)


def decide(verdicts: Iterable[Verdict], default: Verdict = FAIL_CLOSED) -> Decision:
    """The cascade as ONE explicit transition: an ordered fold — first decisive verdict wins,
    an `Escalate` defers, and an all-escalate run falls to `default` (fail-closed: `Deny`).

    **Total** (always a `Decision`, never an `Escalate` — a misconfigured `Escalate` default
    resolves to `MISCONFIGURED_DEFAULT`), **deterministic** (a pure function of the verdict
    sequence and the default), and **fail-closed** (nothing here can turn silence into an
    `Allow`). Pure: a park is realized by the driver, as `enforce_measured`'s `Parked` is."""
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
the single park, which a tier's `escalate` asks for."""


def _verdict_of(tier: Tier | RuleTier, op: WorkflowOp) -> Verdict:
    """Run one tier for its verdict, accepting either shape a caller has on hand: a bare
    `op -> Verdict`, or an existing `rules(...)` / `allow_table(...)` generator tier (which yields
    nothing and returns the verdict, so it drives to completion immediately).

    A tier that yields an op is refused: under `govern` the gate owns the single park, and a tier
    asks for it by returning `Escalate`."""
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
        f"a govern policy tier must not yield ops, since the gate owns the single park; return "
        f"`Escalate()` to ask for it (the tier yielded {type(yielded).__name__})."
    )


def as_policy(
    tiers: Sequence[Tier | RuleTier],
    *,
    default: Verdict = FAIL_CLOSED,
    on_escalate: Literal["park", "deny"] = "park",
    name: str = "permission",
    prompt: Callable[[WorkflowOp], str] = lambda op: f"approve {placed_key(op).display()}?",
) -> Policy:
    """Permission as a `govern` policy — the classifier half of the unified gate.

    **Escalation IS the park.** The tiers fold by `decide`; if every tier defers, the policy asks
    the gate to park (`on_escalate="park"`, the default) instead of falling to `default`. That is
    safe here in a way a fail-open default never would be, because parking cannot let the op
    through: nothing proceeds until an answer arrives and says `approve`. On an unattended surface
    that cannot park, pass `on_escalate="deny"` and the fold's fail-closed `default` rules.

    The shared default is a named parameter: budget's is park, permission's is
    park-when-attended, and neither is baked into `govern`, which only combines.

    The request shows the op's effect, and the gate checks that an answer names that effect
    (`govern.refuse_an_unbound_decision`). The policy then reads the latest answer under `name`, a
    mapping as `effective approval approve` and `approval reject` write it. An approval lets the
    op proceed. A rejection gives the approver's `reason`, or `not approved` when the approver gave
    none. One answer settles one op, where a budget's grants add up over the run."""

    def policy(op: WorkflowOp, state: GateState) -> Any:
        match answers_for(state, name):
            case []:
                pass
            case [*_, {"decision": "approve"}]:
                return Proceed()
            case answers:
                return _rejection(answers, name, approver_of(state, name))
        verdicts: list[Verdict] = []
        for tier in tiers:
            verdicts.append(_verdict_of(tier, op))
            if decisive(verdicts[-1]):
                break
        if on_escalate == "park" and not any(map(decisive, verdicts)):
            detail = {"op_key": placed_key(op).stored(), "effect": None}  # the gate fills it in
            return park(ApprovalRequest(name, prompt(op), detail))
        match decide(verdicts, default):
            case Allow():
                return Proceed()
            case Deny(reason=reason):
                return refuse(reason, policy=name)
            case unreachable:
                assert_never(unreachable)  # pragma: no cover - `ty` proves this arm dead

    return policy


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


# --- approval policies: who may decide a ledger row, up to how much -------------------------
#
# An approval policy governs ledger rows of one kind: who proposed a row, how much it measures,
# and each approver's limit. A row measured under the threshold, which `within` admits, proceeds
# without a request. Any other row that no approver's limit covers is refused without one, so a
# policy with no approvers never parks. The rest are decided:
#
# | the latest answer | its approver            | the row                         |
# |-------------------|-------------------------|---------------------------------|
# | none              |                         | parks                           |
# | any               | the row's proposer      | parks again                     |
# | any               | unnamed                 | parks again                     |
# | any               | whose limit is below it | parks again                     |
# | approve           | whose limit covers it   | proceeds                        |
# | any other         | whose limit covers it   | is refused, naming the approver |
#
# A park again says why in its request's `detail["because"]`. The approver is the name the host
# asserts; authenticating it, and granting or withdrawing a limit, are the host's. A
# decision binds the digest of the row it decides, so it cannot approve another.

NOT_APPROVED = "not approved"
BEYOND_EVERY_LIMIT = "no approver's limit covers this amount"

PROPOSERS_DECISION = "its proposer's approval does not count"
UNNAMED_DECISION = "an unnamed decision does not count"
BEYOND_THE_APPROVERS = "the approver's limit does not cover it"
"""Why the policy parks again, as its request's `detail["because"]`."""


def _decided(
    policy: str,
    request: ApprovalRequest,
    state: GateState,
    approvers: Mapping[str, int],
    measured: int | Decimal,
    proposer: str,
) -> Gating:
    """The verdict on a decided row whose `request` names it: by the latest answer and its
    approver."""

    def again(because: str, **more: str) -> Gating:
        detail = {**request.detail, "because": because, **more}
        return park(replace(request, detail=detail))

    match answers_for(state, policy), approver_of(state, policy):
        case [], _:
            return park(request)
        case _, Segment() as approver if approver == proposer:
            return again(PROPOSERS_DECISION)
        case _, None:
            return again(UNNAMED_DECISION)
        case _, Segment() as approver if (
            approver not in approvers or approvers[approver] < measured
        ):
            held = {"limit": str(approvers[approver])} if approver in approvers else {}
            return again(BEYOND_THE_APPROVERS, approver=approver, **held)
        case [*_, {"decision": "approve"}], _:
            return Proceed()
        case answers, approver:
            return _rejection(answers, policy, approver)


def _rejection(answers: Sequence[Any], policy: str, by: Segment | None) -> Gating:
    """A rejection's refusal: the approver's reason, or `not approved` when they gave none."""
    match answers:
        case [*_, {"reason": str(reason)}] if reason:
            return refuse(reason, policy=policy, by=by)
        case _:
            return refuse(NOT_APPROVED, policy=policy, by=by)


class NotAnApproverTable(TypeError):
    """An approval policy's approvers given as something other than a mapping of approver to limit,
    such as one name, whose `in` would match any part of it."""

    def __init__(self, given: str) -> None:
        super().__init__(given)
        self.given = given

    def __str__(self) -> str:
        return (
            f"an approval policy's approvers must map each approver to a limit, not a {self.given}"
        )


def approval_policy(
    policy: str,
    kind: str,
    *,
    prompt: str,
    measure: Callable[[Mapping[str, object]], int | Decimal],
    approvers: Mapping[str, int],
    threshold: int | Decimal,
    terms: Callable[[Mapping[str, object]], dict[str, str]],
    within: Callable[[Mapping[str, object]], bool] = lambda row: True,
    proposer: Callable[[Mapping[str, object]], str] = lambda row: str(row.get("proposed_by", "")),
) -> Policy:
    """A policy over ledger rows of `kind`: a row whose `measure` is under `threshold` and which
    `within` admits proceeds; otherwise it parks for an approver other than its `proposer`, by
    default the row's `proposed_by`, whose limit in `approvers` covers the measure. A measure no
    approver's limit covers is refused without a request."""
    if not isinstance(approvers, Mapping):
        raise NotAnApproverTable(type(approvers).__name__)

    def decide(op: WorkflowOp, state: GateState) -> Gating:
        match op:
            case AppendLedgerRow(row=row) if row.kind == kind:
                pass
            case _:
                return Proceed()
        fields = row.model_dump(mode="json")
        measured, proposed = measure(fields), proposer(fields)
        if measured < threshold and within(fields):
            return Proceed()
        if not any(limit >= measured for limit in approvers.values()):
            return refuse(BEYOND_EVERY_LIMIT, policy=policy)
        request = ApprovalRequest(policy, prompt, terms(fields) | {"proposer": proposed})
        return _decided(policy, request, state, approvers, measured, proposed)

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


class ApprovalPolicy(BaseModel):
    """An `approval_policy` as data, so a run can pin it and a child it spawns rebuild the same
    policy. It is the policy: a gate calls it on each op."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: Literal["approval"] = "approval"
    policy: PolicyName
    row: str
    """The kind of ledger row the policy gates."""
    prompt: str
    measure: str | None = None
    """The row's field whose number, a decimal such as a total, the approvers' limits cover; `None`
    measures a row as 1."""
    approvers: dict[str, int]
    threshold: int | Decimal = 0
    """The measure at which a row begins to need approval. A row under it that satisfies `within`
    proceeds. Any other is asked of an approver whose limit covers it, and refused when none does.
    At `0`, that is every row that measures zero or more."""
    within: dict[str, tuple[JsonValue, ...]] = Field(
        default_factory=dict, exclude_if=lambda held: not held
    )
    """The values each named field of a row must hold, strings, whole numbers, or booleans of their
    type, for a row under the threshold to proceed: a row holding another value, or lacking the
    field, asks whatever its measure. Left out of the pinned record when empty, so a policy without
    it keeps the bytes it was pinned with."""
    terms: tuple[str, ...]
    """The row's fields the approver is shown."""
    evidence: tuple[str, ...] = ()
    """The row's fields the approver is shown when the row holds them."""
    proposer: str | None = None
    """Who proposed every row it gates; `None` reads each row's `proposed_by`."""

    def __call__(self, op: WorkflowOp, state: GateState) -> Gating:
        decide = approval_policy(
            self.policy,
            self.row,
            prompt=self.prompt,
            measure=self._measured,
            approvers=self.approvers,
            threshold=self.threshold,
            terms=self._shown,
            within=self._within,
            proposer=self._proposed_by,
        )
        return decide(op, state)

    def _measured(self, row: Mapping[str, object]) -> int | Decimal:
        if self.measure is None:
            return 1
        try:
            measured = Decimal(str(row[self.measure]))
        except InvalidOperation:
            raise NotAMeasure(self.policy, self.measure) from None
        if not measured.is_finite():
            raise NotAMeasure(self.policy, self.measure)
        return measured

    def _within(self, row: Mapping[str, object]) -> bool:
        """Whether each named field is in the row and holds one of its values, of the value's
        type, so `1` is not `True` and `"true"` is not either."""
        return all(
            field in row and _one_of(row[field], values) for field, values in self.within.items()
        )

    @field_validator("within")
    @classmethod
    def _scalars(
        cls, within: dict[str, tuple[JsonValue, ...]]
    ) -> dict[str, tuple[JsonValue, ...]]:
        """A field's values are strings, whole numbers, or booleans, each compared by type."""
        for field, values in within.items():
            for value in values:
                if type(value) not in (str, int, bool):
                    raise NotAScalar(field, value)
        return within

    def _proposed_by(self, row: Mapping[str, object]) -> str:
        return str(row.get("proposed_by", "")) if self.proposer is None else self.proposer

    def _shown(self, row: Mapping[str, object]) -> dict[str, str]:
        held = (k for k in self.evidence if k in row)
        return {k: str(row[k]) for k in self.terms} | {k: str(row[k]) for k in held}


def _one_of(held: object, values: tuple[JsonValue, ...]) -> bool:
    return any(type(held) is type(value) and held == value for value in values)


class NotAScalar(ValueError):
    """A value `within` names for a field that is not a string, a whole number, or a boolean."""

    def __init__(self, field: str, value: object) -> None:
        super().__init__(field, value)
        self.field, self.value = field, value

    def __str__(self) -> str:
        return f"within's {self.field!r} holds {self.value!r}, not a str, int, or bool"


class NotAMeasure(ValueError):
    """A row whose measured field is not a finite number, which no limit can be compared with."""

    def __init__(self, policy: str, measure: str) -> None:
        super().__init__(policy, measure)
        self.policy, self.measure = policy, measure

    def __str__(self) -> str:
        return f"{self.policy} measures {self.measure}, which the row holds as no finite number"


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


type PolicyConfig = Annotated[ApprovalPolicy | PositiveConfig, Field(discriminator="kind")]


class NamedTwice(ValueError):
    """Two of one gate's policies under one name, so one decision would answer both."""

    def __init__(self, names: list[str]) -> None:
        super().__init__(names)
        self.names = names

    def __str__(self) -> str:
        return f"a gate's policies are each named once; named twice: {self.names}"


def _gated(config: PolicyConfig) -> frozenset[tuple[str, str]]:
    """`config`'s name beside each kind of ledger row it gates."""
    match config:
        case ApprovalPolicy(policy=policy, row=row):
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

    def approvers(self) -> frozenset[str]:
        """Everyone its approval policies' approver tables name."""
        return frozenset().union(
            *(config.approvers for config in self.policies if isinstance(config, ApprovalPolicy))
        )

    def layer(self, run_id: str) -> OpLayer[Any]:
        """The gate for `run_id`, writing each request and decision as an approval's rows."""
        return govern(
            *self.policies,
            gate=self.gate,
            run_id=run_id,
            announce=announced,
            decided=decided,
            revocable=True,
        )


class Unpinned(Enum):
    """A registration that declares nothing of its runs' governance, so its spawns leave it
    unspecified."""

    UNPINNED = "unpinned"


UNPINNED = Unpinned.UNPINNED
"""A registration's governance when it declares none: a spawn pins nothing, and the worker that
claims the run governs it by the governance its own body builds."""

type Governing = Governance | Callable[[Mapping[str, Any]], Governance | None] | None
"""How a registration governs the runs spawned of it: by a value, `None` for none, or by a
function of a run's params, as a gate its carried config sets."""


def pinned_at_spawn(params: Mapping[str, Any], declared: Governing | Unpinned) -> dict[str, Any]:
    """`params` with the governance `declared` resolves to pinned in them. A pin already in
    `params` is kept, `None` included, and an unpinned declaration leaves them unchanged."""
    resolved = UNPINNED if GOVERNANCE_PARAM in params else resolved_over(params, declared)
    if resolved is UNPINNED:
        return dict(params)
    pin = None if resolved is None else resolved.model_dump(mode="json")
    return {**params, GOVERNANCE_PARAM: pin}


def resolved_over(
    params: Mapping[str, Any], declared: Governing | Unpinned
) -> Governance | Unpinned | None:
    """The governance `declared` gives a run of `params`: its value, or what its function of
    `params` returns."""
    match declared:
        case Governance() | Unpinned() | None:
            return declared
        case Callable():
            return declared(params)
        case unreachable:
            assert_never(unreachable)


_REGISTERED: ContextVar[Governing | Unpinned] = ContextVar("registered", default=UNPINNED)
"""The governance the registration of the task being worked declares, which governs a run its
spawn left unpinned."""


def declaring[R](
    declared: Governing | Unpinned, body: Callable[[dict[str, Any], Any], R]
) -> Callable[[dict[str, Any], Any], R]:
    """`body`, run with `declared` as the registration's governance, as an engine runs a task it
    registered."""

    def run(params: dict[str, Any], ctx: Any) -> R:
        token = _REGISTERED.set(declared)
        try:
            return body(params, ctx)
        finally:
            _REGISTERED.reset(token)

    return run


def registered_over(params: Mapping[str, Any]) -> Governance | None:
    """The governance the registration of the task being worked declares for a run of `params`,
    `None` when it declares none."""
    resolved = resolved_over(params, _REGISTERED.get())
    return None if resolved is UNPINNED else resolved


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
    """A decision from outside a run by someone the approver tables of its store's root, at the
    revision in force, do not name."""

    def __init__(self, by: str, revision: int) -> None:
        super().__init__(by, revision)
        self.by, self.revision = by, revision

    def __str__(self) -> str:
        return f"{self.by} is in no approver table of the root at revision {self.revision}"


def refuse_an_unregistered_approver(root: RootScope | None, payload: object) -> None:
    """Raise `Unregistered` when `payload` is a decision by someone outside `root`'s register: the
    approvers its approver tables name. A store with no root registers no one, and refuses no
    one."""
    match root, split_decision(payload):
        case RootScope(governance=governance, revision=revision), (Segment() as by, _) if (
            by not in governance.approvers()
        ):
            raise Unregistered(by, revision)
        case _:
            return


def rooted(root: Governance) -> tuple[PolicyConfig, ...]:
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
    so the root and the run may each hold a policy of one name under approvers of their own."""
    match root, own:
        case Governance() as held, Governance() as given:
            return given.model_copy(update={"policies": (*rooted(held), *given.policies)})
        case Governance() as held, None:
            return held.model_copy(update={"policies": rooted(held)})
        case None, _:
            return own


class RecordedGovernance(BaseModel):
    """What governs a run, as it records it on its tape when it is admitted: its own governance,
    `None` for a run its root alone governs, and the run its gate's requests are written under. The
    run's replay and a fork of it are governed by this record, whatever their registration says."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    governance: Governance | None
    gate_run: str


# --- the rows an approval writes: its request before it parks, and who decided
# -----------------------

REQUESTED = "approval_requested"
"""The kind of the ledger row that carries a park's request to whoever answers it."""

DECIDED = "approval_decided"
"""The kind of the ledger row that records who answered a park, and what."""


def _approval_row(row: Literal["requested", "decided"], state: GateState) -> Key:
    """Where an approval's rows live: the gate, the run, its generation, the pass, and where the
    gated op runs, its gather branch included; a gate no walk places names it by the park."""
    gate, run, generation = Name(state.gate), Run(state.run_id), Index(state.generation)
    passed = Index(state.pass_n)
    where = state.park_name if state.placement is None else state.placement
    match row:
        case "requested":
            return compose_key(
                t"approval-requested:{gate},{run},generation={generation:default=0},"
                t"pass-n={passed:default=0};{where:domain=any}"
            )
        case "decided":
            return compose_key(
                t"approval-decided:{gate},{run},generation={generation:default=0},"
                t"pass-n={passed:default=0};{where:domain=any}"
            )
        case unreachable:
            assert_never(unreachable)


def records_a_decision(key: Key) -> bool:
    """Whether `key` is the recorded step of a `decided` row, whatever scope or branch it is in. A
    step of any other kind may hold a value of the same shape."""
    _frames, identity = split_frames(key.stored())
    return identity.startswith("ledger;approval-decided:")


def announced(parked: Park, state: GateState, effect: Segment) -> WorkflowOp:
    """The park's requests as one ledger row, written before the run parks, so whoever answers
    reads the terms before deciding: the fused prompt, each policy's terms, the digest of the
    effect each binds, `effect`, and the park, by its name and its frames.

    A ledger's ids are unique across runs, so the row is named by the gate, the run, its
    generation, and the pass, and by where the gated op runs: two resolutions gathered in one run
    write two rows, and two gates on one op a row each."""
    return AppendLedgerRow(
        row=LedgerRow(
            event_id=_approval_row("requested", state),
            kind=REQUESTED,
            request=fuse_prompt(parked),
            detail=[dict(request.detail) for request in parked.requests],
            binds={request.policy: effect for request in parked.requests},
            park=state.park_name.stored(),
            frames=[] if state.placement is None else split_frames(state.placement.stored())[0],
        )
    )


type Place = tuple[tuple[str, ...], str]
"""Where a park sits: its frames, outermost first, and its identity within the innermost."""


def request_place(row: Mapping[str, Any]) -> Place:
    """The place of the park a request row names."""
    frames, identity = split_frames(row["park"])
    return (*row["frames"], *frames), identity


def park_place(wake_event: str) -> Place:
    """The place of the park registered as `wake_event`, with a fork's rename dropped: a request
    row holds the name the gate asked under, which a fork's wake event renames. A fork-qualified
    name the key grammar refuses raises `KeySyntaxError`."""
    return split_frames(_as_requested(wake_event))


def forked_by(wake_event: str) -> tuple[str, ...]:
    """The child run ids of the forks whose renames lead `wake_event` (`fork:<child>;`), outermost
    first, or `()` for a park of a run that is no fork's."""
    if wake_event.partition(":")[0] not in QUALIFYING_TAGS:
        return ()
    leading = takewhile(lambda term: term.tag in QUALIFYING_TAGS, Key.parse(wake_event).terms())
    return tuple(
        term.coordinates[0].render() for term in leading if term.tag == "fork" and term.coordinates
    )


def request_row(rows: Iterable[Mapping[str, Any]], wake_event: str) -> Mapping[str, Any] | None:
    """The request row of the park registered as `wake_event`, read from `rows`: the latest row at
    the park's place (`park_place`), or `None` when no row names it. Errors raised while parsing a
    fork-qualified name propagate."""
    parked = park_place(wake_event)
    asked = [row for row in rows if row["kind"] == REQUESTED and request_place(row) == parked]
    return next(reversed(asked), None)


def _as_requested(wake_event: str) -> str:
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
    """The digest each request binds at the park registered as `wake_event`, by policy, read from
    the request rows in `rows`, the latest that names the park.

    For a fork's park, pass its base's rows and then the fork's own, in that order: a fork asks in
    its tail under the park name its base asked under, so its own request must come last to be the
    one read, and a request in its prefix is found among the base's."""
    match request_row(rows, wake_event):
        case None:
            raise NoRequest(wake_event)
        case row:
            return {policy: Segment(digest) for policy, digest in row["binds"].items()}


class NoRequest(LookupError):
    """A park no request row names, so no decision on it binds an effect."""

    def __init__(self, wake_event: str) -> None:
        super().__init__(wake_event)
        self.wake_event = wake_event

    def __str__(self) -> str:
        return f"no request names the park {self.wake_event!r}"


def decided(parked: Park, state: GateState, by: Segment | None, answer: Any) -> WorkflowOp:
    """Who decided a park, and what, as a ledger row under its request's coordinates."""
    return AppendLedgerRow(
        row=LedgerRow(
            event_id=_approval_row("decided", state),
            kind=DECIDED,
            approver=by,
            answer=to_jsonable_python(answer),
        )
    )
