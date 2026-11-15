import Mathlib.Data.List.Basic
import Mathlib.Data.List.Perm.Basic
import Mathlib.Order.Basic

/-!
# The shared cap: credits drawn from one entitlement

The model of `examples.agent_firm.sla.claim.admitted` with the gate's `positive-amount` policy. Filings for one
customer, service and period share one entitlement `E`; `U` is what the chain has granted. A claim
states the customer's total owed, so a filing of `c` restates that total and proposes

| the chain             | the claim                    | proposes                     |
|-----------------------|------------------------------|------------------------------|
| `E − U ≤ 0`           |                              | nothing                      |
| `E − U > 0`           | `c ≤ 0`                      | `c`, which the gate refuses  |
| `E − U > 0`           | `c > 0`                      | `max 0 (min c E − U)`        |

and lands what it proposes, except that a gated chain lands nothing for a proposal of zero or
less. The ungated chain is the chain without `positive-amount`; it lands a negative claim, which
returns entitlement to the chain.

| hypothesis                                               | where it enters                    |
|----------------------------------------------------------|------------------------------------|
| check-and-commit is atomic                               | the filings fold one at a time     |
| every credit passes the gate: complete mediation         | `gated`                            |
| the contract and the telemetry are a fixed snapshot      | one `E` for the whole fold         |
| a credit moves money only toward its recipient: `0 < a`  | `gated`, or `0 < c` for each claim |
| a claim restates the customer's total for the period     | `proposed`                         |

Gated, with `0 ≤ E`, the chain grants the largest total any filing stated, at least zero and
capped at `E`:

| filings                                | grants                       |
|----------------------------------------|------------------------------|
| a claim `c`, once                      | `min (max 0 c) E`            |
| `c` again, by any channel              | the same, as once            |
| any reordering of the filings          | what the filings granted     |
| `c` split into parts of zero or more   | `min (largest part) E`, at most `min c E` |
-/

namespace AgentFirm.Cap

/-- What a filing of `c` proposes, with `U` granted of `E`: what its total, capped at `E`, exceeds
`U`, or a claim of zero or less as it stands, for the gate. -/
def proposed (E U c : Int) : Int :=
  if E - U ≤ 0 then 0 else if c ≤ 0 then c else max 0 (min c E - U)

/-- What a filing of `c` lands on the chain. -/
def landed (gated : Bool) (E U c : Int) : Int :=
  if gated = true ∧ proposed E U c ≤ 0 then 0 else proposed E U c

/-- The credits a sequence of filings lands, in order, from `U` granted. -/
def credits (gated : Bool) (E : Int) : Int → List Int → List Int
  | _, [] => []
  | U, c :: cs => landed gated E U c :: credits gated E (U + landed gated E U c) cs

/-- What the chain has granted after the filings: the credits' sum. -/
def granted (gated : Bool) (E : Int) (cs : List Int) : Int := (credits gated E 0 cs).sum

/-- What posts as memos: the credits above zero. -/
def paid (gated : Bool) (E : Int) (cs : List Int) : Int :=
  ((credits gated E 0 cs).map (max 0)).sum

/-- The largest total the filings state, or `0`. -/
def largest (cs : List Int) : Int := cs.foldl max 0

theorem landed_le_left (gated : Bool) {E U : Int} (c : Int) (h : U ≤ E) :
    landed gated E U c ≤ E - U := by
  unfold landed proposed
  split_ifs <;> omega

/-- **The cap by induction.** From any `U ≤ E`, the chain's total stays at most `E`. -/
theorem total_le_entitlement (gated : Bool) (E : Int) :
    ∀ (U : Int) (cs : List Int), U ≤ E → U + (credits gated E U cs).sum ≤ E := by
  intro U cs
  induction cs generalizing U with
  | nil => simp [credits]
  | cons c cs ih =>
    intro h
    have hl := landed_le_left gated c h
    have := ih (U + landed gated E U c) (by omega)
    simp only [credits, List.sum_cons]
    omega

/-- **Credits never exceed the contract's entitlement, however many times a claim is filed.** The
chain's granted total is at most `E`, gated or not, whatever the claims say. -/
theorem granted_le_entitlement (gated : Bool) {E : Int} (hE : 0 ≤ E) (cs : List Int) :
    granted gated E cs ≤ E := by
  have := total_le_entitlement gated E 0 cs hE
  unfold granted
  omega

theorem landed_nonneg_of_gated {E U : Int} (c : Int) : 0 ≤ landed true E U c := by
  unfold landed
  split_ifs with h
  · exact Int.le_refl 0
  · simp at h
    omega

theorem landed_nonneg_of_claim {E U c : Int} (gated : Bool) (hc : 0 ≤ c) :
    0 ≤ landed gated E U c := by
  unfold landed proposed
  split_ifs <;> omega

theorem sum_max_of_nonneg : ∀ (xs : List Int), (∀ x ∈ xs, 0 ≤ x) → (xs.map (max 0)).sum = xs.sum
  | [], _ => rfl
  | x :: xs, h => by
    have hx := h x (by simp)
    have := sum_max_of_nonneg xs (fun y hy => h y (by simp [hy]))
    simp only [List.map_cons, List.sum_cons, this]
    omega

theorem credits_nonneg_of_gated (E : Int) :
    ∀ (U : Int) (cs : List Int), ∀ x ∈ credits true E U cs, 0 ≤ x := by
  intro U cs
  induction cs generalizing U with
  | nil => simp [credits]
  | cons c cs ih =>
    intro x hx
    simp only [credits, List.mem_cons] at hx
    rcases hx with rfl | hx
    · exact landed_nonneg_of_gated c
    · exact ih _ x hx

theorem credits_nonneg_of_claims (gated : Bool) (E : Int) :
    ∀ (U : Int) (cs : List Int), (∀ c ∈ cs, 0 ≤ c) → ∀ x ∈ credits gated E U cs, 0 ≤ x := by
  intro U cs
  induction cs generalizing U with
  | nil => simp [credits]
  | cons c cs ih =>
    intro hcs x hx
    simp only [credits, List.mem_cons] at hx
    rcases hx with rfl | hx
    · exact landed_nonneg_of_claim gated (hcs c (by simp))
    · exact ih _ (fun d hd => hcs d (by simp [hd])) x hx

/-- **What posts never exceeds the entitlement once the gate refuses a credit of zero or less.**
The memos a sequence of filings posts add up to at most `E`, whatever the claims say. -/
theorem paid_le_entitlement {E : Int} (hE : 0 ≤ E) (cs : List Int) : paid true E cs ≤ E := by
  unfold paid
  rw [sum_max_of_nonneg _ (credits_nonneg_of_gated E 0 cs)]
  exact granted_le_entitlement true hE cs

/-- Without the gate, the same holds of claims of zero or more: no negative claim is what the cap
on memos rests on, and the gate's `positive-amount` policy is one way to hold it. -/
theorem paid_le_entitlement_of_nonnegative (gated : Bool) {E : Int} (hE : 0 ≤ E) (cs : List Int)
    (hpos : ∀ c ∈ cs, 0 ≤ c) : paid gated E cs ≤ E := by
  unfold paid
  rw [sum_max_of_nonneg _ (credits_nonneg_of_claims gated E 0 cs hpos)]
  exact granted_le_entitlement gated hE cs

/-- **Without `0 < a`, a negative claim refills the entitlement.** On any entitlement `E`, a claim
of `a` short of it, a claim of `−a` and a claim of at least `E` post `E + a` of memos on an
ungated chain, and `E` on a gated one. The paper's $5,000, −$5,000 and $30,000 on its $12,000 are
a vector row. -/
theorem a_negative_claim_refills_the_ungated_chain {E a C : Int} (ha : 0 < a) (haE : a < E)
    (hC : E ≤ C) :
    paid false E [a, -a, C] = E + a ∧ paid true E [a, -a, C] = E := by
  have u1 : landed false E 0 a = a := by unfold landed proposed; split_ifs <;> simp_all <;> omega
  have u2 : landed false E (0 + a) (-a) = -a := by
    unfold landed proposed; split_ifs <;> simp_all <;> omega
  have u3 : landed false E (0 + a + -a) C = E := by
    unfold landed proposed; split_ifs <;> simp_all <;> omega
  have g1 : landed true E 0 a = a := by unfold landed proposed; split_ifs <;> simp_all <;> omega
  have g2 : landed true E (0 + a) (-a) = 0 := by
    simp only [landed, proposed]
    split_ifs <;> simp_all
    omega
  have g3 : landed true E (0 + a + 0) C = E - a := by
    unfold landed proposed; split_ifs <;> simp_all <;> omega
  constructor
  · simp only [paid, credits, u1, u2, u3, List.map_cons, List.map_nil, List.sum_cons,
      List.sum_nil]
    omega
  · simp only [paid, credits, g1, g2, g3, List.map_cons, List.map_nil, List.sum_cons,
      List.sum_nil]
    omega

/-! ## Restatement -/

theorem total_restated (E : Int) (hE : 0 ≤ E) :
    ∀ (cs : List Int) (U m : Int), 0 ≤ m → U = min m E →
      U + (credits true E U cs).sum = min (cs.foldl max m) E := by
  intro cs
  induction cs with
  | nil => intro U m _ hU; simp [credits, hU]
  | cons c cs ih =>
    intro U m hm hU
    have hstep : U + landed true E U c = min (max m c) E := by
      unfold landed proposed
      split_ifs <;> simp_all <;> omega
    have := ih (U + landed true E U c) (max m c) (by omega) hstep
    simp only [credits, List.sum_cons, List.foldl_cons]
    omega

/-- **However a claim is filed or refiled, the firm credits at most what the customer says it is
owed for the period, and never more than the contract's entitlement.** Behind the gate, the chain
grants the largest total any filing stated, capped at `E`. -/
theorem granted_is_the_largest_total (gated : Bool) {E : Int} (hE : 0 ≤ E) (cs : List Int)
    (hg : gated = true) : granted gated E cs = min (largest cs) E := by
  subst hg
  have := total_restated E hE cs 0 0 (Int.le_refl 0) (by omega)
  unfold granted largest
  omega

/-- A claim filed again, by any channel, credits what filing it once does. -/
theorem a_claim_filed_twice_is_credited_once {E : Int} (hE : 0 ≤ E) (c : Int) :
    granted true E [c, c] = granted true E [c] := by
  rw [granted_is_the_largest_total true hE _ rfl, granted_is_the_largest_total true hE _ rfl]
  simp [largest]

theorem foldl_max_perm {cs cs' : List Int} (h : cs.Perm cs') (m : Int) :
    cs.foldl max m = cs'.foldl max m :=
  h.foldl_eq' (fun x _ y _ z => by omega) m

/-- Filings in any order credit alike. -/
theorem reordered_filings_credit_alike {E : Int} (hE : 0 ≤ E) {cs cs' : List Int}
    (h : cs.Perm cs') : granted true E cs = granted true E cs' := by
  rw [granted_is_the_largest_total true hE _ rfl, granted_is_the_largest_total true hE _ rfl]
  simp [largest, foldl_max_perm h 0]

theorem foldl_max_le_sum :
    ∀ (ps : List Int) (m : Int), 0 ≤ m → (∀ p ∈ ps, 0 ≤ p) → ps.foldl max m ≤ m + ps.sum := by
  intro ps
  induction ps with
  | nil => intro m _ _; simp
  | cons p ps ih =>
    intro m hm hps
    have hp := hps p (by simp)
    have := ih (max m p) (by omega) (fun q hq => hps q (by simp [hq]))
    simp only [List.foldl_cons, List.sum_cons]
    omega

/-- **Splitting a claim credits no more than filing it once.** Parts of zero or more grant the
largest part, capped, which is at most their sum, capped. -/
theorem split_filing_credits_no_more_than_filing_once {E : Int} (hE : 0 ≤ E) (parts : List Int)
    (hparts : ∀ p ∈ parts, 0 ≤ p) : granted true E parts ≤ granted true E [parts.sum] := by
  rw [granted_is_the_largest_total true hE _ rfl, granted_is_the_largest_total true hE _ rfl]
  have := foldl_max_le_sum parts 0 (Int.le_refl 0) hparts
  simp only [largest, List.foldl_cons, List.foldl_nil] at this ⊢
  omega

/-- **A restatement credits only what it adds.** On any entitlement `E`, filings of `a` and then
`b`, each within it, credit `a` and then what `b` exceeds `a` by, or nothing. The paper's $5,000
then $7,000, and $7,000 then $5,000, on its $12,000 are vector rows. -/
theorem a_restatement_credits_what_it_adds {E a b : Int} (ha : 0 ≤ a) (haE : a ≤ E)
    (hbE : b ≤ E) : credits true E 0 [a, b] = [a, max 0 (b - a)] := by
  simp only [credits, landed, proposed]
  (repeat' split_ifs) <;> simp_all <;> omega

theorem foldl_max_replicate (x : Int) (hx : 0 ≤ x) :
    ∀ (n : Nat) (m : Int), 0 ≤ m → m ≤ x → (List.replicate n x).foldl max m = if n = 0 then m else x := by
  intro n
  induction n with
  | zero => intro m _ _; simp
  | succ n ih =>
    intro m _ hmx
    simp only [List.replicate_succ, List.foldl_cons, Int.max_eq_right hmx]
    rw [ih x hx (Int.le_refl x)]
    simp

/-- **A total filed again and again grants it once.** From an empty chain, a total `x` of zero or
more filed one or more times grants `min x E`. The paper's $4,000 filed three times is a vector
row. -/
theorem a_total_filed_repeatedly_grants_it_once {E x : Int} (hE : 0 ≤ E) (hx : 0 ≤ x) (n : Nat)
    (hn : 0 < n) : granted true E (List.replicate n x) = min x E := by
  rw [granted_is_the_largest_total true hE _ rfl]
  simp only [largest]
  rw [foldl_max_replicate x hx n 0 (Int.le_refl 0) hx]
  simp [Nat.pos_iff_ne_zero.mp hn]

#print axioms granted_le_entitlement
#print axioms paid_le_entitlement
#print axioms paid_le_entitlement_of_nonnegative
#print axioms a_negative_claim_refills_the_ungated_chain
#print axioms granted_is_the_largest_total
#print axioms a_claim_filed_twice_is_credited_once
#print axioms reordered_filings_credit_alike
#print axioms split_filing_credits_no_more_than_filing_once
#print axioms a_restatement_credits_what_it_adds
#print axioms a_total_filed_repeatedly_grants_it_once

end AgentFirm.Cap
