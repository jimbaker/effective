# A permission cascade allows an op only when a tier or its default allows it

**Needs.** Nothing earlier.

**What can go wrong.** A permission cascade asks its tiers in order whether an op may run: a
tier allows, denies, or defers to the next. If a cascade whose tiers all deferred fell through to
"allowed", an op no tier approved would run.

**Claim.** The first tier that decides settles the cascade, and the tiers after it are not
consulted. An op is allowed only if some tier allowed it or the default allows: deferral never
becomes permission. A cascade whose every tier defers takes its default, and a default that would
itself defer denies. For every finite list of tiers' answers the decision terminates with one of
allow or deny. Run as a `govern` policy that can park, a cascade whose every tier defers asks a person
whatever its default, so there an op is allowed, unasked, only if some tier allowed it.

**Why it holds.** The decision is recursion on the list of answers, and each theorem an induction
on it. A deciding head settles; a deferring head passes the rest of the list on; the empty list
gives the default. Allow appears in the result only when it appears in the list or is the
default. Order matters, by design: "the first decisive answer wins" is associative but not
commutative, and the cascade's order is the order its tiers are asked in.

**Where it stops.** The claim is about the decision function. A tier that escalates to a person,
and the person's answer read back on replay, are the gate's protocol, modeled in `govern_park.qnt`.

**Basis.** `no_allow_in_no_allow_out`, `suffix_absorbed`, `all_escalate_falls_to_default`, and
`parking_policy_allows_only_a_tiers_allow` in `formal/lean/Effective/Decide.lean`, with
`decideBad_diverges`, a cascade that allows once every tier defers. The code is `decide`, the
`cascade` driver, and `as_policy` (`src/effective/permission.py`), and
`tests/test_decide_conformance.py` runs the model's rows through all three. The rest is on the [correspondence page](../correspondence/cascade.md).
