# A council rules as its strictest member, in any order

**Needs.** Nothing earlier.

**What can go wrong.** A `govern` gate asks a council of policies about an op: each proceeds,
parks the op for a person to answer, or refuses it. If a park could override a refusal, the
council `[refuse, park]` would park an op one policy forbids. If the council took its first
answer, reversing that list would change its ruling.

**Claim.** Order the kinds proceed below park below refuse. The council's ruling is the largest
kind among its answers, starting from proceed: it refuses if any policy refuses, parks if none
refuses and any parks, and otherwise proceeds, an empty council included. A refusal carries a spend
exactly when some policy's refusal gave one, which is how the gate tells a budget's refusal, which a
loop raises again, from a denial, which it may route around. Listing the policies in another order
changes neither the kind of ruling nor whether a refusal carries a spend. It reorders the questions
a park fuses and the reasons a refusal gives, and adds or drops none.

**Why it holds.** Start at proceed and take, at each answer, the larger kind. If any answer
refuses, refuse is the largest; otherwise a park is, when one is present; otherwise the result is
proceed. So the kind is a fold of the largest, and taking the larger of two is commutative and
associative, so the fold gives the same value in any order. That a fold of the largest ignores
order is a lemma of its own, used again by [`cap-maximum`](cap-maximum.md). Whether a refusal
carries a spend is whether any member gave one, which no order changes.

**Where it stops.** Where two policies give a spend, the ruling names the first. The fused question
and the refusal's reasons follow the policies' order. `govern_park.qnt` models a park reaching a person, and its answer read
back by name on replay.

**Basis.** `kind_combine_eq_max`, `combine_kind_perm_invariant`, `spent_isSome_perm`, `asks_perm`,
and `refusals_perm` in `formal/lean/Effective/Govern.lean`, over `foldl_max_perm` in
`formal/lean/Effective/Core/Fold.lean`, with `combineBad_diverges`, a council that parks over a
refusal, and `combineFirst_orders`, one that keeps the first refusal's spend, given or not. The code is `combine` (`src/effective/govern.py`), and `tests/test_govern_conformance.py`
runs the model's rows, every permutation among them, through the live `combine`. The rest is on the
[correspondence page](../correspondence/council.md).
