# Effective — Lean 4 formalization

The **pure-lemma half** of the Effective formal-verification investigation: the
facts true of the *algebra of names and rules*, independent of any interleaving
(the reachability/temporal half is Quint, in `formal/quint/`). The goals are T1–T3,
the proof DAG is the `L1.x`/`L2.x`/`L3.x` nodes below, and Lean owns the pure facts
while Quint owns reachability and interleavings.

## Status

| Node | What | Tactic | Axioms | Where |
|---|---|---|---|---|
| L1.1 | `Key` type + `key` / `keyBad` encoders | — | — | `Effective/Keys.lean` |
| L1.2 | regression: the cross-gather collision; `keyBad` not injective | `decide` | none | `Effective/Keys.lean` |
| L1.3 | `Function.Injective key` — the correct encoder never aliases | induction | `propext` | `Effective/Keys.lean` |
| L1.4 | `branch_disjoint` — different `(g,i)` frames never collide | `key_injective`+`simp` | `propext` | `Effective/Keys.lean` |
| L1.5 | `gather_naming_injective` — fan-out naming injective (⨄ defined; the Quint export) | `key_injective`+`simp` | `propext` | `Effective/Keys.lean` |
| L1.6 | scope grammar defs: `flatten` + the delimiter-free `flattenBad` foil | — | — | `Effective/Scopes.lean` |
| L1.7 | regression: `flattenBad` aliases `("a","12")`/`("a1","2")`; `flatten` separates them | `decide` | none | `Effective/Scopes.lean` |
| L1.8 | `flatten_injective_on` — the flattening is injective on the `WF` domain | induction | `propext` | `Effective/Scopes.lean` |
| T2 | `step_deterministic` — the transition relation is a partial function (I6) | `cases`+`simp_all` | `propext` | `Effective/Step.lean` |
| L2.5 | `replay_stable` — recorded checkpoint forces replay; oracle never consulted | `cases`+`simp_all` | `propext` | `Effective/Step.lean` |
| T3 | `ledger_monotone` — the ledger is append-only along a run (I5) | induction on `ReflTransGen` | `propext` | `Effective/Ledger.lean` |
| L3.4 | `ledger_idem` (no-op re-commit) / `advance_nodup` (no duplicates) | `cases` | — / `propext`,`Quot.sound` | `Effective/Ledger.lean` |
| C1 | the config combinator's laws: `both_assoc` (where defined), `both_comm`, `both_idem`, `both_empty_left`/`_right`, `over_empty`, `over_disjoint_comm`, `over_overwrites`, `within_both`, `canonical_perm`, `record_perm`; witnesses `over_no_left_identity`, `over_not_assoc`; vectors `ConfigVectors.lean` | case analysis + `simp_all` | `propext`, `Classical.choice`, `Quot.sound` | `Effective/Config.lean` |
| C2 | the finite evaluator the vectors run computes the algebra: `bothF_refines`, `overF_refines`, `lookupF_withinF`, the validity and typing theorems; a refusal lists every name whose operation refuses there and no other, or, when every name joins, the prefix collisions: `bothF_refusals`, `overF_refusals`, `bothAt_error`, `overAt_error`, `overF_undeclared` | induction on the parts + case analysis | `propext`, `Classical.choice`, `Quot.sound` | `Effective/ConfigRefine.lean` |
| C3 | a value's canonical form, nested records and lists and the secret's tag: `tag_record_perm`, `tag_record_congr`, `tag_list_congr`, `tag_list_order_kept`, `tag_record_ne_secret`, `tag_secret_inj`; vectors `ConfigVectors.lean`'s `value` rows | `List.Perm.eq_of_pairwise'` + `simp` | `propext`, `Classical.choice`, `Quot.sound` | `Effective/ConfigValue.lean` |
| F1 | the agent firm's entitlement, for any contract and telemetry: `lines_sum_eq_entitlement`, `entitlement_mono`, `entitlement_le_cap` (the contract's cap of the covered fee) and its corollary `entitlement_le_half`, `lines_nonneg`; vectors `FirmVectors.lean` | `omega` over integer cents | `propext`, `Quot.sound` | `AgentFirm/Entitlement.lean` |
| F2 | the agent firm's credit chain, for any entitlement and filings: `granted_le_entitlement`, `paid_le_entitlement`, `paid_le_entitlement_of_nonnegative`, `granted_is_the_largest_total`, `a_claim_filed_twice_is_credited_once`, `reordered_filings_credit_alike`, `split_filing_credits_no_more_than_filing_once`, `a_restatement_credits_what_it_adds`, `a_total_filed_repeatedly_grants_it_once`; witness `a_negative_claim_refills_the_ungated_chain`; vectors `FirmVectors.lean`'s `cap` | induction on the filings + `omega` | `propext`, `Classical.choice`, `Quot.sound` | `AgentFirm/Cap.lean` |
| F3 | the agent firm's write-off across its collector's death, its successors and a credit's settlement, a transition system that takes every step `formal/quint/write_off.qnt` takes, and a few more, for any number of collectors, deaths, revisions, refusals and retries: `Inv.init`, `Inv.step`, `Reachable.inv` (the invariant holds of every reachable state), and from it the model's `memosAccounted`, `writeOffsRecorded`, `writtenOffHeld`, `approvedWriteOffs`, `nothingAfterWriteOff`; `Inv.one_memo_stands`; proved with a collector watching its episode or not | case analysis on the step + `grind only`, one theorem per clause | `propext`, `Classical.choice`, `Quot.sound` | `AgentFirm/WriteOff.lean` |
| S1 | the secret flow: `write_excludes`, `exclusion` (no credential atom in any recorded or logged output, under the trust hypothesis `NoRevealed`), `held_refused`, `replay_asks_nothing`, `replay_independent_of_provider`, `live_equal_under_equal_responses`; witnesses `revealed_leaks`, `live_differs_without_equal_responses`; vectors `SecretVectors.lean` | structural induction + `simp` | `propext`, `Quot.sound` | `Effective/Secrets.lean` |
| L3.5 | `L_not_function_of_C` / `C_not_function_of_L` — bookkeepers independent (modest direction) | witnesses | `propext` | `Effective/Ledger.lean` |

Tracks: `Keys.lean` (names / I1), `Scopes.lean` (names / I1, the string layer),
`Step.lean` (rules / I6), `Ledger.lean` (rules / I5).
Not modeled: gather frames composed with scope atoms in `Key`, and compound ops
in T2/T3.

## Build

Pinned: **Lean `v4.36.0`** (`lean-toolchain`), **Mathlib `v4.36.0`**
(`lakefile.toml`, exact deps in `lake-manifest.json`).

```sh
# one-time: install elan (the Lean toolchain manager), official source
curl https://elan.lean-lang.org/elan-init.sh -sSf | sh

lake exe cache get   # download prebuilt Mathlib oleans (skips the hours-long compile)
lake build           # builds Effective.Keys; `decide` checks the regression
```

`/.lake` (build output) is gitignored; `lake-manifest.json` is committed so the
dependency set is reproducible.
