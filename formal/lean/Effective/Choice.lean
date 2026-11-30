import Mathlib.Data.List.Sort

/-!
# Effective: a race's choice

This file models `decide` (`src/effective/choice.py`), the rule every interpreter applies to a
race's batch, and the loop of `Racing.read` over batches (`src/effective/handlers/base.py`), and
defines the inputs that `ChoiceVectors.lean` evaluates for the conformance test
(`tests/test_choice_conformance.py`).

A race reads its branches' completions in batches. `decide` is handed the successes of the
batches already read (`earlier`), this batch's successes and losses, how many branches are in no
batch yet, and whether the deadline has arrived. It tries three rows in order:

| after the batch                                     | the choice                               |
|-----------------------------------------------------|------------------------------------------|
| `want ≤ earlier.length + succeeded.length`          | winners: every earlier success, then the |
|                                                     | first `want - earlier.length` of the     |
|                                                     | batch's successes in index order, the    |
|                                                     | subtraction truncated at zero            |
| the deadline has arrived                            | timeout                                  |
| no branch is running                                | impossible                               |
| otherwise                                           | none: the race waits for another batch   |

When the earlier successes number at most `want`, a choice of winners holds exactly `want`.

What is proved:

| the law                                              | the theorems                             |
|------------------------------------------------------|------------------------------------------|
| the rows, in order                                   | `decide_winners`, `decide_timeout`,      |
|                                                      | `decide_impossible`, and `decide_waits`  |
| a choice other than winners is short of `want`       | `shortUnlessWinners`                     |
| an earlier success is never dropped                  | `earlierKept`                            |
| a success of the batch is chosen before every higher | `lowestOfBatch`                          |
| one                                                  |                                          |
| `want` winners, while the earlier successes number   | `exactlyWanted`                          |
| at most `want`                                       |                                          |
| the winners are the earlier successes and then the   | `earlierThenLeast`                       |
| batch's least, up to `want`                          |                                          |
| the order of each input list is forgotten            | `decide_ignores_order`                   |
| over batches, the `want` least successes by batch,   | `run_winners_least`                      |
| then by index within a batch                         |                                          |

`earlierKept`, `lowestOfBatch`, `exactlyWanted`, `earlierThenLeast`, and `shortUnlessWinners` are
invariants of `formal/quint/race_choice.qnt` too, under those names, of the choice a race saves
against what it read. `formal/correspondence/race-choice.md` sets out where the two differ.

A branch index is a natural number, and a branch ends once, so the race's successes hold no
duplicate. The laws need that only where they say so (`lowestOfBatch`'s disjointness).
Determinism needs no theorem: `decide` is a Lean function.

`decide` models the choice rule on batches already classified into successes and losses. `run`
models its repeated application, carrying each undecided batch's successes forward until it
returns a choice. Its correspondence with `Racing.read` assumes that the read publishes the
choice it computes. Outside the model are:

- the classification of a slot: a value succeeds, a refusal loses, and any other error is a
  programming error, which keeps a timeout or impossible choice from being published
  (`race_errors`), while a choice of none leaves the race waiting as before;
- a success's completion time: one that lands at or after the deadline loses and counts as the
  deadline's arrival (`Racing.in_time`);
- an enclosing race whose choice stops this one, and a choice already published;
- which branch ends in which batch, which is the interpreter's (a thread's timing, or a recorded
  choice served on replay).

The race's errors across retries are `formal/quint/race_errors.qnt`'s, and the admission of a loser
after the choice `race_stop.qnt`'s.
-/

namespace Effective.Race

/-- Ascending order of branch indices, as Python's `sorted`. -/
def sort (l : List ℕ) : List ℕ := l.insertionSort (· ≤ ·)

theorem sort_pairwise (l : List ℕ) : (sort l).Pairwise (· ≤ ·) :=
  List.pairwise_insertionSort _ l

theorem sort_perm (l : List ℕ) : (sort l).Perm l := List.perm_insertionSort _ l

theorem length_sort (l : List ℕ) : (sort l).length = l.length := List.length_insertionSort _ l

theorem mem_sort {x : ℕ} {l : List ℕ} : x ∈ sort l ↔ x ∈ l := List.mem_insertionSort _

/-- Sorting forgets the order it was handed. -/
theorem sort_eq_of_perm {l₁ l₂ : List ℕ} (h : l₁.Perm l₂) : sort l₁ = sort l₂ :=
  List.Perm.eq_of_pairwise' (sort_pairwise _) (sort_pairwise _)
    ((sort_perm _).trans (h.trans (sort_perm _).symm))

/-- How a race ended its choice: `Choice.kind`. -/
inductive Kind
  | winners
  | timeout
  | impossible
  deriving DecidableEq, Repr

/-- The choice as it is stored: its kind, the winners' indices, and the batch that decided it.
    Mirrors `choice.Choice`. -/
structure Choice where
  kind : Kind
  winners : List ℕ
  batch : List ℕ
  deriving DecidableEq, Repr

/-- The choice after one batch, or `none` while the race must wait for another: `choice.decide`,
    line for line. -/
def decide (want : ℕ) (earlier succeeded failed : List ℕ) (running : ℕ) (expired : Bool) :
    Option Choice :=
  let e := sort earlier
  let w := sort succeeded
  let batch := sort (w ++ failed)
  if want ≤ e.length + w.length then
    some ⟨.winners, sort (e ++ w.take (want - e.length)), batch⟩
  else if expired then some ⟨.timeout, [], batch⟩
  else if running = 0 then some ⟨.impossible, [], batch⟩
  else none

/-! ## The rows, in order -/

/-- Enough successes answer the race, whatever the deadline and the running branches. -/
theorem decide_winners {want running : ℕ} {earlier succeeded failed : List ℕ} {expired : Bool}
    (h : want ≤ earlier.length + succeeded.length) :
    decide want earlier succeeded failed running expired =
      some ⟨.winners, sort (sort earlier ++ (sort succeeded).take (want - earlier.length)),
        sort (succeeded ++ failed)⟩ := by
  have hb : sort (sort succeeded ++ failed) = sort (succeeded ++ failed) :=
    sort_eq_of_perm ((sort_perm _).append_right _)
  simp [decide, length_sort, h, hb]

/-- Short of `want`, a deadline that has arrived answers `timeout`. -/
theorem decide_timeout {want running : ℕ} {earlier succeeded failed : List ℕ}
    (h : earlier.length + succeeded.length < want) :
    decide want earlier succeeded failed running true =
      some ⟨.timeout, [], sort (succeeded ++ failed)⟩ := by
  have hb : sort (sort succeeded ++ failed) = sort (succeeded ++ failed) :=
    sort_eq_of_perm ((sort_perm _).append_right _)
  simp [decide, length_sort, Nat.not_le.2 h, hb]

/-- Short of `want` before the deadline, a race with no branch running answers `impossible`. -/
theorem decide_impossible {want : ℕ} {earlier succeeded failed : List ℕ}
    (h : earlier.length + succeeded.length < want) :
    decide want earlier succeeded failed 0 false =
      some ⟨.impossible, [], sort (succeeded ++ failed)⟩ := by
  have hb : sort (sort succeeded ++ failed) = sort (succeeded ++ failed) :=
    sort_eq_of_perm ((sort_perm _).append_right _)
  simp [decide, length_sort, Nat.not_le.2 h, hb]

/-- Otherwise the race waits for another batch. -/
theorem decide_waits {want running : ℕ} {earlier succeeded failed : List ℕ}
    (h : earlier.length + succeeded.length < want) (hr : running ≠ 0) :
    decide want earlier succeeded failed running false = none := by
  simp [decide, length_sort, Nat.not_le.2 h, hr]

/-- A choice other than winners leaves the race short of `want`. -/
theorem shortUnlessWinners {want running : ℕ} {earlier succeeded failed : List ℕ}
    {expired : Bool} {c : Choice}
    (h : decide want earlier succeeded failed running expired = some c)
    (hk : c.kind ≠ .winners) : earlier.length + succeeded.length < want := by
  refine Nat.lt_of_not_le fun hw => hk ?_
  rw [decide_winners hw] at h
  cases h
  rfl

/-! ## The winners -/

/-- The winners row's choice, from any choice of kind winners. -/
theorem earlierThenLeast {want running : ℕ} {earlier succeeded failed : List ℕ}
    {expired : Bool} {c : Choice}
    (h : decide want earlier succeeded failed running expired = some c)
    (hk : c.kind = .winners) :
    want ≤ earlier.length + succeeded.length ∧
      c.winners = sort (sort earlier ++ (sort succeeded).take (want - earlier.length)) := by
  by_cases hw : want ≤ earlier.length + succeeded.length
  · rw [decide_winners hw] at h
    cases h
    exact ⟨hw, rfl⟩
  · exfalso
    simp only [decide, length_sort, hw, ite_false] at h
    split_ifs at h <;> (cases h; cases hk)

/-- An earlier success is never dropped: the race's winners include every one. -/
theorem earlierKept {want running : ℕ} {earlier succeeded failed : List ℕ}
    {expired : Bool} {c : Choice}
    (h : decide want earlier succeeded failed running expired = some c)
    (hk : c.kind = .winners) : ∀ x ∈ earlier, x ∈ c.winners := by
  intro x hx
  rw [(earlierThenLeast h hk).2, mem_sort, List.mem_append, mem_sort]
  exact Or.inl hx

/-- `want` winners, while the earlier successes number at most `want`. The race reads a batch only
    while it is undecided, so its earlier successes number fewer. -/
theorem exactlyWanted {want running : ℕ} {earlier succeeded failed : List ℕ}
    {expired : Bool} {c : Choice}
    (h : decide want earlier succeeded failed running expired = some c)
    (hk : c.kind = .winners) (he : earlier.length ≤ want) : c.winners.length = want := by
  obtain ⟨hw, hc⟩ := earlierThenLeast h hk
  rw [hc, length_sort, List.length_append, length_sort, List.length_take, length_sort]
  omega

/-- A success of the batch is chosen before every higher one: of two successes of the batch, one
    chosen and one not, the chosen has the lower index. -/
theorem lowestOfBatch {want running : ℕ} {earlier succeeded failed : List ℕ}
    {expired : Bool} {c : Choice} {x y : ℕ}
    (h : decide want earlier succeeded failed running expired = some c)
    (hk : c.kind = .winners) (hd : ∀ z ∈ succeeded, z ∉ earlier)
    (hx : x ∈ succeeded) (hxw : x ∈ c.winners) (hy : y ∈ succeeded) (hyw : y ∉ c.winners) :
    x ≤ y := by
  obtain ⟨-, hc⟩ := earlierThenLeast h hk
  set n := want - earlier.length
  have hsplit := List.take_append_drop n (sort succeeded)
  have hpw := sort_pairwise succeeded
  rw [← hsplit, List.pairwise_append] at hpw
  rw [hc, mem_sort, List.mem_append, mem_sort] at hxw hyw
  have hxt : x ∈ (sort succeeded).take n := hxw.resolve_left (hd x hx)
  have hyd : y ∈ (sort succeeded).drop n := by
    have : y ∈ sort succeeded := mem_sort.2 hy
    rw [← hsplit, List.mem_append] at this
    exact this.resolve_left fun ht => hyw (Or.inr ht)
  exact hpw.2.2 x hxt y hyd

/-! ## The input's order -/

/-- The choice forgets the order of each list it is handed. -/
theorem decide_ignores_order {want running : ℕ} {expired : Bool}
    {earlier earlier' succeeded succeeded' failed failed' : List ℕ}
    (he : earlier.Perm earlier') (hs : succeeded.Perm succeeded') (hf : failed.Perm failed') :
    decide want earlier succeeded failed running expired =
      decide want earlier' succeeded' failed' running expired := by
  have hb : sort (sort succeeded' ++ failed) = sort (sort succeeded' ++ failed') :=
    sort_eq_of_perm (List.Perm.append_left _ hf)
  simp only [decide, sort_eq_of_perm he, sort_eq_of_perm hs, hb]

/-! ## Over batches -/

/-- One batch as the race reads it: its successes and losses, how many branches are in no batch
    yet, and whether the deadline has arrived. -/
structure Batch where
  succeeded : List ℕ
  failed : List ℕ
  running : ℕ
  expired : Bool
  deriving DecidableEq, Repr

/-- A race reads its batches in turn until one decides, carrying each undecided batch's successes
    into `earlier` (`Racing.read`'s `earlier += won`). -/
def run (want : ℕ) : List ℕ → List Batch → Option Choice
  | _, [] => none
  | earlier, b :: bs =>
    match decide want earlier b.succeeded b.failed b.running b.expired with
    | some c => some c
    | none => run want (earlier ++ b.succeeded) bs

/-- The successes in the order the race reads them: by batch, then by index within one. -/
def successes (bs : List Batch) : List ℕ := bs.flatMap fun b => sort b.succeeded

theorem successes_cons (b : Batch) (bs : List Batch) :
    successes (b :: bs) = sort b.succeeded ++ successes bs := by
  simp [successes]

/-- If the requested length includes the whole prefix, permuting that prefix leaves the sorted
    result unchanged. -/
theorem sort_take_of_perm {n : ℕ} {a a' r : List ℕ} (ha : a.Perm a') (hn : a.length ≤ n) :
    sort ((a ++ r).take n) = sort ((a' ++ r).take n) := by
  have hn' : a'.length ≤ n := ha.length_eq ▸ hn
  rw [List.take_append, List.take_append,
    List.take_of_length_le hn, List.take_of_length_le hn', ha.length_eq]
  exact sort_eq_of_perm (ha.append_right _)

theorem run_winners_least_from {want : ℕ} {c : Choice} :
    ∀ (earlier : List ℕ) (bs : List Batch), earlier.length ≤ want →
      run want earlier bs = some c → c.kind = .winners →
      c.winners = sort ((earlier ++ successes bs).take want)
  | _, [], _, h, _ => by simp [run] at h
  | earlier, b :: bs, he, h, hk => by
    simp only [run] at h
    split at h
    · rename_i c' hd
      cases h
      obtain ⟨hw, hc⟩ := earlierThenLeast hd hk
      rw [hc, successes_cons, List.take_append,
        List.take_of_length_le he, List.take_append, length_sort,
        show want - earlier.length - b.succeeded.length = 0 by omega, List.take_zero,
        List.append_nil]
      exact sort_eq_of_perm ((sort_perm _).append_right _)
    · rename_i hd
      have hs : earlier.length + b.succeeded.length < want := by
        by_contra hw
        rw [decide_winners (Nat.le_of_not_lt hw)] at hd
        cases hd
      have hl : (earlier ++ b.succeeded).length ≤ want := by
        rw [List.length_append]; omega
      rw [run_winners_least_from _ bs hl h hk, successes_cons, ← List.append_assoc]
      exact sort_take_of_perm ((sort_perm _).symm.append_left _) hl

/-- A race whose batches end in winners chooses the `want` least successes, ordered by batch and
    then by index within a batch: a success of an earlier batch is chosen before every success of
    a later one, whatever its index. -/
theorem run_winners_least {want : ℕ} {bs : List Batch} {c : Choice}
    (h : run want [] bs = some c) (hk : c.kind = .winners) :
    c.winners = sort ((successes bs).take want) :=
  run_winners_least_from [] bs (Nat.zero_le _) h hk

/-! ## Conformance vectors

The vectors are the model evaluated on small inputs, printed by `lake exe choice_vectors`
(`ChoiceVectors.lean`). Each list is printed in descending order; the test also hands `decide`
every permutation of a call's earlier and successful branches, which the model answers alike
(`decide_ignores_order`). A reading begins with the empty batch the race reads before it starts a
branch (`Racing.before_any_branch`). Every success in a reading lands before the deadline. -/

/-- One call of `decide`: its inputs. -/
structure Call where
  want : ℕ
  earlier : List ℕ
  succeeded : List ℕ
  failed : List ℕ
  running : ℕ
  expired : Bool
  deriving Repr

/-- Where a branch stands before a call: an earlier success, a success or loss of this batch, or
    in no batch. -/
inductive Place
  | earlier
  | succeeded
  | failed
  | absent
  deriving DecidableEq, Repr

/-- Every list of three items drawn from `xs`. -/
def triples {α : Type} (xs : List α) : List (List α) := do
  let a ← xs; let b ← xs; let c ← xs; pure [a, b, c]

def placed (ps : List Place) (p : Place) : List ℕ :=
  ((List.range ps.length).filter fun i => ps[i]? = some p).reverse

/-- Every placement of three branches, `want` from 0 to 3, a running count of 0 or 2, and either
    reading of the deadline. -/
def calls : List Call := do
  let ps ← triples [Place.earlier, .succeeded, .failed, .absent]
  let want ← List.range 4
  let running ← [0, 2]
  let expired ← [false, true]
  pure ⟨want, placed ps .earlier, placed ps .succeeded, placed ps .failed, running, expired⟩

/-- How a branch of a race of three ends: a success or a loss, in the first batch or the
    second. -/
structure Outcome where
  won : Bool
  second : Bool
  deriving Repr

/-- A sequence of batches for the read loop. -/
structure Reading where
  want : ℕ
  branches : ℕ
  batches : List Batch
  deriving Repr

/-- When a reading's deadline arrives. -/
inductive Deadline
  | never
  | atSecond
  | betweenBatches
  | beforeStart
  deriving DecidableEq, Repr

/-- The batches a race reads as its branches end: the empty read before any branch starts, the
    branches that end first, an empty wake on the deadline when it falls between, and the rest.
    Each carries the branches it leaves running and whether the deadline has arrived. -/
def batchesOf (es : List Outcome) (d : Deadline) : List Batch :=
  let idx (second won : Bool) : List ℕ :=
    ((List.range es.length).filter fun i =>
      match es[i]? with
      | some e => e.second == second && e.won == won
      | none => false).reverse
  let afterFirst := es.length - (idx false true).length - (idx false false).length
  let start : Batch := ⟨[], [], es.length, d == .beforeStart⟩
  let first : Batch := ⟨idx false true, idx false false, afterFirst, d == .beforeStart⟩
  let wake : List Batch := if d == .betweenBatches then [⟨[], [], afterFirst, true⟩] else []
  start :: first :: wake ++ [⟨idx true true, idx true false, 0, d != .never⟩]

/-- Every way three branches end in two batches, `want` from 0 to 3, with the deadline arriving
    never, at the second batch, between the two, or before the race starts. -/
def readings : List Reading := do
  let es ← triples [Outcome.mk true false, ⟨false, false⟩, ⟨true, true⟩, ⟨false, true⟩]
  let want ← List.range 4
  let d ← [Deadline.never, .atSecond, .betweenBatches, .beforeStart]
  pure ⟨want, 3, batchesOf es d⟩

/-! ## Trust check -/

#print axioms sort_eq_of_perm
#print axioms decide_winners
#print axioms decide_timeout
#print axioms decide_impossible
#print axioms decide_waits
#print axioms shortUnlessWinners
#print axioms earlierKept
#print axioms exactlyWanted
#print axioms lowestOfBatch
#print axioms decide_ignores_order
#print axioms run_winners_least

end Effective.Race
