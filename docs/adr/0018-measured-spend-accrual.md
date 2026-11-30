# ADR-0018: Measured-spend accrual: usage in the checkpoint for the in-task trip, the ledger for a cross-task pool, and a confluent per-branch fold with no lock

- **Date:** 2026-07-17
- **Status:** Accepted. Built: the `{result, usage}` checkpoint envelope behind the spawn-param
  recorded format (`FORMAT_PARAM`, `RecordedFormat` in [`src/effective/cost.py`](../../src/effective/cost.py)), the handler-owned
  replay-derived meter with per-branch subtotals folded at the gather barrier, the sequential
  trip and park (`MeasuredBudget`, `enforce_measured` in [`src/effective/budget.py`](../../src/effective/budget.py), driven by
  `DurableHandler._enforce_measured`), the accrual carry across a `respawn`, conformance on both
  engines, and equal per-branch shares inside a `gather` or race (§4, §5) for runs spawned with
  the `budget.shares` feature (§2). Unbuilt: the cross-task pool (§6), the ledger half of the dual
  write, and the per-generation ceiling's enforcement (§5). The handler is the one driver (§8).
- **Relates to:** [ADR-0002](0002-harness-layer-stack.md) (harness layers: `metered` is a `@domain_layer`), [ADR-0008](0008-dynamic-workflows-as-ops-applicative-parallelism.md) (applicative
  `gather` and structural checkpoint keying), [ADR-0009](0009-durable-backend-two-regimes-taskcontext.md) (one `TaskContext`, no SQLite-specific
  handler), [ADR-0016](0016-formalization-and-operational-semantics.md) (the serialization-injectivity family), [ADR-0019](0019-govern-serve-composition-combinators.md) (why a `govern` gate does not
  drive the budget, §6).

## Context

The structural budget dimensions (depth, breadth) are deterministic threaded counters with no
handler-side state. The measured dimensions (dollars, tokens) are different: their trip depends on
nondeterministic spend reported by the provider.

**The meter is empty after replay.** Spend is accrued by `metered`, a `@domain_layer`, inside the
checkpoint thunk. Replay returns the committed value without running the thunk, and the checkpoint
stores the bare result, so the meter reads zero after any replayed prefix and the layer can never
re-trip. The trip has to become a function of recorded state.

Three mechanisms were candidates:

| mechanism | idea |
|---|---|
| (i) usage in the checkpoint | record usage beside the result, so replay re-folds it and the trip re-derives at the same op |
| (ii) a recorded budget-poll op | a checkpointed poll at each gated boundary |
| (iii) ledger-projected spend | fold spend from the canonical ledger |

They are not parallel alternatives. (ii) records the trip verdict rather than the spend: a poll
after a resume runs its thunk fresh and reads the same empty meter, so (ii) as a trip source
re-imports the bug. (iii) as the in-task trip source has a replay-prefix problem: on replay the
ledger already holds the whole run's rows, so a fold at op 3 would see op 9's spend, and bounding
it to the replayed prefix means correlating rows to op positions, which the checkpoint stream
already does. So (iii) as a trip is (i) with extra steps. But (iii) is the only mechanism for a
pool shared across tasks, since a Python object cannot cross a `spawn` to another worker. The real
axis is where spend becomes recorded state, and the two stores play different roles.

## Decision

### 1. Roles: (i) for the in-task trip, (iii) for a cross-task pool and audit, (ii) dropped

| job | mechanism | why |
|---|---|---|
| in-task measured trip (the park gate) | (i) usage in the checkpoint | re-derives at the same op on replay; the checkpoint stream already correlates spend to op positions |
| cross-task spend pool and canonical audit | (iii) ledger-projected spend | the pool must live in a shared store, and spend is a business fact whose canonical home is the ledger |
| observables such as wall-clock | the recorded-poll pattern of (ii) | a poll records an observation; it cannot source a spend trip |

Writing the provider's usage to both the checkpoint and the ledger is a dual write of one fact,
which the bookkeeper invariant permits; computing either book from the other stays forbidden.

### 2. The envelope, and a versioned recorded format

Accrual moves above the checkpoint boundary by enveloping the model call's `Step` checkpoint value
as `{result, usage}` on the same row. A separate `usage:{op_key}` row is broken by a crash between
the two commits: the first step replays without its thunk, and the usage lived only in the provider
response.

Sniffing for a dict with `result` and `usage` keys would collide with a legitimate workflow result
of that shape, so the record says what it is: a run's `RecordedFormat` is fixed at spawn in its
immutable params under the reserved key `__recorded_format__` (`FORMAT_PARAM`), read by
`RecordedFormat.from_params`. The engines' `spawn` marks every run it spawns with the newest
format, whatever mark its params carry, and the handler marks a spawned child and a respawned
generation the same way, so a workflow cannot set it. A producer that spawns through
the raw Absurd SDK marks its params with `marked`. A spawn param is present or absent from birth,
immutable and replayed identically, so no task holds rows of two formats.

`RecordedFormat.V1`, stored as `"v1"`, is the one format: a model call records `{result, usage}`,
decided by the op class alone (an unmetered domain records zero usage), and every answer to an
authority park is a ruling naming who ruled. With one format nothing chooses between formats, so
a run's format is read for one purpose: to refuse a record this release cannot read. A handler
reads it from its task context, and no argument names it:

| the context | answers |
|---|---|
| an engine's, on either Absurd adapter or SQLite | the format its task's stored params mark, read from the store, never from the dict the task body was handed |
| an in-process one | the newest: a log held in memory does not outlive the release that wrote it |
| a gather or race branch's | its parent's context's, which reads the store once per run |

Params without the key, which every run recorded before the format carries, or marking a format
this release does not read, are `UnreadFormat` where the handler is built, unretried; so is a
context that does not answer the format at all. A fork reads its base's params and its own task's
record, and refuses either before it delivers its delta or writes its genesis; a measured export
refuses an unread base before it exports a step. A fork's delta is the one answer at its fork
point: the genesis records it, and the fork delivers it to the child itself.

A second format has three things to decide that one format does not: whether a child or a fork
records under its parent's format, how each decoder chooses by format, and what format an
exported step carries.

A refused run has no workflow effect: no step, event, ledger row, domain call, seal, or answer from
the workflow. The engine keeps its own books: the worker's claim on the task, and the `Failed`
answer it sends a parent's done event.

The format grows additively, and a change that cannot is a new format:

| rule | what holds |
|---|---|
| a record says what it is | the format is in the params under a key no earlier release wrote; a stored answer is a ruling around its payload |
| a reader is strict about shape | it refuses a shape it does not know by name (`UnreadFormat`, `RecordedValueRejected`, `UnruledAnswer`), and ignores an optional key it does not know |
| a change is additive | a new field is optional, and its default reads an older record as it was written; an optional field of a ruling goes inside `__ruling__` |
| a change of behavior inside a format is a feature | a run's params record the features it runs under (`__recorded_features__`) as a JSON object from each `cost.Feature`'s dotted name to a boolean, read as an `effective.config` `Config` over `cost.BEFORE`, the base that binds each feature to the behavior runs had before it; a run whose params bind none replays as it was written, and one naming a feature this release does not know is `UnreadFeatures`. A fork runs under its base's features. A revision number inside a format would be a second format version under another name, so there is none |
| a change that is not additive is a new format | the release refuses a run under the older format by name before its walk, and an operator finishes such runs under the release that spawned them |
| each sync proves it | runs banked under the released tree resume under the new one as they did there, or fail by name where the format broke (`tests/fixtures/public-runs/`) |

Pinned by `test_a_bare_model_checkpoint_fails_loud_not_silent`
([`tests/test_budget_accrual.py`](../../tests/test_budget_accrual.py)),
`test_a_child_records_under_the_newest_format`
([`tests/test_spawn_identity.py`](../../tests/test_spawn_identity.py)),
`test_a_banked_run_resumes_as_it_did_there_or_fails_by_name`
([`tests/test_public_runs_resume.py`](../../tests/test_public_runs_resume.py)) and
`test_an_engine_marks_every_run_it_spawns` and `test_this_release_records_one_format`
([`tests/test_contract_at_spawn.py`](../../tests/test_contract_at_spawn.py)), and
`test_every_build_of_a_handler_refuses_a_run_whose_record_marks_no_format` and
`test_a_fork_of_a_run_whose_format_is_unread_is_refused_before_it_writes`
([`tests/test_the_record_decides_the_format.py`](../../tests/test_the_record_decides_the_format.py)).

### 3. A handler-owned, replay-derived meter

`metered` cannot host the enforcement trip: it is a `@domain_layer`, which may not yield an
`AwaitEvent`, and it sits below the checkpoint. The fold moves to op grain, above `ctx.step`,
owned by `DurableHandler`.

- The handler drives the domain's `run_metered`, which returns `(result, usage)` without
  `metered`'s unwrap. The handler writes the envelope, unwraps above the checkpoint, and the
  workflow still receives the bare result, so workflow code is unchanged.
- The trip reads the handler's replay-derived meter: a park reads recorded state, never a live
  side channel.
- `MeteredInterpreter.meter` is live telemetry and not an enforcement bookkeeper. Kept as
  telemetry, it is constructed with `budget=None`, since a `CostBudget` makes its pre-forward
  `exceeded()` refusal a second enforcement point racing the handler's trip. In the tree the
  budget-bearing constructions are agent benches ([`src/agent/eval.py`](../../src/agent/eval.py),
  [`src/agent/contrastbench.py`](../../src/agent/contrastbench.py), [`src/agent/skillsbench.py`](../../src/agent/skillsbench.py), [`src/agent/debug.py`](../../src/agent/debug.py)), which run
  in-process and are the case this permits.

### 4. Concurrency: a per-branch fold at barriers, no lock

| design | verdict | evidence |
|---|---|---|
| per-branch subtotal, folded at the gather barrier in branch-index order | confluent on every schedule, lock-free by construction (proved for a flat gather of branch programs that go on by the gate's answer, each under a fixed branch-local limit) | Lean `Effective.Budget.drained_run_eq_alone` (a conservation law) and its corollary `operational_confluent`; Quint `budget_confluence.qnt` `branchesDecideAlone` |
| one shared meter gated mid-branch | the trip fires at a schedule-dependent op, so replay diverges | Lean `shared_gate_order_dependent`; the `sharedMeter = true` tooth in [`scripts/formal_checks.sh`](../../scripts/formal_checks.sh) |
| a shared meter behind a lock | still non-confluent: a lock cures lost updates, not the trip's schedule dependence | Lean `shared_lock_insufficient`; the Quint model is atomic and still violates confluence |

Each branch handler accrues into its own subtotal, single-threaded within the branch, and the
parent sums them at the barrier. Enforcement in the middle of a fan-out is a per-branch share,
fixed when the structure begins and checked against the branch's own subtotal, so each branch's
refusals follow from its own op order and the confluence above, proved for fixed branch-local
limits, still holds (§5). The locks on `CostBudget.add` and
`MeteredInterpreter._accrue` keep the telemetry totals correct under concurrent accrual and play
no part in enforcement.

### 5. The trip, the park, and the grant name

`MeasuredBudget(run_id=..., overall=..., per_generation=..., on_exhaust=...)` is the measured
ceiling. At a sequential program point, before a v1 model call, the handler classifies with
`enforce_measured`:

| outcome | when | effect |
|---|---|---|
| `Cleared` | spend is under `overall + Σ grants` | the call runs |
| `Parked` | over the ceiling, `on_exhaust="park"` (the default), no answer delivered for this trip | parks on `budget-grant:{run_id},{trip}` |
| `Exceeded` | over the ceiling with `on_exhaust="fail"`, or the grant answers `stop` or a non-positive amount | raises `BudgetRefused` |

A positive `Grant.add_dollars` refills and re-checks. `trip` counts recorded prior trips, so it is
deterministic and a grant name never answers a later trip. The run id is in the name because
durable event names are global. `on_exhaust="fail"` serves an unattended batch.

The trip is a pre-check: it refuses or parks the next call once spend has reached the ceiling, and
a call's cost is unknown until it runs. The handler is its one driver: it checks before each
metered model `Step` that reaches dispatch, after every op layer, so a model step a layer injects
is checked too, and it parks on `budget-grant:{run_id},{trip}`. A free tool call spends nothing
and is not checked. For spend whose usage is checkpointed, in a sequential run, the bound is
**`spend ≤ overall + Σ grants + one in-flight call`**, bounded and non-compounding. A call billed
before it failed, and each retry of it, is outside that spend (Consequences). Lean states it
as `run_bounded_by_limit_grants_and_one_call` with `run_overshoot_is_tight` in
`EnforceMeasured.lean`; the conformance pin is
`test_measured_trip_just_sufficient_grant_respects_the_overshoot_bound`.

In a run spawned with the `budget.shares` feature (`cost.Feature`), a `gather` or race of `n`
branches gives each an equal share of what its frame had left when it began (`govern.Share`): a
branch may spend `fraction * (ceiling - base)` of its own. `fraction` is the product of the `1/n`
down the nesting. `base` is the frame's spend counted as the run's, defined by the recurrence
`child.base = parent.base + parent.spent / parent.fraction` from a root of zero, so a nested branch
splits what its parent had left. The ceiling is the limit and the grants the trip takes at
`start`, the run's own spend when the outermost structure around the branch began, from the
answers the run held then, so an answer arriving inside a branch cannot enlarge its share. A
branch's next model call is refused once its own spend reaches its share. A flat gather whose
branches make sequential calls spends at most what was left plus one call per branch
(`gather_within_room_and_one_call_per_branch` in `EnforceMeasured.lean`); a nested one overshoots
by up to one call for every branch it holds, nested branches included, which is not proved.

The share check is branch-local: a branch's refusals follow from its share, fixed when the
structure began, and its own recorded spend. The barrier folds the branches' subtotals in index
order, a round that raised included when no branch parked, and a share a branch leaves unspent
returns to the run there. A race's stored choice and horizon constrain how a replay stops its
losers. Branches never park for budget, in either mode: the next sequential trip point after the
barrier drives the run's one grant sequence, which may park again when a grant falls short, and
the handler's grant name, which carries no branch frame, stays one per trip. Equal shares are the
one split; a weighted split or redistribution is deferred. A run spawned without the feature
replays as it was written: its branches' calls are not checked, and the barrier folds their
spend. Deep research, whose tasks a budget gate held before the feature, refuses such a task
before it asks anything (`QueuedBeforeShares`).

Across a `respawn` chain the two ceilings ask different questions: `overall` caps the run across
every generation, and `per_generation` is an allowance that re-arms. The handler carries its
accrual `(spent, granted, trips)` to the successor in a reserved spawn param (`ACCRUAL_PARAM`), so
`overall` holds across generations. `enforce_generation`, the per-generation transition on
`generation-grant:{run_id},{generation},{trip}`, is written and driven by no handler; pinned as a
strict xfail, [`tests/test_respawn_durable.py::test_a_per_generation_ceiling_is_ACTUALLY_ENFORCED`](../../tests/test_respawn_durable.py).

### 6. The cross-task pool: a shared store, serialized by the database

A budget shared across a durable subagent tree is append-only usage rows and a projected spend
total. A gate at spawn grain reserves or consumes against the projection, coarse by nature, so its
cost scales with the spawn rate. Serialization is a database transaction (an atomic reserve or
`UPDATE … SET spent = spent + :u`), since cross-task state must live in a shared store anyway.
Whether the substrate is a budget row with atomic reserve and consume or a ledger-projected fold
is decided when the pool is built.

### 7. One change, both engines

There is one durable handler over the `TaskContext` protocol ([ADR-0009](0009-durable-backend-two-regimes-taskcontext.md)), so the envelope and the
fold land once, in `DurableHandler` and its serde, and [`tests/_conformance.py`](../../tests/_conformance.py) carries the gates
to both engines. The pins in [`tests/test_conformance.py`](../../tests/test_conformance.py) cover park, grant and resume
(`test_measured_trip_parks_grants_and_resumes`), worker death
(`test_measured_trip_survives_worker_death`), the overshoot bound, `trip` re-derived across
replays with several grants, and a concurrent runaway inside a `gather`
(`test_measured_concurrent_gather_runaway_trips_deterministically`, with its worker-death twin).
Branch shares are pinned on both engines in
[`tests/test_gate_meter.py`](../../tests/test_gate_meter.py) (`test_each_branch_spends_an_equal_share_of_what_the_run_has_left`).

### 8. One driver, so a `respawn` carries every grant

The budget has one driver, the handler, whose spend, grants and trips carry across a `respawn`
(§5), so a successor keeps the ceiling its predecessor's grants raised. A `govern` gate does not
drive a budget ([ADR-0019](0019-govern-serve-composition-combinators.md) §6): a gate sees only the ops above it, so a model step a layer
below it injects would pass, and a gate's answers live in a per-attempt run scope a successor
starts empty.

## The `at` index convention

The measured machinery indexes ops at several sites in two coordinate systems: all ops (every
yielded op, what "fork at the review decision" means) and Step-only (what the free-replay prefix
counts). The public `at` is all-ops, `OpIndex`; the Step-only `StepIndex` is internal; and one
named conversion, `to_step_index` in [`src/effective/fork.py`](../../src/effective/fork.py), crosses at the one boundary. Both are
`NewType`s, so `ty` rejects one where the other is wanted. The conversion's agreement with the
bridge's own Step filter is pinned in [`tests/test_at_index.py`](../../tests/test_at_index.py). The theorems here are stated over
concern-local sub-streams (the trip index, the cost list), so the conversion is a precondition
below them; a Lean boundary law waits until the crossing has more than one site.

## Alternatives rejected

| alternative | why it lost |
|---|---|
| (ii), a recorded budget poll, as the in-task trip source | a post-resume poll reads the empty meter |
| (iii), ledger-projected spend, as the in-task trip source | bounding the fold to the replayed prefix reinvents the checkpoint stream's op-position correlation, plus a query per gate |
| a lock on a shared meter | fixes the total, not the trip; formally non-confluent even when atomic |
| usage in a separate `usage:{op_key}` checkpoint row | broken by a crash between the result commit and the usage commit |
| a start-of-task checkpoint marker for the contract version | absent from a fresh task until its first step writes it, so the first step cannot read it |
| a reader per earlier format, kept until its runs retire | nobody can observe when an adopter's runs retire, so the readers never leave |

## Consequences

- The measured park and ask is available: a run that crosses its ceiling waits durably for a
  grant, resumable from recorded state, with per-seam spend attribution, and a fork can re-run the
  free recorded prefix and probe both grant arms before the grant is decided.
- Enabling it is a handler-side choice: pass the handler a `MeasuredBudget`. The handler reads the
  run's recorded format from its task context, so no argument names it.
- `CallTool` cost is out of scope until a tool reports usage; only model-call `Usage` is
  enveloped. Tokens ride the same `Usage`.
- A caller that wraps a failure after it obtained usage raises `cost.Billed`: the telemetry meter
  and the call's error span count that usage, and the handler's meter, which reads checkpoints,
  does not, so the recorded spend can be below what was paid.
- A grant reaches the budget only as the answer to its own trip's park,
  `budget-grant:{run_id},{trip}`, so a ruling on another policy's park cannot grant. Who may
  answer that park is not checked: whoever can emit the event grants.
- The benches (`agent/eval.py`, `agent/skillsbench.py`) report `MeteredInterpreter.meter`, the
  telemetry total, which counts billed failures; the handler's meter is the enforcement total.
