# A permission cascade allows an op only when a tier or its default allows it

**Rests on.** *Requires* [`replay`](../sketches/replay.md): a replay rules the same way only if a
ruling is a function of its inputs, read from the tape. Each ruling here is a Lean function, so
identical inputs give identical rulings, with no theorem needed beyond being a function.

**Claim.** The **permission cascade** asks its tiers in order, and the first decisive tier settles
it. An op is allowed only if some tier allowed it or the default allows: silence and deferral never
become permission (*fail-closed*).

**Example.** A cascade of `[escalate, deny 7, allow]` settles at its second tier: `deny 7`, and
the third tier never runs.

**Statement.** For the cascade, verdicts are $\mathsf{allow}$, $\mathsf{deny}\,r$, and
$\mathsf{escalate}$, a decision is $\mathsf{allow}$ or $\mathsf{deny}\,r$, and $\mathbin{+\!\!+}$
concatenates lists:

- `no_allow_in_no_allow_out`: if no verdict is $\mathsf{allow}$ and the default is not, the
decision is not $\mathsf{allow}$;
- `suffix_absorbed`: after a decisive verdict, whatever follows is not consulted,
  $`\mathsf{decide}(p \mathbin{+\!\!+} [v] \mathbin{+\!\!+} q,\, d) = \mathsf{decide}(p \mathbin{+\!\!+} [v],\, d)`$
  for a decisive $v$;
- `all_escalate_falls_to_default`: any number of deferrals falls to the default;
- `policy_parks_iff`: as a policy that parks, the cascade parks exactly when every tier defers, and
`parking_policy_allows_only_a_tiers_allow`: it allows only when some tier did. As a policy that
denies where it cannot park, it is the cascade (`policy_deny`).

**Proof.** The cascade is structural recursion on the verdicts, and each theorem is an induction
on them: a decisive head settles, an $\mathsf{escalate}$ head passes to the tail, the empty list
settles the default. "First decisive wins" is associative but not commutative, which is the
cascade's meaning: its order is the order the tiers are asked in.

Two rejected designs are told apart: `decideBad_diverges` (a cascade that allows once every tier
defers, even with a denying default) and `default_before_park_allows` (a parking policy whose
default rules first).

**Anchors.** `formal/lean/Effective/Decide.lean`: `decide`, `no_allow_in_no_allow_out`,
`suffix_absorbed`, `all_escalate_falls_to_default`, `misconfigured_default_denies`,
`policy`, `policy_parks_iff`, `parking_policy_allows_only_a_tiers_allow`, `decideBad_diverges`,
`default_before_park_allows`, `conformance_vectors_hold`.

**Code.** `decide`, the `cascade` driver, and `as_policy` (`src/effective/permission.py`). `cascade`
stops at the first decisive tier; `as_policy` runs every tier, each of which is pure and yields no
op.

**Tests.** `tests/test_decide_conformance.py` runs the Lean rows through the live `decide`
(`test_the_driver_stops_at_the_first_decisive_tier`, the eager short-circuit `suffix_absorbed`
licenses) and through `as_policy` under both of its settings
(`test_the_policy_rules_as_the_model_says`). The vector file is the Lean model's own output, and `just formal-vectors-check` fails
when it is stale.

**Totality.** `decide` is structural recursion on the answers: a deferral passes the rest on, and
a decisive answer, or the default once the list is empty, returns allow or deny. The codomain has
no $\mathsf{escalate}$: an $\mathsf{escalate}$ default settles as a denial
(`misconfigured_default_denies`), so the driver has no "fell through" path. The Python annotates
the same codomain, `type Decision = Allow | Deny`; the driver's `match` ends in an `assert_never`
arm `ty` proves unreachable, and `decide` rejects a malformed verdict at runtime with a
`TypeError`. It reads an `Iterable` and stops at the first decisive verdict, so it ends on a finite
or decisive input, and an error raised while the iterable yields a verdict propagates.

**Assumptions.**
- Reasons are abstract tags; their strings are the conformance tests' to check.

**Exclusions.**
- A verdict that is none of the three is outside the model's type: `decide` raises a `TypeError` at
it (`test_a_non_verdict_tier_fails_loudly_rather_than_closed_and_silent` in `tests/test_govern.py`).
- A policy's ruling once an answer is delivered is the latest answer's, and no tier runs again.

**Leads to.** A council folds its policies' answers differently:
[`council`](../sketches/council.md).
