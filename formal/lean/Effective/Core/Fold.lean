import Mathlib.Order.Lattice
import Mathlib.Data.List.Perm.Basic

/-!
# The largest of a list: a fold that ignores order

Folding `max` from a start `m` over a list returns the largest value among `m` and the list's
elements. Because `max` is commutative and associative, permuting the list preserves that value.
Two of Effective's rulings are that fold:

* `Govern.combine`'s kind of ruling is the most severe kind any policy returned, starting from
  `proceed` and ordering `proceed < park < refuse` (`Govern.kind_combine_eq_max`); so `govern`, a
  council of peers, rules the same kind whatever order its policies are listed in;
* for a gated credit chain with a nonnegative entitlement `E`, the grant is the largest of zero
  and the filed totals, capped at `E` (`Cap.granted_is_the_largest_total`); so reordering the
  filings preserves the grant.

`Permission.decide` is the contrast: the first decisive tier wins, an operation that is
associative but not commutative, and the cascade's order is its meaning.
-/

namespace Effective.Fold

variable {α : Type*} [LinearOrder α]

/-- Permuting a list leaves the fold of `max` over it unchanged. -/
theorem foldl_max_perm {xs ys : List α} (h : xs.Perm ys) (m : α) :
    xs.foldl max m = ys.foldl max m :=
  h.foldl_eq' (fun x _ y _ z => by simp only [max_assoc, max_comm x y]) m

/-- The fold of `max` is at least its start. -/
theorem le_foldl_max (xs : List α) (m : α) : m ≤ xs.foldl max m := by
  induction xs generalizing m with
  | nil => exact le_rfl
  | cons x xs ih => exact (le_max_left m x).trans (ih _)

/-- The fold of `max` is at least every element of the list. -/
theorem le_foldl_max_of_mem {xs : List α} {x : α} (hx : x ∈ xs) (m : α) :
    x ≤ xs.foldl max m := by
  induction xs generalizing m with
  | nil => simp at hx
  | cons y ys ih =>
    rcases List.mem_cons.mp hx with rfl | hx
    · exact (le_max_right m x).trans (le_foldl_max ys _)
    · exact ih hx _

/-- The fold of `max` is at most any bound of its start and of every element. -/
theorem foldl_max_le {xs : List α} {m b : α} (hm : m ≤ b) (hxs : ∀ x ∈ xs, x ≤ b) :
    xs.foldl max m ≤ b := by
  induction xs generalizing m with
  | nil => exact hm
  | cons x xs ih =>
    exact ih (max_le hm (hxs x (by simp))) (fun y hy => hxs y (by simp [hy]))

end Effective.Fold
