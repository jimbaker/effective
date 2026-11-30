# Storing a name keeps it distinct

**Needs.** [`distinct-names`](distinct-names.md).

**What can go wrong.** Written one after another, the frame `a` over the identity `12` and the
frame `a1` over `2` both read `a12`: two keys, one checkpoint. Ending each frame with `;` gives
`a;12` and `a1;2`. A frame that looked like an op would still collide: `sleep:3` over
`step;tool:y` reads like no frame over an identity that opens with `sleep`.

**Claim.** Store a key as each frame's atom followed by `;`, then the identity. Two well-formed
keys that store to the same string have the same frame atoms and the same identity. A term's
*tag* is its text before `:`, and the op tags are `step`, `event`, `ledger`, `ledger-read`,
`artifact`, `sleep`, and `monitor`. A key is well-formed when each frame atom is nonempty, holds no
`;`, and has no op tag, and the identity's first term has an op tag or the identity holds no `;`.

**Why it holds.** A frame ends at its first `;`, so two encodings that both begin with a frame
begin with the same one: take it off both, and the rest agree. Nor can one side still have a frame
when the other has reached its identity. An identity whose first term has an op tag cannot begin
with a frame, since a frame's first term has none; an identity with no `;` holds no terminated
frame at all. So induction on the frames ends with both sides at their identities, which agree.

**Where it stops.** Lean proves the step from frame atoms and identity to the string. That an atom
determines its typed frame, that `compose_key` writes identities without collision, and that `#N`
is the placement's alone (the code refuses a numbered name) rest on the code and its tests, not on
a proof. A key an engine wraps in its own term (`$awaitEvent:…`) lies outside.

**Basis.** `flatten_injective_on` in `formal/lean/Effective/Scopes.lean`. `scope_prefix`
(`src/effective/keys/frame.py`) enforces the frame conditions. `tests/test_scope_conformance.py`
checks, on `ScopeVectors.lean`'s sample, that the pairs `scope_prefix` accepts and whose
identities `split_frames` returns whole are well-formed and stored as Lean stores them, and that
one key of each family the code stores reads back well-formed. The rest is on the
[correspondence page](../correspondence/name-encoding.md).
