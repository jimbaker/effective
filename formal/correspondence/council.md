# A council rules as its strictest member, in any order

**Rests on.** *Requires* [`replay`](../sketches/replay.md): a replay rules the same way only if a
ruling is a function of its inputs, read from the tape. Each ruling here is a Lean function, so
identical inputs give identical rulings, with no theorem needed beyond being a function.

**Claim.** The **`govern` council** asks its policies, and rules as the strictest: it refuses if
any policy refuses, parks if none refuses and any parks, and otherwise proceeds. The order the
policies are listed in cannot change the kind of ruling.

**Example.** A council of `[park, proceed, refuse]` refuses, and so does every
permutation of it.

**Statement.** For the council, the kinds are ordered
$\mathsf{proceed} < \mathsf{park} < \mathsf{refuse}$:

- `kind_combine_eq_max`: $\mathsf{kind}(\mathsf{combine}\,vs)$ is the largest kind in
$vs$, starting from $\mathsf{proceed}$;
- `combine_kind_perm_invariant`: a permutation of $vs$ has the same kind of ruling;
- `no_silent_proceed`: if any policy objects, the ruling is not $\mathsf{proceed}$;
- `spent_isSome`: the ruling carries a spend exactly when some policy's refusal gave one, so whether
it does is the same in every order (`spent_isSome_perm`);
- `asks_perm`, `refusals_perm`: a permutation of $vs$ permutes the fused asks, and the reasons.

**Proof.** The council's kind is a fold of $\max$ over a linear order
(`formal/lean/Effective/Core/Fold.lean`). `kind_combine_eq_max` follows `combine`'s three branches:
a refusal is the top kind, so the fold reaches it; failing that, a park bounds every answer and
some policy parked; failing that, every answer is $\mathsf{proceed}$. Order-freedom then follows at
once: $\max$ is commutative and associative, so a fold of it ignores order (`foldl_max_perm`).

`spent_isSome` follows the branches too: a verdict that carries a spend is a refusal, so `combine`
takes its first branch. `asks_perm` and `refusals_perm` are inductions on the permutation.

Two rejected designs are told apart: `combineBad_diverges` (a council that parks over a refusal) and
`combineFirst_orders` (a council that keeps the first refusal's spend, given or not, so a denial
listed before a budget's refusal hides it). `spent_order` shows that which spend the ruling names
does follow the order.

**Anchors.** `formal/lean/Effective/Govern.lean`: `combine`, `kind_combine_eq_max`,
`combine_kind_perm_invariant`, `refuse_dominates`, `no_silent_proceed`, `park_asks_fuse`,
`spent_isSome_perm`, `asks_perm`, `refusals_perm`, `combineBad_diverges`, `combineFirst_orders`,
`spent_order`. `formal/lean/Effective/Core/Fold.lean`: `foldl_max_perm`,
`le_foldl_max_of_mem`, `foldl_max_le`.

**Code.** `combine` (`src/effective/govern.py`). A refusal's spend is its `exceeded`, and `refused`
raises `BudgetRefused` for one that carries it and `Refused` for one that does not; `routable` raises
a `BudgetRefused` again.

**Tests.** `tests/test_govern_conformance.py` runs the Lean rows through the live `combine`
(`test_every_permutation_yields_the_same_KIND`), and through `refused`
(`test_every_permutation_raises_the_same_exception`). The vector file is the Lean model's own output,
and `just formal-vectors-check` fails when it is stale.

**Totality.** `combine` scans a finite list and returns proceed, park, or refuse. The Python
annotates the same codomain, `type Verdict = Proceed | Park | Refuse`; it classifies the verdicts
with `isinstance` filters and ends in `Proceed`. It
collects an `Iterable`, which must finish yielding for the ruling to be made.

**Assumptions.**
- Reasons and asks are abstract tags; their strings are the conformance tests' to check.

**Exclusions.**
- The protocols around a decision are not here: a park reaching a person, the replay that reads the
decision back by name, and each grant counted at most once are `formal/quint/govern_park.qnt`'s.
- The council's payload, the fused question or the reasons, does reorder with its policies, and which
spend a ruling names is the first given.

**Leads to.** A ruling folds answers; a config composes bindings, and the same questions of order
and refusal arise: [`config-regrouping`](../sketches/config-regrouping.md).
