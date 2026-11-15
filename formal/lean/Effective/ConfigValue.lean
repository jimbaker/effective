import Mathlib.Data.List.Sort
import Mathlib.Data.List.Perm.Basic
import Mathlib.Data.String.Basic

/-!
# Effective: a config value's canonical form

`Effective/Config.lean` proves the algebra over abstract values. The digest reads each value
through `_tagged` in `effective.config.combinator`, which `json.dumps(sort_keys=True)` then
encodes: a record's fields sorted by key at every depth, a list in its order, and a secret
reference as a one-field object under the key `$secret`. This file models that encoding over a
recursive value type and proves what it keeps and what it forgets.

| property                                                   | theorem                            |
|------------------------------------------------------------|------------------------------------|
| a record's field order never reaches the encoding          | `tag_record_perm`                  |
| a record or list whose parts encode alike encodes alike    | `tag_record_congr`, `tag_list_congr` |
| so reordering fields at any depth, keys distinct in each record, leaves the encoding | `tag_record_perm`, `tag_record_congr` and `tag_list_congr`, composed |
| a list's order reaches the encoding                        | `tag_list_order_kept`              |
| no record with segment keys encodes as a secret reference  | `tag_record_ne_secret`             |
| two secret references encode alike only when they are one  | `tag_secret_inj`                   |

A record's keys are segments, as `effective.config.combinator` requires of every record key: an
ASCII lower-case letter, then ASCII lower-case letters, digits and single underscores. `$secret`
is not one, which is why no record can spell the tag. Python's floats are left out; they are
atoms as `int` is, and every theorem here treats atoms alike.
-/

namespace Effective.Config

/-- A config value: Python's `Value`. -/
inductive Value
  | null
  | bool (b : Bool)
  | int (n : Int)
  | str (s : String)
  | list (xs : List Value)
  | record (fields : List (String × Value))
  | secret (scope name purpose : String)

/-- The JSON the digest hashes. -/
inductive Json
  | null
  | bool (b : Bool)
  | int (n : Int)
  | str (s : String)
  | arr (xs : List Json)
  | obj (fields : List (String × Json))

/-- An object's fields sorted by key, as `json.dumps(sort_keys=True)` writes them. -/
def sortKeys {α : Type} (kvs : List (String × α)) : List (String × α) :=
  kvs.insertionSort (fun a b => a.1 ≤ b.1)

/-- `_tagged`, then `sort_keys`: the value's canonical form. -/
def tag : Value → Json
  | .null => .null
  | .bool b => .bool b
  | .int n => .int n
  | .str s => .str s
  | .list xs => .arr (xs.map tag)
  | .record kvs => .obj (sortKeys (kvs.map fun kv => (kv.1, tag kv.2)))
  | .secret s n p =>
    .obj [("$secret", .obj [("name", .str n), ("purpose", .str p), ("scope", .str s)])]
decreasing_by
  all_goals first
    | decreasing_tactic
    | (rename_i h; have := List.sizeOf_lt_of_mem h; cases kv; simp_all; omega)

/-- A record key `effective.config.combinator` accepts: an ASCII lower-case letter, then ASCII
    lower-case letters, digits and single underscores. -/
def segmentOk (k : String) : Bool :=
  match k.toList with
  | [] => false
  | c :: _ => c.isLower && k.toList.all (fun ch => ch.isLower || ch.isDigit || ch == '_') &&
      (k.splitOn "__").length == 1

/-- Fields with distinct keys, in any order, sort to one list. -/
theorem sortKeys_perm {α : Type} {r₁ r₂ : List (String × α)} (h : r₁.Perm r₂)
    (keys : (r₁.map Prod.fst).Nodup) : sortKeys r₁ = sortKeys r₂ := by
  have k₂ : (r₂.map Prod.fst).Nodup := (h.map Prod.fst).nodup_iff.1 keys
  have strict : ∀ {r : List (String × α)}, (r.map Prod.fst).Nodup →
      (sortKeys r).Pairwise (fun a b => a.1 < b.1) := by
    intro r hr
    have hs := List.pairwise_insertionSort (fun a b : String × α => a.1 ≤ b.1) r
    have hn : ((sortKeys r).map Prod.fst).Nodup :=
      ((List.perm_insertionSort _ r).map Prod.fst).nodup_iff.2 hr
    have hne : (sortKeys r).Pairwise (fun a b => a.1 ≠ b.1) := List.pairwise_map.1 hn
    exact (hs.and hne).imp fun ⟨h₁, h₂⟩ => lt_of_le_of_ne h₁ h₂
  have : Std.Antisymm (fun a b : String × α => a.1 < b.1) :=
    ⟨fun a b h₁ h₂ => absurd (h₁.trans h₂) (lt_irrefl _)⟩
  exact List.Perm.eq_of_pairwise' (strict keys) (strict k₂)
    ((List.perm_insertionSort _ _).trans (h.trans (List.perm_insertionSort _ _).symm))

theorem tag_record (kvs : List (String × Value)) :
    tag (.record kvs) = .obj (sortKeys (kvs.map fun kv => (kv.1, tag kv.2))) := by
  simp [tag]

theorem tag_list (xs : List Value) : tag (.list xs) = .arr (xs.map tag) := by
  simp [tag]

/-- A record's fields in any order, keys distinct, encode alike. -/
theorem tag_record_perm {r₁ r₂ : List (String × Value)} (h : r₁.Perm r₂)
    (keys : (r₁.map Prod.fst).Nodup) : tag (.record r₁) = tag (.record r₂) := by
  rw [tag_record, tag_record, sortKeys_perm (h.map _) (by simpa [Function.comp_def] using keys)]

/-- A record whose fields pair off, key for key, with values that encode alike encodes alike. -/
theorem tag_record_congr {r₁ r₂ : List (String × Value)}
    (h : List.Forall₂ (fun a b => a.1 = b.1 ∧ tag a.2 = tag b.2) r₁ r₂) :
    tag (.record r₁) = tag (.record r₂) := by
  rw [tag_record, tag_record]
  congr 2
  induction h with
  | nil => rfl
  | cons hab _ ih => simp [hab.1, hab.2, ih]

/-- A list whose items encode alike, in order, encodes alike. -/
theorem tag_list_congr {xs ys : List Value} (h : List.Forall₂ (fun a b => tag a = tag b) xs ys) :
    tag (.list xs) = tag (.list ys) := by
  rw [tag_list, tag_list]
  congr 1
  induction h with
  | nil => rfl
  | cons hab _ ih => simp [hab, ih]

/-- A list's order reaches the encoding: two items that encode differently, swapped, encode
    differently. -/
theorem tag_list_order_kept {x y : Value} (h : tag x ≠ tag y) :
    tag (.list [x, y]) ≠ tag (.list [y, x]) := by
  rw [tag_list, tag_list]
  simp [h]

theorem segmentOk_secret_tag : segmentOk "$secret" = false := by decide

/-- No record whose keys are segments encodes as a secret reference: the tag's key, `$secret`,
    is not a segment, and a record's encoding lists only its own keys. -/
theorem tag_record_ne_secret {kvs : List (String × Value)} (s n p : String)
    (keys : ∀ k ∈ kvs.map Prod.fst, segmentOk k = true) :
    tag (.record kvs) ≠ tag (.secret s n p) := by
  intro h
  rw [tag_record] at h
  simp only [tag, Json.obj.injEq] at h
  have mem : "$secret" ∈ (sortKeys (kvs.map fun kv => (kv.1, tag kv.2))).map Prod.fst := by
    rw [h]; simp
  have : "$secret" ∈ kvs.map Prod.fst := by
    have := ((List.perm_insertionSort _ _).map Prod.fst).mem_iff.1 mem
    simpa [sortKeys, Function.comp_def] using this
  exact absurd (keys _ this) (by rw [segmentOk_secret_tag]; decide)

/-- Two secret references encode alike exactly when they name one secret. -/
theorem tag_secret_inj {s n p s' n' p' : String} :
    tag (.secret s n p) = tag (.secret s' n' p') ↔ s = s' ∧ n = n' ∧ p = p' := by
  simp only [tag, Json.obj.injEq, List.cons.injEq, Prod.mk.injEq, Json.str.injEq, and_true,
    true_and]
  tauto

#print axioms sortKeys_perm
#print axioms tag_record_perm
#print axioms tag_record_congr
#print axioms tag_list_congr
#print axioms tag_list_order_kept
#print axioms tag_record_ne_secret
#print axioms tag_secret_inj

end Effective.Config
