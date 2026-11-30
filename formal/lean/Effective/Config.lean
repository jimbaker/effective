import Mathlib.Data.List.Sort
import Mathlib.Data.List.Dedup
import Mathlib.Data.List.Lex
import Mathlib.Data.String.Basic

/-!
# Effective: the config combinator's algebra

`effective.config.combinator` composes configs top down: `union`, modeled here as `both`, is a
compatible union, `over` an ordered update checked against the base's declarations, `within` a
prefix, and the canonical form (the digest's input) the bound names and values in sorted order.
This file models that algebra and proves the laws `docs/config-combinator-design.md`
(effective-workspace) states.

A config is a function from paths to an optional entry: the declared schema, and, when bound,
the value with its history of layers. Schemas and values are abstract types with decidable
equality, and `admits` an abstract predicate, so every law below holds whatever the value
language; the vector program instantiates them at `Sch` and `Val` below.

| law                                    | theorem                                     |
|----------------------------------------|---------------------------------------------|
| `both` associates where defined        | `both_assoc`                                |
| `empty` is `both`'s identity           | `both_empty_left`, `both_empty_right`       |
| `both` commutes, is idempotent         | `both_comm`, `both_idem`                    |
| `over` has a right identity            | `over_empty`                                |
| `over` has no left identity            | `over_no_left_identity`                     |
| `over` is not associative              | `over_not_assoc` (a witness)                |
| updates binding disjoint names commute | `over_disjoint_comm`                        |
| a later update overwrites, and the     | `over_overwrites`                           |
| history keeps both layers              |                                             |
| `within` distributes over `both`       | `within_both`                               |
| the canonical form ignores the order   | `canonical_perm`, `canonical_values_only`,  |
| names were bound in, and schemas       | `canonical_both_comm`                       |
| and histories                          |                                             |
| a record's key order, keys distinct,   | `list_order_kept` here; `sortKeys_perm` and |
| never reaches identity, a list's       | nested records, lists, and secret tags in   |
| order does                             | `ConfigValue.lean`                          |

**Definedness.** Python raises; here an operation returns `Option`. Which refusal Python raises
first can depend on dict order when several names clash at once, so the laws are about
definedness, and the pointwise `Except` (`bothAt`, `overAt`) names the refusal at one name, which
the vectors pin where a single name refuses.

**Well-formedness.** Python's `Config` constructor refuses a declared name that is a proper
prefix of another (`NameCollision`). Here `WF` is that predicate, and `both` checks it of its
result, as the constructor does.
-/

namespace Effective.Config

-- `Config` names the type as Python's class does; the namespace follows the module.
set_option linter.dupNamespace false
-- Schemas and values carry decidable equality throughout; a lemma that needs neither keeps them.
set_option linter.unusedSectionVars false

abbrev Path := List String
abbrev Layer := String
abbrev History := List Layer

/-! ## The history join -/

/-- A list's distinct members, sorted: Python's `tuple(sorted({*held, *new}))`. -/
def canonSet {α : Type} [LinearOrder α] (l : List α) : List α :=
  l.dedup.insertionSort (· ≤ ·)

theorem mem_canonSet {α : Type} [LinearOrder α] (l : List α) (a : α) :
    a ∈ canonSet l ↔ a ∈ l := by
  unfold canonSet
  rw [(List.perm_insertionSort _ _).mem_iff, List.mem_dedup]

theorem canonSet_ext {α : Type} [LinearOrder α] {l₁ l₂ : List α}
    (h : ∀ a, a ∈ l₁ ↔ a ∈ l₂) : canonSet l₁ = canonSet l₂ := by
  apply List.Perm.eq_of_pairwise' (r := (· ≤ ·))
  · exact List.pairwise_insertionSort _ _
  · exact List.pairwise_insertionSort _ _
  · unfold canonSet
    refine (List.perm_insertionSort _ _).trans ?_
    refine List.Perm.trans ?_ (List.perm_insertionSort _ _).symm
    exact (List.perm_ext_iff_of_nodup (List.nodup_dedup _) (List.nodup_dedup _)).2
      (fun a => by simp [List.mem_dedup, h a])

/-- Two nonempty histories of one binding: kept as is when they agree, else their layers sorted. -/
def hmerge (x y : History) : History := if x = y then x else canonSet (x ++ y)

theorem hmerge_comm (x y : History) : hmerge x y = hmerge y x := by
  unfold hmerge
  by_cases h : x = y
  · subst h; rfl
  · rw [ite_eq_right h, ite_eq_right (Ne.symm h)]
    exact canonSet_ext (fun a => by simp [or_comm])

theorem hmerge_idem (x : History) : hmerge x x = x := by simp [hmerge]

/-- The three-way merge both groupings reach. -/
def hmerge3 (x y z : History) : History := if x = y ∧ y = z then x else canonSet (x ++ y ++ z)

theorem hmerge_left (x y z : History) : hmerge (hmerge x y) z = hmerge3 x y z := by
  by_cases hxy : x = y
  · subst hxy
    by_cases hxz : x = z
    · subst hxz; simp [hmerge, hmerge3]
    · rw [hmerge_idem]
      simp only [hmerge, hmerge3, ite_eq_right hxz, true_and]
      exact canonSet_ext (fun a => by simp only [List.mem_append]; tauto)
  · have h3 : ¬ (x = y ∧ y = z) := fun h => hxy h.1
    simp only [hmerge, hmerge3, ite_eq_right hxy, ite_eq_right h3]
    split_ifs with hu
    · rw [← hu]; exact canonSet_ext (fun a => by simp only [List.mem_append, mem_canonSet]; tauto)
    · exact canonSet_ext (fun a => by simp only [List.mem_append, mem_canonSet])

theorem hmerge_right (x y z : History) : hmerge x (hmerge y z) = hmerge3 x y z := by
  by_cases hyz : y = z
  · subst hyz
    by_cases hxy : x = y
    · subst hxy; simp [hmerge, hmerge3]
    · rw [hmerge_idem]
      simp only [hmerge, hmerge3, and_true, ite_eq_right hxy]
      exact canonSet_ext (fun a => by simp only [List.mem_append]; tauto)
  · have h3 : ¬ (x = y ∧ y = z) := fun h => hyz h.2
    simp only [hmerge, hmerge3, ite_eq_right hyz, ite_eq_right h3]
    split_ifs with hu
    · rw [hu]; exact canonSet_ext (fun a => by simp only [List.mem_append, mem_canonSet]; tauto)
    · exact canonSet_ext (fun a => by simp only [List.mem_append, mem_canonSet]; tauto)

theorem hmerge_assoc (x y z : History) : hmerge (hmerge x y) z = hmerge x (hmerge y z) := by
  rw [hmerge_left, hmerge_right]

theorem hmerge_ne_nil {x y : History} (hx : x ≠ []) : hmerge x y ≠ [] := by
  unfold hmerge
  split_ifs
  · exact hx
  · intro h
    obtain ⟨a, ha⟩ := List.exists_mem_of_ne_nil x hx
    have : a ∈ canonSet (x ++ y) := (mem_canonSet _ a).2 (List.mem_append_left _ ha)
    rw [h] at this
    exact List.not_mem_nil this

/-- Two parts' histories of one binding. A plain `given`'s empty history is neutral, so merging
    a chain of layers with it keeps the chain in the order applied; two nonempty histories merge
    by `hmerge`. -/
def hjoin (x y : History) : History :=
  if x = [] then y else if y = [] then x else hmerge x y

@[simp] theorem hjoin_nil_left (y : History) : hjoin [] y = y := by simp [hjoin]

@[simp] theorem hjoin_nil_right (x : History) : hjoin x [] = x := by
  unfold hjoin; split_ifs with h <;> simp_all

theorem hjoin_ne_ne {x y : History} (hx : x ≠ []) (hy : y ≠ []) : hjoin x y = hmerge x y := by
  simp [hjoin, hx, hy]

theorem hjoin_comm (x y : History) : hjoin x y = hjoin y x := by
  by_cases hx : x = []
  · subst hx; simp
  by_cases hy : y = []
  · subst hy; simp
  rw [hjoin_ne_ne hx hy, hjoin_ne_ne hy hx, hmerge_comm]

theorem hjoin_idem (x : History) : hjoin x x = x := by
  by_cases hx : x = []
  · subst hx; simp
  rw [hjoin_ne_ne hx hx, hmerge_idem]

theorem hjoin_assoc (x y z : History) : hjoin (hjoin x y) z = hjoin x (hjoin y z) := by
  by_cases hx : x = []
  · subst hx; simp
  by_cases hy : y = []
  · subst hy; simp
  by_cases hz : z = []
  · subst hz; simp
  rw [hjoin_ne_ne hx hy, hjoin_ne_ne hy hz, hjoin_ne_ne (hmerge_ne_nil hx) hz,
    hjoin_ne_ne hx (hmerge_ne_nil hy), hmerge_assoc]

/-! ## Entries and the pointwise operations -/

variable {S V : Type} [DecidableEq S] [DecidableEq V]

/-- A bound value with its history of layers. -/
structure Binding (V : Type) where
  value : V
  history : History
  deriving DecidableEq, Repr

/-- A declared name: its schema, and its binding when bound. -/
structure Entry (S V : Type) where
  schema : S
  bound : Option (Binding V)
  deriving DecidableEq, Repr

/-- Why one name refuses. `Undeclared` and `NameCollision`'s prefix case are whole-config. -/
inductive Refusal
  | mistyped
  | conflict
  | undeclared
  | collision
  deriving DecidableEq, Repr

/-- Two parts' entries for one name: one schema, and one value if both bind. -/
def bothE (e₁ e₂ : Entry S V) : Except Refusal (Entry S V) :=
  if e₁.schema ≠ e₂.schema then .error .mistyped else
  match e₁.bound, e₂.bound with
  | none, b => .ok ⟨e₁.schema, b⟩
  | b, none => .ok ⟨e₁.schema, b⟩
  | some b₁, some b₂ =>
    if b₁.value ≠ b₂.value then .error .conflict
    else .ok ⟨e₁.schema, some ⟨b₁.value, hjoin b₁.history b₂.history⟩⟩

/-- `both` at one name. -/
def bothAt : Option (Entry S V) → Option (Entry S V) → Except Refusal (Option (Entry S V))
  | none, y => .ok y
  | x, none => .ok x
  | some e₁, some e₂ => (bothE e₁ e₂).map some

/-- `over` at one name: the change's value, checked against the base's schema; the declaration
    stays the base's, and the history is the base's with `layer` appended. A change's own
    history is not carried: Python's `over` reads `base.histories` only. -/
def overAt (admits : S → V → Bool) (layer : Layer) :
    Option (Entry S V) → Option (Entry S V) → Except Refusal (Option (Entry S V))
  | b, none => .ok b
  | none, some _ => .error .undeclared
  | some eb, some ec =>
    match ec.bound with
    | none => .ok (some eb)
    | some bc =>
      if admits eb.schema bc.value then
        .ok (some ⟨eb.schema, some ⟨bc.value, (eb.bound.map (·.history)).getD [] ++ [layer]⟩⟩)
      else .error .mistyped

theorem bothAt_comm (x y : Option (Entry S V)) : bothAt x y = bothAt y x := by
  rcases x with _ | ⟨s₁, _ | ⟨v₁, h₁⟩⟩ <;> rcases y with _ | ⟨s₂, _ | ⟨v₂, h₂⟩⟩ <;>
    simp only [bothAt, bothE, Except.map] <;> (repeat' split_ifs) <;>
    simp_all [eq_comm, hjoin_comm]

/-- `both` at one name, as a partial function: defined when it does not refuse. -/
def bothD (x y : Option (Entry S V)) : Option (Option (Entry S V)) := (bothAt x y).toOption

theorem bothD_assoc (x y z : Option (Entry S V)) :
    (bothD x y).bind (bothD · z) = (bothD y z).bind (bothD x ·) := by
  rcases x with _ | ⟨s₁, _ | ⟨v₁, h₁⟩⟩ <;> rcases y with _ | ⟨s₂, _ | ⟨v₂, h₂⟩⟩ <;>
    rcases z with _ | ⟨s₃, _ | ⟨v₃, h₃⟩⟩ <;>
    simp only [bothD, bothAt, bothE, Except.toOption, Except.map, Option.bind] <;>
    (repeat' split_ifs) <;> simp_all [hjoin_assoc]

theorem bothAt_idem (x : Option (Entry S V)) : bothAt x x = .ok x := by
  rcases x with _ | ⟨s, _ | ⟨v, h⟩⟩ <;> simp [bothAt, bothE, Except.map, hjoin_idem]

/-- A defined `both` declares exactly what its parts declare. -/
theorem bothD_isSome {x y r : Option (Entry S V)} (h : bothD x y = some r) :
    r.isSome ↔ (x.isSome ∨ y.isSome) := by
  rcases x with _ | ⟨s₁, _ | ⟨v₁, h₁⟩⟩ <;> rcases y with _ | ⟨s₂, _ | ⟨v₂, h₂⟩⟩ <;>
    simp only [bothD, bothAt, bothE, Except.toOption, Except.map] at h <;> simp_all <;>
    split_ifs at h <;> simp_all <;> subst h <;> rfl

/-! ## Configs -/

/-- A config: each path's entry, when declared. -/
abbrev Config (S V : Type) := Path → Option (Entry S V)

/-- No declared name is a proper prefix of another (Python's `NameCollision`). -/
def WF (c : Config S V) : Prop :=
  ∀ p q, (c p).isSome → (c q).isSome → p <+: q → p = q

def empty : Config S V := fun _ => none

/-- A pointwise partial operation lifted to configs: defined when it is defined at every name. -/
noncomputable def lift (f : Path → Option (Option (Entry S V))) : Option (Config S V) :=
  open Classical in
  if h : ∀ p, (f p).isSome then some (fun p => (f p).get (h p)) else none

theorem lift_eq_some {f : Path → Option (Option (Entry S V))} {c : Config S V} :
    lift f = some c ↔ ∀ p, f p = some (c p) := by
  unfold lift
  split_ifs with h
  · constructor
    · rintro ⟨⟩ p; simp
    · intro hc; congr; funext p; simp [hc p]
  · simp only [false_iff]
    intro hc; exact h (fun p => by simp [hc p])

/-- `both a b`: the union, refused at a clash or a name that collides with another's prefix. -/
noncomputable def both (a b : Config S V) : Option (Config S V) :=
  open Classical in
  (lift fun p => bothD (a p) (b p)).filter (fun c => decide (WF c))

theorem both_eq_some {a b c : Config S V} :
    both a b = some c ↔ (∀ p, bothD (a p) (b p) = some (c p)) ∧ WF c := by
  unfold both
  rw [Option.filter_eq_some_iff, lift_eq_some]
  simp

theorem both_comm (a b : Config S V) : both a b = both b a := by
  unfold both bothD
  simp only [bothAt_comm]

theorem both_idem {c : Config S V} (h : WF c) : both c c = some c := by
  rw [both_eq_some]
  exact ⟨fun p => by simp [bothD, bothAt_idem, Except.toOption], h⟩

theorem both_empty_left {c : Config S V} (h : WF c) : both empty c = some c := by
  rw [both_eq_some]
  exact ⟨fun p => by simp [bothD, bothAt, empty, Except.toOption], h⟩

theorem both_empty_right {c : Config S V} (h : WF c) : both c empty = some c := by
  rw [both_comm]; exact both_empty_left h

/-- A config that declares at least what another does is well-formed only if the other is. -/
theorem WF_mono {c d : Config S V} (hd : WF d) (sub : ∀ p, (c p).isSome → (d p).isSome) :
    WF c := fun p q hp hq => hd p q (sub p hp) (sub q hq)

theorem both_assoc (a b c : Config S V) :
    (both a b).bind (both · c) = (both b c).bind (both a ·) := by
  apply Option.ext
  intro d
  simp only [Option.bind_eq_some_iff, both_eq_some]
  constructor
  · rintro ⟨ab, ⟨hab, wab⟩, hd, wd⟩
    -- the pointwise associativity gives each name's `b ⊔ c` and then `a ⊔ (b ⊔ c)`
    have pt : ∀ p, ((bothD (b p) (c p)).bind (bothD (a p) ·)) = some (d p) := by
      intro p; rw [← bothD_assoc, hab p]; exact hd p
    refine ⟨fun p => ((bothD (b p) (c p)).get (by
        have := pt p; cases h : bothD (b p) (c p) <;> simp_all)), ⟨fun p => by simp, ?_⟩, ?_, wd⟩
    · apply WF_mono wd; intro p hp
      have := pt p
      cases h : bothD (b p) (c p) with
      | none => simp_all
      | some r =>
        simp only [h, Option.get_some] at hp
        rw [h, Option.bind_some] at this
        exact (bothD_isSome this).2 (Or.inr hp)
    · intro p
      have := pt p
      cases h : bothD (b p) (c p) <;> simp_all
  · rintro ⟨bc, ⟨hbc, wbc⟩, hd, wd⟩
    have pt : ∀ p, ((bothD (a p) (b p)).bind (bothD · (c p))) = some (d p) := by
      intro p; rw [bothD_assoc, hbc p]; exact hd p
    refine ⟨fun p => ((bothD (a p) (b p)).get (by
        have := pt p; cases h : bothD (a p) (b p) <;> simp_all)), ⟨fun p => by simp, ?_⟩, ?_, wd⟩
    · apply WF_mono wd; intro p hp
      have := pt p
      cases h : bothD (a p) (b p) with
      | none => simp_all
      | some r =>
        simp only [h, Option.get_some] at hp
        rw [h, Option.bind_some] at this
        exact (bothD_isSome this).2 (Or.inl hp)
    · intro p
      have := pt p
      cases h : bothD (a p) (b p) <;> simp_all

/-! ## `over` -/

variable (admits : S → V → Bool)

def overD (layer : Layer) (x y : Option (Entry S V)) : Option (Option (Entry S V)) :=
  (overAt admits layer x y).toOption

/-- `over base change` at `layer`. The base is well-formed and `over` keeps its declarations,
    so no prefix check is needed. -/
noncomputable def over (layer : Layer) (base change : Config S V) : Option (Config S V) :=
  lift fun p => overD admits layer (base p) (change p)

theorem over_eq_some {layer} {base change c : Config S V} :
    over admits layer base change = some c ↔ ∀ p, overD admits layer (base p) (change p) = some (c p) :=
  lift_eq_some

theorem over_empty (layer) (c : Config S V) : over admits layer c empty = some c := by
  rw [over_eq_some]; intro p; simp [overD, overAt, empty, Except.toOption]

/-- Two pointwise operations in turn, lifted, are the lift of the pointwise composition. -/
theorem lift_bind (f : Path → Option (Option (Entry S V)))
    (g : Path → Option (Entry S V) → Option (Option (Entry S V))) :
    (lift f).bind (fun m => lift fun p => g p (m p)) = lift fun p => (f p).bind (g p) := by
  apply Option.ext; intro d
  rw [Option.bind_eq_some_iff, lift_eq_some]
  constructor
  · rintro ⟨m, hm, hd⟩ p
    rw [lift_eq_some] at hm hd
    rw [hm p, Option.bind_some]; exact hd p
  · intro hd
    have hs : ∀ p, (f p).isSome := fun p => by
      have := hd p; cases h : f p <;> simp_all
    refine ⟨fun p => (f p).get (hs p), lift_eq_some.2 (fun p => by simp),
      lift_eq_some.2 (fun p => ?_)⟩
    obtain ⟨v, hv⟩ := Option.isSome_iff_exists.1 (hs p)
    have := hd p
    simp only [hv, Option.bind_some] at this
    simpa [hv] using this

/-- At one name, two updates of which at most one binds it commute. -/
theorem overD_disjoint_comm (L C : Layer) (x y z : Option (Entry S V))
    (disjoint : (y.bind (·.bound)).isNone ∨ (z.bind (·.bound)).isNone) :
    (overD admits L x y).bind (overD admits C · z) =
      (overD admits C x z).bind (overD admits L · y) := by
  rcases x with _ | ⟨sb, _ | ⟨vb, hb⟩⟩ <;> rcases y with _ | ⟨s₂, _ | ⟨v₂, h₂⟩⟩ <;>
    rcases z with _ | ⟨s₃, _ | ⟨v₃, h₃⟩⟩ <;> simp at disjoint
  all_goals (try (by_cases ha : admits sb v₂ = true))
  all_goals (try (by_cases hc : admits sb v₃ = true))
  all_goals simp [overD, overAt, Except.toOption, *]

/-- Updates that bind disjoint names commute, histories included; they may declare names in
    common. -/
theorem over_disjoint_comm (L C : Layer) (base b c : Config S V)
    (disjoint : ∀ p, ((b p).bind (·.bound)).isNone ∨ ((c p).bind (·.bound)).isNone) :
    (over admits L base b).bind (over admits C · c) =
      (over admits C base c).bind (over admits L · b) := by
  have l₁ := lift_bind (fun p => overD admits L (base p) (b p)) (fun p m => overD admits C m (c p))
  have l₂ := lift_bind (fun p => overD admits C (base p) (c p)) (fun p m => overD admits L m (b p))
  beta_reduce at l₁ l₂
  simp only [over]
  rw [l₁, l₂]
  congr 1; funext p
  exact overD_disjoint_comm admits L C _ _ _ (disjoint p)

/-- The value a config binds at a name. -/
def valueAt (c : Config S V) (p : Path) : Option V := ((c p).bind (·.bound)).map (·.value)

/-- The history a config records at a name. -/
def historyAt (c : Config S V) (p : Path) : History :=
  (((c p).bind (·.bound)).map (·.history)).getD []

/-- `over` twice at one name: where the second update binds, its value wins, and the history
    is the base's, then each layer that bound the name, in order. -/
theorem overD_overwrites (B C : Layer) {x y z mp dp ep : Option (Entry S V)}
    (h1 : overD admits B x y = some mp) (h2 : overD admits C mp z = some dp)
    (h3 : overD admits C x z = some ep)
    (covers : ((y.bind (·.bound)).map (·.value)).isSome →
      ((z.bind (·.bound)).map (·.value)).isSome) :
    (dp.bind (·.bound)).map (·.value) = (ep.bind (·.bound)).map (·.value) ∧
      ((dp.bind (·.bound)).map (·.history)).getD [] =
        ((x.bind (·.bound)).map (·.history)).getD [] ++
          (if ((y.bind (·.bound)).map (·.value)).isSome then [B] else []) ++
          (if ((z.bind (·.bound)).map (·.value)).isSome then [C] else []) := by
  rcases x with _ | ⟨sb, _ | ⟨vb, hb⟩⟩ <;> rcases y with _ | ⟨s₂, _ | ⟨v₂, h₂⟩⟩ <;>
    rcases z with _ | ⟨s₃, _ | ⟨v₃, h₃⟩⟩
  all_goals (try (by_cases ha : admits sb v₂ = true))
  all_goals (try (by_cases hc : admits sb v₃ = true))
  all_goals (simp [overD, overAt, Except.toOption, *] at h1 h3 covers)
  all_goals subst h1
  all_goals subst h3
  all_goals (simp [overD, overAt, Except.toOption, *] at h2)
  all_goals subst h2
  all_goals simp_all

/-- Two updates in turn, at a name the second binds whenever the first does: the value is the one
    the second update alone gives, and the history is the base's, then each layer that bound the
    name, in order. Names neither update binds keep the base's value. -/
theorem over_overwrites (B C : Layer) {base b c m d e : Config S V}
    (hm : over admits B base b = some m) (hd : over admits C m c = some d)
    (he : over admits C base c = some e) (p : Path)
    (covers : (valueAt b p).isSome → (valueAt c p).isSome) :
    valueAt d p = valueAt e p ∧
      historyAt d p = historyAt base p ++ (if (valueAt b p).isSome then [B] else []) ++
        (if (valueAt c p).isSome then [C] else []) := by
  rw [over_eq_some] at hm hd he
  exact overD_overwrites admits B C (hm p) (hd p) (he p) covers

/-- Over the empty base, which declares nothing, any declared name is undeclared. -/
theorem over_empty_base_refuses (layer) (c : Config S V) (p : Path) (h : (c p).isSome) :
    over admits layer empty c = none := by
  cases hc : over admits layer empty c with
  | none => rfl
  | some d =>
    rw [over_eq_some] at hc
    have := hc p
    obtain ⟨e, he⟩ := Option.isSome_iff_exists.1 h
    simp [overD, overAt, empty, he, Except.toOption] at this

/-- `over` has no left identity: a left identity `e` gives `over e empty = some empty`, so `e` is
    `empty` (`over_empty`), and over `empty` a config declaring a name refuses. -/
theorem over_no_left_identity [Nonempty S] (layer) :
    ¬ ∃ e : Config S V, ∀ c, over admits layer e c = some c := by
  rintro ⟨e, he⟩
  have h₀ := he empty
  rw [over_empty] at h₀
  cases h₀
  obtain ⟨s⟩ := ‹Nonempty S›
  let c : Config S V := fun p => if p = [] then some ⟨s, none⟩ else none
  have := over_empty_base_refuses admits layer c [] (by simp [c])
  rw [he c] at this
  cases this

/-- `over` is not associative. With `a` binding `x` and `y`, `b` binding `x` and `c` binding `y`,
    the updates applied in turn succeed, and grouping the updates first refuses `y`: `b` does not
    declare it. Python's `test_over_is_not_associative` is this case. -/
theorem over_not_assoc :
    let admits : Unit → Nat → Bool := fun _ _ => true
    let e : Nat → History → Option (Entry Unit Nat) := fun v h => some ⟨(), some ⟨v, h⟩⟩
    let a : Config Unit Nat := fun p => if p = ["x"] ∨ p = ["y"] then e 0 [] else none
    let b : Config Unit Nat := fun p => if p = ["x"] then e 1 [] else none
    let c : Config Unit Nat := fun p => if p = ["y"] then e 1 [] else none
    ((over admits "B" a b).bind (over admits "C" · c)).isSome ∧
      (over admits "C" b c).bind (over admits "B" a ·) = none := by
  intro admits e a b c
  have hxy : (["x"] : Path) ≠ ["y"] := by decide
  constructor
  · let m : Config Unit Nat := fun p =>
      if p = ["x"] then e 1 ["B"] else if p = ["y"] then e 0 [] else none
    let d : Config Unit Nat := fun p =>
      if p = ["x"] then e 1 ["B"] else if p = ["y"] then e 1 ["C"] else none
    have hm : over admits "B" a b = some m := by
      rw [over_eq_some]; intro p
      by_cases h1 : p = ["x"]
      · subst h1; simp [overD, overAt, Except.toOption, a, b, m, e, admits]
      · by_cases h2 : p = ["y"]
        · subst h2; simp [overD, overAt, Except.toOption, a, b, m, e, hxy.symm]
        · simp [overD, overAt, Except.toOption, a, b, m, h1, h2]
    have hd : over admits "C" m c = some d := by
      rw [over_eq_some]; intro p
      by_cases h1 : p = ["x"]
      · subst h1; simp [overD, overAt, Except.toOption, c, m, d, e, hxy]
      · by_cases h2 : p = ["y"]
        · subst h2; simp [overD, overAt, Except.toOption, c, m, d, e, admits, hxy.symm]
        · simp [overD, overAt, Except.toOption, c, m, d, h1, h2]
    simp [hm, hd]
  · have : over admits "C" b c = none := by
      cases h : over admits "C" b c with
      | none => rfl
      | some r =>
        rw [over_eq_some] at h
        have := h ["y"]
        simp [overD, overAt, Except.toOption, b, c, e, hxy.symm] at this
    simp [this]

/-! ## `within` -/

/-- `config` with every name under `head`. -/
def within (head : Path) (c : Config S V) : Config S V :=
  fun p => if head <+: p then c (p.drop head.length) else none

theorem within_append (head q : Path) (c : Config S V) : within head c (head ++ q) = c q := by
  simp [within, List.prefix_append]

theorem within_off (head p : Path) (c : Config S V) (h : ¬ head <+: p) : within head c p = none := by
  simp [within, h]

theorem WF_within {head : Path} {c : Config S V} : WF (within head c) ↔ WF c := by
  constructor
  · intro w p q hp hq hpq
    have := w (head ++ p) (head ++ q) (by rwa [within_append]) (by rwa [within_append])
      ((List.prefix_append_right_inj head).2 hpq)
    exact List.append_cancel_left this
  · intro w p q hp hq hpq
    by_cases h₁ : head <+: p
    · by_cases h₂ : head <+: q
      · obtain ⟨p', rfl⟩ := h₁; obtain ⟨q', rfl⟩ := h₂
        rw [within_append] at hp hq
        rw [w p' q' hp hq ((List.prefix_append_right_inj head).1 hpq)]
      · simp [within_off _ _ _ h₂] at hq
    · simp [within_off _ _ _ h₁] at hp

theorem within_both (head : Path) (a b : Config S V) :
    both (within head a) (within head b) = (both a b).map (within head) := by
  apply Option.ext
  intro d
  rw [both_eq_some, Option.map_eq_some_iff]
  constructor
  · rintro ⟨hd, wd⟩
    refine ⟨fun q => d (head ++ q), both_eq_some.2 ⟨fun q => ?_, ?_⟩, ?_⟩
    · have := hd (head ++ q); simpa [within_append] using this
    · have : WF (within head (fun q => d (head ++ q))) := by
        apply WF_mono wd; intro p hp
        by_cases h : head <+: p
        · obtain ⟨q, rfl⟩ := h; simpa [within_append] using hp
        · simp [within_off _ _ _ h] at hp
      exact WF_within.1 this
    · funext p
      by_cases h : head <+: p
      · obtain ⟨q, rfl⟩ := h; simp [within_append]
      · have := hd p
        simp only [within_off _ _ _ h, bothD, bothAt, Except.toOption] at this
        simp [within_off _ _ _ h, Option.some.inj this]
  · rintro ⟨c, hc, rfl⟩
    rw [both_eq_some] at hc
    refine ⟨fun p => ?_, WF_within.2 hc.2⟩
    by_cases h : head <+: p
    · obtain ⟨q, rfl⟩ := h; simp only [within_append]; exact hc.1 q
    · simp [within_off _ _ _ h, bothD, bothAt, Except.toOption]

/-! ## The canonical form -/

/-- The digest's input over the names a config was built from, `names`: each bound name and its
    value, sorted by name. Python's `_canonical`, with `sorted(config.values)`. -/
def canonical (names : List Path) (c : Config S V) : List (Path × V) :=
  (canonSet names).filterMap fun p => (valueAt c p).map (p, ·)

/-- The order the names were bound in never reaches the canonical form. -/
theorem canonical_perm {n₁ n₂ : List Path} (h : n₁.Perm n₂) (c : Config S V) :
    canonical n₁ c = canonical n₂ c := by
  unfold canonical; rw [canonSet_ext (fun a => h.mem_iff)]

/-- The canonical form reads values only: schemas and histories never reach it. -/
theorem canonical_values_only (names : List Path) {c d : Config S V}
    (h : ∀ p, valueAt c p = valueAt d p) : canonical names c = canonical names d := by
  unfold canonical; simp only [h]

/-- The parts of a `both` in either order give one canonical form. -/
theorem canonical_both_comm (names : List Path) {a b c d : Config S V}
    (hc : both a b = some c) (hd : both b a = some d) : canonical names c = canonical names d := by
  rw [both_comm, hd] at hc; cases hc; rfl


/-! ## Finite configs: what the vector program evaluates

A finite config lists its declared names with their entries; `lookupF` reads it as a `Config`.
`Effective/ConfigRefine.lean` proves that `bothF`, `overF`, and `withinF` compute `both`, `over`,
and `within` read that way.
Each operation evaluates the pointwise `bothAt`/`overAt` the laws above are proved of, over the
names its parts declare: at any other name both parts are `none`, where `bothAt none none` and
`overAt _ _ none` are the identity (`bothAt_none`, `overAt_none`). A refusal lists every name that
refuses with its kind, so a conformance test can accept whichever of them Python meets first.
-/

theorem bothAt_none : bothAt (none : Option (Entry S V)) none = .ok none := rfl

theorem overAt_none (layer) (x : Option (Entry S V)) : overAt admits layer x none = .ok x := by
  cases x <;> rfl

abbrev FConfig (S V : Type) := List (Path × Entry S V)

def lookupF (c : FConfig S V) (p : Path) : Option (Entry S V) := (c.find? (·.1 == p)).map (·.2)

/-- Every pair of declared names one of which is a proper prefix of the other, as Python's
    `NameCollision` sees them: the longer name with the refusal. -/
def collisionsF (c : FConfig S V) : List (Path × Refusal) :=
  c.flatMap fun (p, _) => c.filterMap fun (q, _) =>
    if p ≠ q ∧ p.isPrefixOf q then some (q, .collision) else none

/-- The outcome of a finite operation: a config, or every name that refuses. -/
abbrev Outcome (S V : Type) := Except (List (Path × Refusal)) (FConfig S V)

/-- An outcome's entry, when it is defined and declares the name. -/
def okSome : Except Refusal (Option (Entry S V)) → Option (Entry S V)
  | .ok (some e) => some e
  | _ => none

/-- An outcome's refusal. -/
def errOf : Except Refusal (Option (Entry S V)) → Option Refusal
  | .error e => some e
  | _ => none

/-- The finite config over `names` holding each name `f` gives an entry, in `names`' order. -/
def pick (names : List Path) (f : Path → Option (Entry S V)) : FConfig S V :=
  names.filterMap fun q => (f q).map (q, ·)

/-- Every name in `names` whose outcome refuses, with its refusal. -/
def failsOf (names : List Path) (f : Path → Except Refusal (Option (Entry S V))) :
    List (Path × Refusal) :=
  names.filterMap fun q => (errOf (f q)).map (q, ·)

/-- One part joined into what the parts before it give at `p`. -/
def stepAt (p : Path) (acc : Except Refusal (Option (Entry S V))) (c : Config S V) :
    Except Refusal (Option (Entry S V)) :=
  acc.bind (bothAt · (c p))

/-- `both` over `cs` at `p`, joined in part order from nothing, as Python's variadic `union`. -/
def foldAt (cs : List (Config S V)) (p : Path) : Except Refusal (Option (Entry S V)) :=
  cs.foldl (stepAt p) (.ok none)

/-- The entries at `p` joined in part order across finite configs: `foldAt` over their
    lookups. -/
def joinF (parts : List (FConfig S V)) (p : Path) : Except Refusal (Option (Entry S V)) :=
  foldAt (parts.map lookupF) p

/-- `both` over any number of parts, as Python's variadic `union`: each name's entries joined in
    part order, then the prefix check on the result. -/
def bothF (parts : List (FConfig S V)) : Outcome S V :=
  let names := canonSet (parts.flatMap (·.map (·.1)))
  let fails := failsOf names (joinF parts)
  let c := pick names fun p => okSome (joinF parts p)
  if fails ≠ [] then .error fails
  else if collisionsF c ≠ [] then .error (collisionsF c) else .ok c

/-- `over` at `p`, read from the finite configs. -/
def overAtF (layer : Layer) (base change : FConfig S V) (p : Path) :
    Except Refusal (Option (Entry S V)) :=
  overAt admits layer (lookupF base p) (lookupF change p)

/-- `over base change` at `layer`. -/
def overF (layer : Layer) (base change : FConfig S V) : Outcome S V :=
  let names := canonSet (base.map (·.1) ++ change.map (·.1))
  let fails := failsOf names (overAtF admits layer base change)
  if fails ≠ [] then .error fails
  else .ok (pick names fun p => okSome (overAtF admits layer base change p))

/-- `within head`: every name under `head`. -/
def withinF (head : Path) (c : FConfig S V) : FConfig S V := c.map fun (p, e) => (head ++ p, e)

/-- The canonical form of a finite config: Python's `_canonical`. -/
def canonicalF (c : FConfig S V) : List (Path × V) :=
  canonical (c.map (·.1)) (lookupF c)


/-! ## The value language the vectors use -/

/-- The schemas the vectors use: Python's `INT`, `optional(INT)` and `list_of(INT)`. -/
inductive Sch
  | int
  | optInt
  | listInt
  deriving DecidableEq, Repr

/-- The values the vectors use: `None`, an integer, a list of integers. -/
inductive Val
  | null
  | int (n : Int)
  | ints (l : List Int)
  deriving DecidableEq, Repr

/-- Python's `admits`, for these schemas. -/
def admitsV : Sch → Val → Bool
  | .int, .int _ => true
  | .optInt, .null => true
  | .optInt, .int _ => true
  | .listInt, .ints _ => true
  | _, _ => false

/-! ## List order and record key order -/

/-- A name bound alone has its value as its canonical form. -/
theorem canonicalF_single (p : Path) (s : S) (v : V) (h : History) :
    canonicalF [(p, (⟨s, some ⟨v, h⟩⟩ : Entry S V))] = [(p, v)] := by
  simp [canonicalF, canonical, canonSet, valueAt, lookupF]

/-- A list's order reaches the canonical form: the same name bound to a list and to its reverse
    has two canonical forms. -/
theorem list_order_kept (p : Path) (h : History) :
    canonicalF [(p, (⟨.listInt, some ⟨.ints [1, 2], h⟩⟩ : Entry Sch Val))] ≠
      canonicalF [(p, (⟨.listInt, some ⟨.ints [2, 1], h⟩⟩ : Entry Sch Val))] := by
  rw [canonicalF_single, canonicalF_single]; simp

/-! ## Counterexamples -/

/-- A union in which the later part's value wins: at one name, two parts that bind different
    values give a different binding in each order. -/
def lastWins (e₁ e₂ : Entry S V) : Entry S V := ⟨e₁.schema, e₂.bound <|> e₁.bound⟩

theorem lastWins_not_comm : ∃ e₁ e₂ : Entry Unit Nat, lastWins e₁ e₂ ≠ lastWins e₂ e₁ :=
  ⟨⟨(), some ⟨1, []⟩⟩, ⟨(), some ⟨2, []⟩⟩, by decide⟩

/-- Joining histories by concatenation neither commutes nor is idempotent. -/
theorem concatenated_histories : ∃ x y : History, x ++ y ≠ y ++ x ∧ x ++ x ≠ x :=
  ⟨["L"], ["M"], by decide, by decide⟩

/-- Sorting the layers of every join is not idempotent: a chain of two layers loses its order when
    joined with itself. `hmerge` keeps two equal histories as they are. -/
theorem sorted_histories : ∃ x : History, canonSet (x ++ x) ≠ x :=
  ⟨["z", "a"], by decide⟩

/-- Checking the parts for prefix collisions and not the result admits a config with one: each of
    two parts is well-formed and their union declares `x` and `x.y`. -/
theorem parts_wellformed_union_not : ∃ a b d : Config Unit Nat, WF a ∧ WF b ∧
    (∀ p, bothD (a p) (b p) = some (d p)) ∧ ¬ WF d := by
  refine ⟨fun p => if p = ["x"] then some ⟨(), none⟩ else none,
    fun p => if p = ["x", "y"] then some ⟨(), none⟩ else none,
    fun p => if p = ["x"] ∨ p = ["x", "y"] then some ⟨(), none⟩ else none, ?_, ?_, ?_, ?_⟩
  · intro p q hp hq _; simp_all
  · intro p q hp hq _; simp_all
  · intro p
    by_cases h₁ : p = ["x"]
    · subst h₁; simp [bothD, bothAt, Except.toOption]
    · by_cases h₂ : p = ["x", "y"] <;> simp [bothD, bothAt, Except.toOption, h₁, h₂]
  · intro w
    have := w ["x"] ["x", "y"] (by simp) (by simp) ⟨["y"], rfl⟩
    simp at this

#print axioms both_assoc
#print axioms both_comm
#print axioms both_idem
#print axioms both_empty_left
#print axioms over_empty
#print axioms over_disjoint_comm
#print axioms over_overwrites
#print axioms over_no_left_identity
#print axioms list_order_kept
#print axioms over_not_assoc
#print axioms within_both
#print axioms canonical_perm
#print axioms lastWins_not_comm
#print axioms concatenated_histories
#print axioms sorted_histories
#print axioms parts_wellformed_union_not

end Effective.Config
