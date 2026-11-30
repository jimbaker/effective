# A property that every step keeps holds along every run that starts with it

**Statement.** In `formal/lean/Effective/Core/Run.lean`, `Invariant step P` says every step from
a state satisfying `P` ends in one: `∀ s t, P s → step s t → P t`. A run is a finite sequence of
steps, `Relation.ReflTransGen step s t`, written $s \to^* t$. `Invariant.along`: from
`Invariant step P`, a run $s \to^* t$, and `P s`, conclude `P t`.

**Proof.** The proof proceeds by induction on the run: `refl` is the empty run, which ends at `s`;
`tail` adds a last step, which preserves `P` by the invariant.

**Where it is used.**

| theorem | its invariant, and the one-step fact | where |
|---|---|---|
| `rows_stay` | the ledger holds row `r` under id `eid` (`move_keeps`) | `formal/lean/Effective/Ledger.lean` |
| `answers_stay` | the checkpoints hold answer `a` under name `n` (`move_keeps`) | `formal/lean/Effective/Ledger.lean` |
| `events_stay` | the event `e` holds `x` (`move_keeps`) | `formal/lean/Effective/Ledger.lean` |
| `never_refused` | `OwnRows task P`: every stored row attributed to `(task, m)` has a plain append in `P` at placement `m` with that event id (`move_ownRows`); it also assumes `OnePlacement P`, and `OwnRows` in the starting state | `formal/lean/Effective/Ledger.lean` |
| `finalFrom_conserved` | `finalFrom pb c = finalFrom pb s`, for the fixed starting state `s` (`step_preserves_finalFrom`) | `formal/lean/Effective/Budget.lean` |
| `Reachable.inv` | `Inv`, the write-off's strengthened invariant (`Inv.init`, `Inv.step`) | `formal/lean/AgentFirm/WriteOff.lean` |

**Code and tests.** The lemma is about models. It meets the code through the theorems that use
it: for the ledger, `DurableHandler._record_ledger` (`src/effective/handlers/durable.py`) and
`tests/test_ledger_conformance.py`, which runs Lean's append table against both stores; the
others' ties are on [`replay`](replay.md), [`budget-branches`](budget-branches.md), and
[`write-off`](write-off.md).

**Exclusions.** The lemma makes no claim about states that a run from `s` does not reach. The lemma
covers every state reached after finitely many steps, every state an endless execution visits among
them; that a run ends, or makes progress, needs a separate argument.
