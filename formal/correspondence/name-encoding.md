# Storing a name keeps it distinct

**Rests on.** [`distinct-names`](distinct-names.md): distinct structured keys, which this claim
carries to the strings the checkpoints are stored under. It uses `Core/Code.lean`, no earlier
sketch's lemma.

**Claim.** For well-formed pairs of frame atoms and an identity (`WF`, defined under
**Statement**), a stored key determines its frame atoms and its op's own key, whatever the frames'
kinds and depth. Together with [`distinct-names`](distinct-names.md) and the premises under
**Assumptions**, the ops one walk places are stored under distinct strings. Dropping a frame's
terminator, or letting a frame open with an op arm, makes two places share a key.

**Example.** The frame `a` over `12` and the frame `a1` over `2` are both `a12` without a
terminator, and `a;12` and `a1;2` with it. A frame `sleep:3` over `step;tool:y` would be stored as
`sleep:3;step;tool:y`, which is also the key of no frame over an identity that opens with the arm
`sleep`.

**Statement.** A key is stored as its frames' atoms, each ended by the separator, then its
identity, then `#N` past the first occurrence (`Key.stored`):

$$
\mathsf{flatten}(A, n) \;=\; \big(\textstyle\bigcirc_{a \in A} a \cdot [/]\big) \cdot n ,
$$

where $\bigcirc$ concatenates, the atoms $A$ are the frames outermost first, $n$ is the op's own
key, its identity, and $/$ stands for the term separator `;`. `flatten_injective_on`:
$`\mathsf{flatten}(A_1, n_1) = \mathsf{flatten}(A_2, n_2)`$ implies $`A_1 = A_2`$ and
$`n_1 = n_2`$ when both pairs are well-formed. `WF` states where the code's reader,
`split_frames`, ends the frames: every frame is nonempty, holds no `;`, and does not open with an
op arm other than a frame's (`Frame`); the identity opens with such an arm, or holds no `;`
(`Identity`), as a race's record `race:{r};choice` leaves `choice`. `WF` sits between two rules of
the code. A pair the code composes meets it when `split_frames` returns its identity whole, since
`scope_prefix` refuses more of a frame (an occurrence, a record tag); and `split_frames` reads back
every pair that meets it, while also reading some that do not (an empty frame).

What keeps distinct producers apart then follows from the theorem and one refusal. A race
branch's record of a refused step is stored as the branch's frames, the record tag `refusal` (or
`gated`) as one more frame, and the step's key; so it equals an op's stored key only if that op
ran under the same frames with a frame `refusal`, which `Scoped` and `scope_prefix` refuse
(`RECORD_TAGS`).

**Proof.** The frames ended by the separator are an injective **prefix code**: distinct
frames have distinct codewords, and no codeword is a proper prefix of another, so a reader can
take the first codeword off the front, and with it the frame it encodes, without looking further.
No well-formed identity begins with a codeword, so the reader knows where the codewords stop. The
lemma `flatMap_append_injective` turns the two facts into injectivity, by induction on the list of
frames: two concatenations that agree begin with the codeword of the same frame; the remaining
suffixes agree, and the induction hypothesis finishes. A frame ends at its first `;`, so two
frames followed by `;` that begin the same list are the same frame (`atom_prefixFree`, splitting
at the first `;` by induction on the atom). No identity begins with a frame
(`identity_unprefixed`): a frame followed by `;` is the first term of what it begins
(`term_of_frame`), so an identity led by an arm would make the frame open with one, which `Frame`
excludes; an identity of one term holds no `;`.

The witnesses break one rule each and show a collision, checked by `decide`: the `flattenBad`
examples for the terminator, and the `armFrame` example for a frame that opens with an op arm.

**Anchors.** `formal/lean/Effective/Keys.lean`: `Fr.atom`, `Key.stored`.
`formal/lean/Effective/Core/Code.lean`: `PrefixFree`, `Unprefixed`,
`flatMap_append_injective`. `formal/lean/Effective/Scopes.lean`: `flatten`, `WF`, `Frame`,
`Identity`, `arms`, `flatten_injective_on`, `atom_prefixFree`, `identity_unprefixed`,
`term_of_frame`, `flattenBad`, `armFrame`.

**Code.** `scope_prefix` (`src/effective/keys/frame.py`) ends each frame atom with the term
separator `;`, and refuses an atom that carries it or opens with an op arm other than a frame's
(`ArmFrame`); `split_frames` reads a stored key back at the first such arm.

**Tests.** `tests/test_op_key_injectivity.py`: `test_op_key_injective_across_arms` over the
serialized keys, and `test_op_key_of_a_gather_raises_no_content_key`.
`tests/test_scope_conformance.py` reads `ScopeVectors.lean`'s vectors, a finite sample: the model's
arms are the code's; each pair the code composes whose identity `split_frames` returns whole is
`WF` and stored as the model stores it (a pair such as `rec:0` over `choice;extra` composes, but is
split elsewhere, so it is outside the claim); each `WF` pair is split back into itself; and one key
of each family the code stores (each keyed op, a sleep, an occurrence, a branch's records, a
race's, the run's governance, a respawn's cut, the wake races a Postgres run stores) splits into a
pair the model counts `WF`. `tests/test_key_structure.py` refuses each op arm and each record tag
as a scope.

**Totality.** $\mathsf{flatten}$ is total, and `WF` is decidable. In the code, `split_frames`
is total over strings, and `scope_prefix` returns the frame's text or raises a `ValueError`
(`ArmFrame` and `RecordFrame` among them). `flatten_injective_on` is proved under `WF`, of the
frames' atoms and the identity; the lift from structured keys also uses the refusals under
**Assumptions**. `scope_prefix` enforces the frame conditions, refusing an atom that holds the
separator or opens with a non-frame op arm, and refuses more besides (an occurrence, a record
tag); `op_key` raises on a `Gather` rather than return a key a gather could alias. The identity
condition is a separate premise: the conformance test admits only identities `split_frames`
returns whole.

**Assumptions.**
- Distinct structured keys are stored under distinct strings. Lean proves the step from the
  frames' atoms and the identity to the string (`flatten_injective_on`, under `WF`); the rest is
  argued from the code's refusals, not proved. A frame's atom determines the frame: a scope atom
  opens with no frame arm, since `Scoped` refuses every arm to an author, and the branch and
  record frames carry their kind's tag and decimal ordinals (`Fr.atom`). The identity carries no
  occurrence of its own, so the suffix `#N` is the placement's alone: `step_key`
  (`NumberedStepName`), `event_name` (`NumberedEventName`), and the ledger ops' keys
  (`NumberedLedgerId`) refuse a numbered key.
- The op's own key is rendered injectively from its typed parts by `compose_key`, and a frame's
  atom from its kind and ordinals (`Fr.atom`): held by construction (typed parts, reserved
  delimiters, a tag per frame kind) and sampled by the tests, not proved.
- A key an engine wraps in a foreign term (`$awaitEvent:…`) is outside the correspondence the tests
  hold: `WF` may admit its string, but `split_frames` reads the wrapper as part of the identity, so
  the frames behind it are not the frames the pair was composed with.

**Leads to.** A scope is a prefix on names, and a config composes under a prefix the same way:
[`config-regrouping`](../sketches/config-regrouping.md)'s `within`.
