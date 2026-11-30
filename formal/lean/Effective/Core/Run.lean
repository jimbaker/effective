import Mathlib.Logic.Relation

/-!
# Runs of a transition system, and what holds along them

A model of Effective's runtime is a transition system: states and a step relation between them. A
run is a sequence of steps, `Relation.ReflTransGen step s t` (written `s →* t` in the sketches).
An **invariant** is a property every step keeps, so it holds at the end of any run that starts in
it; proved once here, by induction on the run. The ledger keeps its rows and the checkpoints
their answers (`Ledger.rows_stay`, `Ledger.answers_stay`); budget accrual's `finalFrom` keeps its
starting value (`Budget.finalFrom_conserved`), the conserved quantity its confluence rests on.
-/

namespace Effective.Run

open Relation

variable {σ : Type*}

/-- `P` is an invariant of `step`: every step from a state satisfying `P` ends in one. -/
def Invariant (step : σ → σ → Prop) (P : σ → Prop) : Prop :=
  ∀ ⦃s t⦄, P s → step s t → P t

/-- An invariant holds at the end of every run that starts in it. -/
theorem Invariant.along {step : σ → σ → Prop} {P : σ → Prop} (hP : Invariant step P)
    {s t : σ} (h : ReflTransGen step s t) (hs : P s) : P t := by
  induction h with
  | refl => exact hs
  | tail _ hlast ih => exact hP ih hlast

end Effective.Run
