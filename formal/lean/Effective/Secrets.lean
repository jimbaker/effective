import Effective.Step

/-!
# Effective, rules track: credentials kept off the record (the secret flow)

Extends the operational semantics of `Effective.Step` with a credential a handler resolves. A
config names a credential by a reference (`SecretRef`); a handler resolves the reference through
a provider `κ` to a `Secret`, inside the live step that needs it; only an adapter calls `reveal`,
and it sends the revealed string to the outside service alone.

The model is what `effective.config.secrets` and the serializers do with each value:

* a value is a number, a reference, an unrevealed `Secret` (its reference and its credential), a
  revealed string, or a pair of values (a list or a record's entries);
* `serialize` is `to_jsonable_python`, which every durable surface writes through (a checkpoint,
  a ledger row, a task's result, an event, the cache): it refuses a `Secret` and writes a
  revealed string as it is, since a serializer cannot tell a credential from any other string;
* `display` is `repr`, `str`, `format` and `json.dumps(default=str)`, which a task failure and
  telemetry write through: a `Secret` reads as its reference;
* a model call's prompt refuses to be built when it holds a `Secret` (`held`);
* a refused write records `SecretRecorded`, which names the reference.

The two properties the secrets layer states (`effective/config/secrets.py`):

* **Exclusion** (`exclusion`): no credential atom appears in any recorded or logged output of a
  run, given the trust hypothesis: no value the workflow or an adapter returns holds a revealed
  string (`NoRevealed`). The hypothesis is a premise of each theorem, and `revealed_leaks` shows
  that without it a credential reaches the record. The exclusion is symbolic: a credential is
  its own kind of atom, so the theorem says no output holds one; that a number or a reference an
  adapter returns is not a credential's bytes in disguise is part of the trust hypothesis, as is
  the adapter's obligation over what it raises and logs, which this model's adapter cannot do.
* **Credential-free replay** (`replay_asks_nothing`): a run whose every call is on the tape
  resolves no credential. A call is on the tape by its name; the Python places each occurrence
  of a name apart (`call#2`), so the vectors name each call once. A write is live in every run:
  the tape holds calls, and its outputs do not depend on the provider
  (`replay_independent_of_provider`). Equal outputs for two providers on a live run hold under
  the design's stated condition, equal service responses (`live_equal_under_equal_responses`).

The serialization boundary itself (that the Python serializers do what `serialize` and `display`
say) stays a set of tests, the canaries: `tests/test_config_secrets.py`, and the vectors this
model emits for `tests/test_secret_conformance.py`.
-/

namespace Effective.Secrets

open Effective.Step (Name)

abbrev Ref := Nat
abbrev Cred := Nat

/-- A value a workflow or a handler holds. -/
inductive Val where
  | nat (n : Nat)
  | ref (r : Ref)
  | secret (r : Ref) (c : Cred)
  | revealed (c : Cred)
  | pair (a b : Val)
  deriving DecidableEq, Repr

/-- What a recorded or logged output is made of: a credential is its own atom, `cred`. -/
inductive Atom where
  | nat (n : Nat)
  | ref (r : Ref)
  | cred (c : Cred)
  deriving DecidableEq, Repr

/-- The trust hypothesis, on one value: it holds no revealed string. -/
def NoRevealed : Val → Prop
  | .revealed _ => False
  | .pair a b => NoRevealed a ∧ NoRevealed b
  | _ => True

/-- Whether a value holds an unrevealed `Secret` (`effective.config.secrets.held`). -/
def held : Val → Bool
  | .secret _ _ => true
  | .pair a b => held a || held b
  | _ => false

/-- `to_jsonable_python`: `none` when it refuses. -/
def serialize : Val → Option (List Atom)
  | .nat n => some [.nat n]
  | .ref r => some [.ref r]
  | .secret _ _ => none
  | .revealed c => some [.cred c]
  | .pair a b => match serialize a, serialize b with
    | some x, some y => some (x ++ y)
    | _, _ => none

/-- `repr`, `str`, `format`, `json.dumps(default=str)`: a `Secret` reads as its reference. -/
def display : Val → List Atom
  | .nat n => [.nat n]
  | .ref r => [.ref r]
  | .secret r _ => [.ref r]
  | .revealed c => [.cred c]
  | .pair a b => display a ++ display b

/-- What a refused write records: `SecretRecorded` names the first secret's reference. -/
def refusal : Val → List Atom
  | .secret r _ => [.ref r]
  | .pair a b => match refusal a with
    | [] => refusal b
    | found => found
  | _ => []

/-- The surfaces a value reaches. -/
inductive Surface where
  | checkpoint | ledger | result | event | cache | failure | telemetry | prompt
  deriving DecidableEq, Repr

/-- What a surface writes for a value, or `none` when it refuses the value. -/
def write : Surface → Val → Option (List Atom)
  | .failure, v | .telemetry, v => some (display v)
  | .prompt, v => if held v then none else some (display v)
  | _, v => serialize v

/-- What the record holds after writing `v` to `s`: the output, or the refusal. The cache keeps
    nothing it refuses, and records no refusal. -/
def recorded (s : Surface) (v : Val) : List Atom :=
  match write s v with
  | some out => out
  | none => if s = .cache then [] else refusal v

def CredFree (out : List Atom) : Prop := ∀ c, Atom.cred c ∉ out

theorem credFree_append {x y : List Atom} (hx : CredFree x) (hy : CredFree y) :
    CredFree (x ++ y) := by
  intro c h
  rcases List.mem_append.mp h with h | h
  · exact hx c h
  · exact hy c h

theorem serialize_credFree {v : Val} (hv : NoRevealed v) {out : List Atom}
    (h : serialize v = some out) : CredFree out := by
  induction v generalizing out with
  | nat n => simp [serialize] at h; subst h; intro c; simp
  | ref r => simp [serialize] at h; subst h; intro c; simp
  | secret r c => simp [serialize] at h
  | revealed c => exact absurd hv (by simp [NoRevealed])
  | pair a b iha ihb =>
    simp only [NoRevealed] at hv
    simp only [serialize] at h
    split at h
    · rename_i x y hx hy
      simp at h; subst h
      exact credFree_append (iha hv.1 hx) (ihb hv.2 hy)
    · simp at h

theorem display_credFree {v : Val} (hv : NoRevealed v) : CredFree (display v) := by
  induction v with
  | nat n => intro c; simp [display]
  | ref r => intro c; simp [display]
  | secret r c => intro c'; simp [display]
  | revealed c => exact absurd hv (by simp [NoRevealed])
  | pair a b iha ihb =>
    simp only [NoRevealed] at hv
    exact credFree_append (iha hv.1) (ihb hv.2)

/-- A refusal names references only, whatever the value holds. -/
theorem refusal_credFree (v : Val) : CredFree (refusal v) := by
  induction v with
  | nat n => intro c; simp [refusal]
  | ref r => intro c; simp [refusal]
  | secret r c => intro c'; simp [refusal]
  | revealed c => intro c'; simp [refusal]
  | pair a b iha ihb =>
    simp only [refusal]
    split
    · exact ihb
    · exact iha

/-- A value holding an unrevealed `Secret` is refused by every serializer. -/
theorem held_refused {v : Val} (h : held v = true) : serialize v = none := by
  induction v with
  | nat n => simp [held] at h
  | ref r => simp [held] at h
  | secret r c => rfl
  | revealed c => simp [held] at h
  | pair a b iha ihb =>
    simp only [held, Bool.or_eq_true] at h
    simp only [serialize]
    rcases h with h | h
    · rw [iha h]
    · rw [ihb h]; split <;> simp_all

/-- **Exclusion, one write.** No surface records a credential atom from a value holding no
    revealed string. -/
theorem write_excludes {v : Val} (hv : NoRevealed v) (s : Surface) :
    CredFree (recorded s v) := by
  unfold recorded
  split
  · rename_i out h
    unfold write at h
    split at h
    · simp at h; subst h; exact display_credFree hv
    · simp at h; subst h; exact display_credFree hv
    · split at h
      · simp at h
      · simp at h; subst h; exact display_credFree hv
    · exact serialize_credFree hv h
  · split
    · intro c; simp
    · exact refusal_credFree v

/-- The hypothesis is needed: a revealed string reaches a checkpoint as it is. -/
theorem revealed_leaks (c : Cred) : Atom.cred c ∈ recorded .checkpoint (.revealed c) := by
  simp [recorded, write, serialize]

/-! ## Runs: calls on the tape, and writes -/

/-- A workflow's value: a literal, the recorded result of a call, or a pair. -/
inductive Expr where
  | lit (v : Val)
  | result (n : Name)
  | pair (a b : Expr)
  deriving Repr

/-- A workflow's instruction: a credentialed call named `n` for the reference `r`, or a write. -/
inductive Instr where
  | call (n : Name) (r : Ref)
  | write (s : Surface) (e : Expr)
  deriving Repr

/-- A run's state: the tape (checkpoints by name), the record, the references the provider was
    asked for, and whether the run failed. -/
structure Run where
  C : Name → Option Val
  log : List (List Atom)
  asked : List Ref
  failed : Bool

def eval (C : Name → Option Val) : Expr → Val
  | .lit v => v
  | .result n => (C n).getD (.nat 0)
  | .pair a b => .pair (eval C a) (eval C b)

/-- One run of a program. A call on the tape replays its value and asks the provider nothing; a
    call off the tape resolves its reference through `κ`, the adapter calls the service `svc`,
    and the result is checkpointed, or refused, failing the run. A write records its output, or
    its refusal, failing the run (the cache refuses quietly). A failed run stops. -/
def exec (κ : Ref → Cred) (svc : Ref → Cred → Val) : List Instr → Run → Run
  | [], ρ => ρ
  | .call n r :: rest, ρ =>
    match ρ.C n with
    | some _ => exec κ svc rest ρ
    | none =>
      let v := svc r (κ r)
      let ρ' := { ρ with asked := ρ.asked ++ [r] }
      match serialize v with
      | some out =>
        exec κ svc rest
          { ρ' with C := fun m => if m = n then some v else ρ.C m, log := ρ.log ++ [out] }
      | none => { ρ' with log := ρ.log ++ [refusal v], failed := true }
  | .write s e :: rest, ρ =>
    let v := eval ρ.C e
    match write s v with
    | some out => exec κ svc rest { ρ with log := ρ.log ++ [out] }
    | none =>
      if s = .cache then exec κ svc rest ρ
      else { ρ with log := ρ.log ++ [refusal v], failed := true }

/-- The trust hypothesis, on a program: none of its literals holds a revealed string. -/
def ExprNoRevealed : Expr → Prop
  | .lit v => NoRevealed v
  | .result _ => True
  | .pair a b => ExprNoRevealed a ∧ ExprNoRevealed b

def ProgNoRevealed (p : List Instr) : Prop :=
  ∀ s e, Instr.write s e ∈ p → ExprNoRevealed e

/-- What the exclusion theorem keeps along a run: the tape and the record hold no revealed
    string and no credential atom. -/
def Clean (ρ : Run) : Prop :=
  (∀ n v, ρ.C n = some v → NoRevealed v) ∧ ∀ out ∈ ρ.log, CredFree out

theorem eval_noRevealed {C : Name → Option Val} (hC : ∀ n v, C n = some v → NoRevealed v)
    {e : Expr} (he : ExprNoRevealed e) : NoRevealed (eval C e) := by
  induction e with
  | lit v => exact he
  | result n =>
    simp only [eval]
    cases h : C n with
    | none => simp [NoRevealed]
    | some v => exact hC n v h
  | pair a b iha ihb => exact ⟨iha he.1, ihb he.2⟩

theorem clean_log {ρ : Run} (h : Clean ρ) {out : List Atom} (hout : CredFree out) :
    ∀ o ∈ ρ.log ++ [out], CredFree o := by
  intro o ho
  rcases List.mem_append.mp ho with ho | ho
  · exact h.2 o ho
  · simp at ho; subst ho; exact hout

/-- **Exclusion.** Given the trust hypothesis on the service (`hsvc`) and on the program's
    literals (`hp`), a run that starts clean records no credential atom, whatever the
    provider. -/
theorem exclusion (κ : Ref → Cred) (svc : Ref → Cred → Val)
    (hsvc : ∀ r c, NoRevealed (svc r c)) :
    ∀ (p : List Instr) (ρ : Run), ProgNoRevealed p → Clean ρ → Clean (exec κ svc p ρ) := by
  intro p
  induction p with
  | nil => intro ρ _ h; exact h
  | cons i rest ih =>
    intro ρ hp hρ
    have hrest : ProgNoRevealed rest := fun s e he => hp s e (List.mem_cons_of_mem _ he)
    cases i with
    | call n r =>
      simp only [exec]
      split
      · exact ih ρ hrest hρ
      · split
        · rename_i out hser
          apply ih _ hrest
          refine ⟨?_, clean_log hρ (serialize_credFree (hsvc r (κ r)) hser)⟩
          intro m v hm
          simp only at hm
          split at hm
          · simp at hm; subst hm; exact hsvc r (κ r)
          · exact hρ.1 m v hm
        · exact ⟨hρ.1, clean_log hρ (refusal_credFree _)⟩
    | write s e =>
      have he : ExprNoRevealed e := hp s e (List.mem_cons_self ..)
      have hv := eval_noRevealed hρ.1 he
      simp only [exec]
      split
      · rename_i out hw
        apply ih _ hrest
        refine ⟨hρ.1, clean_log hρ ?_⟩
        have := write_excludes hv s
        simp only [recorded, hw] at this
        exact this
      · split
        · exact ih ρ hrest hρ
        · exact ⟨hρ.1, clean_log hρ (refusal_credFree _)⟩

/-- Every call the program makes is on the tape. -/
def OnTape (p : List Instr) (C : Name → Option Val) : Prop :=
  ∀ n r, Instr.call n r ∈ p → (C n).isSome

/-- **Credential-free replay.** A run whose every call is on the tape asks the provider for
    nothing. -/
theorem replay_asks_nothing (κ : Ref → Cred) (svc : Ref → Cred → Val) :
    ∀ (p : List Instr) (ρ : Run), OnTape p ρ.C → (exec κ svc p ρ).asked = ρ.asked := by
  intro p
  induction p with
  | nil => intro ρ _; rfl
  | cons i rest ih =>
    intro ρ hp
    have hrest : OnTape rest ρ.C := fun n r h => hp n r (List.mem_cons_of_mem _ h)
    cases i with
    | call n r =>
      have hsome := hp n r (List.mem_cons_self ..)
      simp only [exec]
      split
      · exact ih ρ hrest
      · rename_i hnone; simp [hnone] at hsome
    | write s e =>
      simp only [exec]
      split
      · exact ih _ hrest
      · split
        · exact ih ρ hrest
        · rfl

/-- **Credential-free replay, its outputs.** On a run whose every call is on the tape, two
    providers give the same run: the record does not depend on any credential. -/
theorem replay_independent_of_provider (κ₁ κ₂ : Ref → Cred) (svc : Ref → Cred → Val) :
    ∀ (p : List Instr) (ρ : Run), OnTape p ρ.C → exec κ₁ svc p ρ = exec κ₂ svc p ρ := by
  intro p
  induction p with
  | nil => intro ρ _; rfl
  | cons i rest ih =>
    intro ρ hp
    have hrest : OnTape rest ρ.C := fun n r h => hp n r (List.mem_cons_of_mem _ h)
    cases i with
    | call n r =>
      have hsome := hp n r (List.mem_cons_self ..)
      simp only [exec]
      split
      · exact ih ρ hrest
      · rename_i hnone; simp [hnone] at hsome
    | write s e =>
      simp only [exec]
      split
      · exact ih _ hrest
      · split
        · exact ih ρ hrest
        · rfl

/-- **Equal outputs on a live run**, under the design's condition: when the service answers the
    two providers' credentials alike, the two runs are the same run. Without the condition they
    may differ (`live_differs_without_equal_responses`). -/
theorem live_equal_under_equal_responses (κ₁ κ₂ : Ref → Cred) (svc : Ref → Cred → Val)
    (hsame : ∀ r, svc r (κ₁ r) = svc r (κ₂ r)) :
    ∀ (p : List Instr) (ρ : Run), exec κ₁ svc p ρ = exec κ₂ svc p ρ := by
  intro p
  induction p with
  | nil => intro ρ; rfl
  | cons i rest ih =>
    intro ρ
    cases i with
    | call n r => simp only [exec, hsame r]; split <;> (try split) <;> simp_all
    | write s e => simp only [exec]; split <;> (try split) <;> simp_all

/-- A service whose answer depends on the credential gives two providers two records: equal
    tapes need equal responses. -/
theorem live_differs_without_equal_responses :
    ∃ (κ₁ κ₂ : Ref → Cred) (svc : Ref → Cred → Val) (p : List Instr) (ρ : Run),
      exec κ₁ svc p ρ ≠ exec κ₂ svc p ρ :=
  ⟨fun _ => 1, fun _ => 2, fun _ c => .nat c, [.call 0 0],
   ⟨fun _ => none, [], [], false⟩, by
    intro h
    have := congrArg Run.log h
    simp [exec, serialize] at this⟩

/-! ## Trust check -/

#print axioms write_excludes
#print axioms held_refused
#print axioms revealed_leaks
#print axioms exclusion
#print axioms replay_asks_nothing
#print axioms replay_independent_of_provider
#print axioms live_equal_under_equal_responses
#print axioms live_differs_without_equal_responses

end Effective.Secrets
