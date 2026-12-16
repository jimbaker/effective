# Effective: the Lean 4 proofs

Lean proves properties of Effective's models for every input their hypotheses admit. These
properties range from the names and rules of one op to invariants of interleaved transition systems
(`Budget.lean`, `WriteOff.lean`). Quint, in `formal/quint/`, checks bounded instances of models,
and liveness under fairness. The table of named results below lists the goals (T1 to T3) and the
lemmas (`L1.x`, `L2.x`, `L3.x`) each rests on.

## Modules

Each module with a declaration in `declarations.txt`, which indexes the modules `Effective` and
`AgentFirm` import, with the sketches whose sketch or correspondence page cites its file. `just
docs-check` fails when the table is stale; `just formal-modules` writes it.

<!-- modules: written by scripts/formal_modules.py from declarations.txt -->
| module | file | about | cited by |
|---|---|---|---|
| `AgentFirm.Cap` | `AgentFirm/Cap.lean` | The shared cap: credits drawn from one entitlement | cap-maximum |
| `AgentFirm.Clearing` | `AgentFirm/Clearing.lean` | Clearing: one generation stands for all, and where escalation ends |  |
| `AgentFirm.Entitlement` | `AgentFirm/Entitlement.lean` | The entitlement: what a contract grants on one period's telemetry | cap-maximum |
| `AgentFirm.WriteOff` | `AgentFirm/WriteOff.lean` | The write-off's invariant, which every step keeps | run-induction, write-off |
| `AgentFirm.WriteOffBound` | `AgentFirm/WriteOffBound.lean` | A bound on the write-off's chain of revisions | write-off |
| `Effective.Budget` | `Effective/Budget.lean` | a measured budget under `gather`, and why each branch decides alone | run-induction, budget-branches |
| `Effective.Choice` | `Effective/Choice.lean` | a race's choice | race-choice |
| `Effective.Config` | `Effective/Config.lean` | the config combinator's algebra | config-regrouping |
| `Effective.ConfigFamily` | `Effective/ConfigFamily.lean` | a family of names in the config algebra | config-regrouping |
| `Effective.ConfigRefine` | `Effective/ConfigRefine.lean` | the finite config evaluator refines the config algebra | config-regrouping |
| `Effective.ConfigValue` | `Effective/ConfigValue.lean` | a config value's canonical form | config-regrouping |
| `Effective.Core.Code` | `Effective/Core/Code.lean` | Prefix codes: why a concatenated key can be read back | name-encoding |
| `Effective.Core.Fold` | `Effective/Core/Fold.lean` | The largest of a list: a fold that ignores order | council, cap-maximum |
| `Effective.Core.Run` | `Effective/Core/Run.lean` | Runs of a transition system, and what holds along them | run-induction, replay |
| `Effective.Core.Tape` | `Effective/Core/Tape.lean` | The tape: what a run has recorded, by name | replay |
| `Effective.Decide` | `Effective/Decide.lean` | the permission cascade's decision `decide` | cascade |
| `Effective.EnforceMeasured` | `Effective/EnforceMeasured.lean` | the measured trip transition `enforce_measured` | budget-trip |
| `Effective.Govern` | `Effective/Govern.lean` | the `govern` gate's ruling `combine` | council |
| `Effective.Keys` | `Effective/Keys.lean` | the walk gives every op it places a key of its own | distinct-names, name-encoding, replay |
| `Effective.Ledger` | `Effective/Ledger.lean` | a run with crashes keeps its rows and its answers | run-induction, replay, ledger-window |
| `Effective.Retry` | `Effective/Retry.lean` | retries, the tape as an effect, and the retry decision | futile-retry |
| `Effective.Scopes` | `Effective/Scopes.lean` | a stored key splits back into its frames and its op's own key | name-encoding |
| `Effective.Secrets` | `Effective/Secrets.lean` | credentials kept off the record | credential-exclusion |
| `Effective.Step` | `Effective/Step.lean` | the durable handler's rules for one op | replay, ledger-window, revocation |
<!-- /modules -->

## Named results

The results the models and documents cite by node name, with the axioms each rests on.
`Audit.lean` holds every declaration that `Effective` and `AgentFirm` import to Lean's three
standard axioms (`propext`, `Classical.choice`, `Quot.sound`), so a `sorry` or a new axiom there
fails the build.

| Node | What | Tactic | Axioms | Where |
|---|---|---|---|---|
| L1.1 | the walk: `Fr`, `Key`, `Op`, `Pos` (`FramePosition`), `Pos.place`, `walk`; the stored string `Key.stored`; vectors `KeyVectors.lean` | not applicable | not applicable | `Effective/Keys.lean` |
| L1.2 | regressions: `twoGathers` read through `dropOrdinal` (the cross-gather collision), a step placed twice with its occurrence dropped | `decide` | none | `Effective/Keys.lean` |
| L1.3 | `walk_nodup`: the keys one walk places are pairwise distinct, for every workflow tree (the Quint export); by `walk_ok`, `walkOp_ok`, `branches_ok` | mutual structural induction | `propext`, `Classical.choice`, `Quot.sound` | `Effective/Keys.lean` |
| L1.6 | the scope grammar's definitions: `flatten`, and `flattenBad`, which drops the delimiter | not applicable | not applicable | `Effective/Scopes.lean` |
| L1.7 | regression: `flattenBad` aliases `("a","12")`/`("a1","2")`; `flatten` separates them | `decide` | none | `Effective/Scopes.lean` |
| L1.8 | `flatten_injective_on`: the flattening is injective on the `WF` domain | induction | `propext` | `Effective/Scopes.lean` |
| T2 | `step_deterministic`: the handler's rules (replay, run, resume, expire, park, land, held, refuse, read) are a partial function (I6); `appendStep`/`appendStep_steps`, the store's table as a function; vectors `LedgerVectors.lean` | `cases`+`simp_all` | `propext` | `Effective/Step.lean` |
| L2.5 | `replay_stable`: a recorded op replays its answer; the oracle, events, and ledger never consulted | `step_deterministic` | `propext` | `Effective/Step.lean` |
| T3 | `rows_stay`, `answers_stay`: along a run with crashes, rows and answers stay (I5); `move_keeps` | `Invariant.along` | `propext` | `Effective/Ledger.lean` |
| L3.4 | `retry_answers_the_written_row` (the crash window's retry answers its row), `never_refused` (from a ledger whose rows this task wrote are its own plain appends', a program whose plain appends write each id at one placement is never refused); `events_stay`; counterexamples `TakesNotOwn`, `TakesAny` | `step_deterministic`; `Invariant.along` over `OwnRows` | `propext` / `propext`, `Classical.choice`, `Quot.sound` | `Effective/Ledger.lean` |
| C1 | the config combinator's laws: `both_assoc` (where defined), `both_comm`, `both_idem`, `both_empty_left`/`_right`, `over_empty`, `over_disjoint_comm`, `over_overwrites`, `within_both`, `canonical_perm`; witnesses `over_no_left_identity`, `over_not_assoc`, and, for rejected designs, `lastWins_not_comm`, `concatenated_histories`, `sorted_histories`, `parts_wellformed_union_not`; vectors `ConfigVectors.lean` | case analysis + `simp_all` | `propext`, `Classical.choice`, `Quot.sound` | `Effective/Config.lean` |
| C2 | the finite evaluator the vectors run computes the algebra: `bothF_refines`, `overF_refines`, `lookupF_withinF`, the validity and typing theorems; a refusal lists every name whose operation refuses there and no other, or, when every name joins, the prefix collisions: `bothF_refusals`, `overF_refusals`, `bothAt_error`, `overAt_error`, `overF_undeclared` | induction on the parts + case analysis | `propext`, `Classical.choice`, `Quot.sound` | `Effective/ConfigRefine.lean` |
| C3 | a value's canonical form, over nested records, lists, and the secret's tag: `sortKeys_perm` (fields with distinct keys, in any order, sort to one list), `tag_record_perm`, `tag_record_congr`, `tag_list_congr`, `tag_list_order_kept`, `tag_record_ne_secret`, `tag_secret_inj`, `untag_tag`, and `tag_inj` (values that encode alike are one value up to field order); counterexample `tagBare_collides`; vectors: the `record`, `value`, and `join` rows of `ConfigVectors.lean` | `List.Perm.eq_of_pairwise'` + `simp` | `propext`, `Classical.choice`, `Quot.sound` | `Effective/ConfigValue.lean` |
| F1 | the agent firm's entitlement, for any contract and telemetry: `lines_sum_eq_entitlement`, `entitlement_mono`, `entitlement_le_cap` (the contract's cap of the covered fee) and its corollary `entitlement_le_half`, `lines_nonneg`; vectors `FirmVectors.lean` | `omega` over integer cents | `propext`, `Quot.sound` | `AgentFirm/Entitlement.lean` |
| F2 | the agent firm's credit chain, for any entitlement and filings: `granted_le_entitlement`, `paid_le_entitlement`, `paid_le_entitlement_of_nonnegative`, `granted_is_the_largest_total`, `a_claim_filed_twice_is_credited_once`, `reordered_filings_credit_alike`, `split_filing_credits_no_more_than_filing_once`, `a_restatement_credits_what_it_adds`, `a_total_filed_repeatedly_grants_it_once`; witness `a_negative_claim_refills_the_ungated_chain`; vectors: the `cap` rows of `FirmVectors.lean` | induction on the filings + `omega` | `propext`, `Classical.choice`, `Quot.sound` | `AgentFirm/Cap.lean` |
| F3 | the agent firm's write-off across its collector's death, its successors, and a credit's settlement, a transition system that takes every step `formal/quint/write_off.qnt` takes, and a few more, for any number of collectors, deaths, revisions, refusals, and retries: `Inv.init`, `Inv.step`, `Reachable.inv` (the invariant holds of every reachable state), and from it the model's `memosAccounted`, `writeOffsRecorded`, `writtenOffHeld`, `approvedWriteOffs`, `nothingAfterWriteOff`; `Inv.one_memo_stands`; proved with a collector watching its episode or not | case analysis on the step + `grind only`, one theorem per clause | `propext`, `Classical.choice`, `Quot.sound` | `AgentFirm/WriteOff.lean` |
| F4 | a bound on the write-off's chain, for any number of collectors, retries, and spawns: `Measure.step` (each step lowers the measure by at least the revisions it lands), `head_le` (at most `17 + 7 * maxCrashes + 2 * maxRefusals` revisions after the first), `room_left`; with a collector watching its episode, and none spawned beside one that runs | case analysis on the step + `grind only` + `omega`, the measure in four parts | `propext`, `Classical.choice`, `Quot.sound` | `AgentFirm/WriteOffBound.lean` |
| S1 | the secret flow: `write_excludes`, `exclusion` (no credential atom in any recorded or logged output, under the trust hypothesis `NoRevealed`), `held_refused`, `replay_asks_nothing`, `replay_independent_of_provider`, `live_equal_under_equal_responses`; witnesses `revealed_leaks`, `exclusion_needs_the_service`, `exclusion_needs_the_program`, `exclusion_needs_a_clean_tape`, `live_differs_without_equal_responses`, and, for rejected designs, `unwrapping_leaks`, `eager_resolution_asks_on_replay`; vectors `SecretVectors.lean` | structural induction + `simp` | `propext`, `Quot.sound` | `Effective/Secrets.lean` |

`Keys.lean` and `Scopes.lean` prove the names (I1), the structured keys and the stored strings;
`Step.lean` and `Ledger.lean` prove the rules (I6 and I5), of one op and of a run with crashes.
Not modeled: compound ops in T2/T3.

## Build

Pinned: **Lean `v4.36.0`** (`lean-toolchain`), **Mathlib `v4.36.0`**
(`lakefile.toml`, exact deps in `lake-manifest.json`).

```sh
# one-time: install elan (the Lean toolchain manager), official source
curl https://elan.lean-lang.org/elan-init.sh -sSf | sh

lake exe cache get   # download prebuilt Mathlib oleans (skips the hours-long compile)
lake build           # every module, the axiom audit, and the `decide` regressions
```

`/.lake` (build output) is gitignored; `lake-manifest.json` is committed so the
dependency set is reproducible.
