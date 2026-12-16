# The config combinator's algebra

**Rests on.** *Reuses* [`distinct-names`](../sketches/distinct-names.md)'s idea: `within` puts a
config under a prefix, as a scope puts a name under one. The proof of `within_both` uses
list-prefix facts and well-formedness of its own, not
[`distinct-names`](../sketches/distinct-names.md)'s lemmas.

**Claim.** `union` composes configs as a partial operation that is commutative, associative
wherever defined, and, on well-formed configs, idempotent with the empty config as its identity: a
partial commutative idempotent monoid on well-formed configs. `over` applies an ordered update:
it has a right identity, no left identity, and is not associative. "Equal" here compares whether
the result is defined and, when it is, every name's schema, value, and history of layers.

**Example.** In the agent-firm example
([`src/examples/agentfirm/README.md`](../../src/examples/agentfirm/README.md)), `DEPLOYMENT` binds
`critic` to `True`. `NO_CRITIC = cfg.over(DEPLOYMENT, cfg.given("critic", False), layer="no-critic")`
updates it, and the history records the layer: `cfg.history(NO_CRITIC, 'critic') ==
('no-critic',)`. Composing instead, `cfg.union(DEPLOYMENT, cfg.given("critic", False))` refuses with
`Conflict`: `union` combines parts that agree, and these two bind one name to two values.

**Statement.** A config is a function $c : \mathsf{Path} \to \mathsf{Entry}_\varepsilon$, where
$\varepsilon$ marks a path the config does not declare, and an entry holds a schema and, when the
name is bound, a value and its history of layers. A config is *well-formed*, $\mathsf{WF}(c)$, when
no declared path is a proper prefix of another. Composition can refuse, written $\bot$, which is
distinct from $\varepsilon$: composing two parts that both leave a path undeclared succeeds, with
the path undeclared. `union` is defined pointwise. At one path, taking the first case that applies:

$$
\varepsilon \sqcup y = y \qquad x \sqcup \varepsilon = x \qquad
e_1 \sqcup e_2 =
\begin{cases}
\bot\ \text{(mistyped)} & \text{if } e_1, e_2 \text{ declare different schemas}\\
\bot\ \text{(conflict)} & \text{if both bind, to different values}\\
\text{the schema, unbound} & \text{if neither binds}\\
\text{the schema and the one binding} & \text{if exactly one binds}\\
\text{the schema, the value, the histories joined} & \text{if both bind the same value}
\end{cases}
$$

and $a \sqcup b$ is defined when it is defined at every path and the result is well-formed. The
laws, the first two for any configs, the others for well-formed $a$:

| law | statement | theorem |
|---|---|---|
| commutative | $a \sqcup b \simeq b \sqcup a$ | `both_comm` |
| associative where defined | $(a \sqcup b) \sqcup c \simeq a \sqcup (b \sqcup c)$ | `both_assoc` |
| idempotent | $a \sqcup a = a$ | `both_idem` |
| identity | $\varnothing \sqcup a = a = a \sqcup \varnothing$, where $\varnothing$ declares nothing | `both_empty_left`, `both_empty_right` |

For `over`, write $a \triangleleft_\ell b$ for "update the base $a$ with the change $b$ at layer
$\ell$". Every path $b$ declares, bound or not, must be one $a$ declares, or the update refuses
(`Undeclared`); each value $b$ binds must be admitted by $a$'s schema for that path, or it refuses
(`mistyped`). The result keeps $a$'s declarations, takes $b$'s values, and appends $\ell$ to the
history of each path $b$ binds.

| law | statement | theorem |
|---|---|---|
| right identity | $a \triangleleft_\ell \varnothing = a$ | `over_empty` |
| no left identity | when at least one schema exists, no $e$ has $e \triangleleft_\ell c = c$ for every $c$ | `over_no_left_identity` |
| not associative | some $a, b, c$ have $(a \triangleleft_B b) \triangleleft_C c$ defined and $a \triangleleft_B (b \triangleleft_C c)$ refused | `over_not_assoc` |
| disjoint updates commute | updates binding disjoint paths give the same config in either order | `over_disjoint_comm` |
| a later update overwrites | when the compositions succeed and the later update binds a path wherever the earlier one does, the value is the later update's alone, and the history is the base's followed by each layer that bound the path, in order | `over_overwrites` |

**Proof.** Two ideas carry the `union` laws.

*Reduce to one path.* Each law of configs follows from the same law at a single path, because
`union` works path by path. At one path each argument has one of three shapes (undeclared,
declared and unbound, bound), so associativity there has $3^3 = 27$ cases (`bothD_assoc`). Each
closes by deciding the schema and value equalities and by the associativity of the history join
`hjoin`. That join treats an empty history as neutral, so a chain of layers applied in order keeps
its order; two nonempty histories join by `hmerge`, which keeps them when they agree and otherwise
takes the sorted set of their layers. Rather than compare `hmerge`'s two groupings directly, both
are shown equal to one three-way merge (`hmerge_left`, `hmerge_right`), a common technique: prove
each side equal to a normal form.

*Lift, then check well-formedness.* Lifting a pointwise law to configs needs the composition
defined at every path (`lift_eq_some`). Well-formedness is the one condition that is not
pointwise: it speaks of two paths at once. Suppose $(a \sqcup b) \sqcup c = d$, defined. At each
path, pointwise associativity gives a successful $b \sqcup c$ there, and these assemble into a
config. The other grouping needs that config well-formed, which nothing on the first side checked.
It holds because it declares only paths $d$ declares (`bothD_isSome`), and a config declaring a
subset of a well-formed config's paths is well-formed (`WF_mono`). The symmetric argument gives the
converse.

The `over` non-laws are witnesses. *No left identity*: a left identity $e$ would give
$e \triangleleft \varnothing = \varnothing$, so $e = \varnothing$ by the right identity; but
$\varnothing \triangleleft c$ refuses any $c$ that declares a path, since the empty base declares
nothing, and such a $c$ exists once there is a schema to declare it with. *Not associative*: let
$a$ bind `x` and `y`, $b$ bind `x`, and $c$ bind `y`, every value admitted (the theorem
instantiates the schemas as one schema and the values as natural numbers). Updating $a$ by $b$ and
then by $c$ succeeds. Grouping the updates first computes $b \triangleleft c$, which refuses: $b$
does not declare `y`. Regrouping updates can change whether the composition succeeds.

Four rejected designs of `union` are told apart: `lastWins_not_comm` (the later part's value wins),
`concatenated_histories` (histories joined end to end neither commute nor are idempotent),
`sorted_histories` (every join sorted, so a chain of layers joined with itself loses its order), and
`parts_wellformed_union_not` (the prefix check run on the parts alone).

*Values by their canonical form.* The model's `union` compares two values, and the code compares their
canonical forms, so the model is the code's only if the form tells values apart. Over a value language with no
floats it does. `untag_tag` reads a
canonical form back: for a value whose record keys are segments, `untag (tag v)` is `v` with every
record's fields sorted. So values that encode alike are one value up to field order (`tag_inj`).
`tagBare_collides` is the design without the secret's tag: a reference and a record of its fields
encode alike.

**Families.** A name declared at `map_of(...)` is a *family*: the names one segment below it are
its members, each declared at the family's members' schema when a layer first binds it. A family
is no entry. Beside a config $c$ sits a table $F$ from a family's path to its members' schema,
and the pair is well-formed, $\mathsf{FWF}(F, c)$, when no path is both an entry and a family and
a declared path is a proper prefix of another only as a family is of an entry one segment below
it, at its members' schema. With no families, $\mathsf{FWF}$ is $\mathsf{WF}$. `over` with
families refuses a change that declares a family the base lacks, or declares at another schema;
otherwise it first declares, unbound, each name the change declares that a family of the base
admits, then applies the pointwise update. That first step and the update each keep the pair
well-formed, and one such `over` is the pointwise `over` on its expanded base, so a law above about
one `over` holds of it there. A law about two updates does not carry over, since the first can
declare a member that changes how the second expands the base: disjoint updates of one family can
fail to commute (`test_disjoint_family_updates_can_depend_on_their_order`).

**Anchors.** `formal/lean/Effective/Config.lean`: the laws above, `within_both` (a prefix
distributes over `both`, the Lean model's name for Python's `union`), and `canonical_perm` (the
digest's input ignores the order names were bound in). `formal/lean/Effective/ConfigRefine.lean`
proves that the finite evaluator the vectors run (`bothF`, `overF`) computes this algebra, so a
vector row is the algebra's answer and not only an evaluator's.
`formal/lean/Effective/ConfigValue.lean`: `tag`, `tag_inj`, `tag_record_perm`, and
`tag_record_ne_secret`. `formal/lean/Effective/ConfigFamily.lean`: `FWF_none_iff`, `expand_FWF`,
`overFam_FWF`, `overFam_refuses_family`, and `overFamF_refines`, the last proving that the finite
evaluator the family rows run computes `overFam`.

**Code.** `union` and `over` in `src/effective/config/combinator.py`, read as `cfg.union` and
`cfg.over`. The Lean model names the operation `both`, so its theorems are named `both_comm`,
`both_assoc`, and so on.

**Tests.** `tests/test_config_conformance.py` runs every row of `formal/config_vectors.json`
through the Python, and checks that `union` commutes and that `within` distributes over it on the
two-part rows, and that it groups either way on the three-part rows. Its `join` rows bind one name to
two values and hold `union` to the model's canonical forms
(`test_union_joins_the_values_the_model_encodes_alike`). `tests/test_config_laws.py`
states the laws and non-laws directly, `test_over_is_not_associative` among them. The
`over_family` rows apply layers to a base with a family
(`test_over_on_a_base_with_families_matches_the_model`), and `tests/test_config_families.py`
holds `union` with families to both groupings and to the refusals of `FWF`.

**Assumptions.**
- Values and schemas are abstract types with decidable equality, and "this schema admits this
  value" is an abstract predicate: the laws hold for any value language. The vectors instantiate
  both.
- Python's records have distinct keys, floats are outside `ConfigValue.lean`, and the text
  `json.dumps` writes tells any two canonical forms apart. Escaped text spells two surrogates and the
  one character they encode alike, so a config holds the character, as a record reads it back
  (`test_two_surrogates_are_the_character_they_encode` in `tests/test_config_combinator.py`). A value
  never held, such as a string a resolved model's validator returns, is still compared escaped.
- Every bound value has that text. Python raises a `ValueError` for an integer past its conversion
  limit, 4,300 digits by default, when a `union` compares it or a digest reads it.
- Python raises an exception where the model refuses. When several paths refuse at once, which
  exception Python raises first can depend on dictionary order, so the laws are about definedness.
  The conformance test accepts any refusal the model lists for the exception's type, except
  `Undeclared`, which `over` raises before anything else and must name every undeclared path.

**Totality.** `union` (`both`) and `over` are partial, and the model's type says so: at a path
each returns an entry or a refusal (`Except Refusal`), and over a whole config an `Option` for
the definedness the laws speak of. `within` is total: it returns a config. The Python raises the
refusal's exception instead, one class per kind of refusal.

**Exclusions.**
- The laws speak of whether a composition is defined, not of which refusal it raises.
- The digest's hash function is not modeled.
- `union` of two configs with families is not modeled. The Python merges the family tables as it
  merges schemas, one members' schema per family, and checks `FWF` on the result.
- `resolve`, which builds a model from a config, and the JSON of schemas and values that a record
  holds (`spelled`, `as_json`, and their inverses) are outside the model: `tests/test_config_combinator.py` and
  `tests/test_config_pinned.py` test them.

**Leads to.** Two configs compose under `union` when their shared declarations have equal schemas,
their shared bindings equal values, and their combined declarations no name a proper prefix of
another, except a family of its members; composing is then commutative and associative with the empty config as unit. That is the
shape separation logic calls a *separation algebra*, where two heaps compose when they are
disjoint; `within`, which moves a whole config under a prefix and distributes over `union`, plays
the frame's part. `docs/effective-101.md` §5.2 gives a related law for workflow frames, where
composing workflows concatenates their frame paths. How a config refers to a credential is the
subject of [`credential-exclusion`](../sketches/credential-exclusion.md).
