import Mathlib.Logic.Function.Defs
import Effective.Core.Code

/-!
# Effective: a stored key splits back into its frames and its op's own key

A checkpoint is stored under one string: the frames of the place the op ran in, each atom ended
by the term separator `;`, then the op's own key, its identity. A frame is an author's scope atom
(`rec:0`) or one the substrate mints for a branch (`gather:0,1`, `race:2,0`). The identity is
what `compose_key` built for the op (`step;tool:x`, `ledger;e1`, `sleep:3`), and it may hold `;`
itself. So the string can be read back only if the reader knows where the frames end, and the
code's reader, `split_frames` in `effective.keys.frame`, ends them at the first term that opens
with an op arm other than a frame's, or at the last term when none does.

This file proves that rule sound: on pairs the code composes, `flatten` is injective, so distinct
(frames, identity) pairs are stored under distinct strings, whatever the frames' kinds and depth.

* **The frame rule.** A frame atom holds no `;` and does not open with a non-frame op arm.
  `scope_prefix` refuses both (`ArmFrame` for the second), and `Scoped` refuses every arm for an
  author.
* **The identity rule.** The identity opens with a non-frame op arm, or is one term (holds no
  `;`), as a race's choice record `race:{r};choice` leaves `choice`.

Two counterexamples show why each rule is needed, each a collision checked by `decide`: `flattenBad` drops the
terminator, and `armFrame` lets a frame open with an op arm, which reads back as the start of the
op's key. The arm set is the code's (`ARM_TAGS` less `FRAME_ARMS`), held to it by
`ScopeVectors.lean`'s vectors.
-/

namespace Effective.Scopes

/-- An atom: the characters of one frame, between two separators. -/
abbrev Atom := List Char

/-- A path: the frames outermost first, each stored as `atom ;`. -/
abbrev Scope := List Atom

/-- The term separator, `TERM_SEPARATOR` in `effective.keys.grammar`. -/
def sep : Char := ';'

/-- The stored string: each frame ended by the separator, then the identity (`frame_path`, then
    `Key.prefixed`). -/
def flatten (s : Scope) (identity : List Char) : List Char :=
  (s.flatMap (fun a => a ++ [sep])) ++ identity

/-- The op arms that are not frames: `ARM_TAGS` less `FRAME_ARMS` in `effective.keys.frame`. -/
def arms : List (List Char) :=
  ["step", "event", "ledger", "ledger-read", "artifact", "sleep", "monitor"].map String.toList

/-- A string's first term: everything before its first separator. -/
def term (l : List Char) : List Char := l.takeWhile (· != sep)

/-- A term's tag: everything before its first `:`. -/
def tag (t : List Char) : List Char := t.takeWhile (· != ':')

/-- Whether a string's first term opens with a non-frame op arm. -/
def Opens (l : List Char) : Prop := tag (term l) ∈ arms

instance (l : List Char) : Decidable (Opens l) := by unfold Opens; infer_instance

/-- A frame atom the code composes: nonempty, free of the separator, and not led by an op arm. -/
def Frame (a : Atom) : Prop := a ≠ [] ∧ sep ∉ a ∧ ¬ Opens a

/-- An identity the code composes: led by an op arm, or a single term. -/
def Identity (n : List Char) : Prop := Opens n ∨ sep ∉ n

instance (a : Atom) : Decidable (Frame a) := by unfold Frame; infer_instance
instance (n : List Char) : Decidable (Identity n) := by unfold Identity; infer_instance

/-- Well-formed: every frame and the identity as the code composes them. -/
def WF (s : Scope) (identity : List Char) : Prop := (∀ a ∈ s, Frame a) ∧ Identity identity

instance (s : Scope) (n : List Char) : Decidable (WF s n) := by unfold WF; infer_instance

/-- The foil for the terminator: frames concatenated with no separator. -/
def flattenBad (s : Scope) (identity : List Char) : List Char :=
  s.flatMap id ++ identity

/-- The terminator's witnesses: scope `["a"]` + `"12"` and scope `["a1"]` + `"2"`. -/
def collideA : Scope × List Char := ([['a']], ['1', '2'])
def collideB : Scope × List Char := ([['a', '1']], ['2'])

/-- **The terminator's regression, by `decide`.** Without it both are stored as `a12`. -/
example :
    flattenBad collideA.1 collideA.2 = flattenBad collideB.1 collideB.2
      ∧ collideA ≠ collideB := by decide

/-- The fix, on the same witnesses: `a;12` and `a1;2`. -/
example : flatten collideA.1 collideA.2 ≠ flatten collideB.1 collideB.2 := by decide

/-- The frame rule's witnesses: a frame `sleep:3` over `step;tool:y`, and no frame over the
    identity `sleep:3;step;tool:y`, which opens with an arm and so is one the code reads. -/
def armFrame : Scope × List Char := (["sleep:3".toList], "step;tool:y".toList)
def armIdentity : Scope × List Char := ([], "sleep:3;step;tool:y".toList)

/-- **The frame rule's regression, by `decide`.** A frame led by an op arm is stored as the
    bare identity it begins: the two pairs differ, flatten alike, and only the frame rule rules
    the first out, since its atom holds no separator. -/
example :
    flatten armFrame.1 armFrame.2 = flatten armIdentity.1 armIdentity.2
      ∧ armFrame ≠ armIdentity
      ∧ WF armIdentity.1 armIdentity.2
      ∧ (∀ a ∈ armFrame.1, sep ∉ a)
      ∧ ¬ WF armFrame.1 armFrame.2 := by decide

/-- Two separator-free atoms each followed by the separator split a list the same way. -/
private theorem split_at_first_sep :
    ∀ (a₁ a₂ t₁ t₂ : List Char), sep ∉ a₁ → sep ∉ a₂ →
      a₁ ++ sep :: t₁ = a₂ ++ sep :: t₂ → a₁ = a₂ ∧ t₁ = t₂ := by
  intro a₁
  induction a₁ with
  | nil =>
      intro a₂ t₁ t₂ _ h₂ h
      cases a₂ with
      | nil => simpa using h
      | cons c rest =>
          simp only [List.nil_append, List.cons_append, List.cons.injEq] at h
          exact absurd (by simp [← h.1]) h₂
  | cons c₁ rest₁ ih =>
      intro a₂ t₁ t₂ h₁ h₂ h
      cases a₂ with
      | nil =>
          simp only [List.cons_append, List.nil_append, List.cons.injEq] at h
          exact absurd (by simp [h.1]) h₁
      | cons c₂ rest₂ =>
          simp only [List.cons_append, List.cons.injEq] at h
          obtain ⟨hc, hrest⟩ := h
          have h₁' : sep ∉ rest₁ := fun m => h₁ (List.mem_cons_of_mem _ m)
          have h₂' : sep ∉ rest₂ := fun m => h₂ (List.mem_cons_of_mem _ m)
          obtain ⟨ha, ht⟩ := ih rest₂ t₁ t₂ h₁' h₂' hrest
          subst hc; subst ha; subst ht
          exact ⟨rfl, rfl⟩

/-- A separator-free atom is its own first term. -/
theorem term_of_free : ∀ (a : Atom), sep ∉ a → term a = a
  | [], _ => rfl
  | c :: rest, h => by
      have hc : c ≠ sep := fun e => h (by simp [e])
      have hr : sep ∉ rest := fun m => h (List.mem_cons_of_mem _ m)
      have ih := term_of_free rest hr
      simp only [term] at ih ⊢
      simp [hc, ih]

/-- A separator-free atom followed by the separator is the first term of what it begins. -/
theorem term_of_frame : ∀ (a s : List Char), sep ∉ a → term (a ++ sep :: s) = a
  | [], s, _ => by simp [term]
  | c :: rest, s, h => by
      have hc : c ≠ sep := fun e => h (by simp [e])
      have hr : sep ∉ rest := fun m => h (List.mem_cons_of_mem _ m)
      have ih := term_of_frame rest s hr
      simp only [term] at ih ⊢
      simp [hc, ih]

/-- A frame ended by the separator is a code word: two frames that begin one list are the same
    frame, followed by the same rest (split at the first separator). -/
theorem atom_prefixFree :
    Code.PrefixFree Frame (fun a => a ++ [sep]) := by
  intro a b s t ha hb h
  simp only [List.append_assoc, List.singleton_append] at h
  exact split_at_first_sep a b s t ha.2.1 hb.2.1 h

/-- No identity begins with a frame: one led by an arm would make the frame's atom its first
    term, which the frame rule says opens with no arm; a single term holds no separator. -/
theorem identity_unprefixed :
    Code.Unprefixed Frame (fun a => a ++ [sep]) Identity := by
  rintro t b s ht ⟨-, hfree, hopen⟩ rfl
  simp only [List.append_assoc, List.singleton_append] at ht
  rcases ht with hleads | hsingle
  · apply hopen
    unfold Opens at hleads ⊢
    rwa [term_of_frame b s hfree, ← term_of_free b hfree] at hleads
  · exact hsingle (by simp)

/-- **The theorem.** On the pairs the code composes, the stored string determines the frames and
    the identity: distinct places in a run, under any frames, are stored under distinct strings.
    The frames ended by the separator are a prefix code and no identity begins with one
    (`Code.flatMap_append_injective`). -/
theorem flatten_injective_on :
    ∀ (s₁ s₂ : Scope) (n₁ n₂ : List Char),
      WF s₁ n₁ → WF s₂ n₂ →
      flatten s₁ n₁ = flatten s₂ n₂ → s₁ = s₂ ∧ n₁ = n₂ :=
  fun s₁ s₂ n₁ n₂ w₁ w₂ h =>
    Code.flatMap_append_injective atom_prefixFree identity_unprefixed s₁ s₂ n₁ n₂
      w₁.1 w₂.1 w₁.2 w₂.2 h

end Effective.Scopes
