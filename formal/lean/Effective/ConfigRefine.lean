import Effective.Config

/-!
# Effective: the finite config evaluator refines the config algebra

`Effective/Config.lean` proves the algebra's laws of `Config = Path → Option Entry`, and the
vector program (`ConfigVectors.lean`) evaluates `bothF`, `overF` and `withinF` over lists of
entries. This file proves that those finite operations compute the proved ones, read through
`lookupF`, so a vector row is an instance of a law's operation rather than a separate model.

| result                                                   | theorem                            |
|----------------------------------------------------------|------------------------------------|
| `bothF` computes `both` over any number of parts, defined exactly when it is | `bothF_refines`; two parts: `bothF_refines_pair` |
| `overF` computes `over`, defined exactly when it is      | `overF_refines`                    |
| `withinF` computes `within`                              | `lookupF_withinF`                  |
| what they return is valid: each name once, none a proper prefix of another | `bothF_valid`, `overF_valid`, `withinF_valid` |
| a defined composition of well-typed configs is well-typed | `bothN_wellTyped`, `over_wellTyped`, `within_wellTyped` |
| `over` keeps the base's declarations and schemas         | `over_keeps_declarations`          |
| `over` succeeds exactly when the change's names are declared and its values admitted | `over_isSome_iff` |

**Definedness, not refusals.** Refinement is stated on `Except.toOption`: the finite operation
refuses exactly when the abstract one is undefined. Which names a refusal lists is pinned by the
vectors, not here.

**Variadic `both`.** Python's `both(*parts)` joins every name across the parts and checks prefixes
once, at the end. `bothN` folds the binary `both` from `empty`, checking at each step; the two
agree (`bothF_refines`) because a composition declares at least what each step before it does,
so a prefix collision at a step remains in the result.

**Validity.** `ValidF` is structural: each name listed once (`lookupF` reads the first of two,
where a Python dict would keep the last) and none a proper prefix of another. `bothF` over any
parts, `withinF` over a valid config, and `overF` over a valid base return valid configs. Python's
constructor asks more, which the model leaves abstract: each segment in its grammar, each schema
one of its classes, each bound value admitted. The vector generator holds its inputs to the names
half of that (`admissible` in `ConfigVectors.lean`); the rest is sampled by the conformance
tests, not proved.
-/

namespace Effective.Config
set_option linter.dupNamespace false
set_option linter.unusedSectionVars false

variable {S V : Type} [DecidableEq S] [DecidableEq V]

/-- The names a finite config lists. -/
def namesF (c : FConfig S V) : List Path := c.map (·.1)

theorem lookupF_isSome {c : FConfig S V} {p : Path} :
    (lookupF c p).isSome ↔ p ∈ namesF c := by
  induction c with
  | nil => simp [lookupF, namesF]
  | cons x c ih =>
    obtain ⟨q, e⟩ := x
    by_cases h : q = p
    · subst h; simp [lookupF, namesF]
    · simp only [lookupF, namesF] at ih ⊢
      simp [h, Ne.symm h]

theorem lookupF_none {c : FConfig S V} {p : Path} (h : p ∉ namesF c) : lookupF c p = none := by
  cases hc : lookupF c p with
  | none => rfl
  | some e => exact absurd (lookupF_isSome.1 (by simp [hc])) h

theorem lookupF_pick {names : List Path} (hn : names.Nodup) (f : Path → Option (Entry S V))
    (p : Path) : lookupF (pick names f) p = if p ∈ names then f p else none := by
  induction names with
  | nil => simp [pick, lookupF]
  | cons q rest ih =>
    obtain ⟨hq, hr⟩ := List.nodup_cons.1 hn
    have ih := ih hr
    by_cases hp : p = q
    · subst hp
      cases hf : f p with
      | none =>
        simp only [pick, List.filterMap_cons, hf, Option.map_none] at ih ⊢
        simp [ih, hq]
      | some e => simp [pick, lookupF, hf]
    · cases hf : f q with
      | none =>
        simp only [pick, List.filterMap_cons, hf, Option.map_none] at ih ⊢
        simp [ih, hp]
      | some e =>
        simp only [pick, lookupF, List.filterMap_cons, hf, Option.map_some] at ih ⊢
        simp [Ne.symm hp, hp] at ih ⊢
        exact ih

theorem namesF_pick (names : List Path) (f : Path → Option (Entry S V)) :
    (namesF (pick names f)).Sublist names := by
  induction names with
  | nil => simp [pick, namesF]
  | cons q rest ih =>
    cases hf : f q with
    | none =>
      simp only [pick, namesF, List.filterMap_cons, hf, Option.map_none] at ih ⊢
      exact ih.cons q
    | some e =>
      simp only [pick, namesF, List.filterMap_cons, hf, Option.map_some, List.map_cons] at ih ⊢
      exact ih.cons_cons q

/-! ## `both` over any number of parts -/

/-- One part joined into what the parts before it give at `p`. -/
def stepAt (p : Path) (acc : Except Refusal (Option (Entry S V))) (c : Config S V) :
    Except Refusal (Option (Entry S V)) :=
  acc.bind (bothAt · (c p))

/-- `both` over `cs` at `p`, joined in part order from nothing, as Python's variadic `both`. -/
def foldAt (cs : List (Config S V)) (p : Path) : Except Refusal (Option (Entry S V)) :=
  cs.foldl (stepAt p) (.ok none)

/-- `both` over any number of parts, two at a time from `empty`, each step checked. -/
noncomputable def bothN (cs : List (Config S V)) : Option (Config S V) := cs.foldlM both empty

theorem fold_error (p : Path) (cs : List (Config S V)) (e : Refusal) :
    cs.foldl (stepAt p) (.error e) = .error e := by
  induction cs with
  | nil => rfl
  | cons c cs ih => exact ih

theorem bothD_some_iff {x y r : Option (Entry S V)} : bothD x y = some r ↔ bothAt x y = .ok r := by
  unfold bothD
  cases bothAt x y <;> simp [Except.toOption]

theorem fold_mono (p : Path) (cs : List (Config S V)) (x r : Option (Entry S V))
    (h : cs.foldl (stepAt p) (.ok x) = .ok r) (hx : x.isSome) : r.isSome := by
  induction cs generalizing x with
  | nil => simp at h; subst h; exact hx
  | cons c cs ih =>
    simp only [List.foldl_cons, stepAt, Except.bind] at h
    cases hb : bothAt x (c p) with
    | error e => rw [hb, fold_error] at h; cases h
    | ok y =>
      rw [hb] at h
      exact ih y h ((bothD_isSome (bothD_some_iff.2 hb)).2 (Or.inl hx))

theorem fold_none (p : Path) (cs : List (Config S V)) (h : ∀ c ∈ cs, c p = none) :
    cs.foldl (stepAt p) (.ok none) = .ok none := by
  induction cs with
  | nil => rfl
  | cons c cs ih =>
    simp only [List.foldl_cons, stepAt, Except.bind, h c (by simp)]
    exact ih (fun c' hc' => h c' (by simp [hc']))

theorem foldlM_both_iff (cs : List (Config S V)) (a d : Config S V) (wa : WF a) :
    cs.foldlM both a = some d ↔ (∀ p, cs.foldl (stepAt p) (.ok (a p)) = .ok (d p)) ∧ WF d := by
  induction cs generalizing a with
  | nil =>
    simp only [List.foldlM_nil, List.foldl_nil]
    constructor
    · rintro ⟨⟩; exact ⟨fun _ => rfl, wa⟩
    · rintro ⟨h, _⟩
      have : a = d := funext fun p => by injection h p
      subst this; rfl
  | cons c cs ih =>
    simp only [List.foldlM_cons, List.foldl_cons]
    constructor
    · intro h
      obtain ⟨a', ha', hd⟩ := Option.bind_eq_some_iff.1 h
      obtain ⟨pt, wa'⟩ := both_eq_some.1 ha'
      obtain ⟨hd, wd⟩ := (ih a' wa').1 hd
      refine ⟨fun p => ?_, wd⟩
      simp only [stepAt, Except.bind, (bothD_some_iff.1 (pt p))]
      exact hd p
    · rintro ⟨hd, wd⟩
      have hex : ∀ p, ∃ r, bothAt (a p) (c p) = .ok r := fun p => by
        have := hd p
        simp only [stepAt, Except.bind] at this
        cases hb : bothAt (a p) (c p) with
        | error e => rw [hb, fold_error] at this; cases this
        | ok r => exact ⟨r, rfl⟩
      choose a' ha' using hex
      have wa' : WF a' := WF_mono wd fun p hp => by
        have := hd p
        simp only [stepAt, Except.bind, ha'] at this
        exact fold_mono p cs _ _ this hp
      have hboth : both a c = some a' := both_eq_some.2 ⟨fun p => bothD_some_iff.2 (ha' p), wa'⟩
      refine Option.bind_eq_some_iff.2 ⟨a', hboth, (ih a' wa').2 ⟨fun p => ?_, wd⟩⟩
      have := hd p
      simpa only [stepAt, Except.bind, ha'] using this

theorem WF_empty : WF (empty : Config S V) := fun p _ hp => by simp [empty] at hp

/-- `bothN` is defined exactly when every name's fold is, and the result is well-formed. -/
theorem bothN_eq_some (cs : List (Config S V)) (d : Config S V) :
    bothN cs = some d ↔ (∀ p, foldAt cs p = .ok (d p)) ∧ WF d :=
  foldlM_both_iff cs empty d WF_empty

/-! ## `bothF` refines `bothN` -/

theorem nodup_canonSet {α : Type} [LinearOrder α] (l : List α) : (canonSet l).Nodup :=
  (List.perm_insertionSort _ _).nodup_iff.2 (List.nodup_dedup l)

theorem joinF_eq (parts : List (FConfig S V)) (p : Path) :
    joinF parts p = foldAt (parts.map lookupF) p := by
  simp [joinF, foldAt, List.foldl_map, stepAt]

theorem failsOf_nil {names : List Path} {f : Path → Except Refusal (Option (Entry S V))} :
    failsOf names f = [] ↔ ∀ p ∈ names, errOf (f p) = none := by
  simp [failsOf, List.filterMap_eq_nil_iff]

theorem errOf_none {r : Except Refusal (Option (Entry S V))} :
    errOf r = none ↔ ∃ x, r = .ok x := by
  cases r <;> simp [errOf]

theorem okSome_ok (x : Option (Entry S V)) : okSome (.ok x) = x := by
  cases x <;> rfl

/-- Two names one of which is a proper prefix of the other are what `collisionsF` lists. -/
theorem collisionsF_nil {c : FConfig S V} :
    collisionsF c = [] ↔ ∀ p ∈ namesF c, ∀ q ∈ namesF c, p <+: q → p = q := by
  simp only [collisionsF, List.flatMap_eq_nil_iff, List.filterMap_eq_nil_iff, namesF,
    List.mem_map]
  constructor
  · rintro h p ⟨⟨p', e⟩, hp, rfl⟩ q ⟨⟨q', e'⟩, hq, rfl⟩ hpq
    have := h (p', e) hp (q', e') hq
    by_contra hne
    simp [hne, List.isPrefixOf_iff_prefix.2 hpq] at this
  · rintro h ⟨p, e⟩ hp ⟨q, e'⟩ hq
    by_cases hpq : p <+: q
    · simp [h p ⟨(p, e), hp, rfl⟩ q ⟨(q, e'), hq, rfl⟩ hpq]
    · simp [List.isPrefixOf_iff_prefix, hpq]

theorem WF_lookupF {c : FConfig S V} :
    WF (lookupF c) ↔ ∀ p ∈ namesF c, ∀ q ∈ namesF c, p <+: q → p = q := by
  simp only [WF, lookupF_isSome]
  exact ⟨fun h p hp q hq => h p q hp hq, fun h p q hp hq => h p hp q hq⟩

/-- A finite config is valid when it names each path once and no name is a proper prefix of
    another. Python's constructor admits fewer (see the module docstring). -/
def ValidF (c : FConfig S V) : Prop := (namesF c).Nodup ∧ WF (lookupF c)

/-- `bothF` computes the abstract `both` of its parts, read through `lookupF`, defined exactly
    when it is: a refusal on one side is a refusal on the other. -/
theorem bothF_refines (parts : List (FConfig S V)) :
    (bothF parts).toOption.map lookupF = bothN (parts.map lookupF) := by
  set names := canonSet (parts.flatMap (·.map (·.1))) with hnames
  have hn : names.Nodup := nodup_canonSet _
  have off : ∀ p, p ∉ names → joinF parts p = .ok none := by
    intro p hp
    rw [joinF_eq]
    apply fold_none
    intro c hc
    obtain ⟨part, hpart, rfl⟩ := List.mem_map.1 hc
    apply lookupF_none
    intro hm
    exact hp ((mem_canonSet _ _).2 (List.mem_flatMap.2 ⟨part, hpart, hm⟩))
  unfold bothF
  simp only [← hnames]
  by_cases hf : failsOf names (joinF parts) = []
  · -- every name's join is defined: the pick reads it back at every path
    set c := pick names fun p => okSome (joinF parts p)
    have pt : ∀ p, foldAt (parts.map lookupF) p = .ok (lookupF c p) := by
      intro p
      rw [← joinF_eq, lookupF_pick hn]
      by_cases hp : p ∈ names
      · obtain ⟨x, hx⟩ := errOf_none.1 (failsOf_nil.1 hf p hp)
        simp [hp, hx, okSome_ok]
      · simp [hp, off p hp]
    have uniq : ∀ d, bothN (parts.map lookupF) = some d → d = lookupF c := by
      intro d hd
      funext p
      have := ((bothN_eq_some _ d).1 hd).1 p
      rw [pt p] at this
      injection this with h
      exact h.symm
    by_cases hcol : collisionsF c = []
    · simp only [hf, hcol, ne_eq, not_true_eq_false, if_false, Except.toOption, Option.map_some]
      symm
      exact (bothN_eq_some _ _).2 ⟨pt, WF_lookupF.2 (collisionsF_nil.1 hcol)⟩
    · simp only [hf, hcol, ne_eq, not_true_eq_false, not_false_eq_true, if_false, if_true,
        Except.toOption, Option.map_none]
      symm
      cases hb : bothN (parts.map lookupF) with
      | none => rfl
      | some d =>
        have hw := ((bothN_eq_some _ d).1 hb).2
        rw [uniq d hb, WF_lookupF] at hw
        exact absurd (collisionsF_nil.2 hw) hcol
  · simp only [hf, ne_eq, not_false_eq_true, if_true, Except.toOption, Option.map_none]
    symm
    cases hb : bothN (parts.map lookupF) with
    | none => rfl
    | some d =>
      apply absurd _ hf
      apply failsOf_nil.2
      intro p _
      have := ((bothN_eq_some _ d).1 hb).1 p
      rw [← joinF_eq] at this
      simp [this, errOf]

/-- What `bothF` returns is valid: each name once, none a proper prefix of another. -/
theorem bothF_valid {parts : List (FConfig S V)} {c : FConfig S V} (h : bothF parts = .ok c) :
    ValidF c := by
  unfold bothF at h
  simp only at h
  split_ifs at h with h₁ h₂
  injection h with h
  subst h
  refine ⟨(namesF_pick _ _).nodup (nodup_canonSet _), ?_⟩
  exact WF_lookupF.2 (collisionsF_nil.1 (not_not.1 h₂))

/-- Over two parts, the first well-formed, `bothN` is the binary `both`. -/
theorem bothN_pair {a b : Config S V} (wa : WF a) : bothN [a, b] = both a b := by
  simp [bothN, both_empty_left wa]

/-- So `bothF` over two parts, the first valid, computes `both`. -/
theorem bothF_refines_pair {a b : FConfig S V} (va : ValidF a) :
    (bothF [a, b]).toOption.map lookupF = both (lookupF a) (lookupF b) := by
  rw [bothF_refines, List.map_cons, List.map_cons, List.map_nil, bothN_pair va.2]

/-! ## `overF` refines `over` -/

variable (admits : S → V → Bool)

theorem overD_keeps {layer} {x y r : Option (Entry S V)} (h : overD admits layer x y = some r) :
    r.map (·.schema) = x.map (·.schema) := by
  rcases x with _ | ⟨sb, _ | ⟨vb, hb⟩⟩ <;> rcases y with _ | ⟨s₂, _ | ⟨v₂, h₂⟩⟩
  all_goals (try (by_cases ha : admits sb v₂ = true))
  all_goals (simp [overD, overAt, Except.toOption, *] at h)
  all_goals (try subst h)
  all_goals rfl

/-- `over` keeps the base's declarations and their schemas: a layer never declares, removes,
    narrows or widens a name. -/
theorem over_keeps_declarations {layer} {base change d : Config S V}
    (h : over admits layer base change = some d) (p : Path) :
    (d p).map (·.schema) = (base p).map (·.schema) :=
  overD_keeps admits ((over_eq_some admits).1 h p)

theorem overF_refines (layer : Layer) (base change : FConfig S V) :
    (overF admits layer base change).toOption.map lookupF =
      over admits layer (lookupF base) (lookupF change) := by
  set names := canonSet (base.map (·.1) ++ change.map (·.1)) with hnames
  have hn : names.Nodup := nodup_canonSet _
  have off : ∀ p, p ∉ names → overAtF admits layer base change p = .ok none := by
    intro p hp
    have hb : lookupF base p = none := lookupF_none fun hm =>
      hp ((mem_canonSet _ _).2 (List.mem_append_left _ hm))
    have hc : lookupF change p = none := lookupF_none fun hm =>
      hp ((mem_canonSet _ _).2 (List.mem_append_right _ hm))
    simp [overAtF, hb, hc, overAt]
  have toD : ∀ p, overD admits layer (lookupF base p) (lookupF change p) =
      (overAtF admits layer base change p).toOption := fun _ => rfl
  unfold overF
  simp only [← hnames]
  by_cases hf : failsOf names (overAtF admits layer base change) = []
  · set c := pick names fun p => okSome (overAtF admits layer base change p)
    simp only [hf, ne_eq, not_true_eq_false, if_false, Except.toOption, Option.map_some]
    symm
    rw [over_eq_some]
    intro p
    rw [toD, lookupF_pick hn]
    by_cases hp : p ∈ names
    · obtain ⟨x, hx⟩ := errOf_none.1 (failsOf_nil.1 hf p hp)
      simp [hp, hx, okSome_ok, Except.toOption]
    · simp [hp, off p hp, Except.toOption]
  · simp only [hf, ne_eq, not_false_eq_true, if_true, Except.toOption, Option.map_none]
    symm
    cases hb : over admits layer (lookupF base) (lookupF change) with
    | none => rfl
    | some d =>
      apply absurd _ hf
      apply failsOf_nil.2
      intro p _
      have := (over_eq_some admits).1 hb p
      rw [toD] at this
      cases hr : overAtF admits layer base change p <;> simp_all [Except.toOption, errOf]

/-- Over a valid base, what `overF` returns is valid. -/
theorem overF_valid {layer} {base change c : FConfig S V} (vb : ValidF base)
    (h : overF admits layer base change = .ok c) : ValidF c := by
  have hr := overF_refines admits layer base change
  rw [h] at hr
  simp only [Except.toOption, Option.map_some] at hr
  refine ⟨?_, WF_mono vb.2 fun p hp => ?_⟩
  · unfold overF at h
    simp only at h
    split_ifs at h
    injection h with h
    subst h
    exact (namesF_pick _ _).nodup (nodup_canonSet _)
  · have := over_keeps_declarations admits hr.symm p
    cases hd : lookupF c p <;> cases hb : lookupF base p <;> simp_all

/-! ## `withinF` refines `within` -/

theorem lookupF_withinF (head : Path) (c : FConfig S V) :
    lookupF (withinF head c) = within head (lookupF c) := by
  funext p
  induction c with
  | nil => simp [lookupF, withinF, within]
  | cons x c ih =>
    obtain ⟨q, e⟩ := x
    by_cases hp : head <+: p
    · obtain ⟨r, rfl⟩ := hp
      rw [within_append] at ih ⊢
      by_cases hq : q = r
      · subst hq; simp [lookupF, withinF]
      · have h1 : (head ++ q == head ++ r) = false := by simp [hq]
        have h2 : (q == r) = false := by simp [hq]
        simp only [lookupF, withinF, List.map_cons, List.find?_cons, h1, h2] at ih ⊢
        exact ih
    · have h1 : (head ++ q == p) = false := by
        rw [beq_eq_false_iff_ne]; intro h; exact hp (h ▸ List.prefix_append head q)
      rw [within_off _ _ _ hp] at ih ⊢
      simp only [lookupF, withinF, List.map_cons, List.find?_cons, h1] at ih ⊢
      exact ih

theorem withinF_valid (head : Path) {c : FConfig S V} (vc : ValidF c) : ValidF (withinF head c) := by
  refine ⟨?_, ?_⟩
  · have : namesF (withinF head c) = (namesF c).map (head ++ ·) := by
      simp [namesF, withinF]
    rw [this]
    exact vc.1.map fun _ _ h => List.append_cancel_left h
  · rw [lookupF_withinF]; exact WF_within.2 vc.2

/-! ## What a caller relies on -/

/-- A name's entry is typed when its bound value, if any, is one its schema admits. -/
def TypedAt : Option (Entry S V) → Prop
  | some ⟨s, some b⟩ => admits s b.value = true
  | _ => True

/-- Every bound value is one its name's schema admits. -/
def WellTyped (c : Config S V) : Prop := ∀ p, TypedAt admits (c p)

theorem bothD_typed {x y r : Option (Entry S V)} (hx : TypedAt admits x) (hy : TypedAt admits y)
    (h : bothD x y = some r) : TypedAt admits r := by
  rcases x with _ | ⟨s₁, _ | ⟨v₁, h₁⟩⟩ <;> rcases y with _ | ⟨s₂, _ | ⟨v₂, h₂⟩⟩ <;>
    simp only [bothD, bothAt, bothE, Except.toOption, Except.map] at h <;>
    (repeat' split_ifs at h) <;> simp only [Option.some.injEq] at h <;>
    (try subst h) <;> simp_all [TypedAt]

/-- A defined `both` of well-typed parts is well-typed. -/
theorem both_wellTyped {a b c : Config S V} (ha : WellTyped admits a) (hb : WellTyped admits b)
    (h : both a b = some c) : WellTyped admits c := fun p =>
  bothD_typed admits (ha p) (hb p) ((both_eq_some.1 h).1 p)

theorem bothN_wellTyped {cs : List (Config S V)} {d : Config S V}
    (hcs : ∀ c ∈ cs, WellTyped admits c) (h : bothN cs = some d) : WellTyped admits d := by
  unfold bothN at h
  have key : ∀ (cs : List (Config S V)) (a : Config S V), WellTyped admits a →
      (∀ c ∈ cs, WellTyped admits c) → cs.foldlM both a = some d → WellTyped admits d := by
    intro cs
    induction cs with
    | nil => intro a ha _ h; simp at h; subst h; exact ha
    | cons c cs ih =>
      intro a ha hcs h
      simp only [List.foldlM_cons] at h
      obtain ⟨a', ha', hd⟩ := Option.bind_eq_some_iff.1 h
      exact ih a' (both_wellTyped admits ha (hcs c (by simp)) ha')
        (fun c' hc' => hcs c' (by simp [hc'])) hd
  exact key cs empty (fun p => by simp [empty, TypedAt]) hcs h

theorem overD_typed {layer} {x y r : Option (Entry S V)} (hx : TypedAt admits x)
    (h : overD admits layer x y = some r) : TypedAt admits r := by
  rcases x with _ | ⟨sb, _ | ⟨vb, hb⟩⟩ <;> rcases y with _ | ⟨s₂, _ | ⟨v₂, h₂⟩⟩
  all_goals (try (by_cases ha : admits sb v₂ = true))
  all_goals (simp [overD, overAt, Except.toOption, *] at h)
  all_goals (try subst h)
  all_goals simp_all [TypedAt]

/-- A defined `over` of a well-typed base is well-typed, whatever the change holds: each value
    the change binds is checked against the base's schema. -/
theorem over_wellTyped {layer} {base change d : Config S V} (hb : WellTyped admits base)
    (h : over admits layer base change = some d) : WellTyped admits d := fun p =>
  overD_typed admits (hb p) ((over_eq_some admits).1 h p)

theorem within_wellTyped (head : Path) {c : Config S V} (hc : WellTyped admits c) :
    WellTyped admits (within head c) := by
  intro p
  by_cases hp : head <+: p
  · simp only [within, hp, if_true]; exact hc _
  · simp [within, hp, TypedAt]

theorem lift_isSome {f : Path → Option (Option (Entry S V))} :
    (lift f).isSome ↔ ∀ p, (f p).isSome := by
  unfold lift
  split_ifs with h <;> simp [h]

theorem overD_isSome {layer} {x y : Option (Entry S V)} :
    (overD admits layer x y).isSome ↔
      ∀ ec, y = some ec → ∃ eb, x = some eb ∧ ∀ bc, ec.bound = some bc →
        admits eb.schema bc.value = true := by
  rcases x with _ | ⟨sb, _ | ⟨vb, hb⟩⟩ <;> rcases y with _ | ⟨s₂, _ | ⟨v₂, h₂⟩⟩
  all_goals (try (by_cases ha : admits sb v₂ = true))
  all_goals simp [overD, overAt, Except.toOption, *]

/-- An update succeeds exactly when every name it declares the base declares, and every value it
    binds the base's schema admits. -/
theorem over_isSome_iff (layer : Layer) (base change : Config S V) :
    (over admits layer base change).isSome ↔
      ∀ p ec, change p = some ec → ∃ eb, base p = some eb ∧
        ∀ bc, ec.bound = some bc → admits eb.schema bc.value = true := by
  unfold over
  rw [lift_isSome]
  exact forall_congr' fun p => overD_isSome admits

#print axioms bothF_refines
#print axioms bothF_valid
#print axioms bothF_refines_pair
#print axioms overF_refines
#print axioms overF_valid
#print axioms lookupF_withinF
#print axioms withinF_valid
#print axioms bothN_wellTyped
#print axioms over_wellTyped
#print axioms over_keeps_declarations
#print axioms over_isSome_iff

end Effective.Config
