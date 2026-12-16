# Coverage, findings, and the gates

This page maps Effective's formal coverage by op, explains how proofs correspond to the code,
records defects the work has found, and states the rules for maintaining the sketches. The sketches
themselves are listed in [`README.md`](README.md).

## Coverage by operation

Effective's op set is closed (`docs/effective-101.md` §2), so its coverage can be stated op by op.
A Lean model covers an op when it gives the op's rules and a theorem holds of them for every
input; a Quint model covers it for the interleavings of a bounded instance.

| op | Lean | Quint | remaining gap |
|---|---|---|---|
| `Step` | [`replay`](sketches/replay.md) (run, replay, a crash's retry); [`futile-retry`](sketches/futile-retry.md) (the tape as an effect) | `retry.qnt` | |
| `AwaitEvent` | [`replay`](sketches/replay.md) (resume, park, a bounded wait's expiry); [`branch-wait`](sketches/branch-wait.md) (a bounded wait in a gather branch); [`revocation`](sketches/revocation.md) (a wait on a past deadline as the gate's revocation check) | `govern_park.qnt` (a gate's park, its decision read back by name on replay), `branch_bounded_wait.qnt` (a bounded wait in a branch), `revocation.qnt` (a wait on a past deadline as the gate's revocation check) | |
| `AppendLedgerRow` | [`replay`](sketches/replay.md) (the store's table, a claim, the crash window, other tasks' rows) | `erp_claim.qnt` (ending rows keyed by round and continuation) | a superseded attempt's append, which the engines' fence refuses (`tests/test_ledger_fence.py`) |
| `ReadLedgerRow` | [`replay`](sketches/replay.md) (a read recorded and replayed); [`write-off`](sketches/write-off.md) abstracts the firm's ledger reads | | |
| `StoreArtifact` | | | no model |
| `SleepUntil` | [`distinct-names`](sketches/distinct-names.md) (its ordinal name) | `branch_bounded_wait.qnt` models a wait's deadline | no model of a standalone sleep's wake |
| `Gather` | [`budget-branches`](sketches/budget-branches.md) (accrual); [`distinct-names`](sketches/distinct-names.md) (branch names) | `gather.qnt`, `budget_confluence.qnt` | its determinism as a compound op in Lean |
| `Race` | [`race-choice`](sketches/race-choice.md) (its choice); [`distinct-names`](sketches/distinct-names.md) (branch names, the race's records) | `race_choice.qnt`, `race_stop.qnt`; `race_errors.qnt` ([`race-errors`](sketches/race-errors.md): its branches' errors across retries) | no run of these models replayed on the code |
| `Scoped` | [`distinct-names`](sketches/distinct-names.md) (scope names; a stored key over any frames) | | |
| `Respawn` | | | no model |

The files no sketch cites yet, each with its reason. Every Lean module and Quint model the
declaration indexes name is either cited by a sketch or its correspondence page, or listed here,
and not both:
`just docs-check` fails otherwise, and on a listed file no index names. Review checks the
reasons.

<!-- uncovered: the files no sketch cites, each with its reason -->
| file | why no sketch cites it |
|---|---|
| `quint/common.qnt` | list and set functions the models share: it states no property |
| `quint/clearing_books.qnt` | a design whose code is not written; its page is `formal/case-studies/clearing.md` |
| `quint/clearing_authority.qnt` | as for `clearing_books.qnt` |
| `AgentFirm/Clearing.lean` | as for `clearing_books.qnt` |
<!-- /uncovered -->

Totality, testing, and algebra recur across the sketches.

- **Totality.** A Lean function is total by construction: structural recursion, a decreasing
  measure (`decreasing_by`), or fuel that runs out ([`futile-retry`](sketches/futile-retry.md)).
  Where the code can refuse, the model's type says so (`Option`, `Except`, a closed variant set),
  and the Python's annotation names the same union: `permission.Decision` is `Allow | Deny` as
  `Permission.Decision` is `allow | deny`, and the `assert_never` arms in `effective.permission`
  and `effective.govern` are the ones `ty` proves dead. These are different facts and the
  correspondence pages keep them apart: Lean's function terminates on every finite input; the
  Python returns a value of the union on valid input, and a runtime error, such as a failed read,
  may still propagate. Each correspondence page's **Totality** field names the pair.
- **Testing.** A model meets the code through vectors, teeth, witnesses, and trace replay (below).
  The gate holds the proofs themselves to two checks: `formal/lean/Audit.lean` fails the build
  when a theorem rests on an axiom beyond Lean's standard three (a `sorry` included), and the
  docs gate (`scripts/link_check.py`) resolves each name this page cites after its file (a list
  after `` `File.lean`: `` or `` `File.lean`'s ``) against the indexes Lean and Quint write. A
  name cited without its file, and whether a cited statement supports the prose, are review's to
  check.
- **Algebra.** Composition recurs as a fold: of a cascade's verdicts (first decisive wins), of a
  council's (the largest), of a run's steps (an invariant), of configs (a partial monoid). The
  shared lemmas live in `formal/lean/Effective/Core/`: `Tape.lean`, `Run.lean`, `Fold.lean`,
  `Code.lean`.

## How a proof meets the code

A proof is about a model, so each correspondence page says how the model corresponds to the
Python. The mechanisms below carry that correspondence, and the gate runs each:

| mechanism | what it is | example |
|---|---|---|
| **vectors** | a Lean program evaluates the model on finite inputs and writes the answers to JSON; a pytest runs the same inputs through the Python and compares | `ConfigVectors.lean` writes `formal/config_vectors.json`; `tests/test_config_conformance.py` reads it |
| **teeth** | a design rule in a Quint model is a boolean; the gate flips it to the rejected design and requires the checker to find a counterexample | `budget_confluence.qnt`'s `sharedMeter`, `write_off.qnt`'s `takeBack` |
| **witnesses** | an `observation` a model declares: a situation the checker must reach, so a passing invariant was checked over runs that matter | `budget_confluence.qnt`'s `reachedRoundRaised`, `write_off.qnt`'s `reachedLate` |
| **trace replay** | a run the checker writes is replayed against the code as a test; `just formal-traces` writes the runs into `quint/traces/`, and `just formal` checks that each is still a run of its model. [`quint/traces/README.md`](quint/traces/README.md) works the `sla_cap` example through | `sla_cap_unguarded.itf.json`, a counterexample with the guard removed, replayed by `tests/test_agentfirm_cap_schedules.py`; the `branch_bounded_wait_*` runs, one per witness that ends with every wait answered, replayed on both engines by `test_each_run_of_the_bounded_wait_model_answers_as_the_model_on_both_engines`; the `revocation_*` runs, outside a gather and in a branch, each ending with the walk over, replayed on both engines by `test_each_run_of_the_revocation_model_checks_as_the_model_on_both_engines` |

`just formal` builds the Lean and type-checks the Quint; `just formal-verify` runs every registered
check, witness, and tooth in `scripts/formal_checks.sh`, in a network-less container.

### What holds each artifact

Each model and each module is tied to the code, and to the other tool where they share a subject. The
code mutants a tie names were run by hand when the artifact was written, and are not in the gate.

| Quint model | its tie to the code | its tie to Lean |
|---|---|---|
| `gather.qnt` | runs replayed on both engines, the wake race's two designs both (`tests/test_gather_replay.py`) | takes `Step.replay_stable` and `Keys.walk_nodup` as given |
| `govern_park.qnt` | runs replayed on both engines (`tests/test_govern_replay.py`) | none: `Govern.lean` is of how one gate's verdicts combine, and this of a park and its replay |
| `budget_confluence.qnt` | runs replayed on both engines (`tests/test_budget_replay.py`); code mutants | `Budget.lean` proves the same branches' spend for any number; the correspondence page maps the two |
| `retry.qnt` | runs replayed on both engines (`tests/test_retry_replay.py`) | `Retry.lean` has the decision on an error, and this the counts it reads |
| `race_choice.qnt` | by its rule, `choice.decide`, through `Choice.lean`'s vectors; no run replayed | five names shared with `Choice.lean`'s theorems |
| `race_stop.qnt` | tests, named by property; no run replayed | none; `race_choice.qnt` checks what it takes of a choice |
| `race_errors.qnt` | tests, named by property; no run replayed | rests on `Retry.lean`'s decision on one error, by correspondence |
| `branch_bounded_wait.qnt` | runs replayed on both engines, and one rejected design; code mutants | none |
| `revocation.qnt` | runs replayed on both engines; code mutants | `Step.lean` has the replay of a checkpoint, which this leaves out |
| `sla_cap.qnt` | a run and its rejected design replayed, and a sweep of schedules | `Cap.lean` proves the chain for any filings; the correspondence page maps the two |
| `erp_claim.qnt`, `plan_license.qnt`, `cash_ownership.qnt` | code mutants that fail the firm's tests; no run replayed | take `Ledger.rows_stay` as given |
| `write_off.qnt` | code mutants that fail the firm's tests; no run replayed | `WriteOff.lean`'s clauses and `WriteOffBound.lean`'s `Lone` checked under their names; its chain's room is Lean's bound |
| `clearing_books.qnt`, `clearing_authority.qnt` | none: the design is not built | the hypotheses of `Clearing.lean`'s theorems checked under their names |

| Lean module | its tie to the code | its tie to Quint |
|---|---|---|
| `Step.lean` | by correspondence; crash-at-every-op tests on both engines | `gather.qnt` takes `replay_stable` |
| `Ledger.lean` | vectors run on both engines | the firm's models take `rows_stay` |
| `Keys.lean`, `Scopes.lean` | vectors run on the recorder, replay, and both engines | `gather.qnt` takes `walk_nodup` |
| `Choice.lean` | vectors run through `decide` and `Racing.read` | `race_choice.qnt`, above |
| `Retry.lean`, `Budget.lean`, `Cap.lean`, `WriteOff.lean`, `WriteOffBound.lean` | `Retry.lean` and `Cap.lean` by vectors; the others through the Quint model beside them | above |
| `EnforceMeasured.lean`, `Govern.lean`, `Decide.lean`, `Config.lean`, `ConfigRefine.lean`, `ConfigValue.lean`, `Secrets.lean`, `Entitlement.lean` | vectors | none: each is of a function, with no interleaving |
| `Clearing.lean` | none: the design is not built | above |
| `Core/` | lemmas the others use | none |

What is left, and for each the reason it is left or what would reopen it:

| gap | why it is left, or what reopens it |
|---|---|
| `StoreArtifact` has no model | to do: an artifact's content digest can differ on replay (the changelog's known limitations) |
| no run of the race's models is replayed | the adapter is designed, in [`race-choice`](correspondence/race-choice.md); reopened by a change to the protocol of `choice.py`, `DurableHandler._admit`, or a guard |
| no run of the firm's models but `sla_cap.qnt`'s is replayed | reopened with the clearing's code, whose models need replays too |
| `Respawn` has no model | its tests are the crash suites' |
| a standalone sleep's wake has no model | the engines' own timers hold it |
| `Gather`'s determinism as a compound op, in Lean | `gather.qnt` checks a bounded round |
| a superseded attempt's append has no model | `tests/test_ledger_fence.py` holds the engines' fence |
| the projection of a race onto `race_stop.qnt`, and its liveness, are argued | the split is stated in `quint/README.md` |

### Which teeth the code can run

A tooth flips a design rule in a model. Where the code has a seam that runs the same rejected
design without an edit to its source, the tooth's counterexample can be replayed on the code
twice: with the guard removed, where the code should fail as the model does, and with it in
place, where the property should hold. These teeth have such a seam:

| tooth | the seam in the code | both arms replayed |
|---|---|---|
| `sla_cap.qnt`'s `atomic` | `admitted`'s `commit=` keyword (`src/examples/agentfirm/sla/claim.py`), which tests pass a commit that appends without claiming the revision | yes: `sla_cap_unguarded`, in `tests/test_agentfirm_cap_schedules.py` |
| `branch_bounded_wait.qnt`'s `wokenFirst` with `wakeGuard` | the handler reads the engine's `deadline_woke` through `getattr` (`DurableHandler._rearm`, `_branch_await_until`), so a ctx without it turns off both rules at once | yes: `branch_bounded_wait_unwoken`, on both engines, in `tests/test_conformance.py` |
| `gather.qnt`'s `onRace = "retry"` | the handler reads the engine's `repark` through `getattr` (`DurableHandler._join`), so a ctx without it falls to `GatherWakeRace` and the engine's retry | yes: `gather_race_retries`, and the wake race of `gather_done_after_race` and `gather_refused_after_wait` with `repark` in place, on both engines, in `tests/test_gather_replay.py` |
| `budget_confluence.qnt`'s `sharedMeter` | `MeteredInterpreter(budget=CostBudget(...))` (`src/effective/cost.py`), one ceiling across a gather's branches | no: the ceiling raises `BudgetExceeded`, a `RuntimeError`, inside the step, which no branch catches as a refusal, so the arm cannot follow the model's steps |
| `cash_ownership.qnt`'s `attemptByToken`, `generationByToken`, `successorByToken` | `World.operations["claimant"]` (`src/examples/agentfirm/world.py`), and `posted`'s `token=` | no |
| `erp_claim.qnt`'s `claimed` with `counted` | `World(erp=...)` (`src/examples/agentfirm/world.py`) with an `Erp` that applies without claiming the match and releases without counting | no |
| `write_off.qnt`'s `retireKey` | `World(erp=...)` with an `Erp` whose `Retire` answers without retiring the key | no |

The other teeth have no seam: the rule each flips is written into the code, so replaying its
counterexample would mean editing the source. They are `branch_bounded_wait.qnt`'s `plainRearm`, `eventByPosition`,
`wakeUnnamed`, `deadlineFirst`, `doneAtBarrier`, and `branchDecides` (and `branchPeeks`, which
hiding `deadline_woke` reproduces only in part), each held instead by a code mutant that fails the
replayed runs; `revocation.qnt`'s teeth, held the same way; `govern_park.qnt`'s teeth; `gather.qnt`'s teeth but `onRace =
"retry"`; every tooth of `race_choice.qnt`, `race_stop.qnt`, and `race_errors.qnt`; `write_off.qnt`'s teeth but `retireKey`;
`retry.qnt`'s teeth; `erp_claim.qnt`'s teeth that turn off `waits` or `continues`, rules
`ar.settle` holds; and `plan_license.qnt`'s `checkContinuation`, `executorFromPlan`, and
`checkClaimedPlan`.

## What the formal work has found

Each row is a defect found in the code, a design, a model, or the tests' harness; what found it,
whether a proof, the checker, a tooth, or a replay; and what keeps it fixed now. A defect found
elsewhere and then reproduced by a model is marked so: the model's part there is to keep it from
coming back.

| the defect | where | how it was met | what holds it now |
|---|---|---|---|
| two gathers at one branch index shared a checkpoint key: the prefix `gather:i:` dropped the gather's id, so one gather replayed the other's checkpoint | the code | found in the code; `formal/lean/Effective/Keys.lean` reproduces it as `twoGathers` read through `dropOrdinal`, and proves the walk's keys distinct, `walk_nodup` | [`distinct-names`](sketches/distinct-names.md)'s tests, among them `test_durable_gather_keys_distinct_across_two_same_shaped_gathers` on both engines |
| an `AwaitEvent` inside a gather branch had neither a transition nor a park on the durable path, and the run crashed silently | the code | found in the code | `test_gather_branch_await_parks_with_the_qualified_name`; `formal/quint/gather.qnt` models the park the fix added, a value at the barrier, and `tests/test_gather_replay.py` runs both engines through its runs |
| a park named by an in-process counter, after its worker died, awaited a name whose answer was already consumed; a suite's second run resumed at once on a persisted approval | the code | hit by the project | the name, composed from what the claim absorbed (`GateState.park_name`) and run-scoped (`test_two_runs_under_distinct_gates_are_isolated_on_both_engines`); `formal/quint/govern_park.qnt`'s tooth `passFromRecord` checks a related counter design, where a counter kept across claims makes the replay ask an answered question under a fresh name, with `noRulingStranded` |
| two filings under one executor shared a posting generation | the agent firm's settlement design | found by the checker in `formal/quint/cash_ownership.qnt` (`bc4cc17`) | the model in the gate; `tests/test_agentfirm_posting.py`'s `test_an_open_generation_claimed_with_no_token_is_left_to_a_person` |
| a sibling's next park overwrote the wake a branch's deadline had set, so a late event answered a wait its timer had ended | the barrier's re-arm in `DurableHandler._branch_await_until` | found by a review; the checker reproduces it in `formal/quint/branch_bounded_wait.qnt` once a branch waits twice (the tooth `wokenFirst`) | the tooth; the run `sibling_wake` replayed on both engines; `test_a_deadline_wake_survives_a_siblings_next_park_on_both_engines` |
| an early `erp_claim.qnt` let a late ledger row overwrite an earlier one, giving a counterexample the code could not reach | the model | a review, reading the model against `claim_ledger`, whose first append at a key holds it | the model, which keys each row as the code keys it |
| the tests' reader of parked tasks on Absurd ignored the tests' clock, so a park past its deadline read as parked on Absurd and as due on SQLite | the tests' harness | the bounded-wait replay, once it compared the code with the model after every step (`3e35f62`) | `test_each_run_of_the_bounded_wait_model_answers_as_the_model_on_both_engines` |
| the race's model chose the lowest-numbered eligible branches, where the code keeps every success an earlier batch read: with `k = 2` and batches `[2]` then `[0, 1]` the code chooses `{0, 2}` and the model `{0, 1}`. No invariant told them apart | the model | writing the race's replay adapter, which needs a code step for each model step ([`correspondence/race-choice.md`](correspondence/race-choice.md)) | the model's `wake`, which reads a batch as `choice.decide` does; `earlierThenLeast`, `earlierKept`, `lowestOfBatch`, and `decidedAtFirstChance`, which read the choice against the batches read, each with a tooth; and the witness `reachedHigherBeatsLower` |
| the race's model let a loser admit an op between the save of the choice and its flag, and let branches run in a race its first read had decided; the code's seal (`RaceState.publish`) and `Racing.before_any_branch` rule out both. Its invariants read a loser's admission only once a flag was up, so they passed either way | the model | a consult reading the race's invariants against the code | the seal and the launch decision as guards on `admit` and `innerDecide`, checked by `noLoserAdmitsAfterChoice`, `noInnerChoiceInALoser`, `launchChoiceStartsNothing`, and `noInnerBeforeLaunch`, each with its tooth |
| the deadline row that wakes a race with every branch still running waited a real 50 ms, since the race's bounded wake was the one wait the tests' clock did not hold | the tests' harness | the same adapter, whose `tick` across the deadline had no held counterpart (`6761ec7`) | `HeldClock.on_races`, and `test_a_bound_is_counted_from_the_read_that_computed_it` |
| `Scopes.lean` proved injectivity for names with no separator, while the op keys the code stores for a step, an await, and a ledger op hold `;` (`step;tool:x`), so the theorem held of none of them; and `scope_prefix` accepted a frame atom that opens with an op arm (`sleep:3`), which `split_frames` then read as the start of the op's key | the model, and the code | the audit of models against the code, reading the model's premise against the keys `op_key` mints | the theorem restated on `split_frames`' rule, with `tests/test_scope_conformance.py` holding it to a sample of each key family the code stores; `scope_prefix`'s `ArmFrame` refusal (`ca4fcae`), and `test_a_scope_atom_opening_with_an_op_arm_is_refused` |
| a race branch stored a refused step's record at `{frames}refusal;{key}`, the key a step of the same name inside an author's scope `refusal` stored its checkpoint under, so that step read the record as its result and never ran; `gated;` likewise | the code | a review of the restated theorem, which separates stored bytes and showed that distinct producers still needed the record tags kept out of authors' frames | `RECORD_TAGS`, refused as a scope by `Scoped` and `scope_prefix` (`611b3ed`), and `test_a_scope_named_for_a_record_is_refused` |
| `effective.qnt`'s sample workflow appended one event id from two placements of one task and ran one step twice, treating the second append as a no-op and the second step as a replay; the code refuses the append (`PlacedWriterCollision`) and runs the step twice, at `#2`. Its one invariant, `ledgerNodup`, held of a list the stores keep as one row per id by their `UNIQUE` key | the model | the audit of models against the code, running the model's workflow on both engines | retired; [`replay`](sketches/replay.md)'s Lean model covers its invariant for every program and every crash |
| `Ledger.lean` made a repeated append a no-op that bound nothing, where the code checkpoints the append and answers the row the store holds, and refuses a second placement of the task; the crash window between the store's write and the checkpoint, the case the store's table is written for, was not in the model, nor a bounded wait's settle | the model | the same audit, reading `_record_ledger` and `refuse_placed_writer_collision` against the rules | the rules rebuilt on the handler and the store (`Takes`, `appendStep`), a run with crashes (`Move`), and `never_refused`, with `tests/test_ledger_conformance.py` holding both engines' ledgers to the table |
| a ledger read or append under an `event_id` an author numbered (`row#2`) was placed as written, so the recorder stored two reads under one key and replay accepted the trace, while both engines failed the run on a second suffix | the code | a review of the rebuilt `Keys.lean`, whose walk counts every placement, against `FramePosition.place`, which places a numbered key as written | `NumberedLedgerId`, refused where the ledger ops' keys are composed, a refusal `placed_key` no longer renames as a sleep when a layer appends beside one; `test_the_recorder_refuses_a_ledger_id_an_author_numbered`, `test_the_recorder_refuses_a_numbered_ledger_id_a_layer_appends_beside_a_sleep`, and their engine twins |
| `Keys.lean` proved injective a key of gather frames and a step index, where the code names an op by its identity at an occurrence its thread counts, under gather, race, and scope frames; that the walk gives two positions two keys, the property replay needs, was assumed and sampled | the model | the audit of models against the code, reading `FramePosition` against the model | the walk modeled on `FramePosition` and `walk_nodup` proved of it, with `tests/test_key_walk_conformance.py` holding the recorder, replay, and both engines to it |
| `gather.qnt` held an await in a branch in place while its sibling ran on, where the code ends the branch as a park, re-arms at the barrier, and replays the whole task. Its `total` read the toggle that broke it, `ledgerNodup` held with its guard removed, and the barrier's rules for an error, for refusals beside a park, and for the wake race were not in it | the model | the audit of models against the code, reading `_run_gather`, `_join`, `_rearm`, and `barrier_errors`, with a mutant per invariant | rebuilt on the barrier's rules, each invariant with a tooth from a design the code rejects; its runs replayed on both engines by `test_each_run_of_the_gather_model_runs_as_the_model_on_both_engines` |
| `govern_park.qnt` resumed a parked worker with the decisions it had absorbed held in durable state, where the code holds none: each claim replays the task and reads every decision again by its name. Its `failClosed` and `bounded` held with `evaluate`'s guards loosened, `exactlyOnce` held under the in-process counter it was cited against, and it had one op, one policy, a fixed grant, and no refusal by a policy | the model | the audit of models against the code, reading `gate_layer`, `GateState.park_name`, `absorb`, and `_answered`, with a mutant per invariant | rebuilt on the gate's replay, with two calls of one tool under an accumulator and an approval, each invariant with a tooth from a design the code rejects; its runs replayed on both engines by `test_each_run_of_the_govern_model_runs_as_the_model_on_both_engines` |
| every model and every interleaving test took an op's arguments for a fixed value, where Python gives a tool an iterator that is empty once the gate, a digest, or a first try has read it: an approver was shown a batch the tool never got, and a retry sent an empty one | the models and the tests | a review of the gate, by a probe | a tool call and an artifact refuse an iterator where they are made, and a gate refuses any other op holding one (`tests/test_effect.py`); `govern_park.qnt` states the assumption |
| `retry.qnt` let every counted read end its run, so the half of the rule that reads the substrate's count was never met by user code's own error, and a mark ignoring that count for it held; it wrote a refusal to the tape and served it on a retry, where the code records none and calls the domain again; its `countIsTheSubstrates` compared the count with a ghost copy only a toggle parted, so the toggle it caught changed no decision; and its `noFutileAttemptBurned` was false of Absurd's retry strategies that wait, which keep a rederived error's attempts by design | the model | the audit of models against the code, reading `_Unreplayed`, `_StoreCalls`, `failing_leaf`, and `_checkpointed`, with a probe on SQLite of a layer that answers a store error and a TLC mutant per suspicion | rebuilt with a refusal the domain gives again, stated as an assumption, a store error at any read, a layer's fallback after an error, and a retry that waits, each invariant with a tooth from a design the code rejects; its runs over two steps replayed on both engines by `test_each_run_of_the_retry_model_retries_as_the_model_on_both_engines` |
| `Budget.lean` gated every op and dropped a refused branch's remaining work, where the code checks a branch's model calls alone and delivers `BudgetRefused`, which the branch may catch and go on from; it compared only the ids that ran. `budget_confluence.qnt` held each branch to a fixed budget, folded nothing at the barrier, and declared `assume Lean_operationalRunEqAggregate`, which imported nothing. The test named for the barrier's index-order fold ran its branches in index order from a zero meter, where no order of addition shows | the model, and a test | the audit of models against the code, reading `_enforce_measured`, `govern.Share`, and `_run_gather`, with a mutant per invariant | branches as programs that go on by the gate's answer, and `drained_run_eq_alone` over each branch's events and spend; the model rebuilt with the share's base and the barrier's fold, each invariant with a tooth, its schedules replayed on both engines by `test_each_run_of_the_budget_model_decides_as_the_model_on_both_engines`; the test named for what it shows, and the fold's order held by `tests/test_schedule_axis.py`'s row for the root meter's bits |
| a race whose round raised folded none of its branches' meters into the parent's, so a layer that injected the race and went on from a failed save of its choice lost the spend its branches recorded | the code | the audit's inventory of the race models against the code, by a probe, reproduced as a red test | the fold made wherever the branches leave the race, on a raised round for runs with `Feature.BUDGET_SHARES`; `test_a_races_spend_reaches_the_meter_when_its_choice_fails_to_save` |
| a winner's value depended on an input the record does not hold; after a death between saving the choice and saving the endings, that branch raised on the retry, and the race answered with fewer winners than its saved choice | the code | the same inventory, by a probe, reproduced as a red test | `WinnerLost`, an `EndingLost`, raised in `_settle_endings`; `test_a_saved_winner_that_no_longer_wins_fails_the_race` |
| `choice.decide` handed more earlier successes than `want` sliced the batch's successes with a negative bound, so `want = 0` with one earlier success and two in the batch chose two winners, where taking none chooses one. `Racing.read` stops once a choice is saved, so no race made the call | the code | `Choice.lean`'s vectors, whose model subtracts in the naturals, run through the live `decide` | the bound clamped at zero; `tests/test_choice_conformance.py` |
| `race_errors.qnt` decided whether a branch's error clears on a retry from the program's kind, where the code decides from the branch's counts: a branch that raised before its op, having run nothing, replays in the code and retried in the model, and an op that ran fresh before its branch raised retries in the code and replayed in the model | the model | the same inventory, by probes on both shapes of ctx | the model rebuilt on the counts, a recorded op served to a loser as the code serves it, each invariant with a tooth; `answeringAttemptWithinOne`, a bound of the catalogue no rejected design breaks, dropped |
| the race's model took a branch's admission as one step, where the code admits at the walk and then checks the published choice again at the engine's guard, so a loser the walk admitted before the flag stops there with its effect never run, a run the model could not take | the model | the same inventory, holding a loser after `_admit` | the guard as its own rule, `noLoserEffectAfterFlag` with the tooth `guardIgnoresFlag`, and the observation `reachedStoppedAtGuard` |
| The revocation model's `atMostOnce` restated `runOp`'s guard: the model excluded the op's effect-to-checkpoint window, running both in one step, so no design of the revocation check could break it, and `Step.lean` holds the replay of an existing checkpoint | the model | the audit's step for the branch's waits and the revocation check, giving each invariant a tooth from a design the code rejects | the invariant dropped; the README names why |
| a saga whose undo the ERP rejected raised an error the task retried, though the rejection is on the undo's record and every retry replays it. `posting.py` said the retry would resume the generation, and a test showed it by running a new task under the old token | the code and its test | the audit's step for the firm's models, reading `plan_license.qnt`'s terminal `failed` against `saga`, then running the engine's retry | `UndoRejected`, an `Unretryable`; `test_a_compensation_the_port_rejects_fails_its_task_with_the_generation_open` |
| the entitlement's vectors held no availability at a tier and no response or restoration at its deadline, so each strict comparison made inclusive passed them | the vectors | the same step, mutating `sla.contract.entitlement` | two rows in `FirmVectors.lean` that sit on the three boundaries |
| The cash ownership model's `neverLateLanded` said that a flag set only when the `fenced` toggle is off is never set, and `holderNotRefused` held under every design in the model | the model | the same step | the first dropped, with the late writes it read; the second given `tokenRecorded`, the design its claim is about |
| `erp_claim.qnt` ended a round unlanded at its apply or its unapply, where only the reminder is retriable | the model | the same step, against `saga.LegKind` | `stall` at the reminder alone |
| `erp_claim.qnt`'s `fenced` broke `endingsAreTheDecision` only because a retry could choose its reminder's answer again, where the code replays the answers its ending is derived from: with the answer recorded, no invariant of the model needs the ledger's fence | the model | a review of the step, then the model with the recorded answer, checked with the fence off | `told`, a checkpoint; the late ending rows dropped; `keyedByContinuation`, a tooth from the key `ar._ended_of` gives a continuation |
| `write_off.qnt` and `WriteOff.lean` approved every write-off asked, refused a memo only under a reversed or retired key, and had the settlement always record over an open obligation, where the code's may be offered to another office | the models | the same step, against `qtc/collect.py` | `deny`, a memo refused by the ERP's choice, and the settlement's choice to leave an open head, in both models; the Lean proof gains `ZeroUnused` |
| `plan_license.qnt` sent four legs where a settlement has five, and no tooth broke `approvedByAnother` | the model | the same step, against `ar.settlement` | the payment's apply; `anotherRules`, and a gate that reads no verdict |
| no test failed when a write-off was kept on a statement that still owed, or when a successor took a write-off back without first holding its revision | the tests | the same step, mutating `qtc/collect.py` by `write_off.qnt`'s `keepOnStatement` and `reclaimFirst` | a test for each in `tests/test_agentfirm_collect.py`, failing under its mutant on both engines |
| a posting or a round whose memo's post the ERP refused ended compensated with the memo's key unused, so an earlier delivery of the post, landing after, left a memo beside the next generation's or round's; a discount's left a memo unapplied | the code | the clearing's model, whose settlement retires the key (`compensatedIsOff`, with the tooth `settlementRetires`), read against `posted`, then run on both engines | `ar.posted_memo`, which retires the key before it answers a refusal; `tests/test_agentfirm_refused_post.py` |
| the measured trip cleared a spend or a ceiling that is no number, since it tripped where `meter >= ceiling` holds and no comparison with a NaN does, while the model clears where `meter < ceiling` holds; a branch's share and `CostBudget` compared the same way | the code | the audit's step for the vector-backed modules, reading `EnforceMeasured.lean`'s guard beside `_trip`'s | `cost.under` in each; `test_a_spend_that_is_not_finite_is_over_every_ceiling` |
| `union` took two surrogates of a Python string for the one character they encode, and kept the last part's, so the configs it gave in each order compared unequal | the code | the same step, asking whether the canonical form `union` compares tells values apart, which no theorem said | `_frozen`, which holds text as a record reads it back; `tag_inj`; `test_two_surrogates_are_the_character_they_encode` |
| the trip's rows all started from a fresh run, with a ceiling, and with answers that are grants, so a driver that started its trips over, a budget with no overall ceiling, and an answer that is no grant were outside them; the driver the test called the in-process one was the transition itself | the vectors and their test | the same step | rows from an earlier trip's accrual, with no ceiling, and with a value that is no grant, through `trip_at` and the durable handler; `enforce_resumes` |
| `run_bounded_by_limit_grants_and_one_call` bounded a run whose ceiling held every grant from its first call, where a grant raises the ceiling when the trip takes it | the model | the same step | the bound proved of `tripRun`, which trips before each call |
| `Govern.lean` left out the spend a refusal carries, which decides whether the gate raises `BudgetRefused` or `Refused`, and `park_asks_fuse` restated `combine`'s definition | the model | the same step | `spent_isSome_perm`, `asks_perm`, `refusals_perm`, and `combineFirst_orders` |
| `Secrets.lean` said a refusal names the first secret a value holds, where `held` names the last it was handed and a serialization error names none | the model | the same step | a refusal's names made a parameter, with every theorem proved for any choice |
| no theorem showed what each premise of `exclusion` is for along a run, and no design of the serializer or of the replay was rejected | the model | the same step | a leaking run for each premise; `unwrapping_leaks` and `eager_resolution_asks_on_replay` |
| `Decide.lean` covered the cascade's driver and not `as_policy`, which runs the same tiers under a gate that parks | the model | the same step | `policy_parks_iff` and `parking_policy_allows_only_a_tiers_allow`, with rows through `as_policy` |
| no test failed when a record inside a list, whose keys a model declares in another order, was read by `resolve` as reshaped | the tests | the same step, mutating `_leaves` | `test_a_records_key_order_inside_a_list_never_reshapes_it` |

## Keeping the sketches true

A sketch and its correspondence page are a specification maintained beside the code, and a green
build does not show that their prose still states the right claim. A change to a theorem, a model,
or the code a page names updates the page in the same change, and the pages hold to these rules:

| rule | what it asks of a change | what checks it |
|---|---|---|
| each edge states its strength | a new or moved dependency is *uses*, *requires*, or *reuses*; two proofs of one fact joined by *reuses* should move onto a shared lemma | a *uses* edge, the build; the rest, review |
| every indexed file is accounted for | a Lean module or Quint model a change adds to an index, or a page stops citing, is cited by a sketch or its correspondence page or named with its reason in the list of files no sketch cites, and a file a page starts citing leaves that list | `scripts/formal_modules.py`, run by `just docs-check`; review, the reasons |
| coverage is read against the op set | a change to the op set (`type WorkflowOp` in `src/effective/ops.py`) or to which models cover an op updates the coverage map | review |
| totality is stated in both languages | a correspondence page names the Lean type and the Python annotation separately from termination and from the errors that may propagate | `ty` for the `assert_never` arms; review for the rest |
| a safety claim's scenarios are reachable | a property of every reachable state comes with evidence that its scenarios are reached, and a mutation of a relevant rule that makes the property fail | Quint's declared observations (reachability), each of which the gate requires reached, and teeth (mutations), both registered in `scripts/formal_checks.sh`; in Lean, a witness theorem, and any mutation of it reported by hand |
| Core's admission policy | `formal/lean/Effective/Core/` admits a definition with two callers, in the reader's vocabulary, that makes a theorem a sketch cites clearer and keeps apart what the code keeps apart; `Name` stands as a known exception, kept for the tape it types | review |
| the proofs rest on standard axioms | the declarations `Audit.lean` imports from `Effective` and `AgentFirm` use no `sorry`, `native_decide`, or new axiom | `formal/lean/Audit.lean`, built by `lake build` |
| a cited name exists | a name cited after its file, in a list after the file and a colon or after the file's possessive, is declared there | `scripts/link_check.py`, against the indexes Lean and Quint write; review checks names cited without their file, tests and code paths, and whether a cited declaration supports the prose |
| the vectors are the model's | a change to a model regenerates its vectors | `just formal-vectors-check` |

When a review corrects a claim, search every page for its other statements (the orientation's
tables, the sketch, its correspondence page, the sketches that need it) before the next review: a
fix in one place leaves the others contradicting it.
