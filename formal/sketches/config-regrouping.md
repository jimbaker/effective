# Configs regroup when composition permits it

**Needs.** Nothing earlier.

**What can go wrong.** A firm's config is built from parts: `cfg.union(a, b)` combines two parts
that agree, refusing when they bind one name to two values. Regrouping three parts should change
neither whether the union succeeds nor what it gives; otherwise a config would depend on the order
its author wrote the parts in.

**Claim.** `union` is a partial operation: it may refuse. Where defined it is commutative and
associative, and on *well-formed* configs, where no declared name is a proper prefix of another,
it is idempotent, with the empty config as its identity. Equal means both refuse, or both succeed
with the same schema, value, and history of layers at every name. `over`, an ordered update, is not
associative: regrouping updates can make a composition refuse.

**Why it holds.** `union` works name by name, so most laws reduce to one name, where each part is
undeclared, declared and unbound, or bound, and the cases close by deciding equalities and by the
history join's laws. The step that does not reduce is well-formedness, which speaks of two names at
once. Suppose `union(union(a, b), c)` is defined. Name by name, `union(b, c)` succeeds, and the
results assemble into a config; the other grouping needs that config well-formed, which nothing on
the first side checked. It is, because it declares only names the defined result declares, and a
subset of a well-formed config's names is well-formed. The converse follows symmetrically.

**Where it stops.** The laws speak of whether a composition is defined, not of which refusal it
raises: when several names refuse, which exception the code raises first can depend on dictionary
order. Values and schemas are abstract in the model. The code compares two values by their canonical
forms, which `tag_inj` shows tell two values apart, up to the order of a record's fields, in a value
language with no floats. That the code's text of two canonical forms tells them apart is assumed, and
so is that each has one: Python refuses to write an integer past its conversion limit, so two parts
that bind one raise a `ValueError`.

**Basis.** `both_comm`, `both_assoc`, `both_idem`, and `over_not_assoc` in
`formal/lean/Effective/Config.lean`, where `both` is Python's `union`, with
`lastWins_not_comm`, `concatenated_histories`, `sorted_histories`, and `parts_wellformed_union_not`
for the designs it rejects, and `tag_inj` in `formal/lean/Effective/ConfigValue.lean`;
`formal/lean/Effective/ConfigRefine.lean` proves that the finite evaluator the vectors run computes
this algebra. The code is `union` and `over` (`src/effective/config/combinator.py`).
`tests/test_config_conformance.py` compares the vectors' outcomes with the Python's, and checks
commutativity on two-part rows and regrouping on three-part rows. The rest is on the
[correspondence page](../correspondence/config-regrouping.md).
