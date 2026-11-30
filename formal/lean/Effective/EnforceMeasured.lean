import Mathlib.Data.Nat.Basic

/-!
# Effective: the measured trip transition `enforce_measured`

The measured trip (`effective/budget.py::enforce_measured`) classifies a run at a metered model
call as **cleared**, **parked**, or **refused**. It reads the run's ceiling, its spend, what
earlier trips granted, and the answers delivered to this one. `trip_at` (`effective/fork.py`) and
`DurableHandler._enforce_measured` both call it, and the conformance test holds each to the rows
this model emits.

The trip is sequential: a partial function of its inputs, total by recursion on the answers.
`on_exhaust="fail"` refuses before it consults an answer. The trip it parks at is a function of
the inputs, so the park's name, `budget-grant:{run_id},{trip}`, is the same on a replay. Accrual
under `gather` is `Budget.lean`'s; a branch checks its own spend against a share fixed when the
gather begins, and the gather's bound is below.

Money is a natural number of units (`A-money`). The Python's is floating point, and the vectors
sample the correspondence at a fixed scale; no proof covers it. The code clears a spend by the
test the model does, `meter < ceiling`, and treats a spend that is not finite, which the model has
none of, as at its ceiling.
-/

namespace Effective.EnforceMeasured

/-- What answers a park: `stop`, `add n` more units (`add 0` is a zero grant, which refuses as
    `stop` does), or `other`, a value that is no grant. The durable handler decodes an answer as
    a `Grant` before the trip reads it, so there `other` is a decoding error; `trip_at` hands the
    trip the value as it is. -/
inductive Grant
  | stop
  | add (n : ℕ)
  | other
  deriving DecidableEq, Repr

/-- The trip's outcome. `parked` carries the trip the park's name ends in. -/
inductive Outcome
  | cleared (granted trips : ℕ)
  | parked (trip : ℕ)
  | refused (spent ceiling : ℕ)
  deriving DecidableEq, Repr

/-- `_trip`, from `granted` units and `trips` trips so far, with `gs` the answers to the trips
    from `trips` on. While the spend has reached `limit + granted`: refuse under `fail`; park
    where no answer is delivered; refuse at a `stop`, a zero grant, or no grant; and otherwise
    add the grant and read the next trip's answer. -/
def enforce (limit meter : ℕ) (fail : Bool) : ℕ → ℕ → List Grant → Outcome
  | granted, trips, gs =>
    if meter < limit + granted then Outcome.cleared granted trips
    else
      match fail, gs with
      | true, _ => Outcome.refused meter (limit + granted)
      | false, [] => Outcome.parked trips
      | false, Grant.stop :: _ => Outcome.refused meter (limit + granted)
      | false, Grant.other :: _ => Outcome.refused meter (limit + granted)
      | false, Grant.add 0 :: _ => Outcome.refused meter (limit + granted)
      | false, Grant.add (n + 1) :: rest =>
        enforce limit meter fail (granted + (n + 1)) (trips + 1) rest

/-- `enforce_measured`: the trip where the budget has an overall ceiling, and cleared as it
    stands where it has none. -/
def enforceMeasured (limit : Option ℕ) (meter : ℕ) (fail : Bool) (granted trips : ℕ)
    (gs : List Grant) : Outcome :=
  match limit with
  | none => Outcome.cleared granted trips
  | some l => enforce l meter fail granted trips gs

/-! ## Trip theorems -/

variable (limit meter granted trips : ℕ)

/-- A spend under the ceiling clears and consults no answer. -/
theorem under_ceiling_clears (fail : Bool) (gs : List Grant) (h : meter < limit + granted) :
    enforce limit meter fail granted trips gs = Outcome.cleared granted trips := by
  unfold enforce; simp [h]

/-- With no overall ceiling, every spend clears. -/
theorem no_ceiling_clears (fail : Bool) (gs : List Grant) :
    enforceMeasured none meter fail granted trips gs = Outcome.cleared granted trips := rfl

/-- Under `on_exhaust="fail"`, a spend at the ceiling refuses whatever answers are delivered.
    `enforceBad` below consults them first. -/
theorem fail_refuses_before_grants (gs : List Grant) (h : limit + granted ≤ meter) :
    enforce limit meter true granted trips gs = Outcome.refused meter (limit + granted) := by
  unfold enforce; simp [Nat.not_lt.2 h]

/-- A spend at the ceiling with no answer parks at the current trip. -/
theorem park_when_no_grant (h : limit + granted ≤ meter) :
    enforce limit meter false granted trips [] = Outcome.parked trips := by
  unfold enforce; simp [Nat.not_lt.2 h]

/-- An answer that adds nothing: `stop`, a zero grant, or no grant. -/
def Grant.addsNothing : Grant → Bool
  | .add (_ + 1) => false
  | _ => true

/-- An answer that adds nothing refuses: to park again would ask the same question forever. -/
theorem refuses_at_an_answer_that_adds_nothing (g : Grant) (rest : List Grant)
    (hg : g.addsNothing = true) (h : limit + granted ≤ meter) :
    enforce limit meter false granted trips (g :: rest)
      = Outcome.refused meter (limit + granted) := by
  unfold enforce
  match g with
  | .stop => simp [Nat.not_lt.2 h]
  | .other => simp [Nat.not_lt.2 h]
  | .add 0 => simp [Nat.not_lt.2 h]
  | .add (n + 1) => simp [Grant.addsNothing] at hg

/-- A positive grant raises the ceiling and reads the next trip's answer. -/
theorem positive_grant_advances (n : ℕ) (rest : List Grant) (h : limit + granted ≤ meter) :
    enforce limit meter false granted trips (Grant.add (n + 1) :: rest)
      = enforce limit meter false (granted + (n + 1)) (trips + 1) rest := by
  rw [enforce]; simp [Nat.not_lt.2 h]

/-- The units a list of answers adds. -/
def total : List Grant → ℕ
  | [] => 0
  | .add n :: gs => n + total gs
  | _ :: gs => total gs

/-- **A cleared trip.** The spend is under the raised ceiling, and what the trip granted is the
    sum of the answers it consumed, so granted and undelivered units together are unchanged. -/
theorem cleared_grants_what_it_consumed (fail : Bool) (gs : List Grant) :
    ∀ {granted trips granted' trips' : ℕ},
      enforce limit meter fail granted trips gs = Outcome.cleared granted' trips' →
      meter < limit + granted' ∧ trips ≤ trips' ∧
        granted' + total (gs.drop (trips' - trips)) = granted + total gs := by
  induction gs with
  | nil =>
    intro granted trips granted' trips' h
    unfold enforce at h
    split at h
    · cases h; simp_all
    · cases fail <;> simp at h
  | cons g gs ih =>
    intro granted trips granted' trips' h
    unfold enforce at h
    split at h
    · cases h; simp_all
    · match fail, g with
      | true, _ => simp at h
      | false, .stop => simp at h
      | false, .other => simp at h
      | false, .add 0 => simp at h
      | false, .add (n + 1) =>
        obtain ⟨hlt, hle, hsum⟩ := ih h
        refine ⟨hlt, by omega, ?_⟩
        have : trips' - trips = (trips' - (trips + 1)) + 1 := by omega
        rw [this, List.drop_succ_cons, hsum, total]
        omega

/-- **Later answers change no cleared trip.** A trip that clears on the answers delivered so far
    clears alike once more are delivered, so a replay over every delivered answer admits the calls
    the run admitted. -/
theorem enforce_more_answers (fail : Bool) (gs more : List Grant) :
    ∀ {granted trips granted' trips' : ℕ},
      enforce limit meter fail granted trips gs = Outcome.cleared granted' trips' →
      enforce limit meter fail granted trips (gs ++ more) = Outcome.cleared granted' trips' := by
  induction gs with
  | nil =>
    intro granted trips granted' trips' h
    unfold enforce at h
    split at h
    · rename_i hlt; cases h; exact under_ceiling_clears _ _ _ _ _ _ hlt
    · cases fail <;> simp at h
  | cons g gs ih =>
    intro granted trips granted' trips' h
    unfold enforce at h
    split at h
    · rename_i hlt; cases h; exact under_ceiling_clears _ _ _ _ _ _ hlt
    · rename_i over
      match fail, g with
      | true, _ => simp at h
      | false, .stop => simp at h
      | false, .other => simp at h
      | false, .add 0 => simp at h
      | false, .add (n + 1) =>
        rw [List.cons_append, positive_grant_advances _ _ _ _ _ _ (by omega)]
        exact ih h

/-- **A trip resumes.** Once a trip has cleared, checking a larger spend from what it carried,
    against the answers it did not consume, is the same as checking that spend from the start
    against every answer. -/
theorem enforce_resumes {meter' : ℕ} (hm : meter ≤ meter') (fail : Bool) (gs : List Grant) :
    ∀ {granted trips granted' trips' : ℕ},
      enforce limit meter fail granted trips gs = Outcome.cleared granted' trips' →
      enforce limit meter' fail granted trips gs
        = enforce limit meter' fail granted' trips' (gs.drop (trips' - trips)) := by
  induction gs with
  | nil =>
    intro granted trips granted' trips' h
    unfold enforce at h
    split at h
    · cases h; simp
    · cases fail <;> simp at h
  | cons g gs ih =>
    intro granted trips granted' trips' h
    have h₀ := h
    unfold enforce at h
    split at h
    · cases h; simp
    · rename_i over
      match fail, g with
      | true, _ => simp at h
      | false, .stop => simp at h
      | false, .other => simp at h
      | false, .add 0 => simp at h
      | false, .add (n + 1) =>
        have hle := (cleared_grants_what_it_consumed limit meter false gs h).2.1
        have hd : trips' - trips = (trips' - (trips + 1)) + 1 := by omega
        rw [hd, List.drop_succ_cons, ← ih h,
          positive_grant_advances _ _ _ _ _ _ (by omega)]

/-! ## The run-level overshoot bound

The preceding theorems describe one trip. This section bounds the spend of a whole run, which a
pytest test samples. A run is a list of call costs. `runSpend` admits each while the spend is under
a fixed ceiling, as a branch does under its share; `tripRun` admits each by the trip, whose grants
raise the ceiling as they are consumed. Either stops at the first call it does not admit. The spend
can overshoot by *one* call, and only by as much as that call cost:

    spend ≤ ceiling + c_max        with `ceiling := limit + Σ grants`

Overshoot is unavoidable: the meter can only be read *before* a call, and a call's true cost is
known only *after* it. The excess is bounded by a single call's cost and does not accumulate, so a
ceiling plus a known worst-case call price is a guarantee, and it is what a grantor decides against
at a park. -/

/-- One run: fold call `costs` into `spent`, admitting a call only while under `ceiling`, and
    stopping at the first call the gate rejects (structurally recursive, so it cannot diverge). -/
def runSpend (ceiling : ℕ) : ℕ → List ℕ → ℕ
  | spent, [] => spent
  | spent, c :: cs => if spent < ceiling then runSpend ceiling (spent + c) cs else spent

/-- **The run-level overshoot bound.** If every call costs at most `cmax` and the run starts
    within `ceiling + cmax`, it ends within `ceiling + cmax` — the excess never accumulates
    across calls, however many the run makes.

    The induction is on the call list, and the step is the whole argument: a call is admitted only
    when `spent < ceiling`, so the post-call spend is at most `(ceiling - 1) + cmax`. -/
theorem run_overshoot_bound (ceiling cmax : ℕ) :
    ∀ (spent : ℕ) (costs : List ℕ), spent ≤ ceiling + cmax → (∀ c ∈ costs, c ≤ cmax) →
      runSpend ceiling spent costs ≤ ceiling + cmax
  | spent, [], h, _ => by simpa [runSpend] using h
  | spent, c :: cs, h, hc => by
    rw [runSpend]
    split
    · rename_i hlt
      have hcm : c ≤ cmax := hc c (List.mem_cons_self ..)
      exact run_overshoot_bound ceiling cmax (spent + c) cs (by omega)
        (fun x hx => hc x (List.mem_cons_of_mem _ hx))
    · exact h

/-- A run under the trip itself: each call is made once the trip clears, the trip's accrual and the
    answers it did not consume carry to the next, and the run stops where the trip does not
    clear. -/
def tripRun (limit : ℕ) (fail : Bool) : ℕ → ℕ → ℕ → List Grant → List ℕ → ℕ
  | spent, _, _, _, [] => spent
  | spent, granted, trips, gs, c :: cs =>
    match enforce limit spent fail granted trips gs with
    | .cleared granted' trips' =>
      tripRun limit fail (spent + c) granted' trips' (gs.drop (trips' - trips)) cs
    | _ => spent

theorem tripRun_bound (limit cmax : ℕ) (fail : Bool) :
    ∀ (costs : List ℕ) (spent granted trips : ℕ) (gs : List Grant),
      spent ≤ limit + (granted + total gs) + cmax → (∀ c ∈ costs, c ≤ cmax) →
      tripRun limit fail spent granted trips gs costs ≤ limit + (granted + total gs) + cmax
  | [], spent, granted, trips, gs, h, _ => by simpa [tripRun] using h
  | c :: cs, spent, granted, trips, gs, h, hc => by
    rw [tripRun]
    split
    · rename_i granted' trips' hcl
      obtain ⟨hlt, -, hsum⟩ := cleared_grants_what_it_consumed limit spent fail gs hcl
      have hcm : c ≤ cmax := hc c (List.mem_cons_self ..)
      rw [← hsum]
      exact tripRun_bound limit cmax fail cs _ _ _ _ (by omega)
        (fun x hx => hc x (List.mem_cons_of_mem _ hx))
    · exact h

/-- The bound as an operator states it: a run from zero spend, over a fixed list of answers, ends at
    most one worst-case call past its limit and what those answers grant. -/
theorem run_bounded_by_limit_grants_and_one_call (limit cmax : ℕ) (fail : Bool)
    (gs : List Grant) (costs : List ℕ) (hc : ∀ c ∈ costs, c ≤ cmax) :
    tripRun limit fail 0 0 0 gs costs ≤ limit + total gs + cmax := by
  simpa using tripRun_bound limit cmax fail costs 0 0 0 gs (Nat.zero_le _) hc

/-- **The bound is tight to one unit.** For every positive ceiling and every call cost, a run at
    `ceiling - 1` is admitted one more call of cost `cmax` and ends at `(ceiling - 1) + cmax`, one
    unit below the bound. The strict gate keeps that unit. -/
theorem run_overshoot_is_tight (ceiling cmax : ℕ) (h : 0 < ceiling) :
    runSpend ceiling (ceiling - 1) [cmax] = ceiling - 1 + cmax := by
  have hlt : ceiling - 1 < ceiling := by omega
  simp [runSpend, hlt]

/-- The instance the bound was first checked on: a ceiling of 3, a spend of 2, a call of 5. -/
example : runSpend 3 2 [5] = 7 := run_overshoot_is_tight 3 5 (by decide)

/-! ## A gather's shares

A gather or race of `n` branches gives each an equal share of the room its frame had left when it
began (`govern.Share`), and each branch runs the trip above against its own spend and its share.
In `ℕ` a share is a whole `s` with `n * s ≤ room`; the Python's shares are real (`A-money`). Each
branch overshoots its share by at most one call, so the gather's spend is within the room plus one
worst-case call per branch. The model is a flat gather whose branches make sequential calls. A
nested gather splits a branch's share again, and each of its branches can take one call past its
own share, so a structure overshoots by up to one call for every branch it holds, nested branches
included: the deeper the fan-out, the wider the overshoot. That recursive bound is not proved
here. -/

/-- Each of `branches` runs under a share of `s`, so together they spend at most
    `length * (s + cmax)`. -/
theorem gather_bounded_by_shares (s cmax : ℕ) :
    ∀ (branches : List (List ℕ)), (∀ b ∈ branches, ∀ c ∈ b, c ≤ cmax) →
      (branches.map (runSpend s 0)).sum ≤ branches.length * (s + cmax)
  | [], _ => by simp
  | b :: bs, hb => by
    have hone : runSpend s 0 b ≤ s + cmax :=
      run_overshoot_bound s cmax 0 b (Nat.zero_le _) (hb b (List.mem_cons_self ..))
    have hrest := gather_bounded_by_shares s cmax bs (fun x hx => hb x (List.mem_cons_of_mem _ hx))
    rw [List.map_cons, List.sum_cons, List.length_cons, Nat.succ_mul, Nat.add_comm _ (s + cmax)]
    exact Nat.add_le_add hone hrest

/-- **The gather-level bound.** Shares that fit the room keep a gather's spend within the room
    plus one worst-case call per branch. -/
theorem gather_within_room_and_one_call_per_branch (room s cmax : ℕ) (branches : List (List ℕ))
    (hs : branches.length * s ≤ room) (hc : ∀ b ∈ branches, ∀ c ∈ b, c ≤ cmax) :
    (branches.map (runSpend s 0)).sum ≤ room + branches.length * cmax := by
  have h := gather_bounded_by_shares s cmax branches hc
  rw [Nat.mul_add] at h
  exact Nat.le_trans h (Nat.add_le_add_right hs _)

/-! ## Counterexamples -/

/-- A trip that consults answers first and never `fail`, so a fail-mode run spends a grant where
    it should refuse. -/
def enforceBad (limit meter granted trips : ℕ) (gs : List Grant) : Outcome :=
  enforce limit meter false granted trips gs

/-- Consulting answers first decides differently: a fail-mode run at its ceiling with a grant
    delivered refuses, where `enforceBad` clears. -/
theorem enforceBad_diverges :
    ∃ (limit meter : ℕ) (gs : List Grant),
      enforce limit meter true 0 0 gs ≠ enforceBad limit meter 0 0 gs :=
  ⟨3, 3, [Grant.add 5], by decide⟩

/-- A driver that carries what its trips granted and not how many there were reads the first
    answer again at its next trip, and counts it twice: a run under a limit of 3 that a grant of 5
    cleared at 4 parks at trip 1 once it has spent 9, where this driver clears. -/
theorem restart_counts_a_grant_twice :
    ∃ (limit meter meter' : ℕ) (gs : List Grant) (granted' trips' : ℕ),
      enforce limit meter false 0 0 gs = Outcome.cleared granted' trips' ∧
        enforce limit meter' false granted' trips' (gs.drop trips') = Outcome.parked 1 ∧
        enforce limit meter' false granted' 0 gs = Outcome.cleared 10 1 :=
  ⟨3, 4, 9, [Grant.add 5], 5, 1, by decide, by decide, by decide⟩

/-- A trip that takes an answer that is no grant for an undelivered one parks at a name already
    answered, where the trip refuses. -/
theorem a_non_grant_answers_the_park :
    enforce 3 3 false 0 0 [Grant.other] ≠ enforce 3 3 false 0 0 [] := by decide

/-! ## Conformance vectors

Each row is `(limit, meter, fail, granted, trips, grants) ↦ outcome`, checked against the model by
`decide`. `formal/enforce_vectors.json` is the table the Python conformance test
(`tests/test_enforce_measured_conformance.py`) runs through the trip's two drivers. -/

/-- Inputs to one conformance row. `grants` answers the trips from `trips` on. -/
structure Vec where
  limit : Option ℕ
  meter : ℕ
  fail : Bool
  grants : List Grant
  granted : ℕ := 0
  trips : ℕ := 0
  deriving Repr

/-- The canonical rows: one per decision-table arm, plus the adversarial and boundary cases. -/
def conformanceVectors : List (Vec × Outcome) :=
  [ -- under the ceiling: cleared with no trip
    (⟨some 3, 2, false, [], 0, 0⟩, .cleared 0 0),
    (⟨some 3, 2, true, [], 0, 0⟩, .cleared 0 0),
    -- under the ceiling, a delivered answer is not consulted
    (⟨some 3, 2, false, [.stop], 0, 0⟩, .cleared 0 0),
    -- no overall ceiling: cleared as it stands, whatever was spent
    (⟨none, 9, false, [], 0, 0⟩, .cleared 0 0),
    (⟨none, 9, true, [], 0, 0⟩, .cleared 0 0),
    (⟨none, 9, false, [.add 1], 4, 2⟩, .cleared 4 2),
    -- at and over the ceiling, park-mode, no grant: parks at trip 0
    (⟨some 3, 3, false, [], 0, 0⟩, .parked 0),
    (⟨some 3, 5, false, [], 0, 0⟩, .parked 0),
    -- fail-first: refuses at the ceiling before consulting grants
    (⟨some 3, 3, true, [.add 5], 0, 0⟩, .refused 3 3),
    (⟨some 3, 5, true, [], 0, 0⟩, .refused 5 3),
    -- an answer that adds nothing refuses
    (⟨some 3, 3, false, [.stop], 0, 0⟩, .refused 3 3),
    (⟨some 3, 3, false, [.add 0], 0, 0⟩, .refused 3 3),
    (⟨some 3, 3, false, [.other], 0, 0⟩, .refused 3 3),
    -- a positive grant refills and clears (trip advanced to 1)
    (⟨some 3, 3, false, [.add 5], 0, 0⟩, .cleared 5 1),
    -- a positive grant that is insufficient re-parks at the next trip
    (⟨some 3, 5, false, [.add 1], 0, 0⟩, .parked 1),
    -- one that reaches the spend exactly is insufficient too: a spend at the ceiling trips
    (⟨some 3, 5, false, [.add 2], 0, 0⟩, .parked 1),
    -- two grants: the first refills but is still over, the second clears
    (⟨some 3, 5, false, [.add 1, .add 2], 0, 0⟩, .cleared 3 2),
    (⟨some 3, 5, false, [.add 3], 0, 0⟩, .cleared 3 1),
    -- a refusal after a refill names the raised ceiling
    (⟨some 3, 9, false, [.add 5, .stop], 0, 0⟩, .refused 9 8),
    (⟨some 3, 9, false, [.add 5, .other], 0, 0⟩, .refused 9 8),
    -- from an earlier trip's accrual: its grant counts, and its name is not asked again
    (⟨some 3, 7, false, [], 5, 1⟩, .cleared 5 1),
    (⟨some 3, 9, false, [], 5, 1⟩, .parked 1),
    (⟨some 3, 9, false, [.add 5], 5, 1⟩, .cleared 10 2),
    (⟨some 3, 9, false, [.stop], 5, 1⟩, .refused 9 8),
    (⟨some 3, 9, true, [.add 5], 5, 1⟩, .refused 9 8) ]

/-- Every conformance vector holds against the model. -/
theorem conformance_vectors_hold :
    ∀ vo ∈ conformanceVectors, enforceMeasured vo.1.limit vo.1.meter vo.1.fail vo.1.granted
      vo.1.trips vo.1.grants = vo.2 := by
  decide

/-! ## Trust check -/

#check @enforceMeasured
#print axioms under_ceiling_clears
#print axioms no_ceiling_clears
#print axioms fail_refuses_before_grants
#print axioms park_when_no_grant
#print axioms refuses_at_an_answer_that_adds_nothing
#print axioms positive_grant_advances
#print axioms cleared_grants_what_it_consumed
#print axioms enforce_more_answers
#print axioms enforce_resumes
#print axioms run_overshoot_bound
#print axioms run_bounded_by_limit_grants_and_one_call
#print axioms run_overshoot_is_tight
#print axioms gather_bounded_by_shares
#print axioms gather_within_room_and_one_call_per_branch
#print axioms enforceBad_diverges
#print axioms restart_counts_a_grant_twice
#print axioms a_non_grant_answers_the_park
#print axioms conformance_vectors_hold

end Effective.EnforceMeasured
