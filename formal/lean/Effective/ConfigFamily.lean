import Effective.ConfigRefine

/-!
# Effective: a family of names in the config algebra

A name declared at `map_of(...)` in `effective.config.combinator` is a family: each key of its
map is a name of its own, one segment below the family, at the family's members' schema. A layer
binds the members it names, and `over` first declares each new one in the base, so the layer
keeps the members it does not name.

Python's `Config` holds what this file models as a pair: its `schemas`, `values`, and
`histories` are the entries of a `Config` (`Config.lean`), and its `families` are a separate
table, `Families`, from a family's path to its members' schema. A family is no entry, so it
binds no value. `FWF` is the pair's well-formedness, which `_check_declared` checks: no name is
both an entry and a family, and a name is the prefix of another only as a family is of a member
one segment below it, at its members' schema. With no families `FWF` is `WF`.

`expand` is the step Python's `over` takes before the pointwise update: it declares, unbound,
each name the change declares that the base lacks and a family of the base admits.
`overFam` refuses a change that declares a family the base lacks or declares at another schema,
and is `over` on the expanded base otherwise.

| claim                                                       | theorem                     |
|-------------------------------------------------------------|-----------------------------|
| with no families, `FWF` is `WF`                             | `FWF_none_iff`              |
| `expand` keeps each name the base declares                  | `expand_keeps`              |
| a name `expand` adds is unbound, at the family's schema     | `expand_adds`               |
| a name outside every family is left undeclared              | `expand_outside`            |
| with no families, `expand` is the base                      | `expand_none`               |
| `expand` keeps the pair well formed                         | `expand_FWF`                |
| a change declaring a family the base lacks is refused       | `overFam_refuses_family`    |
| with no families, `overFam` is `over`                       | `overFam_none`              |
| a name a layer leaves unnamed keeps its entry               | `overFam_keeps`             |
| `overFam` keeps the pair well formed                        | `overFam_FWF`               |
| the finite `expandF` is `expand`                            | `expandF_refines`           |
| the finite `overFamF` is `overFam`                          | `overFamF_refines`          |

One `overFam` is `over` on its expanded base, so a law `Config.lean` proves of one `over` holds
of one `overFam` there. A law about two updates does not transfer: the first can declare a member
the second's expansion then reads, so the two can expand the base differently. Disjoint updates
need not commute: with `limits` a family of integers, declaring `limits.a` and then binding it at
an optional integer succeeds, while the other order refuses the binding, whose schema is not the
family's. `expandF` and `overFamF` evaluate the two on finite tables, for the conformance
vectors `ConfigVectors.lean` writes.
-/

namespace Effective.Config

-- A lemma that needs no decidable equality of values keeps it, as in `Config.lean`.
set_option linter.unusedSectionVars false

variable {S V : Type} [DecidableEq S] [DecidableEq V]

/-- The families a config declares: a family's path to its members' schema. -/
abbrev Families (S : Type) := Path → Option S

/-- The family `p` would be a member of: its path without the last segment, when it has one. -/
def familyOf (p : Path) : Option Path := if p = [] then none else some p.dropLast

/-- The schema `p` takes as a new member of one of `fam`'s families, if it is one. -/
def memberSchema (fam : Families S) (p : Path) : Option S := (familyOf p).bind fam

/-- The base with each name `change` declares, that the base lacks, and that a family admits at
    the schema `change` gives it, declared unbound. -/
def expand (fam : Families S) (base change : Config S V) : Config S V := fun p =>
  match base p, change p with
  | some e, _ => some e
  | none, some ec =>
    if memberSchema fam p = some ec.schema then some ⟨ec.schema, none⟩ else none
  | none, none => none

theorem expand_keeps (fam : Families S) (base change : Config S V) {p : Path} {e : Entry S V}
    (h : base p = some e) : expand fam base change p = some e := by
  simp [expand, h]

theorem expand_adds (fam : Families S) (base change : Config S V) {p : Path} {e : Entry S V}
    (hb : base p = none) (h : expand fam base change p = some e) :
    e.bound = none ∧ memberSchema fam p = some e.schema := by
  unfold expand at h
  rw [hb] at h
  rcases hc : change p with _ | ec <;> rw [hc] at h <;> simp at h
  obtain ⟨hm, rfl⟩ := h
  exact ⟨rfl, hm⟩

theorem expand_outside (fam : Families S) (base change : Config S V) {p : Path}
    (hb : base p = none) (hf : memberSchema fam p = none) : expand fam base change p = none := by
  unfold expand
  rw [hb]
  rcases change p with _ | ec <;> simp [hf]

theorem expand_none (base change : Config S V) : expand (fun _ => none) base change = base := by
  funext p
  unfold expand
  rcases hb : base p with _ | e <;> rcases change p with _ | ec <;> simp [memberSchema]

/-- A name the pair declares: an entry of `c`, or a family. -/
def Declares (fam : Families S) (c : Config S V) (p : Path) : Prop :=
  (c p).isSome ∨ (fam p).isSome

/-- Families beside entries, well formed: no name is both, and a name is the prefix of another
    only as a family is of an entry one segment below it, at its members' schema. -/
def FWF (fam : Families S) (c : Config S V) : Prop :=
  (∀ p, (c p).isSome → (fam p).isSome → False) ∧
  ∀ p q, Declares fam c p → Declares fam c q → p <+: q → p ≠ q →
    ∃ s e, fam p = some s ∧ c q = some e ∧ e.schema = s ∧ q.length = p.length + 1

theorem FWF_none_iff (c : Config S V) : FWF (fun _ => none) c ↔ WF c := by
  constructor
  · rintro ⟨-, h⟩ p q hp hq hpq
    by_contra hne
    obtain ⟨s, -, hs, -⟩ := h p q (Or.inl hp) (Or.inl hq) hpq hne
    simp at hs
  · intro h
    refine ⟨fun _ _ hf => by simp at hf, fun p q hp hq hpq hne => ?_⟩
    simp only [Declares, Option.isSome_none, Bool.false_eq_true, or_false] at hp hq
    exact absurd (h p q hp hq hpq) hne

theorem prefix_length_lt {p q : Path} (h : p <+: q) (hne : p ≠ q) : p.length < q.length := by
  rcases Nat.lt_or_eq_of_le h.length_le with hl | hl
  · exact hl
  · exact absurd (h.eq_of_length hl) hne

theorem prefix_dropLast {p q : Path} (h : p <+: q) (hne : p ≠ q) : p <+: q.dropLast := by
  obtain ⟨t, rfl⟩ := h
  have ht : t ≠ [] := by rintro rfl; simp at hne
  rw [List.dropLast_append_of_ne_nil ht]
  exact List.prefix_append _ _

theorem memberSchema_some {fam : Families S} {p : Path} {s : S}
    (h : memberSchema fam p = some s) : p ≠ [] ∧ fam p.dropLast = some s := by
  unfold memberSchema familyOf at h
  by_cases hp : p = []
  · simp [hp] at h
  · simp [hp] at h
    exact ⟨hp, h⟩

/-- A name `expand` declares that the base does not is a member of a family above it. -/
theorem expand_new {fam : Families S} {base change : Config S V} {p : Path}
    (h : (expand fam base change p).isSome) (hb : base p = none) :
    ∃ s, p ≠ [] ∧ fam p.dropLast = some s ∧ expand fam base change p = some ⟨s, none⟩ := by
  rcases he : expand fam base change p with _ | e
  · simp [he] at h
  · obtain ⟨hn, hm⟩ := expand_adds fam base change hb he
    obtain ⟨hp, hf⟩ := memberSchema_some hm
    exact ⟨e.schema, hp, hf, by cases e; simp_all⟩

theorem expand_FWF {fam : Families S} {base : Config S V} (change : Config S V)
    (hw : FWF fam base) : FWF fam (expand fam base change) := by
  obtain ⟨hdis, hpre⟩ := hw
  -- no name the base pair declares is a strict prefix of a family
  have below : ∀ f r, (fam f).isSome → Declares fam base r → r <+: f → r ≠ f → False := by
    intro f r hf hr hrf hne
    obtain ⟨_, e, -, hfe, -, -⟩ := hpre r f hr (Or.inr hf) hrf hne
    exact hdis f (by simp [hfe]) hf
  -- what the expanded pair declares, the base pair declares, or it is a new member
  have split : ∀ p, Declares fam (expand fam base change) p →
      Declares fam base p ∨
        ∃ s, base p = none ∧ p ≠ [] ∧ fam p.dropLast = some s ∧
          expand fam base change p = some ⟨s, none⟩ := by
    intro p hp
    rcases hp with hp | hp
    · rcases hb : base p with _ | e
      · exact Or.inr (by obtain ⟨s, h⟩ := expand_new hp hb; exact ⟨s, rfl, h⟩)
      · exact Or.inl (Or.inl (by simp [hb]))
    · exact Or.inl (Or.inr hp)
  have drop : ∀ p : Path, p ≠ [] → p.dropLast <+: p ∧ p.dropLast ≠ p ∧
      p.length = p.dropLast.length + 1 := by
    intro p hp
    refine ⟨List.dropLast_prefix p, fun h => ?_, ?_⟩
    · have := congrArg List.length h
      rw [List.length_dropLast] at this
      have : p.length ≠ 0 := by simpa using hp
      omega
    · rw [List.length_dropLast]
      have : p.length ≠ 0 := by simpa using hp
      omega
  refine ⟨fun p hp hf => ?_, fun p q hp hq hpq hne => ?_⟩
  · rcases hb : base p with _ | e
    · obtain ⟨s, hne, hfd, -⟩ := expand_new hp hb
      obtain ⟨h1, h2, -⟩ := drop p hne
      exact below p p.dropLast hf (Or.inr (by simp [hfd])) h1 h2
    · exact hdis p (by simp [hb]) hf
  · rcases split q hq with hq | ⟨s, hbq, hqne, hfq, heq⟩
    · rcases split p hp with hp | ⟨s', -, hpne, hfp, -⟩
      · obtain ⟨s, e, hs, hqe, hse, hl⟩ := hpre p q hp hq hpq hne
        exact ⟨s, e, hs, expand_keeps fam base change hqe, hse, hl⟩
      · obtain ⟨h1, h2, h3⟩ := drop p hpne
        have hlt := prefix_length_lt hpq hne
        obtain ⟨_, _, -, -, -, hl⟩ :=
          hpre p.dropLast q (Or.inr (by simp [hfp])) hq (h1.trans hpq)
            (fun h => by have := congrArg List.length h; omega)
        omega
    · obtain ⟨-, -, hql⟩ := drop q hqne
      by_cases hpf : p = q.dropLast
      · subst hpf
        exact ⟨s, ⟨s, none⟩, hfq, heq, rfl, hql⟩
      · have hpd := prefix_dropLast hpq hne
        rcases split p hp with hp | ⟨s', -, hpne, hfp, -⟩
        · exact (below q.dropLast p (by simp [hfq]) hp hpd hpf).elim
        · obtain ⟨h1, h2, h3⟩ := drop p hpne
          have hlt := prefix_length_lt hpd hpf
          exact (below q.dropLast p.dropLast (by simp [hfq]) (Or.inr (by simp [hfp]))
            (h1.trans hpd) (fun h => by have := congrArg List.length h; omega)).elim

/-- A config whose entries have the schemas of a well-formed pair's, at the same names, is well
    formed with the same families. -/
theorem FWF_congr {fam : Families S} {c d : Config S V}
    (hw : FWF fam c) (h : ∀ p, (d p).map (·.schema) = (c p).map (·.schema)) : FWF fam d := by
  have some_iff : ∀ p, (d p).isSome = (c p).isSome := by
    intro p; have := congrArg Option.isSome (h p); simpa using this
  obtain ⟨hdis, hpre⟩ := hw
  refine ⟨fun p hp hf => hdis p (by rw [← some_iff]; exact hp) hf, fun p q hp hq hpq hne => ?_⟩
  have tr : ∀ r, Declares fam d r → Declares fam c r := fun r hr => by
    rcases hr with hr | hr
    · exact Or.inl (by rw [← some_iff]; exact hr)
    · exact Or.inr hr
  obtain ⟨s, e, hs, hce, hse, hl⟩ := hpre p q (tr p hp) (tr q hq) hpq hne
  have hq' := h q
  rw [hce] at hq'
  rcases hd : d q with _ | e'
  · simp [hd] at hq'
  · simp only [hd, Option.map_some, Option.some.injEq] at hq'
    exact ⟨s, e', hs, rfl, hq'.trans hse, hl⟩

variable (admits : S → V → Bool)

/-- `over` with the base's families `fam` and the change's `famC`: refused when the change
    declares a family the base lacks or declares at another schema; otherwise the members the
    change binds are declared first. -/
noncomputable def overFam (fam famC : Families S) (layer : Layer) (base change : Config S V) :
    Option (Config S V) :=
  open Classical in
  if ∀ p, famC p = none ∨ famC p = fam p then over admits layer (expand fam base change) change
  else none

theorem overFam_refuses_family (fam famC : Families S) (layer : Layer) (base change : Config S V)
    {p : Path} {s : S} (hc : famC p = some s) (hb : fam p ≠ some s) :
    overFam admits fam famC layer base change = none := by
  have hn : ¬ ∀ p, famC p = none ∨ famC p = fam p := fun h => by
    rcases h p with h | h <;> simp_all
  unfold overFam
  simp [hn]

theorem overFam_none (layer : Layer) (base change : Config S V) :
    overFam admits (fun _ => none) (fun _ => none) layer base change =
      over admits layer base change := by
  simp [overFam, expand_none]

/-- A name the layer does not declare keeps the base's entry, binding and history included. -/
theorem overFam_keeps (fam famC : Families S) (layer : Layer) {base change c : Config S V}
    {p : Path} (h : overFam admits fam famC layer base change = some c) (hc : change p = none) :
    c p = base p := by
  unfold overFam at h
  split at h
  · rw [over_eq_some] at h
    have hp := h p
    rw [hc] at hp
    rcases hb : base p with _ | e
    · have : expand fam base change p = none := by simp [expand, hb, hc]
      rw [this] at hp
      simpa [overD, overAt, Except.toOption] using hp.symm
    · rw [expand_keeps fam base change hb] at hp
      simpa [overD, overAt, Except.toOption] using hp.symm
  · simp at h

theorem overFam_FWF (fam famC : Families S) (layer : Layer) {base change c : Config S V}
    (hw : FWF fam base) (h : overFam admits fam famC layer base change = some c) : FWF fam c := by
  unfold overFam at h
  split at h
  · rw [over_eq_some] at h
    exact FWF_congr (expand_FWF change hw) fun p => overD_keeps admits (h p)
  · simp at h

/-! ## Finite tables, for the conformance vectors -/

/-- A finite family table: each family's path and its members' schema. -/
abbrev FFamilies (S : Type) := List (Path × S)

def lookupFam (fam : FFamilies S) (p : Path) : Option S := (fam.find? (·.1 == p)).map (·.2)

/-- `expand` on finite configs, at every name either lists. -/
def expandF (fam : FFamilies S) (base change : FConfig S V) : FConfig S V :=
  pick (canonSet (namesF base ++ namesF change))
    (expand (lookupFam fam) (lookupF base) (lookupF change))

theorem expandF_refines (fam : FFamilies S) (base change : FConfig S V) :
    lookupF (expandF fam base change) = expand (lookupFam fam) (lookupF base) (lookupF change) := by
  funext p
  rw [expandF, lookupF_pick (nodup_canonSet _)]
  split
  · rfl
  · rename_i hp
    have hb := lookupF_none (c := base) fun hm =>
      hp ((mem_canonSet _ _).2 (List.mem_append_left _ hm))
    have hc := lookupF_none (c := change) fun hm =>
      hp ((mem_canonSet _ _).2 (List.mem_append_right _ hm))
    simp [expand, hb, hc]

/-- `overFam` on finite tables. A family the change declares that the base lacks, or declares at
    another schema, refuses as undeclared, beside each name the change declares that the expanded
    base lacks, since Python's `over` names them in one `Undeclared`. -/
def overFamF (fam famC : FFamilies S) (layer : Layer) (base change : FConfig S V) : Outcome S V :=
  let bad := (famC.map (·.1)).filter fun p => lookupFam famC p != lookupFam fam p
  if bad = [] then overF admits layer (expandF fam base change) change
  else
    let missing := (namesF change).filter fun p => (lookupF (expandF fam base change) p).isNone
    .error ((canonSet (bad ++ missing)).map (·, .undeclared))

theorem lookupFam_isSome {fam : FFamilies S} {p : Path} (h : (lookupFam fam p).isSome) :
    p ∈ fam.map (·.1) := by
  unfold lookupFam at h
  rcases hf : fam.find? (·.1 == p) with _ | ⟨q, s⟩
  · simp [hf] at h
  · have hm := List.mem_of_find?_eq_some hf
    have hq := List.find?_some hf
    simp only [beq_iff_eq] at hq
    exact List.mem_map.2 ⟨(q, s), hm, hq⟩

theorem overFamF_refines (fam famC : FFamilies S) (layer : Layer) (base change : FConfig S V) :
    (overFamF admits fam famC layer base change).toOption.map lookupF =
      overFam admits (lookupFam fam) (lookupFam famC) layer (lookupF base) (lookupF change) := by
  unfold overFamF overFam
  by_cases hbad : ((famC.map (·.1)).filter fun p => lookupFam famC p != lookupFam fam p) = []
  · have hall : ∀ p, lookupFam famC p = none ∨ lookupFam famC p = lookupFam fam p := by
      intro p
      rcases hc : lookupFam famC p with _ | s
      · exact Or.inl rfl
      · right
        have hm := lookupFam_isSome (fam := famC) (p := p) (by simp [hc])
        have := List.filter_eq_nil_iff.1 hbad p hm
        simpa [hc] using this
    simp only [hbad, if_true, hall, implies_true]
    rw [overF_refines, expandF_refines]
  · have hnot : ¬ ∀ p, lookupFam famC p = none ∨ lookupFam famC p = lookupFam fam p := by
      intro hall
      apply hbad
      apply List.filter_eq_nil_iff.2
      intro p hm
      have hs : (lookupFam famC p).isSome := by
        obtain ⟨⟨q, s⟩, hqs, rfl⟩ := List.mem_map.1 hm
        unfold lookupFam
        rcases hf : famC.find? (·.1 == q) with _ | x
        · exact absurd (List.find?_eq_none.1 hf (q, s) hqs) (by simp)
        · simp
          exact ⟨s, hqs⟩
      rcases hall p with h | h
      · simp [h] at hs
      · simp [h]
    simp [hbad, hnot, Except.toOption]

end Effective.Config
