import AgentFirm.WriteOff
import Mathlib.Data.Finset.Card

/-!
# A bound on the write-off's chain of revisions

A run of `AgentFirm/WriteOff.lean`'s model lands at most `17 + 7 * maxCrashes + 2 * maxRefusals`
revisions after the first (`head_le`), whatever the number of collectors, the settlement's retries,
and the spawns. A chain whose room exceeds that never runs out of it, so no write is dropped for
room (`room_left`). The instances of `formal/quint/write_off.qnt` with a death take the bound, and
TLC checks it of the one with one death (`withinBound`).

| hypothesis of `Start`                                           | in the Quint model                  |
|-----------------------------------------------------------------|-------------------------------------|
| `watch`: a collector stops once the head is another episode's   | `design.watchEpisode`               |
| `alone`: no collector is spawned while one of its episode runs  | `canSpawn`, `design.spawnsAlone`    |
| `one`: one collector at most reads at the start                 | `init`                              |
| `owes`: the invoice's amount is above zero                      | `INVOICE`                           |
| `back`: the chargeback is not negative                          | the chargeback of 1                 |

With either of the first two false, two collectors can take back each other's write-offs, each taking
back the last. The Quint model's tooth `watchEpisode` finds the chain past its bound, and its tooth
`spawnsAlone` finds two collectors of one episode running (`lone`). With that design and two collectors
in all, a search of `write_off_none` finds the chain past its bound as well; with four it is too deep
for the gate.

## The measure

A state's measure bounds the revisions still to come, and each step lowers it by at least the
revisions it lands (`Measure.step`). It adds four parts, and the numbers are allowances: each part
may hold more.

`HeadAdds`: what the collectors may land from this head, with no event ahead.

| the head                                                               | at most |
|------------------------------------------------------------------------|---------|
| written off, breached, or discharged and owing nothing                 | 0       |
| discharged, owing, the settlement `posted`: a pass reopens it          | 3       |
| open, and the invoice owes what it says: claimed, then kept            | 2       |
| open, and the invoice owes another amount                              | 4       |
| `writingOff`, its holder on the way to a keep (`Sound`)                | 1       |
| `writingOff`, its holder elsewhere, or closing on what is owed still   | 3       |
| `writingOff`, its holder closing on a statement since changed          | 5       |
| `writingOff`, with no holder that runs: a successor reclaims it        | 4       |

`SettleAdds`: what the settlement's own write may add. It is 0 once the credit is `posted` or
`unposted`, 5 when it is about to write over the head what is no longer owed, and 3 otherwise.

`InFlight`: 4 for each dead collector's step in flight.

`eventsAdd`: what each event still to come may add to the other parts.

| event                                                        | adds at most |
|--------------------------------------------------------------|--------------|
| a death: the head loses its holder, and a step is in flight  | 7            |
| a refusal: a memo is declined, and its write-off taken back  | 2            |
| the credit landing, the rest paid, or a payment taken back   | 4            |

A collector's own step changes what the invoice owes only under a `writingOff` head
(`Inv.applied_head`), so the other heads' parts change at events alone.
-/

namespace AgentFirm.WriteOff

variable {ι : Type} [DecidableEq ι] {P : Params ι} {s s' : State ι} {i : ι}

/-- At most one collector of an episode runs. -/
def Lone (s : State ι) : Prop :=
  ∀ i j, s.gone i = false → (s.pc i).live = true → s.gone j = false → (s.pc j).live = true →
    s.ep i = s.ep j → i = j

/-- A dead collector whose step is in flight is at a step it sends. -/
def GoneSends (s : State ι) : Prop :=
  ∀ i, s.gone i = true → (s.pc i).sends = true ∨ s.pc i = .dead

/-- A collector asks of, or reclaims, a revision of its own episode. -/
def AskedEp (s : State ι) : Prop :=
  ∀ i, (s.pc i).asking = true ∨ s.pc i = .reclaim →
    s.asked i ≤ s.head ∧ (s.revs (s.asked i)).episode = s.ep i

/-- A collector holds a revision of its own episode. -/
def HeldEp (s : State ι) : Prop :=
  ∀ i, (s.pc i).holding = true → (s.revs (s.held i)).episode = s.ep i

/-- A `writingOff` revision on another's keys is of that one's episode. -/
def KeysEp (s : State ι) : Prop :=
  ∀ m, m ≤ s.head → (s.revs m).state = .writingOff →
    (s.revs (s.revs m).keys).episode = (s.revs m).episode

/-- No key past the head names an apply. -/
def FreshApplied (s : State ι) : Prop := ∀ k, s.head < k → s.applied k = .none

/-- What the settlement read is on the chain. -/
def SeenOn (s : State ι) : Prop := s.credit = .statement → s.seenRev ≤ s.head

/-- What is owed is not negative. -/
def OwedNonneg (s : State ι) : Prop := 0 ≤ s.owed

/-- A match standing is not negative. -/
def MatchNonneg (s : State ι) : Prop := ∀ k, s.applied k = .applied → 0 ≤ s.matched k

/-- A memo standing is not negative. -/
def AmountNonneg (s : State ι) : Prop := ∀ k, s.memo k = .posted → 0 ≤ s.memoAmount k

/-- No revision owes less than nothing, and an open one owes something. -/
def RevsOwe (s : State ι) : Prop :=
  ∀ m, m ≤ s.head → 0 ≤ (s.revs m).owed ∧ ((s.revs m).state = .opened → 0 < (s.revs m).owed)

/-- What a collector about to keep or to close saw owed is not negative. -/
def SeenNonneg (s : State ι) : Prop := ∀ i, s.pc i = .close ∨ s.pc i = .keep → 0 ≤ s.seen i

/-- What the settlement read owed is not negative. -/
def SeenOwedNonneg (s : State ι) : Prop := s.credit = .statement → 0 ≤ s.seenOwed

theorem Pc.live_of_holding {p : Pc} : p.holding = true → p.live = true := by
  cases p <;> simp [Pc.holding, Pc.live]

syntax "wb_close" : tactic
macro_rules
  | `(tactic| wb_close) => `(tactic |
      ((try simp only [State.push, State.top, State.halt, Writes, settled, Stops,
          Function.update_apply] at *) <;>
        grind only [Pc.holding, Pc.claiming, Pc.applying, Pc.sent, Pc.asking, Pc.sends, Pc.live,
          observed, Int.min_def,
          → Pc.holding_of_applying, → Pc.claiming_of_applying, → Pc.holding_of_claiming,
          → Pc.holding_of_sent]))

theorem AskedEp.act (hw : P.watch = true) (h0 : AskedEp s) (a : Act P i s s') : AskedEp s' := by
  unfold AskedEp at *
  cases a <;> wb_close

theorem HeldEp.act (h0 : HeldEp s) (h1 : AskedEp s) (h2 : Holds s)
    (a : Act P i s s') : HeldEp s' := by
  unfold HeldEp AskedEp Holds at *
  cases a <;> wb_close

theorem KeysEp.act (h0 : KeysEp s) (h1 : AskedEp s) (h2 : KeysLe s) (h3 : ReclaimHead s)
    (a : Act P i s s') : KeysEp s' := by
  unfold KeysEp AskedEp KeysLe ReclaimHead at *
  cases a <;> wb_close

theorem FreshApplied.act (h0 : FreshApplied s) (h1 : Holds s) (h2 : KeysLe s)
    (a : Act P i s s') : FreshApplied s' := by
  unfold FreshApplied Holds KeysLe at *
  cases a <;> wb_close

theorem SeenOn.act (h0 : SeenOn s) (a : Act P i s s') : SeenOn s' := by
  unfold SeenOn at *
  cases a <;> wb_close

theorem OwedNonneg.act (h0 : OwedNonneg s) (h1 : MatchNonneg s)
    (a : Act P i s s') : OwedNonneg s' := by
  unfold OwedNonneg MatchNonneg at *
  cases a <;> wb_close

theorem MatchNonneg.act (h0 : MatchNonneg s) (h2 : AmountNonneg s)
    (a : Act P i s s') : MatchNonneg s' := by
  unfold MatchNonneg AmountNonneg at *
  cases a <;> wb_close

theorem AmountNonneg.act (h0 : AmountNonneg s) (h1 : Holds s) (h2 : KeysLe s) (h3 : RevsOwe s)
    (a : Act P i s s') : AmountNonneg s' := by
  unfold AmountNonneg Holds KeysLe RevsOwe at *
  cases a <;> wb_close

theorem RevsOwe.act (h0 : RevsOwe s) (h1 : OwedNonneg s) (h2 : SeenNonneg s) (h3 : AskedOpen s)
    (a : Act P i s s') : RevsOwe s' := by
  unfold RevsOwe OwedNonneg SeenNonneg AskedOpen at *
  cases a <;> wb_close

theorem SeenNonneg.act (h0 : SeenNonneg s) (h1 : OwedNonneg s)
    (a : Act P i s s') : SeenNonneg s' := by
  unfold SeenNonneg OwedNonneg at *
  cases a <;> wb_close

theorem SeenOwedNonneg.act (h0 : SeenOwedNonneg s) 
    (a : Act P i s s') : SeenOwedNonneg s' := by
  unfold SeenOwedNonneg at *
  cases a <;> wb_close

theorem AskedEp.env (h0 : AskedEp s) 
    (e : Env P s s') : AskedEp s' := by
  unfold AskedEp at *
  cases e <;> wb_close

theorem AskedEp.halt (h0 : AskedEp s) (i : ι) : AskedEp (s.halt i) := by
  unfold AskedEp at *; wb_close

theorem HeldEp.env (h0 : HeldEp s) (h1 : Holds s)
    (e : Env P s s') : HeldEp s' := by
  unfold HeldEp Holds at *
  cases e <;> wb_close

theorem HeldEp.halt (h0 : HeldEp s) (i : ι) : HeldEp (s.halt i) := by
  unfold HeldEp at *; wb_close

theorem KeysEp.env (h0 : KeysEp s) (h1 : KeysLe s)
    (e : Env P s s') : KeysEp s' := by
  unfold KeysEp KeysLe at *
  cases e <;> wb_close

theorem KeysEp.halt (h0 : KeysEp s) (i : ι) : KeysEp (s.halt i) := by
  unfold KeysEp at *; wb_close

theorem FreshApplied.env (h0 : FreshApplied s) 
    (e : Env P s s') : FreshApplied s' := by
  unfold FreshApplied at *
  cases e <;> wb_close

theorem FreshApplied.halt (h0 : FreshApplied s) (i : ι) : FreshApplied (s.halt i) := by
  unfold FreshApplied at *; wb_close

theorem SeenOn.env (h0 : SeenOn s) 
    (e : Env P s s') : SeenOn s' := by
  unfold SeenOn at *
  cases e <;> wb_close

theorem SeenOn.halt (h0 : SeenOn s) (i : ι) : SeenOn (s.halt i) := by
  unfold SeenOn at *; wb_close

theorem OwedNonneg.env (h0 : OwedNonneg s)  (hb : 0 ≤ P.back)
    (e : Env P s s') : OwedNonneg s' := by
  unfold OwedNonneg at *
  cases e <;> wb_close

theorem OwedNonneg.halt (h0 : OwedNonneg s) (i : ι) : OwedNonneg (s.halt i) := by
  unfold OwedNonneg at *; wb_close

theorem MatchNonneg.env (h0 : MatchNonneg s) 
    (e : Env P s s') : MatchNonneg s' := by
  unfold MatchNonneg at *
  cases e <;> wb_close

theorem MatchNonneg.halt (h0 : MatchNonneg s) (i : ι) : MatchNonneg (s.halt i) := by
  unfold MatchNonneg at *; wb_close

theorem AmountNonneg.env (h0 : AmountNonneg s) 
    (e : Env P s s') : AmountNonneg s' := by
  unfold AmountNonneg at *
  cases e <;> wb_close

theorem AmountNonneg.halt (h0 : AmountNonneg s) (i : ι) : AmountNonneg (s.halt i) := by
  unfold AmountNonneg at *; wb_close

theorem RevsOwe.env (h0 : RevsOwe s) (h1 : SeenOwedNonneg s)
    (e : Env P s s') : RevsOwe s' := by
  unfold RevsOwe SeenOwedNonneg at *
  cases e <;> wb_close

theorem RevsOwe.halt (h0 : RevsOwe s) (i : ι) : RevsOwe (s.halt i) := by
  unfold RevsOwe at *; wb_close

theorem SeenNonneg.env (h0 : SeenNonneg s) 
    (e : Env P s s') : SeenNonneg s' := by
  unfold SeenNonneg at *
  cases e <;> wb_close

theorem SeenNonneg.halt (h0 : SeenNonneg s) (i : ι) : SeenNonneg (s.halt i) := by
  unfold SeenNonneg at *; wb_close

theorem SeenOwedNonneg.env (h0 : SeenOwedNonneg s) (h1 : OwedNonneg s)
    (e : Env P s s') : SeenOwedNonneg s' := by
  unfold SeenOwedNonneg OwedNonneg at *
  cases e <;> wb_close

theorem SeenOwedNonneg.halt (h0 : SeenOwedNonneg s) (i : ι) : SeenOwedNonneg (s.halt i) := by
  unfold SeenOwedNonneg at *; wb_close

theorem GoneSends.env (h0 : GoneSends s) 
    (e : Env P s s') : GoneSends s' := by
  unfold GoneSends at *
  cases e <;> wb_close

theorem GoneSends.halt (h0 : GoneSends s) (i : ι) : GoneSends (s.halt i) := by
  unfold GoneSends at *; wb_close

/-- Spawning a collector of an episode waits until none of it runs. -/
def SpawnsAlone (P : Params ι) : Prop :=
  ∀ s : State ι, ∀ i, P.canSpawn s i → ∀ j, s.gone j = false → (s.pc j).live = true →
    s.ep j ≠ s.top.episode

theorem Lone.act (h0 : Lone s) (a : Act P i s s') : Lone s' := by
  unfold Lone at *
  cases a <;> wb_close

theorem Lone.env (hp : SpawnsAlone P) (h0 : Lone s) (e : Env P s s') : Lone s' := by
  unfold Lone SpawnsAlone at *
  cases e <;> (try have := hp s _ ‹_›) <;> wb_close

theorem Lone.halt (h0 : Lone s) (i : ι) : Lone (s.halt i) := by
  unfold Lone at *; wb_close

theorem GoneSends.live (h0 : GoneSends s) (hg : s.gone i = false) (a : Act P i s s') :
    GoneSends s' := by
  unfold GoneSends at *
  cases a <;> wb_close

theorem GoneSends.late (h0 : GoneSends s) (a : Act P i s s') : GoneSends (s'.halt i) := by
  unfold GoneSends at *
  cases a <;> wb_close

/-! ## The measure -/

/-- Collector `i` runs and holds the head. -/
def Holder (s : State ι) (i : ι) : Prop :=
  s.gone i = false ∧ (s.pc i).holding = true ∧ s.held i = s.head

/-- A holder on its way to a keep: what the memo is of is what the invoice owes. -/
def Sound (s : State ι) (i : ι) : Prop :=
  (s.pc i = .memo ∧ s.memo (s.key i) = .none ∧ s.applied (s.key i) = .none
      ∧ (s.revs (s.key i)).owed = s.owed ∧ 0 < s.owed)
    ∨ (s.pc i = .apply ∧ s.applied (s.key i) = .none ∧ s.memoAmount (s.key i) = s.owed
        ∧ 0 < s.owed)
    ∨ (s.pc i = .statement ∧ s.left i = 0 ∧ s.owed = 0)
    ∨ s.pc i = .keep

/-- `n` bounds the revisions the collectors land with no event ahead of them. -/
def HeadAdds (s : State ι) (n : Nat) : Prop :=
  (s.top.state = .opened → (s.owed = s.top.owed ∧ 2 ≤ n) ∨ 4 ≤ n)
    ∧ (s.top.state = .discharged → s.credit = .posted → s.owed ≠ 0 → 3 ≤ n)
    ∧ (s.top.state = .writingOff →
        (∃ i, Holder s i ∧ Sound s i ∧ 1 ≤ n)
        ∨ (∃ i, Holder s i ∧ (s.pc i = .close → s.seen i = s.owed) ∧ 3 ≤ n)
        ∨ ((∀ i, ¬ Holder s i) ∧ 4 ≤ n)
        ∨ 5 ≤ n)

/-- The settlement has a write ahead of it. -/
def Credit.writes : Credit → Bool
  | .posted | .unposted => false
  | _ => true

/-- `n` bounds what the settlement's own write adds. -/
def SettleAdds (s : State ι) (n : Nat) : Prop :=
  (s.credit.writes = true → 3 ≤ n)
    ∧ (s.credit = .statement → s.seenRev = s.head → Writes s → s.seenOwed ≠ s.owed → 5 ≤ n)

/-- The steps in flight. -/
def InFlight (s : State ι) (F : Finset ι) : Prop :=
  ∀ i, s.gone i = true → (s.pc i).sends = true → i ∈ F

/-- What the events still to come may add: the deaths, the refusals, the credit, the rest
paid, and the payment taken back. -/
def eventsAdd (P : Params ι) (s : State ι) : Nat :=
  7 * (P.maxCrashes - s.crashes) + 2 * (P.maxRefusals - s.refusals)
    + (if s.remitted then 0 else 4) + (if s.chargedBack then 0 else 4)
    + (if s.credit = .recording ∨ s.credit = .statement ∨ s.credit = .posted then 0 else 4)

/-- What the proof of the measure reads. -/
structure Facts (P : Params ι) (s : State ι) : Prop where
  inv : Inv s
  lone : Lone s
  goneSends : GoneSends s
  askedEp : AskedEp s
  heldEp : HeldEp s
  keysEp : KeysEp s
  freshApplied : FreshApplied s
  seenOn : SeenOn s
  owedNonneg : OwedNonneg s
  matchNonneg : MatchNonneg s
  amountNonneg : AmountNonneg s
  revsOwe : RevsOwe s
  seenNonneg : SeenNonneg s
  seenOwedNonneg : SeenOwedNonneg s

theorem Act.eventsAdd_le (a : Act P i s s') : eventsAdd P s' ≤ eventsAdd P s := by
  cases a <;> grind [eventsAdd, State.push]

syntax "facts" : tactic
set_option hygiene false in
macro_rules
  | `(tactic| facts) => `(tactic | (
      have h1 := f.lone
      have h2 := f.askedEp
      have h3 := f.heldEp
      have h4 := f.keysEp
      have h5 := f.freshApplied
      have h6 := f.revsOwe
      have h7 := f.inv.holds
      have h8 := f.inv.holdsApart
      have h9 := f.inv.claimerKey
      have h10 := f.inv.keysLe
      have h11 := f.inv.memoGone
      have h12 := f.inv.appliedPosted
      have h13 := f.inv.postedHead
      have h14 := f.inv.askedOpen
      have h15 := f.inv.reclaimHead
      have h16 := f.inv.freshKeys
      have h17 := f.inv.headMemoStands
      have h18 := f.seenNonneg
      unfold Lone AskedEp HeldEp KeysEp FreshApplied RevsOwe Holds HoldsApart ClaimerKey KeysLe
        MemoGone AppliedPosted PostedHead AskedOpen ReclaimHead FreshKeys HeadMemoStands
        SeenNonneg at *))

syntax "room_close" : tactic
macro_rules
  | `(tactic| room_close) => `(tactic |
      (simp only [HeadAdds, Holder, Sound, State.push, State.top, State.halt, Stops,
          Function.update_apply] at *) <;>
        grind only [Pc.holding, Pc.claiming, Pc.applying, Pc.sent, Pc.asking, Pc.sends, Pc.live,
          observed, Int.min_def,
          → Pc.holding_of_applying, → Pc.claiming_of_applying, → Pc.holding_of_claiming,
          → Pc.holding_of_sent])

set_option maxHeartbeats 4000000 in
/-- The collectors' part, at a live collector's step: each revision it lands lowers the bound. -/
theorem HeadAdds.live (hw : P.watch = true) (f : Facts P s) {n : Nat} (h : HeadAdds s n)
    (hg : s.gone i = false) (a : Act P i s s') (hroom : P.room s.head) :
    ∃ n', HeadAdds s' n' ∧ s'.head + n' + eventsAdd P s' ≤ s.head + n + eventsAdd P s := by
  have rem := a.eventsAdd_le
  facts
  cases a
  case reclaimLands hpc hh hr =>
    -- The reclaimer runs, so no other collector of its episode does, and none holds the head.
    have alone : ∀ j, ¬ Holder s j := by
      rintro j ⟨hgj, hj, hhj⟩
      have hij : j = i := h1 j i hgj (Pc.live_of_holding hj) hg (by simp [hpc, Pc.live])
        (by rw [← h3 j hj, hhj, hh, (h2 i (Or.inr hpc)).2])
      rw [hij, hpc] at hj
      cases hj
    have hs := (h15 i hpc).2
    clear h4 h10
    have hn : 4 ≤ n := by simp only [HeadAdds, State.top] at h; grind only
    refine ⟨n - 1, ?_, by simp only [State.push, eventsAdd] at *; omega⟩
    refine ⟨?_, ?_, fun _ => Or.inr (Or.inl ⟨i, ?_, ?_, by omega⟩)⟩ <;>
      simp [State.push, State.top, Holder, Pc.holding, hg]
  case readBreach | denyLands | keepLands | breachLands | readObserve | checkObserve |
      claimLands | closeLands =>
    have hn : 1 ≤ n := by room_close
    refine ⟨n - 1, ?_, by simp only [State.push, eventsAdd] at *; omega⟩
    room_close
  case memoDeclined =>
    refine ⟨n + 2, ?_, by simp only [eventsAdd] at *; omega⟩
    room_close
  case readSuperseded | readBreachDropped | readReclaim | readSettled | readDisputed |
      readObserveDropped | readAsk | ask | askRefused | denyMisses | checkMoved | checkDisputed
      | checkObserveDropped | checkClaim | claimMisses | reclaimMisses | memoPosts | memoStands
      | memoRefused | applyMatches | applyRefused | applyAnswers | applyVoid | statementKeeps |
      statementUndoes | keepMisses | lookupRetires | lookupFinds | lookupVoid | unapplyRestores
      | unapplyClaims | unapplyRefused | reverseLands | reverseReplayed | reverseRefused |
      closing | closeMisses | strand | breachMisses =>
    exact ⟨n, by room_close, by simp only [eventsAdd] at *; omega⟩

/-! ### A dead collector's late step -/

set_option maxHeartbeats 4000000 in
/-- The collectors' part, at a dead collector's late step: what it lands is within 4, which the step
in flight held. -/
theorem HeadAdds.late (f : Facts P s) {n : Nat} (h : HeadAdds s n) (hg : s.gone i = true)
    (hs : (s.pc i).sends = true) (a : Act P i s s') :
    ∃ n', HeadAdds (s'.halt i) n' ∧
      s'.head + n' + eventsAdd P s' ≤ s.head + (n + 4) + eventsAdd P s := by
  have rem := a.eventsAdd_le
  facts
  cases a
  case denyLands | keepLands | breachLands | claimLands | reclaimLands | closeLands =>
    have hn : 1 ≤ n := by room_close
    refine ⟨4, ?_, by simp only [State.push, eventsAdd] at *; omega⟩
    room_close
  case denyMisses | claimMisses | reclaimMisses | memoPosts | memoStands | memoRefused |
      memoDeclined | applyMatches | applyRefused | applyAnswers | applyVoid | keepMisses |
      lookupRetires | lookupFinds | lookupVoid | unapplyRestores | unapplyClaims |
      unapplyRefused | reverseLands | reverseReplayed | reverseRefused | closeMisses | strand |
      breachMisses =>
    exact ⟨n, by room_close, by simp only [eventsAdd] at *; omega⟩
  case readSuperseded | readBreach | readBreachDropped | readReclaim | readSettled |
      readDisputed | readObserve | readObserveDropped | readAsk | ask | askRefused | checkMoved
      | checkDisputed | checkObserve | checkObserveDropped | checkClaim | statementKeeps |
      statementUndoes | closing =>
    simp_all [Pc.sends]

/-! ### The settlement's part, and the events -/

theorem SettleAdds.act (f : Facts P s) {m : Nat} (h : SettleAdds s m) (a : Act P i s s') :
    SettleAdds s' m := by
  have h1 := f.inv.appliedPosted
  have h2 := f.inv.postedHead
  have h3 := f.seenOn
  unfold SettleAdds AppliedPosted PostedHead SeenOn at *
  cases a <;> wb_close

theorem SettleAdds.halt {m : Nat} (h : SettleAdds s m) (i : ι) : SettleAdds (s.halt i) m := h

theorem InFlight.live {F : Finset ι} (h : InFlight s F) (hg : s.gone i = false)
    (a : Act P i s s') : InFlight s' F := by
  unfold InFlight at *
  cases a <;> wb_close

theorem InFlight.late {F : Finset ι} (h : InFlight s F) (a : Act P i s s') :
    InFlight (s'.halt i) (F.erase i) := by
  unfold InFlight at *
  cases a <;>
    (simp only [State.push, State.halt, Finset.mem_erase, Function.update_apply] at *
     grind only [Pc.sends])

theorem InFlight.lost {F : Finset ι} (h : InFlight s F) (i : ι) :
    InFlight (s.halt i) (F.erase i) := by
  unfold InFlight at *
  simp only [State.halt, Finset.mem_erase, Function.update_apply] at *
  grind only [Pc.sends]

/-- A lost step leaves the collectors' part as it was. -/
theorem HeadAdds.lost {n : Nat} (h : HeadAdds s n) (hg : s.gone i = true) :
    HeadAdds (s.halt i) n := by
  room_close

/-- The revisions the chain may still gain with no event ahead, `m` at most. -/
def Adds (s : State ι) (m : Nat) : Prop :=
  ∃ n a F, HeadAdds s n ∧ SettleAdds s a ∧ InFlight s F ∧ n + a + 4 * F.card ≤ m

syntax "env_close" : tactic
macro_rules
  | `(tactic| env_close) => `(tactic |
      (simp only [HeadAdds, Holder, Sound, SettleAdds, InFlight, State.push, State.top,
          State.halt, Writes,
          settled, Function.update_apply, Finset.mem_insert] at *) <;>
        grind only [Pc.holding, Pc.claiming, Pc.applying, Pc.sent, Pc.asking, Pc.sends, Pc.live,
          Credit.writes, observed])

omit [DecidableEq ι] in
/-- A death leaves the head as it was and may leave it with no holder. -/
theorem HeadAdds.death {n : Nat} (f : Facts P s) (h : HeadAdds s n) (g : ι → Bool)
    (p : ι → Pc) (c : Nat)
    (hold : ∀ j, g j = false → (p j).holding = true → s.gone j = false ∧ p j = s.pc j) :
    HeadAdds { s with gone := g, pc := p, crashes := c } (n + 3) := by
  obtain ⟨ho, hd, hw⟩ := h
  refine ⟨fun e => ?_, fun e e' e'' => ?_, fun e => ?_⟩
  · exact (ho e).imp (fun x => ⟨x.1, by omega⟩) (fun x => by omega)
  · have := hd e e' e''; omega
  · by_cases hj : ∃ j, g j = false ∧ (p j).holding = true ∧ s.held j = s.head
    · obtain ⟨j, hg, hp, hh⟩ := hj
      obtain ⟨hgj, hpj⟩ := hold j hg hp
      by_cases hc : p j = .close → s.seen j = s.owed
      · exact Or.inr (Or.inl ⟨j, ⟨hg, hp, hh⟩, hc, by omega⟩)
      · have apart : ∀ w, Holder s w → w = j := fun w hw' =>
          f.inv.holdsApart w j hw'.2.1 (hpj ▸ hp) (hw'.2.2.trans hh.symm)
        rcases hw e with ⟨w, hwh, hs, _⟩ | ⟨w, hwh, hs, _⟩ | ⟨hn, _⟩ | hn
        · cases apart w hwh
          rw [hpj] at hc
          unfold Sound at hs
          grind only
        · cases apart w hwh
          rw [hpj] at hc
          exact absurd hs hc
        · exact absurd ⟨hgj, hpj ▸ hp, hh⟩ (hn j)
        · exact Or.inr (Or.inr (Or.inr (by omega)))
    · refine Or.inr (Or.inr (Or.inl ⟨fun j hh => hj ⟨j, hh⟩, ?_⟩))
      rcases hw e with ⟨_, _, _, _⟩ | ⟨_, _, _, _⟩ | ⟨_, _⟩ | _ <;> omega

set_option maxHeartbeats 4000000 in
/-- A step that is no collector's: what it adds to the parts, its event paid for. -/
theorem Adds.env (f : Facts P s) {m : Nat} (h : Adds s m) (e : Env P s s') :
    ∃ m', Adds s' m' ∧ s'.head + m' + eventsAdd P s' ≤ s.head + m + eventsAdd P s := by
  obtain ⟨n, a, F, hn, ha, hF, hm⟩ := h
  have h1 := f.revsOwe
  have h2 := f.seenOn
  have h3 := f.seenOwedNonneg
  have h4 := f.owedNonneg
  unfold RevsOwe SeenOn SeenOwedNonneg OwedNonneg at *
  cases e
  case crashSent i hg hs hc =>
    have hi : (insert i F).card ≤ F.card + 1 := Finset.card_insert_le i F
    refine ⟨m + 7, ⟨n + 3, a, insert i F, hn.death f _ _ _ ?_, ?_, ?_, by omega⟩,
        by simp only [eventsAdd]; omega⟩ <;>
      env_close
  case crashDead i hg hl hc =>
    refine ⟨m + 7, ⟨n + 3, a, F, hn.death f _ _ _ ?_, ?_, ?_, by omega⟩,
        by simp only [eventsAdd]; omega⟩ <;>
      env_close
  case spawn =>
    exact ⟨m, ⟨n, a, F, by env_close, by env_close, by env_close, hm⟩, by simp [eventsAdd]⟩
  case creditCheckWrittenOff hc _ =>
    exact ⟨m, ⟨n, 0, F, by env_close, by env_close, by env_close, by omega⟩,
      by simp [eventsAdd, hc]⟩
  case creditCheck hc _ =>
    exact ⟨m, ⟨n, a, F, by env_close, by env_close, by env_close, hm⟩, by simp [eventsAdd, hc]⟩
  case creditLands hc _ =>
    exact ⟨m + 4, ⟨n + 2, a, F, by env_close, by env_close, by env_close, by omega⟩,
      by simp [eventsAdd, hc]; omega⟩
  case creditRefused hc _ =>
    exact ⟨m, ⟨n, a, F, by env_close, by env_close, by env_close, hm⟩,
      by simp only [eventsAdd, hc]; grind⟩
  case settleRead hc =>
    exact ⟨m, ⟨n, a, F, by env_close, by env_close, by env_close, hm⟩, by simp [eventsAdd, hc]⟩
  case settleNothing hc _ =>
    exact ⟨m, ⟨n + 3, 0, F, by env_close, by env_close, by env_close,
      by have : 3 ≤ a := ha.1 (by simp [hc, Credit.writes]); omega⟩, by simp [eventsAdd, hc]⟩
  case settleOffered hc _ =>
    exact ⟨m, ⟨n + 3, 0, F, by env_close, by env_close, by env_close,
      by have : 3 ≤ a := ha.1 (by simp [hc, Credit.writes]); omega⟩, by simp [eventsAdd, hc]⟩
  case settleLands hc hw hh _ =>
    have h3a : 3 ≤ a := ha.1 (by simp [hc, Credit.writes])
    refine ⟨m - 1, ⟨a - 1, 0, F, ?_, by env_close, by env_close, by omega⟩,
      by simp [eventsAdd, hc, State.push]; omega⟩
    env_close
  case settleMoved hc _ _ =>
    exact ⟨m, ⟨n, a, F, by env_close, by env_close, by env_close, hm⟩, by simp [eventsAdd, hc]⟩
  case resolveByPerson hc _ =>
    exact ⟨m, ⟨n, a, F, by env_close, by env_close, by env_close, hm⟩, by simp [eventsAdd]⟩
  case retryAgain hc _ =>
    exact ⟨m, ⟨n, a, F, by env_close, by env_close, by env_close, hm⟩, by simp [eventsAdd, hc]⟩
  case retryEnds hc _ =>
    exact ⟨m, ⟨n, 0, F, by env_close, by env_close, by env_close, by omega⟩,
      by simp [eventsAdd, hc]⟩
  case remit hr _ =>
    by_cases hc : s.credit = .statement
    · exact ⟨m + 4, ⟨n + 2, a + 2, F, by env_close, by env_close, by env_close, by omega⟩,
        by simp [eventsAdd, hr]; omega⟩
    · exact ⟨m + 4, ⟨n + 3, a, F, by env_close, by env_close, by env_close, by omega⟩,
        by simp [eventsAdd, hr]; omega⟩
  case chargeback hr _ _ _ =>
    by_cases hc : s.credit = .statement
    · exact ⟨m + 4, ⟨n + 2, a + 2, F, by env_close, by env_close, by env_close, by omega⟩,
        by simp [eventsAdd, hr]; omega⟩
    · exact ⟨m + 4, ⟨n + 3, a, F, by env_close, by env_close, by env_close, by omega⟩,
        by simp [eventsAdd, hr]; omega⟩
  case repass hc hd ho =>
    have h3n : 3 ≤ n := hn.2.1 hd hc (by omega)
    exact ⟨m, ⟨n - 3, 3, F, by env_close, by env_close, by env_close, by omega⟩,
      by simp [eventsAdd, hc]⟩


/-! ## Along a run -/

/-- A live collector's step keeps the facts. -/
theorem Facts.live (hw : P.watch = true) (f : Facts P s) (hg : s.gone i = false)
    (a : Act P i s s') : Facts P s' where
  inv := f.inv.act a
  lone := f.lone.act a
  goneSends := f.goneSends.live hg a
  askedEp := AskedEp.act hw f.askedEp a
  heldEp := HeldEp.act f.heldEp f.askedEp f.inv.holds a
  keysEp := KeysEp.act f.keysEp f.askedEp f.inv.keysLe f.inv.reclaimHead a
  freshApplied := FreshApplied.act f.freshApplied f.inv.holds f.inv.keysLe a
  seenOn := SeenOn.act f.seenOn a
  owedNonneg := OwedNonneg.act f.owedNonneg f.matchNonneg a
  matchNonneg := MatchNonneg.act f.matchNonneg f.amountNonneg a
  amountNonneg := AmountNonneg.act f.amountNonneg f.inv.holds f.inv.keysLe f.revsOwe a
  revsOwe := RevsOwe.act f.revsOwe f.owedNonneg f.seenNonneg f.inv.askedOpen a
  seenNonneg := SeenNonneg.act f.seenNonneg f.owedNonneg a
  seenOwedNonneg := SeenOwedNonneg.act f.seenOwedNonneg a

/-- A collector's halt keeps the facts. -/
theorem Facts.halt (f : Facts P s) (hg : GoneSends (s.halt i)) : Facts P (s.halt i) where
  inv := f.inv.halt i
  lone := f.lone.halt i
  goneSends := hg
  askedEp := f.askedEp.halt i
  heldEp := f.heldEp.halt i
  keysEp := f.keysEp.halt i
  freshApplied := f.freshApplied.halt i
  seenOn := f.seenOn.halt i
  owedNonneg := f.owedNonneg.halt i
  matchNonneg := f.matchNonneg.halt i
  amountNonneg := f.amountNonneg.halt i
  revsOwe := f.revsOwe.halt i
  seenNonneg := f.seenNonneg.halt i
  seenOwedNonneg := f.seenOwedNonneg.halt i

/-- The facts but `GoneSends` at a dead collector's late step, before its halt. -/
theorem Facts.late (hw : P.watch = true) (f : Facts P s) (a : Act P i s s') :
    Facts P (s'.halt i) where
  inv := (f.inv.act a).halt i
  lone := (f.lone.act a).halt i
  goneSends := f.goneSends.late a
  askedEp := (AskedEp.act hw f.askedEp a).halt i
  heldEp := (HeldEp.act f.heldEp f.askedEp f.inv.holds a).halt i
  keysEp := (KeysEp.act f.keysEp f.askedEp f.inv.keysLe f.inv.reclaimHead a).halt i
  freshApplied := (FreshApplied.act f.freshApplied f.inv.holds f.inv.keysLe a).halt i
  seenOn := (SeenOn.act f.seenOn a).halt i
  owedNonneg := (OwedNonneg.act f.owedNonneg f.matchNonneg a).halt i
  matchNonneg := (MatchNonneg.act f.matchNonneg f.amountNonneg a).halt i
  amountNonneg := (AmountNonneg.act f.amountNonneg f.inv.holds f.inv.keysLe f.revsOwe a).halt i
  revsOwe := (RevsOwe.act f.revsOwe f.owedNonneg f.seenNonneg f.inv.askedOpen a).halt i
  seenNonneg := (SeenNonneg.act f.seenNonneg f.owedNonneg a).halt i
  seenOwedNonneg := (SeenOwedNonneg.act f.seenOwedNonneg a).halt i

/-- A step that is no collector's keeps the facts. -/
theorem Facts.env (hp : SpawnsAlone P) (hb : 0 ≤ P.back) (f : Facts P s) (e : Env P s s') :
    Facts P s' where
  inv := f.inv.env e
  lone := f.lone.env hp e
  goneSends := f.goneSends.env e
  askedEp := AskedEp.env f.askedEp e
  heldEp := HeldEp.env f.heldEp f.inv.holds e
  keysEp := KeysEp.env f.keysEp f.inv.keysLe e
  freshApplied := FreshApplied.env f.freshApplied e
  seenOn := SeenOn.env f.seenOn e
  owedNonneg := OwedNonneg.env f.owedNonneg hb e
  matchNonneg := MatchNonneg.env f.matchNonneg e
  amountNonneg := AmountNonneg.env f.amountNonneg e
  revsOwe := RevsOwe.env f.revsOwe f.seenOwedNonneg e
  seenNonneg := SeenNonneg.env f.seenNonneg e
  seenOwedNonneg := SeenOwedNonneg.env f.seenOwedNonneg f.owedNonneg e

/-- No step lands a revision on a chain with no room. -/
theorem Act.no_room (a : Act P i s s') (h : ¬ P.room s.head) : s'.head = s.head := by
  cases a <;> first | rfl | contradiction

theorem Env.no_room (e : Env P s s') (h : ¬ P.room s.head) : s'.head = s.head := by
  cases e <;> first | rfl | contradiction

theorem Env.eventsAdd_le (e : Env P s s') : eventsAdd P s' ≤ eventsAdd P s := by
  cases e <;> grind [eventsAdd, State.push]

/-- What the chain may still gain: nothing with no room, and otherwise `m` at most with no event. -/
def Measure (P : Params ι) (s : State ι) (m : Nat) : Prop := P.room s.head → Adds s m

/-- **Each step lowers the measure by the revisions it lands.** -/
theorem Measure.step (hw : P.watch = true) (f : Facts P s) {m : Nat}
    (h : Measure P s m) (st : Step P s s') :
    ∃ m', Measure P s' m' ∧ s'.head + m' + eventsAdd P s' ≤ s.head + m + eventsAdd P s := by
  by_cases hroom : P.room s.head
  · cases st with
    | live i hg a =>
      obtain ⟨n, c, F, hn, hc, hF, hm⟩ := h hroom
      obtain ⟨n', hn', hle⟩ := HeadAdds.live hw f hn hg a hroom
      exact ⟨m + n' - n, fun _ => ⟨n', c, F, hn', hc.act f a, hF.live hg a, by omega⟩, by omega⟩
    | @late t i hg a =>
      obtain ⟨n, c, F, hn, hc, hF, hm⟩ := h hroom
      rcases f.goneSends i hg with hs | hd
      · obtain ⟨n', hn', hle⟩ := HeadAdds.late f hn hg hs a
        have hi : i ∈ F := hF i hg hs
        have hcard := Finset.card_erase_add_one hi
        refine ⟨m + n' - (n + 4), fun _ => ⟨n', c, F.erase i, hn', (hc.act f a).halt i,
          hF.late a, by omega⟩, ?_⟩
        have : (t.halt i).head = t.head := rfl
        have : eventsAdd P (t.halt i) = eventsAdd P t := rfl
        omega
      · exact absurd hd (by cases a <;> simp_all)
    | lost i hg =>
      obtain ⟨n, c, F, hn, hc, hF, hm⟩ := h hroom
      have hcard := Finset.card_erase_le (a := i) (s := F)
      exact ⟨m, fun _ => ⟨n, c, F.erase i, hn.lost hg, hc.halt i, hF.lost i, by omega⟩, le_rfl⟩
    | env e => exact (h hroom).env f e |>.imp fun m' hm' => ⟨fun _ => hm'.1, hm'.2⟩
    | stutter _ => exact ⟨m, h, le_rfl⟩
  · have stays : ∀ {t : State ι}, t.head = s.head → Measure P t m :=
      fun ht hr => absurd (ht ▸ hr) hroom
    cases st with
    | live i hg a =>
      have := a.no_room hroom
      have := a.eventsAdd_le
      exact ⟨m, stays ‹_›, by omega⟩
    | @late t i hg a =>
      have := a.no_room hroom
      have := a.eventsAdd_le
      have same : (t.halt i).head = t.head := rfl
      have spent : eventsAdd P (t.halt i) = eventsAdd P t := rfl
      exact ⟨m, stays (same.trans ‹_›), by omega⟩
    | lost i hg => exact ⟨m, stays rfl, le_rfl⟩
    | env e =>
      have := e.no_room hroom
      have := e.eventsAdd_le
      exact ⟨m, stays ‹_›, by omega⟩
    | stutter _ => exact ⟨m, h, le_rfl⟩

/-- A first state of a run the bound holds of. -/
structure Start (P : Params ι) (s : State ι) : Prop where
  init : Init P s
  watch : P.watch = true
  alone : SpawnsAlone P
  owes : 0 < P.invoice
  back : 0 ≤ P.back
  one : ∀ i j, s.pc i = .read → s.pc j = .read → i = j

omit [DecidableEq ι] in
/-- The facts hold of the first state. -/
theorem Start.facts (h : Start P s) : Facts P s := by
  obtain ⟨hi, -, -, ho, -, h1⟩ := h
  have inv := Inv.init hi
  obtain ⟨hrevs, hhead, -, -, -, howed, hmemo, happlied, hpc, hgone, hcredit, -⟩ := hi
  refine ⟨inv, ?_, ?_, ?_, ?_, ?_, ?_, ?_, ?_, ?_, ?_, ?_, ?_, ?_⟩ <;>
    grind only [Lone, GoneSends, AskedEp, HeldEp, KeysEp, FreshApplied, SeenOn, OwedNonneg,
      MatchNonneg, AmountNonneg, RevsOwe, SeenNonneg, SeenOwedNonneg, Pc.live, Pc.asking,
      Pc.holding]

omit [DecidableEq ι] in
/-- The first state's measure. -/
theorem Start.measure (h : Start P s) : Measure P s 5 := by
  intro _
  obtain ⟨hi, -, -, -, -, -⟩ := h
  obtain ⟨hrevs, hhead, -, -, -, howed, -, -, -, hgone, hcredit, -⟩ := hi
  refine ⟨2, 3, ∅, ⟨?_, ?_, ?_⟩, ⟨?_, ?_⟩, ?_, by simp⟩ <;>
    simp [State.top, hhead, hrevs, howed, hcredit, Credit.writes, hgone, InFlight]

/-- **The chain is bounded**: a run lands at most these revisions after the first. -/
theorem head_le (h : Start P s) (hrun : Relation.ReflTransGen (Step P) s s') :
    s'.head ≤ 17 + 7 * P.maxCrashes + 2 * P.maxRefusals := by
  have key : Facts P s' ∧ ∃ m, Measure P s' m ∧
      s'.head + m + eventsAdd P s' ≤ 5 + eventsAdd P s := by
    induction hrun with
    | refl => exact ⟨h.facts, 5, h.measure, by simp [h.init.head]⟩
    | tail _ st ih =>
      obtain ⟨f, m, hm, hle⟩ := ih
      obtain ⟨m', hm', hle'⟩ := hm.step h.watch f st
      refine ⟨?_, m', hm', hle'.trans hle⟩
      cases st with
      | live i hg a => exact f.live h.watch hg a
      | late i hg a => exact f.late h.watch a
      | lost i hg => exact f.halt (f.goneSends.halt i)
      | env e => exact f.env h.alone h.back e
      | stutter _ => exact f
  obtain ⟨-, m, -, hle⟩ := key
  have : eventsAdd P s ≤ 12 + 7 * P.maxCrashes + 2 * P.maxRefusals := by
    unfold eventsAdd; split_ifs <;> omega
  omega

/-- **No write is dropped for room**, on a chain with room for the bound: the model's
`withinBound`. -/
theorem room_left (h : Start P s) (hrun : Relation.ReflTransGen (Step P) s s')
    (hroom : ∀ n, n ≤ 17 + 7 * P.maxCrashes + 2 * P.maxRefusals → P.room n) : P.room s'.head :=
  hroom _ (head_le h hrun)

/-! ## A witness against vacuity

The hypotheses of `head_le` are met, and a run from there lands a revision: `WriteOff.lean`'s
witness, whose one collector a watch leaves alone. -/

/-- The witness's parameters: as `witnessParams`, watching, and spawning none. -/
def boundParams : Params Unit :=
  { witnessParams with watch := true, canSpawn := fun _ _ => False }

theorem witnessStart_start : Start boundParams witnessStart where
  init := ⟨rfl, rfl, fun _ h => h, fun _ h => h, rfl, rfl, fun _ => rfl, fun _ => rfl,
    fun _ => Or.inr rfl, fun _ => rfl, rfl, fun h => h⟩
  watch := rfl
  alone := fun _ _ h => h.elim
  owes := by decide
  back := by decide
  one := fun _ _ _ _ => rfl

/-! ## Trust check -/

#print axioms Measure.step
#print axioms head_le
#print axioms room_left
#print axioms witnessStart_start

end AgentFirm.WriteOff
