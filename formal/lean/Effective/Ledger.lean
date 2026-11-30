import Effective.Step
import Effective.Core.Run
import Mathlib.Logic.Relation

/-!
# Effective: a run with crashes keeps its rows and its answers

A task's run is a sequence of attempts over one program, the ops `P` it places. Between two
moves of an attempt, the world moves too, and an attempt can die. The moves of a run:

* an op of `P` steps (`Step.Step`) and the attempt goes on;
* an attempt dies after its append wrote the ledger and before its checkpoint was recorded: the
  window `DurableHandler._record_ledger` writes the row in, then `ctx.step` records it;
* an attempt dies anywhere else, or is restarted: the next attempt walks `P` again from its first
  op, keeping what was recorded and forgetting the clock's wakes (`restart`);
* an event is delivered; the clock wakes a bounded wait; another task's row lands under a free
  id.

Along any run:

* the ledger keeps every row it holds, the checkpoints every answer, and the events every payload
  (`rows_stay`, `answers_stay`, `events_stay`), so an op whose answer is recorded, and an
  unbounded await whose event is delivered, answer every later attempt alike;
* a retry of the window answers what the dead attempt wrote, as a run with no crash answers it
  (`retry_answers_the_written_row`);
* from a ledger whose rows written by this task are its own appends', a program whose plain
  appends write each id at one placement is never refused, however it crashes
  (`never_refused`).

Two counterexamples show why the store's table distinguishes writers and placements, each checked
by `decide`: refusing a placement's own row would refuse the retry of the window, and taking any
row of the task would drop the second placement's row without refusing the append.
-/

namespace Effective.Ledger

open Effective.Step

/-- The state an outcome goes on in; parking and a refusal end the attempt. -/
def cont : Outcome → Option State
  | .next _ σ => some σ
  | .parked | .refused => none

/-- One move of a run of `task` over the program `P`. -/
inductive Move (ω : Name → Val) (task : Task) (P : List Op) : State → State → Prop where
  | op {o op σ σ'} (hp : op ∈ P) (h : Step ω task op σ o) (hc : cont o = some σ') :
      Move ω task P σ σ'
  | crash {n eid p c σ} (hp : Op.append n eid p c ∈ P) (h : σ.C n = none) (hl : σ.L eid = none) :
      Move ω task P σ (σ.write eid ⟨writerOf task n c, p⟩)
  | restart {σ} : Move ω task P σ { σ with woke := fun _ => false }
  | deliver {e x σ} (he : σ.E e = none) :
      Move ω task P σ { σ with E := Function.update σ.E e (some x) }
  | wake {n e σ} (hp : Op.await n e true ∈ P) :
      Move ω task P σ { σ with woke := Function.update σ.woke n true }
  | foreign {eid r σ} (hl : σ.L eid = none) (ht : ∀ m, r.writer ≠ some (task, m)) :
      Move ω task P σ (σ.write eid r)

theorem write_same (σ : State) (eid : Eid) (r : Row) : (σ.write eid r).L eid = some r := by
  simp [State.write]

theorem write_other (σ : State) {eid eid' : Eid} (r : Row) (h : eid' ≠ eid) :
    (σ.write eid r).L eid' = σ.L eid' := by
  simp [State.write, h]

/-- **A move keeps every row, every answer and every event.** A rule writes the ledger only under
    a free id, records only under a name with no checkpoint, and an event is delivered only
    once. -/
theorem move_keeps (ω : Name → Val) (task : Task) (P : List Op) {σ σ'}
    (h : Move ω task P σ σ') :
    (∀ eid r, σ.L eid = some r → σ'.L eid = some r) ∧
      (∀ n a, σ.C n = some a → σ'.C n = some a) ∧
      (∀ e x, σ.E e = some x → σ'.E e = some x) := by
  have keepW : ∀ (τ : State) eid r, τ.L eid = none →
      ∀ eid' r', τ.L eid' = some r' → (τ.write eid r).L eid' = some r' := by
    intro τ eid r hl eid' r' h'
    have hne : eid' ≠ eid := fun e => by subst e; simp_all
    rw [write_other τ r hne]; exact h'
  have keepA : ∀ (τ : State) n a, τ.C n = none →
      ∀ m b, τ.C m = some b → (τ.answer n a).C m = some b := by
    intro τ n a hn m b hm
    have hne : m ≠ n := fun e => by subst e; simp_all
    simp [State.answer, Tape.record_other _ _ hne, hm]
  cases h with
  | op _ hs hc =>
    cases hs <;> simp only [cont, Option.some.injEq, reduceCtorEq] at hc <;> subst hc
    all_goals first
      | exact ⟨fun _ _ h => h, fun _ _ h => h, fun _ _ h => h⟩
      | exact ⟨fun _ _ h => h, keepA _ _ _ (by assumption), fun _ _ h => h⟩
      | exact ⟨fun e r h => keepW _ _ _ (by assumption) e r h,
          keepA _ _ _ (by assumption), fun _ _ h => h⟩
  | crash _ _ hl =>
    exact ⟨keepW _ _ _ hl, fun _ _ h => by simpa [State.write] using h, fun _ _ h => h⟩
  | restart => exact ⟨fun _ _ h => h, fun _ _ h => h, fun _ _ h => h⟩
  | @deliver e x _ he =>
    refine ⟨fun _ _ h => h, fun _ _ h => h, fun e' x' h' => ?_⟩
    have hne : e' ≠ e := fun h => by subst h; simp_all
    simpa [Function.update_of_ne hne] using h'
  | wake _ => exact ⟨fun _ _ h => h, fun _ _ h => h, fun _ _ h => h⟩
  | foreign hl _ =>
    exact ⟨keepW _ _ _ hl, fun _ _ h => by simpa [State.write] using h, fun _ _ h => h⟩

/-- **The ledger keeps its rows.** Along any run, a row on record stays, unchanged: the first
    write under an id is the one every later reader is answered. -/
theorem rows_stay (ω : Name → Val) (task : Task) (P : List Op) {σ σ'}
    (h : Relation.ReflTransGen (Move ω task P) σ σ') {eid r} (hr : σ.L eid = some r) :
    σ'.L eid = some r :=
  have inv : Run.Invariant (Move ω task P) (fun τ => τ.L eid = some r) :=
    fun _ _ hτ hm => (move_keeps ω task P hm).1 _ _ hτ
  inv.along h hr

/-- **The checkpoints keep their answers.** Along any run, an answer recorded under a name stays,
    so with `replay_stable` every later attempt answers an op whose answer was recorded as the
    attempt that recorded it did. -/
theorem answers_stay (ω : Name → Val) (task : Task) (P : List Op) {σ σ'}
    (h : Relation.ReflTransGen (Move ω task P) σ σ') {n a} (ha : σ.C n = some a) :
    σ'.C n = some a :=
  have inv : Run.Invariant (Move ω task P) (fun τ => τ.C n = some a) :=
    fun _ _ hτ hm => (move_keeps ω task P hm).2.1 _ _ hτ
  inv.along h ha

/-- **The events keep their payloads.** Along any run, a delivered event stays as delivered, so an
    unbounded await, which records nothing, answers every later attempt with the same payload. -/
theorem events_stay (ω : Name → Val) (task : Task) (P : List Op) {σ σ'}
    (h : Relation.ReflTransGen (Move ω task P) σ σ') {e x} (hx : σ.E e = some x) :
    σ'.E e = some x :=
  have inv : Run.Invariant (Move ω task P) (fun τ => τ.E e = some x) :=
    fun _ _ hτ hm => (move_keeps ω task P hm).2.2 _ _ hτ
  inv.along h hx

/-- **The retry of the window answers the written row.** An attempt that wrote its append's row
    and died before its checkpoint leaves a state in which the append answers its own payload, as
    the attempt would have, and is not refused. -/
theorem retry_answers_the_written_row (ω : Name → Val) (task : Task) {n : Name} {eid : Eid}
    {p : Val} {c : Bool} {σ : State} {o : Outcome} (hn : σ.C n = none)
    (h : Step ω task (.append n eid p c) (σ.write eid ⟨writerOf task n c, p⟩) o) :
    o = .next (.v p) ((σ.write eid ⟨writerOf task n c, p⟩).answer n (.v p)) := by
  have ht : Takes task n c ⟨writerOf task n c, p⟩ := by
    cases c
    · exact Or.inr (Or.inr rfl)
    · exact Or.inl rfl
  exact step_deterministic ω task h
    (.held (by simpa [State.write] using hn) (write_same σ eid _) ht)

/-- The program's plain appends write each id at one placement; claims may write it anywhere. -/
def OnePlacement (P : List Op) : Prop :=
  ∀ n m eid p q, Op.append n eid p false ∈ P → Op.append m eid q false ∈ P → n = m

/-- Every row this task wrote on the ledger was written by a plain append of `P`, at its
    placement. -/
def OwnRows (task : Task) (P : List Op) (σ : State) : Prop :=
  ∀ eid r m, σ.L eid = some r → r.writer = some (task, m) → ∃ p, Op.append m eid p false ∈ P

/-- A move keeps `OwnRows`: this task writes a row only by an append of `P`, with no writer for a
    claim and its placement for a plain append, and another task's row is another task's. -/
theorem move_ownRows (ω : Name → Val) (task : Task) (P : List Op) {σ σ'}
    (hσ : OwnRows task P σ) (h : Move ω task P σ σ') : OwnRows task P σ' := by
  intro eid r m hr hw
  have old : σ.L eid = some r → ∃ p, Op.append m eid p false ∈ P := fun h => hσ eid r m h hw
  have mine : ∀ n c p, Op.append n eid p c ∈ P → writerOf task n c = some (task, m) →
      ∃ p, Op.append m eid p false ∈ P := by
    intro n c p hp hwr
    cases c
    · simp only [writerOf, Bool.false_eq_true, ↓reduceIte, Option.some.injEq, Prod.mk.injEq,
        true_and] at hwr
      subst hwr; exact ⟨p, hp⟩
    · simp [writerOf] at hwr
  cases h with
  | op hp hs hc =>
    cases hs <;> simp only [cont, Option.some.injEq, reduceCtorEq] at hc <;> subst hc
    case land n eid' p c hn hl =>
      by_cases he : eid = eid'
      · subst he
        simp only [State.answer, State.write, Function.update_self, Option.some.injEq] at hr
        subst hr; exact mine n c p hp hw
      · exact old (by simpa [State.answer, State.write, he] using hr)
    all_goals exact old hr
  | @crash n eid' p c _ hp _ _ =>
    by_cases he : eid = eid'
    · subst he
      simp only [State.write, Function.update_self, Option.some.injEq] at hr
      subst hr; exact mine n c p hp hw
    · exact old (by simpa [State.write, he] using hr)
  | restart => exact old hr
  | deliver _ => exact old hr
  | wake _ => exact old hr
  | @foreign eid' r' _ _ hne =>
    by_cases he : eid = eid'
    · subst he
      simp only [State.write, Function.update_self, Option.some.injEq] at hr
      subst hr; exact absurd hw (hne m)
    · exact old (by simpa [State.write, he] using hr)

/-- **A program whose plain appends write each id at one placement is never refused**, along any
    run with any crashes, restarts, deliveries, wakes and other tasks' rows, from a ledger whose
    rows written by this task are its own plain appends' (an empty one, say). A refusal needs a
    row this task wrote at another placement, and every such row was written by a plain append of
    `P` at its placement. -/
theorem never_refused (ω : Name → Val) (task : Task) (P : List Op) (one : OnePlacement P)
    {σ₀ σ} (h₀ : OwnRows task P σ₀) (h : Relation.ReflTransGen (Move ω task P) σ₀ σ)
    {op} (hp : op ∈ P) : ¬ Step ω task op σ .refused := by
  have inv : Run.Invariant (Move ω task P) (OwnRows task P) :=
    fun _ _ hτ hm => move_ownRows ω task P hτ hm
  have own := inv.along h h₀
  intro hs
  cases hs with
  | @refuse n eid p _ r _ hl ht =>
    simp only [Takes, Bool.false_eq_true, false_or] at ht
    match hw : r.writer, ht with
    | none, ht => exact ht trivial
    | some (t, m), ht =>
      simp only [Leaves, not_or, not_not] at ht
      obtain ⟨rfl, hne⟩ := ht
      obtain ⟨q, hq⟩ := own eid r m hl hw
      exact hne (one _ _ _ _ _ hq hp)

/-! ## Counterexamples -/

/-- A store that refuses this task's row at any placement, its own included. -/
def TakesNotOwn (task : Task) (_n : Name) (claim : Bool) (r : Row) : Bool :=
  claim || match r.writer with
    | none => true
    | some (t, _) => t != task

/-- **The retry's regression, by `decide`.** Task `0` wrote `e7` at placement `3` and died. The
    store's table takes the retry's own row; a store that took only another task's would refuse
    the retry, and the run would fail on the row it wrote. -/
example :
    decide (Takes 0 3 false ⟨some (0, 3), 42⟩) = true ∧ TakesNotOwn 0 3 false ⟨some (0, 3), 42⟩ = false :=
  by decide

/-- A store that takes every row of the task, whatever its placement. -/
def TakesAny (_task : Task) (_n : Name) (_claim : Bool) (_r : Row) : Bool := true

/-- **The lost row's regression, by `decide`.** Placement `5` appends `e7` after placement `3` did:
    the table refuses it; taking any row would answer `5` with `3`'s payload `42`, so `5`'s row
    would be lost and nothing would say so. -/
example :
    decide (Takes 0 5 false ⟨some (0, 3), 42⟩) = false ∧ TakesAny 0 5 false ⟨some (0, 3), 42⟩ = true :=
  by decide

end Effective.Ledger
