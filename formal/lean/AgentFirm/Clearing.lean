import Mathlib.Algebra.BigOperators.Group.Finset.Basic
import Mathlib.Basic.Finite.Defs
import Mathlib.Order.Interval.Finset.Nat
import Mathlib.Data.Fintype.Card
import Mathlib.Logic.Relation

/-!
# Clearing: one generation stands for all, and where escalation ends

A design, for code not yet written. Two facts that `formal/quint/clearing_books.qnt` and
`formal/quint/clearing_authority.qnt` check only of bounded instances.

A credit posts in generations, each opening once the one before it has ended compensated. The
Quint model checks five facts of each generation:

| the name in both         | what it says of each generation               |
|--------------------------|-----------------------------------------------|
| `startsAfterCompensated` | one that starts follows one that compensated  |
| `compensatedStarted`     | one that ended compensated has started        |
| `compensatedIsOff`       | one that ended compensated leaves no credit   |
| `unstartedIsOff`         | one that has not started leaves no credit     |
| `atMostOne`              | one leaves at most one credit                 |

`creditedOnce` follows for any number of generations. `holds_of_part` carries what is checked of one
generation's reachable states to a system whose every step moves that generation by a step of its
own, or leaves it be.

An ask escalates along `up`. `escalation_ends` says it reaches a fixed point when each move climbs a
rank and the principals are finite. The fixed point is a principal who may rule under the further
hypotheses of `buck_stops`, which `clearing_authority.qnt` checks of its own `up` as `climbs`, `keeps`,
and `covers`; `circulates` and `nobody_is_fixed` are what fails without them.
-/

namespace AgentFirm.Clearing

open Relation Function

/-! ## Generations -/

/-- What one state of a posting says of its generations, numbered from 0. -/
structure Generations where
  started : ℕ → Prop
  compensated : ℕ → Prop
  /-- The credits a generation leaves on the account. -/
  net : ℕ → ℤ
  startsAfterCompensated : ∀ g, started (g + 1) → compensated g
  compensatedStarted : ∀ g, compensated g → started g
  compensatedIsOff : ∀ g, compensated g → net g = 0
  unstartedIsOff : ∀ g, ¬ started g → net g = 0
  atMostOne : ∀ g, net g ≤ 1

variable (p : Generations)

theorem Generations.compensated_below {g k : ℕ} (h : p.started g) (hk : k < g) :
    p.compensated k := by
  induction g with
  | zero => omega
  | succ g ih =>
    rcases Nat.lt_succ_iff_lt_or_eq.mp hk with hlt | rfl
    · exact ih (p.compensatedStarted g (p.startsAfterCompensated g h)) hlt
    · exact p.startsAfterCompensated k h

/-- **Two generations never both leave a credit.** -/
theorem Generations.standing_unique {g k : ℕ} (hg : p.net g ≠ 0) (hk : p.net k ≠ 0) : g = k := by
  have started : ∀ {i}, p.net i ≠ 0 → p.started i := fun hi =>
    Classical.byContradiction fun hn => hi (p.unstartedIsOff _ hn)
  rcases Nat.lt_trichotomy g k with h | h | h
  · exact absurd (p.compensatedIsOff g (p.compensated_below (started hk) h)) hg
  · exact h
  · exact absurd (p.compensatedIsOff k (p.compensated_below (started hg) h)) hk

/-- **At most one credit, whatever the number of generations.** -/
theorem Generations.creditedOnce (n : ℕ) : ∑ g ∈ Finset.range n, p.net g ≤ 1 := by
  by_cases h : ∃ g ∈ Finset.range n, p.net g ≠ 0
  · obtain ⟨g, hg, hne⟩ := h
    rw [Finset.sum_eq_single_of_mem g hg fun k _ hk => by
      by_contra hk0
      exact hk (p.standing_unique hk0 hne)]
    exact p.atMostOne g
  · push Not at h
    rw [Finset.sum_eq_zero h]
    decide

/-- Without the wait the conclusion fails: two generations each leave a credit, and every other
field of `Generations` holds. -/
theorem no_wait_credits_twice :
    ∃ (started compensated : ℕ → Prop) (net : ℕ → ℤ), (∀ g, compensated g → started g) ∧
      (∀ g, compensated g → net g = 0) ∧ (∀ g, ¬ started g → net g = 0) ∧ (∀ g, net g ≤ 1) ∧
        ¬ ∑ g ∈ Finset.range 2, net g ≤ 1 :=
  ⟨fun _ => True, fun _ => False, fun _ => 1, fun _ h => h.elim, fun _ h => h.elim,
    fun _ h => absurd trivial h, fun _ => le_rfl, by decide⟩

/-- **A run of the whole is a run of its part.** When every step of a system moves the part `π` sees
by one of the part's own steps, or leaves it be, every run of the system is, seen through `π`, a run
of the part. -/
theorem run_of_part {σ τ : Type*} {step : σ → σ → Prop} {own : τ → τ → Prop} (π : σ → τ)
    (moves : ∀ {s t}, step s t → own (π s) (π t) ∨ π s = π t) {s t : σ}
    (h : ReflTransGen step s t) : ReflTransGen own (π s) (π t) := by
  induction h with
  | refl => exact .refl
  | tail _ hlast ih =>
    rcases moves hlast with h | h
    · exact ih.tail h
    · exact h ▸ ih

/-- **What holds of every reachable state of the part holds of it in the whole.** The property need
not be inductive: a check of the part's reachable states is enough. -/
theorem holds_of_part {σ τ : Type*} {step : σ → σ → Prop} {own : τ → τ → Prop} (π : σ → τ)
    (moves : ∀ {s t}, step s t → own (π s) (π t) ∨ π s = π t) {P : τ → Prop} {init : σ}
    (checked : ∀ t, ReflTransGen own (π init) t → P t) {s : σ}
    (h : ReflTransGen step init s) : P (π s) :=
  checked _ (run_of_part π moves h)

/-! ## Escalation -/

variable {α : Type*}

/-- **Escalation ends.** When each move climbs a rank among finitely many principals, an ask that
is escalated again and again reaches a fixed point of `up`. -/
theorem escalation_ends [Finite α] (up : α → α) (rank : α → ℕ)
    (climbs : ∀ a, up a ≠ a → rank a < rank (up a)) (a : α) :
    ∃ n, up (up^[n] a) = up^[n] a := by
  by_contra h
  push Not at h
  have mono : StrictMono fun n => rank (up^[n] a) := strictMono_nat_of_lt_succ fun n => by
    simpa only [iterate_succ_apply'] using climbs _ (h n)
  exact not_injective_infinite_finite (fun n => up^[n] a) fun i j hij =>
    mono.injective (congrArg rank hij)

/-- What escalation keeps of an ask's holder, it keeps however often the ask is escalated. -/
theorem held_along {up : α → α} {held : α → Prop} (keeps : ∀ a, held a → held (up a)) {a : α}
    (h : held a) (n : ℕ) : held (up^[n] a) := by
  induction n with
  | zero => exact h
  | succ n ih => rw [iterate_succ_apply']; exact keeps _ ih

/-- **The buck stops.** When each move climbs, escalation keeps an ask with a principal, and every
principal it stops at may rule, the ask reaches a principal who may rule and holds it. -/
theorem buck_stops [Finite α] (up : α → α) (rank : α → ℕ)
    (climbs : ∀ a, up a ≠ a → rank a < rank (up a)) {principal mayRule : α → Prop}
    (keeps : ∀ a, principal a → principal (up a))
    (covers : ∀ a, principal a → up a = a → mayRule a) {a : α} (h : principal a) :
    ∃ n, up (up^[n] a) = up^[n] a ∧ principal (up^[n] a) ∧ mayRule (up^[n] a) := by
  obtain ⟨n, hn⟩ := escalation_ends up rank climbs a
  have held := held_along keeps h n
  exact ⟨n, hn, held, covers _ held hn⟩

/-- **Ruled or unheld.** With `nobody` a place escalation may end, and every other place it stops
at one who may rule, an ask ends with one who may rule or with nobody. -/
theorem ruled_or_unheld [Finite α] (up : α → α) (rank : α → ℕ)
    (climbs : ∀ a, up a ≠ a → rank a < rank (up a)) (nobody : α) {mayRule : α → Prop}
    (covers : ∀ a, a ≠ nobody → up a = a → mayRule a) (a : α) :
    ∃ n, up^[n] a = nobody ∨ up (up^[n] a) = up^[n] a ∧ mayRule (up^[n] a) := by
  obtain ⟨n, hn⟩ := escalation_ends up rank climbs a
  by_cases h : up^[n] a = nobody
  · exact ⟨n, .inl h⟩
  · exact ⟨n, .inr ⟨hn, covers _ h hn⟩⟩

/-- A top that escalates back down has no fixed point: the ask circulates. -/
theorem circulates (a : Bool) (n : ℕ) : not (not^[n] a) ≠ not^[n] a := by
  cases not^[n] a <;> decide

/-- A fixed point alone is not enough: an ask that reached nobody stays there. -/
theorem nobody_is_fixed : ∃ up : Option Unit → Option Unit, up none = none ∧ ∀ a, up a = none :=
  ⟨fun _ => none, rfl, fun _ => rfl⟩

end AgentFirm.Clearing
