import Mathlib.Data.List.Basic

/-!
# Prefix codes: why a concatenated key can be read back

A durable key is a concatenation: each part of an op's location is encoded, the encodings are
joined, and a tail follows (`Scopes.flatten`: the frames' atoms each ended by `;`, then the op's
own key). Two different locations must never produce one key, or
two ops share a checkpoint.

The encoding is an injective **prefix code**: distinct valid parts have distinct codewords, and
no codeword is a proper prefix of another, so a reader takes the first codeword off the front,
and with it the part it encodes, without looking further. If, in addition, a valid tail begins
with no codeword, the reader knows when the codewords stop. Then the whole concatenation is
injective (`flatMap_append_injective`), by induction on the list of parts: the first codewords
identify the same first part, and the rest follows.

`Scopes.flattenBad` omits the terminator, and has a collision.
-/

namespace Effective.Code

variable {α β : Type*}

/-- `enc` is an injective prefix encoding of the parts satisfying `ok`: when the codewords of two
    valid parts begin the same list, the parts are the same, and what follows each is the same. -/
def PrefixFree (ok : α → Prop) (enc : α → List β) : Prop :=
  ∀ ⦃a b s t⦄, ok a → ok b → enc a ++ s = enc b ++ t → a = b ∧ s = t

/-- No tail satisfying `tail` begins with a word of `enc`. -/
def Unprefixed (ok : α → Prop) (enc : α → List β) (tail : List β → Prop) : Prop :=
  ∀ ⦃t b s⦄, tail t → ok b → t ≠ enc b ++ s

/-- **A prefix code with unprefixed tails is injective.** Two lists of parts, each followed by a
    tail, that concatenate to the same key are the same parts with the same tail. -/
theorem flatMap_append_injective {ok : α → Prop} {enc : α → List β} {tail : List β → Prop}
    (hcode : PrefixFree ok enc) (htail : Unprefixed ok enc tail) :
    ∀ (xs ys : List α) (s t : List β), (∀ x ∈ xs, ok x) → (∀ y ∈ ys, ok y) → tail s → tail t →
      xs.flatMap enc ++ s = ys.flatMap enc ++ t → xs = ys ∧ s = t := by
  intro xs
  induction xs with
  | nil =>
    intro ys s t _ hys hs ht h
    cases ys with
    | nil => simpa using h
    | cons y ys =>
      simp only [List.flatMap_nil, List.nil_append, List.flatMap_cons, List.append_assoc] at h
      exact absurd h (htail hs (hys y (by simp)))
  | cons x xs ih =>
    intro ys s t hxs hys hs ht h
    cases ys with
    | nil =>
      simp only [List.flatMap_cons, List.flatMap_nil, List.nil_append, List.append_assoc] at h
      exact absurd h.symm (htail ht (hxs x (by simp)))
    | cons y ys =>
      simp only [List.flatMap_cons, List.append_assoc] at h
      obtain ⟨rfl, hrest⟩ := hcode (hxs x (by simp)) (hys y (by simp)) h
      obtain ⟨rfl, rfl⟩ :=
        ih ys s t (fun z hz => hxs z (by simp [hz])) (fun z hz => hys z (by simp [hz])) hs ht hrest
      exact ⟨rfl, rfl⟩

end Effective.Code
