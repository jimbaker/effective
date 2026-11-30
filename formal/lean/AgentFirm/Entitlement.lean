import Mathlib.Data.List.Basic
import Mathlib.Order.Basic

/-!
# The entitlement: what a contract grants on one period's telemetry

The model of `examples.agentfirm.sla.contract.entitlement`, in integer cents and integer minutes, with Lean's `/`
on `Int`, which rounds down for a positive divisor as Python's `//` does.

| hypothesis                                                                            | where it enters                                      |
|---------------------------------------------------------------------------------------|------------------------------------------------------|
| money is integer cents, and a percent of a fee rounds down                            | `cents`, every lemma                                 |
| the contract and the telemetry are a fixed snapshot                                   | the function takes them as values                    |
| a contract's covered fee and its percents are nonnegative, and its cap is at most 50% | `0 ≤ c.covered`, `Nat` percents, `c.capPercent ≤ 50` |
-/

namespace AgentFirm.Entitlement

/-- Availability below `belowBp` basis points earns `percent` of the covered fee. -/
structure Tier where
  belowBp : Int
  percent : Nat
deriving Repr, DecidableEq

structure Contract where
  covered : Int
  tiers : List Tier
  responseMinutes : Int
  responsePercent : Nat
  restorationMinutes : Int
  restorationPercent : Nat
  capPercent : Nat
deriving Repr

/-- An outage from minute `start` to minute `stop` of the period, answered `responded` minutes
after it began. -/
structure Incident where
  start : Int
  stop : Int
  responded : Int
deriving Repr, DecidableEq

structure Telemetry where
  minutes : Int
  incidents : List Incident
deriving Repr

/-- Minutes inside at least one incident: the incidents swept in order of their start. -/
def down (t : Telemetry) : Int :=
  let sorted := t.incidents.mergeSort (fun a b => decide (a.start ≤ b.start))
  (sorted.foldl
    (fun (acc : Int × Int) i =>
      let s := max i.start acc.2
      (if i.stop > s then acc.1 + (i.stop - s) else acc.1, max acc.2 i.stop))
    (0, 0)).1

/-- The highest tier `up` minutes of `total` miss, or `0`. -/
def availabilityPercent (tiers : List Tier) (up total : Int) : Nat :=
  tiers.foldr (fun tier acc => max (if up * 10000 < tier.belowBp * total then tier.percent else 0) acc) 0

def lateResponse (c : Contract) (t : Telemetry) : Bool :=
  t.incidents.any (fun i => decide (i.responded > c.responseMinutes))

def lateRestoration (c : Contract) (t : Telemetry) : Bool :=
  t.incidents.any (fun i => decide (i.stop - i.start > c.restorationMinutes))

/-- What each clause grants before the cap, as a percent of the covered fee. -/
structure Rates where
  availability : Nat
  response : Nat
  restoration : Nat

def rates (c : Contract) (up total : Int) (late restore : Bool) : Rates :=
  ⟨availabilityPercent c.tiers up total,
   if late then c.responsePercent else 0,
   if restore then c.restorationPercent else 0⟩

/-- The percent of the covered fee granted: the clauses' sum, capped. -/
def percent (c : Contract) (up total : Int) (late restore : Bool) : Nat :=
  min ((rates c up total late restore).availability + (rates c up total late restore).response +
    (rates c up total late restore).restoration) c.capPercent

/-- `p` percent of `fee`, rounded down to the cent. -/
def cents (fee : Int) (p : Nat) : Int := fee * p / 100

/-- What `c` grants on `t`, in cents. -/
def entitlement (c : Contract) (t : Telemetry) : Int :=
  cents c.covered (percent c (t.minutes - down t) t.minutes (lateResponse c t) (lateRestoration c t))

/-- Each clause's line in cents: what it adds to the credit, availability, then response, then
restoration, up to the cap. The credit rounds down once, so a line may exceed its own percent of
the fee by up to a cent. -/
def linesOf (c : Contract) (up total : Int) (late restore : Bool) : List Int :=
  let ⟨a, r, s⟩ := rates c up total late restore
  let p₁ := min a c.capPercent
  let p₂ := min (a + r) c.capPercent
  let p₃ := min (a + r + s) c.capPercent
  [cents c.covered p₁, cents c.covered p₂ - cents c.covered p₁,
    cents c.covered p₃ - cents c.covered p₂]

def lines (c : Contract) (t : Telemetry) : List Int :=
  linesOf c (t.minutes - down t) t.minutes (lateResponse c t) (lateRestoration c t)

/-- **The line items add to the credit.** -/
theorem lines_sum_eq_entitlement (c : Contract) (t : Telemetry) :
    (lines c t).sum = entitlement c t := by
  simp only [lines, linesOf, entitlement, percent, List.sum_cons, List.sum_nil]
  omega


/-! ## Monotone credit -/

theorem cents_mono {fee : Int} (hfee : 0 ≤ fee) {p q : Nat} (h : p ≤ q) : cents fee p ≤ cents fee q := by
  unfold cents
  have : fee * (p : Int) ≤ fee * (q : Int) := Int.mul_le_mul_of_nonneg_left (by exact_mod_cast h) hfee
  exact Int.ediv_le_ediv (by decide) this

theorem availabilityPercent_mono (tiers : List Tier) {up up' : Int} (total : Int) (h : up' ≤ up) :
    availabilityPercent tiers up total ≤ availabilityPercent tiers up' total := by
  induction tiers with
  | nil => simp [availabilityPercent]
  | cons tier rest ih =>
    simp only [availabilityPercent, List.foldr_cons] at ih ⊢
    have head : (if up * 10000 < tier.belowBp * total then tier.percent else 0) ≤
        (if up' * 10000 < tier.belowBp * total then tier.percent else 0) := by
      by_cases hm : up * 10000 < tier.belowBp * total
      · have : up' * 10000 < tier.belowBp * total := by omega
        simp [hm, this]
      · simp [hm]
    omega

/-- **Fewer minutes up, or a deadline missed that was met, never earns less credit.** The credit is
monotone in the minutes up, the response flag and the restoration flag, taken as inputs; how
incidents determine the minutes down is not established here: the theorem assumes the
uptime and the deadline flags. -/
theorem entitlement_mono (c : Contract) (hcov : 0 ≤ c.covered) {up up' total : Int}
    {late late' restore restore' : Bool} (hup : up' ≤ up) (hlate : late = true → late' = true)
    (hrestore : restore = true → restore' = true) :
    cents c.covered (percent c up total late restore) ≤
      cents c.covered (percent c up' total late' restore') := by
  apply cents_mono hcov
  simp only [percent, rates]
  have ha := availabilityPercent_mono c.tiers total hup
  have hl : (if late = true then c.responsePercent else 0) ≤
      (if late' = true then c.responsePercent else 0) := by
    cases late <;> cases late' <;> simp_all
  have hr : (if restore = true then c.restorationPercent else 0) ≤
      (if restore' = true then c.restorationPercent else 0) := by
    cases restore <;> cases restore' <;> simp_all
  omega

/-! ## The cap -/

/-- **The credit never exceeds the contract's cap of the covered fee**, however the outage ran:
any contract, any tiers, any telemetry. -/
theorem entitlement_le_cap (c : Contract) (t : Telemetry) (hcov : 0 ≤ c.covered) :
    entitlement c t ≤ cents c.covered c.capPercent := by
  unfold entitlement
  apply cents_mono hcov
  unfold percent
  omega

/-- **A contract capped at 50% grants at most half of what it covers**, the bound the paper
states, as a corollary of `entitlement_le_cap`. -/
theorem entitlement_le_half (c : Contract) (t : Telemetry) (hcov : 0 ≤ c.covered)
    (hcap : c.capPercent ≤ 50) : entitlement c t ≤ c.covered / 2 := by
  have h := Int.le_trans (entitlement_le_cap c t hcov) (cents_mono hcov hcap)
  unfold cents at h
  omega

/-- No line is negative, for a covered fee of zero or more. -/
theorem lines_nonneg (c : Contract) (t : Telemetry) (hcov : 0 ≤ c.covered) :
    ∀ x ∈ lines c t, 0 ≤ x := by
  simp only [lines, linesOf]
  generalize rates c (t.minutes - down t) t.minutes (lateResponse c t) (lateRestoration c t) = r
  obtain ⟨a, b, s⟩ := r
  have h₀ : cents c.covered 0 ≤ cents c.covered (min a c.capPercent) := cents_mono hcov (Nat.zero_le _)
  have h₁ := cents_mono hcov (show min a c.capPercent ≤ min (a + b) c.capPercent by omega)
  have h₂ := cents_mono hcov (show min (a + b) c.capPercent ≤ min (a + b + s) c.capPercent by omega)
  have hz : cents c.covered 0 = 0 := by simp [cents]
  intro x hx
  simp only [List.mem_cons, List.not_mem_nil, or_false] at hx
  rcases hx with rfl | rfl | rfl <;> omega

#print axioms entitlement_mono
#print axioms entitlement_le_cap
#print axioms entitlement_le_half
#print axioms lines_sum_eq_entitlement
#print axioms lines_nonneg

end AgentFirm.Entitlement
