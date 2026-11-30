import Mathlib.Data.List.Permutation
import Effective.Core.Fold

/-!
# Effective: the `govern` gate's ruling `combine`

`govern` composes **policies** (budget, permission, quota) into one ruling per op:
`proceed | park | refuse`. This file models the fold that produces it; `EnforceMeasured.lean` models budget's trip, and
`Decide.lean` permission's cascade.

What is proved here is the shape of the ruling, and nothing about money or approval:

| property              | statement                                                                  |
|-----------------------|----------------------------------------------------------------------------|
| totality, determinism | by construction: a Lean function into a closed variant set                 |
| refuse dominates park | a gate never asks a human to grant past a policy that already refused; the |
|                       | fail-closed direction, with teeth in `combineBad_diverges`                 |
| no silent proceed     | if any policy objects, the ruling is not `proceed`                         |
| order-freedom         | permuting the policies never changes *which* ruling comes out              |
|                       | (`combine_kind_perm_invariant`); `serve`'s argument order is its semantics |
|                       | and `govern`'s is not                                                      |
| payloads              | a park fuses every parking policy's asks and a refusal every refusing      |
|                       | one's reasons, in argument order: a permutation reorders them and neither  |
|                       | adds nor drops one (`asks_perm`, `refusals_perm`)                          |
| the spend             | a refusal carries the first spend a refusing policy gave; whether it       |
|                       | carries one is order-free (`spent_isSome_perm`), and which one is not      |
|                       | (`spent_order`)                                                            |

Classification is by **constructor**: a `refuse []` with no reason still refuses, so an empty list of reasons cannot turn a
refusal into a park. The Python `combine` matches this, and the vectors pin the case.

A refusal that carries a spend (`govern.Exceeded`) is raised as `BudgetRefused`, which a loop does
not route around (`govern.routable`), and one that carries none as `Refused`. So whether it carries
one is part of what the gate does, and is proved order-free. Which spend it names is a report.

Asks, reasons, and spends are abstract `ℕ` tags; the Python conformance test samples their content,
as `Decide.lean` and `EnforceMeasured.lean` do theirs.

The protocol around this ruling, a park and the replay that reads its ruling back by name, is
Quint's half (`formal/quint/govern_park.qnt`), which model-checks that each grant counts at most once, an
approval settles its own op, and no ruling is stranded, which this file's sequential ruling
cannot see.
-/

namespace Effective.Govern

/-- One policy's answer about one op. `park` carries its share of the fused question; `refuse`
    carries its reasons and, when a budget refused, the spend. Mirrors
    `govern.Proceed | Park | Refuse`. -/
inductive Verdict
  | proceed
  | park (asks : List ℕ)
  | refuse (reasons : List ℕ) (spent : Option ℕ := none)
  deriving DecidableEq, Repr

/-- The ruling's *identity*, payload erased — what "order-free" is a statement about. -/
inductive Kind
  | proceed
  | park
  | refuse
  deriving DecidableEq, Repr

/-- How severe a kind of ruling is: `proceed < park < refuse`. -/
def Kind.severity : Kind → ℕ
  | .proceed => 0
  | .park => 1
  | .refuse => 2

theorem Kind.severity_injective : Function.Injective Kind.severity := by
  intro a b h; cases a <;> cases b <;> simp_all [Kind.severity]

/-- Kinds ordered by severity. -/
instance : LinearOrder Kind := LinearOrder.lift' Kind.severity Kind.severity_injective

def kind : Verdict → Kind
  | .proceed => .proceed
  | .park _ => .park
  | .refuse _ _ => .refuse

def isRefuse : Verdict → Bool
  | .refuse _ _ => true
  | _ => false

def isPark : Verdict → Bool
  | .park _ => true
  | _ => false

/-- Every refusing policy's reasons, concatenated in argument order. -/
def refusals : List Verdict → List ℕ
  | [] => []
  | .refuse rs _ :: vs => rs ++ refusals vs
  | _ :: vs => refusals vs

/-- Every parking policy's asks, concatenated in argument order — the FUSED question. -/
def asks : List Verdict → List ℕ
  | [] => []
  | .park a :: vs => a ++ asks vs
  | _ :: vs => asks vs

/-- The spend a verdict carries. -/
def spentOf : Verdict → Option ℕ
  | .refuse _ spent => spent
  | _ => none

/-- The first spend a refusing policy gave. -/
def spent (vs : List Verdict) : Option ℕ := vs.findSome? spentOf

/-- The council's conjunctive fold: any refuse refuses, else any park parks, else proceed. -/
def combine (vs : List Verdict) : Verdict :=
  if vs.any isRefuse then .refuse (refusals vs) (spent vs)
  else if vs.any isPark then .park (asks vs)
  else .proceed

/-! ## Theorems -/

/-- **An empty council proceeds** — the fold's unit. (The DRIVER rejects a policy-less gate at
    assembly; that is an assembly rule, not an algebraic one.) -/
theorem empty_proceeds : combine [] = Verdict.proceed := rfl

/-- **Refuse dominates park.** If any policy refuses, the ruling refuses — however many policies
    wanted to park. A gate never asks a human to grant past a no. -/
theorem refuse_dominates (vs : List Verdict) (h : vs.any isRefuse = true) :
    kind (combine vs) = Kind.refuse := by
  simp [combine, h, kind]

/-- **Park only in the absence of a refusal**, and only when someone asked. -/
theorem park_when_asked_and_unrefused (vs : List Verdict)
    (hr : vs.any isRefuse = false) (hp : vs.any isPark = true) :
    kind (combine vs) = Kind.park := by
  simp [combine, hr, hp, kind]

/-- **No silent proceed.** If any policy objects — parks or refuses — the ruling is not `proceed`.
    Nothing in the fold turns an objection into permission. -/
theorem no_silent_proceed (vs : List Verdict) (v : Verdict) (hv : v ∈ vs)
    (hobj : v ≠ Verdict.proceed) : combine vs ≠ Verdict.proceed := by
  have hobjects : vs.any isRefuse = true ∨ vs.any isPark = true := by
    cases v with
    | proceed => exact absurd rfl hobj
    | park a => exact Or.inr (List.any_eq_true.mpr ⟨_, hv, rfl⟩)
    | refuse r s => exact Or.inl (List.any_eq_true.mpr ⟨_, hv, rfl⟩)
  rcases hobjects with h | h
  · simp [combine, h]
  · by_cases hR : vs.any isRefuse = true <;> simp [combine, hR, h]

/-- A park's question is every parking policy's asks, in argument order. -/
theorem park_asks_fuse (vs : List Verdict)
    (hr : vs.any isRefuse = false) (hp : vs.any isPark = true) :
    combine vs = Verdict.park (asks vs) := by
  simp [combine, hr, hp]

/-- **The ruling's kind is the maximum severity**, starting from `proceed`: a council rules as its
    strictest member. The proof follows `combine`'s branches; in each, the kind it returns occurs
    among the answers (or is the start) and bounds every answer. -/
theorem kind_combine_eq_max (vs : List Verdict) :
    kind (combine vs) = (vs.map kind).foldl max .proceed := by
  by_cases hR : vs.any isRefuse = true
  · -- some policy refused: `refuse` occurs, and it is the top kind
    simp only [combine, hR, if_true, kind]
    obtain ⟨v, hv, hr⟩ := List.any_eq_true.mp hR
    have refusal : kind v = .refuse := by cases v <;> simp_all [isRefuse, kind]
    have top : ∀ k : Kind, k ≤ .refuse := by intro k; cases k <;> decide
    exact le_antisymm
      (refusal ▸ Fold.le_foldl_max_of_mem (List.mem_map_of_mem hv) _)
      (Fold.foldl_max_le (top _) (fun k _ => top k))
  · have noRefuse : ∀ v ∈ vs, isRefuse v = false := by simpa using hR
    by_cases hP : vs.any isPark = true
    · -- no refusal, some park: `park` occurs, and with no refusal it bounds every answer
      simp only [combine, hR, hP, if_true, kind, Bool.false_eq_true, if_false]
      obtain ⟨v, hv, hp⟩ := List.any_eq_true.mp hP
      have park : kind v = .park := by cases v <;> simp_all [isPark, kind]
      apply le_antisymm
      · exact park ▸ Fold.le_foldl_max_of_mem (List.mem_map_of_mem hv) _
      · refine Fold.foldl_max_le (by decide) ?_
        intro k hk
        obtain ⟨v, hv, rfl⟩ := List.mem_map.mp hk
        have := noRefuse v hv
        cases v <;> simp_all [isRefuse, kind] <;> decide
    · -- no objection: every answer is `proceed`, the start
      simp only [combine, hR, hP, Bool.false_eq_true, if_false, kind]
      have noPark : ∀ v ∈ vs, isPark v = false := by simpa using hP
      apply le_antisymm (Fold.le_foldl_max _ _)
      refine Fold.foldl_max_le le_rfl ?_
      intro k hk
      obtain ⟨v, hv, rfl⟩ := List.mem_map.mp hk
      have := noRefuse v hv
      have := noPark v hv
      cases v <;> simp_all [isRefuse, isPark, kind]

/-- **Permuting the verdicts preserves the ruling's kind.** It follows from the maximum
    characterization (`kind_combine_eq_max`), since `max` is commutative and associative. The asks
    and reasons keep their input order. `govern` is a council of peers; `serve` is a queue whose
    order is its meaning. -/
theorem combine_kind_perm_invariant {vs ws : List Verdict} (h : vs.Perm ws) :
    kind (combine vs) = kind (combine ws) := by
  rw [kind_combine_eq_max, kind_combine_eq_max]
  exact Fold.foldl_max_perm (h.map kind) _

/-- A permutation of the policies reorders the fused asks, and neither adds nor drops one. -/
theorem asks_perm {vs ws : List Verdict} (h : vs.Perm ws) : (asks vs).Perm (asks ws) := by
  induction h with
  | nil => exact .refl _
  | cons v _ ih => cases v <;> simp only [asks] <;> first | exact ih | exact ih.append_left _
  | swap u v _ =>
    cases u <;> cases v <;> simp only [asks] <;> try exact .refl _
    rw [← List.append_assoc, ← List.append_assoc]
    exact List.perm_append_comm.append_right _
  | trans _ _ ih₁ ih₂ => exact ih₁.trans ih₂

/-- A permutation of the policies reorders the reasons, and neither adds nor drops one. -/
theorem refusals_perm {vs ws : List Verdict} (h : vs.Perm ws) :
    (refusals vs).Perm (refusals ws) := by
  induction h with
  | nil => exact .refl _
  | cons v _ ih => cases v <;> simp only [refusals] <;> first | exact ih | exact ih.append_left _
  | swap u v _ =>
    cases u <;> cases v <;> simp only [refusals] <;> try exact .refl _
    rw [← List.append_assoc, ← List.append_assoc]
    exact List.perm_append_comm.append_right _
  | trans _ _ ih₁ ih₂ => exact ih₁.trans ih₂

/-- A council's ruling carries a spend exactly when one of its policies gave one: whether the gate
    raises `BudgetRefused` or `Refused` does not depend on the policies' order. -/
theorem spent_isSome (vs : List Verdict) :
    (spentOf (combine vs)).isSome ↔ ∃ v ∈ vs, (spentOf v).isSome := by
  have carries : ∀ v, (spentOf v).isSome → isRefuse v = true := by
    intro v h; cases v <;> simp_all [spentOf, isRefuse]
  constructor
  · intro h
    by_cases hR : vs.any isRefuse = true
    · simp only [combine, hR, ite_true, spentOf, spent] at h
      obtain ⟨s, hs⟩ := Option.isSome_iff_exists.1 h
      obtain ⟨v, hv, hvs⟩ := List.exists_of_findSome?_eq_some hs
      exact ⟨v, hv, by simp [hvs]⟩
    · by_cases hP : vs.any isPark = true <;> simp [combine, hR, hP, spentOf] at h
  · rintro ⟨v, hv, hs⟩
    have hR : vs.any isRefuse = true := List.any_eq_true.2 ⟨v, hv, carries v hs⟩
    simp only [combine, hR, ite_true, spentOf, spent]
    rw [List.findSome?_isSome_iff]
    exact ⟨v, hv, hs⟩

theorem spent_isSome_perm {vs ws : List Verdict} (h : vs.Perm ws) :
    (spentOf (combine vs)).isSome = (spentOf (combine ws)).isSome := by
  rw [Bool.eq_iff_iff, spent_isSome, spent_isSome]
  simp [h.mem_iff]

/-- Which spend the ruling names does follow the order: the first. -/
theorem spent_order : ∃ vs ws : List Verdict, vs.Perm ws ∧
    spentOf (combine vs) ≠ spentOf (combine ws) :=
  ⟨[.refuse [1] (some 1), .refuse [2] (some 2)], [.refuse [2] (some 2), .refuse [1] (some 1)],
    .swap _ _ _, by decide⟩

/-- **A payload-less refusal still refuses.** Classification is by constructor: deciding on "did a
    reason arrive?" would let an under-populated verdict fall through to a park, i.e. a guard
    silenceable by an empty list. -/
theorem empty_refusal_still_refuses (a : List ℕ) :
    kind (combine [Verdict.refuse [], Verdict.park a]) = Kind.refuse := rfl

/-! ## Counterexample to a park overriding a refusal -/

/-- The dangerous variant: **park dominates refuse** — the gate asks a human to grant past a
    policy that already said no, which is how a guard becomes a formality. -/
def combineBad (vs : List Verdict) : Verdict :=
  if vs.any isPark then .park (asks vs)
  else if vs.any isRefuse then .refuse (refusals vs)
  else .proceed

/-- A council that keeps the first refusal's spend, whether or not it gave one: a denial listed
    before a budget's refusal hides it, and the gate raises a `Refused` a loop routes around. -/
def combineFirst (vs : List Verdict) : Verdict :=
  if vs.any isRefuse then .refuse (refusals vs) ((vs.find? isRefuse).bind spentOf)
  else if vs.any isPark then .park (asks vs)
  else .proceed

theorem combineFirst_orders : ∃ vs ws : List Verdict, vs.Perm ws ∧
    (spentOf (combineFirst vs)).isSome ≠ (spentOf (combineFirst ws)).isSome :=
  ⟨[.refuse [1], .refuse [2] (some 2)], [.refuse [2] (some 2), .refuse [1]], .swap _ _ _, by
    decide⟩

/-- **The inverted-polarity variant diverges** — `decide`-checked, axiom-free. -/
theorem combineBad_diverges : ∃ vs : List Verdict, combine vs ≠ combineBad vs := by
  refine ⟨[Verdict.refuse [1], Verdict.park [2]], ?_⟩
  decide

/-! ## Conformance vectors -/

/-- The canonical rows: one per fold arm, plus the dominance, order, and empty-payload cases. -/
def conformanceVectors : List (List Verdict × Verdict) :=
  [ ([], .proceed),
    ([.proceed, .proceed], .proceed),
    -- a single objection of each kind
    ([.park [1]], .park [1]),
    ([.refuse [1]], .refuse [1]),
    -- asks and reasons fuse, in argument order
    ([.park [1], .proceed, .park [2]], .park [1, 2]),
    ([.refuse [1], .refuse [2]], .refuse [1, 2]),
    ([.park [2], .park [1]], .park [2, 1]),
    ([.refuse [2], .refuse [1]], .refuse [2, 1]),
    -- refuse dominates park, in both orders (the RULING is order-free)
    ([.park [1], .refuse [2]], .refuse [2]),
    ([.refuse [2], .park [1]], .refuse [2]),
    ([.park [1], .refuse [2], .proceed], .refuse [2]),
    -- a refusal carries the first spend given, after a refusal that gave none, and beside a park
    ([.refuse [1] (some 5)], .refuse [1] (some 5)),
    ([.refuse [1], .refuse [2] (some 5)], .refuse [1, 2] (some 5)),
    ([.refuse [2] (some 5), .refuse [1]], .refuse [2, 1] (some 5)),
    ([.refuse [1] (some 4), .refuse [2] (some 5)], .refuse [1, 2] (some 4)),
    ([.park [1], .refuse [2] (some 5), .proceed], .refuse [2] (some 5)),
    -- a refusal with no stated reason still refuses
    ([.refuse [], .park [1]], .refuse []),
    -- a park with no asks still parks (the same rule, other constructor)
    ([.park [], .proceed], .park []) ]

/-- **Every conformance vector holds against the model** — `decide`-checked, axiom-free. -/
theorem conformance_vectors_hold :
    ∀ vo ∈ conformanceVectors, combine vo.1 = vo.2 := by
  decide

/-! ## Trust check -/

#check @combine
#print axioms empty_proceeds
#print axioms refuse_dominates
#print axioms park_when_asked_and_unrefused
#print axioms no_silent_proceed
#print axioms park_asks_fuse
#print axioms asks_perm
#print axioms refusals_perm
#print axioms spent_isSome
#print axioms spent_isSome_perm
#print axioms spent_order
#print axioms kind_combine_eq_max
#print axioms combine_kind_perm_invariant
#print axioms empty_refusal_still_refuses
#print axioms combineBad_diverges
#print axioms combineFirst_orders
#print axioms conformance_vectors_hold

end Effective.Govern
