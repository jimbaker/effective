import Mathlib.Logic.Function.Basic
import Mathlib.Logic.Relation
import Effective.Core.Run

/-!
# The write-off's invariant, which every step keeps

The model of `formal/quint/write_off.qnt` with every field of its `design` true: a collector's
write-off of an invoice's obligation across its death, its successors, the collectors of a later
episode, and a credit's settlement beside them. The Quint model is checked by enumeration within
bounds. Here `Inv` holds of the first state (`Inv.init`) and every step keeps it (`Inv.step`), so
it holds of every reachable state (`Reachable.inv`) for any number of collectors, deaths,
revisions, ERP refusals, and credit retries, under any rule for spawning a collector, and whether
or not a collector watches its episode. The model's properties follow from it: `memosAccounted`,
`writeOffsRecorded`, `writtenOffHeld`, `approvedWriteOffs`, `nothingAfterWriteOff`.

The argument rests on facts about one memo key and the head, each kept by every step alone:

| fact             | what it says                                                                                |
|------------------|---------------------------------------------------------------------------------------------|
| `AppliedPosted`  | a match stands only under a memo that stands                                                |
| `PostedHead`     | a memo stands only under the head's key, the head `writingOff`, `writtenOff`, or `breached` |
| `WrittenOffHead` | under a `writtenOff` head the memo is matched in full and nothing is owed                   |

and what makes them inductive is what a collector's stage says of the revision it holds:

| fact                     | what it says                                                                                                                                                             |
|--------------------------|--------------------------------------------------------------------------------------------------------------------------------------------------------------------------|
| `Holds`, `HoldsApart`    | each collector past its claim or reclaim holds a `writingOff` revision of its own, keyed as its ERP steps are                                                            |
| `ClaimerKey`, `KeysLe`   | the claimer holds the key's first revision, so while that revision is the head no other collector sends a step under its key (`HeadMemoStands`, `Residual`, `KeepReady`) |
| `MemoGone`, `UnsentHeld` | a collector closes only over a key reversed or retired, and a key still unused is the head's                                                                             |

| the Quint model                               | here                                               |
|-----------------------------------------------|----------------------------------------------------|
| `revs`, a list                                | `revs`, a function, with `head` its last index     |
| `at`, `w`, `on`, `obs`                        | `asked`, `key`, `held`, `seen`                     |
| `dispute == "open"`                           | `disputed = true`                                  |
| `pc = "dead"` with `inflight = op`            | `pc = op` with `gone = true`                       |
| `late`, the call or write landing             | `Step.late`: the collector's own step, then `halt` |
| `late`, the call or write lost                | `Step.lost`                                        |
| `landOn` on a moved head or a full chain      | the `…Misses` and `…Dropped` steps                 |
| each `if` of an action                        | one constructor of `Act` or `Env` for each branch  |
| `TASKS`, four collectors                      | any type `ι`                                       |
| `MAX_REVISION`                                | `Params.room`, any predicate of the head           |
| `MAX_CRASHES`, `MAX_REFUSALS`, `MAX_ATTEMPTS` | `Params.maxCrashes`, `maxRefusals`, `maxAttempts`  |
| `canSpawn`                                    | `Params.canSpawn`, any predicate of the state      |
| `design.watchEpisode`                         | `Params.watch`, either value                       |
| `INVOICE`, `CREDIT`, the chargeback of 1      | `Params.invoice`, `credit` above zero, `back`      |
| `init`, collector 1 reading                   | `Init`, any collectors reading                     |
| `history`                                     | left out: it records the witnesses' runs           |

A dead collector's step in flight is that collector's own step, taken once with nothing after it,
so a death adds no case to the proof: `halt` only takes a collector out of the stages the
invariant speaks of (`Inv.halt`). `Step` takes every step the Quint model takes and some it does
not, so what holds of every run here holds of the model's:
- a late unapply or reverse may be refused, which spends a refusal where the model counts the call
  lost;
- a dead collector's late step sets its own `key` and `held`, which the model leaves alone; nothing
  reads a dead collector's locals again.
`Init` likewise admits the model's first state among others.

| hypothesis                                                            | where it enters                      |
|-----------------------------------------------------------------------|--------------------------------------|
| a revision lands only on the head it follows                          | `State.push`, each `…Lands` step     |
| the `writingOff` revision lands only on the revision approved         | `Act.claimLands`                     |
| the settlement records nothing over a `writingOff` head               | `Writes`                             |
| the settlement may record nothing over an open head, which the code's | `Env.settleOffered`                  |
| `offered` is here                                                     |                                      |
| a successor never keeps another's write-off                           | `Act.readReclaim`, `Act.lookupFinds` |
| a successor holds the head before it takes a write-off back           | `Act.reclaimLands`                   |
| a retire claims a key that names no entry                             | `Act.lookupRetires`                  |
| a write-off is kept with no residual, on a statement owing nothing    | `Act.statementKeeps`                 |
| no chargeback while a keep is in flight or after one landed           | `Env.chargeback`                     |
| a memo, an apply, an unapply, and a reverse land once per key         | the ERP steps of `Act`               |
| an approval, each ledger read or write, and each ERP call is one step | each constructor                     |

`Inv.refused_memo_moved`: a claimer whose memo is refused, its entry reversed or its key retired,
no longer holds the head, so the revision it lands after taking the write-off back lands nothing.
A memo the ERP refuses of its own accord is taken back the same way (`Act.memoDeclined`), and that
claimer may hold the head.

Not proved here: `withinBound`, which is false without a bound on deaths and, with
`Params.watch` false, false with no death at all; and `liveness`.
-/

namespace AgentFirm.WriteOff

/-- A revision's state on the chain; `opened` is the model's `open`. -/
inductive Status
  | opened | discharged | writingOff | writtenOff | breached
deriving DecidableEq, Repr

/-- A revision of the obligation. `keys` is the revision whose keys a `writingOff` revision's ERP
steps are sent under. -/
structure Rev where
  state : Status
  owed : Int
  episode : Nat
  keys : Nat

/-- What the ERP holds under a memo's key. -/
inductive Memo
  | none | posted | reversed | retired
deriving DecidableEq, Repr

/-- What the ERP holds under an apply's key. -/
inductive Match
  | none | applied | refused | undone
deriving DecidableEq, Repr

/-- Where a collector is: the step it takes next, or where it stopped. -/
inductive Pc
  | idle | read | ask | deny | check | claim | reclaim | memo | apply | statement | keep | lookup
  | unapply | reverse | closing | close | strand | breach
  | dead | doneSettled | doneStranded | doneDisputed | doneSuperseded
deriving DecidableEq, Repr

/-- Where the settlement's credit is. -/
inductive Credit
  | pending | checked | refused | recording | statement | posted | unposted
deriving DecidableEq, Repr

/-- The stages at which a collector holds a `writingOff` revision. -/
def Pc.holding : Pc → Bool
  | .memo | .apply | .statement | .keep | .lookup | .unapply | .reverse | .closing | .close
  | .strand | .breach => true
  | _ => false

/-- The stages only the collector that claimed a write-off reaches before it undoes anything. -/
def Pc.claiming : Pc → Bool
  | .memo | .apply | .statement | .keep => true
  | _ => false

/-- The claiming stages after the memo's step. -/
def Pc.applying : Pc → Bool
  | .apply | .statement | .keep => true
  | _ => false

/-- The stages reached only once the memo's key names an entry. -/
def Pc.sent : Pc → Bool
  | .apply | .statement | .keep | .unapply | .reverse | .strand | .breach => true
  | _ => false

/-- The stages at which a collector has asked a write-off of an open revision. -/
def Pc.asking : Pc → Bool
  | .ask | .deny | .check | .claim => true
  | _ => false

/-- The steps that are one ERP call or one ledger write, which may land after a death. -/
def Pc.sends : Pc → Bool
  | .memo | .apply | .unapply | .reverse | .lookup | .claim | .reclaim | .keep | .close | .breach
  | .strand | .deny => true
  | _ => false

/-- A collector that runs: neither unspawned, nor dead, nor done. -/
def Pc.live : Pc → Bool
  | .idle | .dead | .doneSettled | .doneStranded | .doneDisputed | .doneSuperseded => false
  | _ => true

/-- The ledger, the ERP, the collectors and the settlement. -/
structure State (ι : Type) where
  revs : Nat → Rev
  head : Nat
  approved : Nat → Prop
  stranded : Nat → Prop
  disputed : Bool
  owed : Int
  memo : Nat → Memo
  memoAmount : Nat → Int
  applied : Nat → Match
  matched : Nat → Int
  chargedBack : Bool
  remitted : Bool
  pc : ι → Pc
  gone : ι → Bool
  ep : ι → Nat
  asked : ι → Nat
  key : ι → Nat
  held : ι → Nat
  left : ι → Int
  seen : ι → Int
  crashes : Nat
  refusals : Nat
  credit : Credit
  seenRev : Nat
  seenOwed : Int
  attempts : Nat
  creditAfterWriteOff : Prop

variable {ι : Type} [DecidableEq ι]

/-- The head's revision. -/
def State.top (s : State ι) : Rev := s.revs s.head

/-- A revision landed on the head. -/
def State.push (s : State ι) (r : Rev) : State ι :=
  { s with revs := Function.update s.revs (s.head + 1) r, head := s.head + 1 }

/-- What a statement owing `o` records: discharged, or open and owing `o`. -/
def observed (o : Int) (e : Nat) : Rev :=
  if o = 0 then ⟨.discharged, 0, e, 0⟩ else ⟨.opened, o, e, 0⟩

/-- What a run is bounded by, how collectors are spawned, and the design's one rule the proof
does not use. -/
structure Params (ι : Type) where
  invoice : Int
  credit : Int
  credit_pos : 0 < credit
  back : Int
  maxCrashes : Nat
  maxRefusals : Nat
  maxAttempts : Nat
  /-- Whether a chain with this head has room for another revision. -/
  room : Nat → Prop
  /-- Whether a collector stops once the head is another episode's. -/
  watch : Bool
  /-- When the settlement spawns a collector. -/
  canSpawn : State ι → ι → Prop

/-- A collector that watches its episode stops on a head of another. -/
def Stops (P : Params ι) (s : State ι) (i : ι) : Prop :=
  P.watch = true ∧ s.top.episode ≠ s.ep i

/-- One step of collector `i`, alive or landing late. -/
inductive Act (P : Params ι) (i : ι) : State ι → State ι → Prop
  | readSuperseded {s} : s.pc i = .read → Stops P s i →
      Act P i s { s with pc := Function.update s.pc i .doneSuperseded }
  | readBreach {s} : s.pc i = .read → ¬ Stops P s i → s.top.state = .writingOff →
      s.stranded s.head → P.room s.head →
      Act P i s { s.push ⟨.breached, s.top.owed, s.top.episode, s.top.keys⟩ with
        pc := Function.update s.pc i .doneStranded }
  | readBreachDropped {s} : s.pc i = .read → ¬ Stops P s i → s.top.state = .writingOff →
      s.stranded s.head → ¬ P.room s.head →
      Act P i s { s with pc := Function.update s.pc i .doneStranded }
  | readReclaim {s} : s.pc i = .read → ¬ Stops P s i → s.top.state = .writingOff →
      ¬ s.stranded s.head →
      Act P i s { s with
        pc := Function.update s.pc i .reclaim, asked := Function.update s.asked i s.head }
  | readSettled {s} : s.pc i = .read → ¬ Stops P s i →
      s.top.state = .discharged ∨ s.top.state = .writtenOff ∨ s.top.state = .breached →
      Act P i s { s with pc := Function.update s.pc i .doneSettled }
  | readDisputed {s} : s.pc i = .read → ¬ Stops P s i → s.top.state = .opened →
      s.disputed = true →
      Act P i s { s with pc := Function.update s.pc i .doneDisputed }
  | readObserve {s} : s.pc i = .read → ¬ Stops P s i → s.top.state = .opened →
      s.disputed = false → s.owed ≠ s.top.owed → P.room s.head →
      Act P i s (s.push (observed s.owed s.top.episode))
  | readObserveDropped {s} : s.pc i = .read → ¬ Stops P s i → s.top.state = .opened →
      s.disputed = false → s.owed ≠ s.top.owed → ¬ P.room s.head →
      Act P i s s
  | readAsk {s} : s.pc i = .read → ¬ Stops P s i → s.top.state = .opened →
      s.disputed = false → s.owed = s.top.owed →
      Act P i s { s with
        pc := Function.update s.pc i .ask, asked := Function.update s.asked i s.head }
  | ask {s} : s.pc i = .ask →
      Act P i s { s with
        approved := fun m => m = s.asked i ∨ s.approved m,
        pc := Function.update s.pc i .check }
  | askRefused {s} : s.pc i = .ask →
      Act P i s { s with pc := Function.update s.pc i .deny }
  | denyLands {s} : s.pc i = .deny → s.head = s.asked i → P.room s.head →
      Act P i s { s.push ⟨.breached, (s.revs (s.asked i)).owed, (s.revs (s.asked i)).episode, 0⟩ with
        pc := Function.update s.pc i .read }
  | denyMisses {s} : s.pc i = .deny → ¬ (s.head = s.asked i ∧ P.room s.head) →
      Act P i s { s with pc := Function.update s.pc i .read }
  | checkMoved {s} : s.pc i = .check → s.head ≠ s.asked i →
      Act P i s { s with pc := Function.update s.pc i .read }
  | checkDisputed {s} : s.pc i = .check → s.head = s.asked i → s.disputed = true →
      Act P i s { s with pc := Function.update s.pc i .doneDisputed }
  | checkObserve {s} : s.pc i = .check → s.head = s.asked i → s.disputed = false →
      s.owed ≠ s.top.owed → P.room s.head →
      Act P i s { s.push (observed s.owed s.top.episode) with
        pc := Function.update s.pc i .read }
  | checkObserveDropped {s} : s.pc i = .check → s.head = s.asked i → s.disputed = false →
      s.owed ≠ s.top.owed → ¬ P.room s.head →
      Act P i s { s with pc := Function.update s.pc i .read }
  | checkClaim {s} : s.pc i = .check → s.head = s.asked i → s.disputed = false →
      s.owed = s.top.owed →
      Act P i s { s with pc := Function.update s.pc i .claim }
  | claimLands {s} : s.pc i = .claim → s.head = s.asked i → P.room s.head →
      Act P i s { s.push ⟨.writingOff, (s.revs (s.asked i)).owed, s.top.episode, s.head + 1⟩ with
        pc := Function.update s.pc i .memo,
        key := Function.update s.key i (s.head + 1),
        held := Function.update s.held i (s.head + 1) }
  | claimMisses {s} : s.pc i = .claim → ¬ (s.head = s.asked i ∧ P.room s.head) →
      Act P i s { s with pc := Function.update s.pc i .read }
  | reclaimLands {s} : s.pc i = .reclaim → s.head = s.asked i → P.room s.head →
      Act P i s { s.push ⟨.writingOff, (s.revs (s.asked i)).owed, (s.revs (s.asked i)).episode,
            (s.revs (s.asked i)).keys⟩ with
        pc := Function.update s.pc i .lookup,
        key := Function.update s.key i (s.revs (s.asked i)).keys,
        held := Function.update s.held i (s.head + 1) }
  | reclaimMisses {s} : s.pc i = .reclaim → ¬ (s.head = s.asked i ∧ P.room s.head) →
      Act P i s { s with pc := Function.update s.pc i .read }
  | memoPosts {s} : s.pc i = .memo → s.memo (s.key i) = .none →
      Act P i s { s with
        memo := Function.update s.memo (s.key i) .posted,
        memoAmount := Function.update s.memoAmount (s.key i) (s.revs (s.key i)).owed,
        pc := Function.update s.pc i .apply }
  | memoStands {s} : s.pc i = .memo → s.memo (s.key i) = .posted →
      Act P i s { s with pc := Function.update s.pc i .apply }
  | memoRefused {s} : s.pc i = .memo →
      s.memo (s.key i) = .reversed ∨ s.memo (s.key i) = .retired →
      Act P i s { s with pc := Function.update s.pc i .lookup }
  | memoDeclined {s} : s.pc i = .memo → s.refusals < P.maxRefusals →
      Act P i s { s with pc := Function.update s.pc i .lookup, refusals := s.refusals + 1 }
  | applyMatches {s} : s.pc i = .apply → s.applied (s.key i) = .none →
      s.memo (s.key i) = .posted → 0 < s.owed →
      Act P i s { s with
        owed := s.owed - min (s.memoAmount (s.key i)) s.owed,
        applied := Function.update s.applied (s.key i) .applied,
        matched := Function.update s.matched (s.key i) (min (s.memoAmount (s.key i)) s.owed),
        left := Function.update s.left i
          (s.memoAmount (s.key i) - min (s.memoAmount (s.key i)) s.owed),
        pc := Function.update s.pc i .statement }
  | applyRefused {s} : s.pc i = .apply → s.applied (s.key i) = .none →
      ¬ (s.memo (s.key i) = .posted ∧ 0 < s.owed) →
      Act P i s { s with
        applied := Function.update s.applied (s.key i) .refused,
        left := Function.update s.left i (-1),
        pc := Function.update s.pc i .statement }
  | applyAnswers {s} : s.pc i = .apply → s.applied (s.key i) = .applied →
      Act P i s { s with
        left := Function.update s.left i (s.memoAmount (s.key i) - s.matched (s.key i)),
        pc := Function.update s.pc i .statement }
  | applyVoid {s} : s.pc i = .apply →
      s.applied (s.key i) = .refused ∨ s.applied (s.key i) = .undone →
      Act P i s { s with
        left := Function.update s.left i (-1),
        pc := Function.update s.pc i .statement }
  | statementKeeps {s} : s.pc i = .statement → s.left i = 0 → s.owed = 0 →
      Act P i s { s with
        pc := Function.update s.pc i .keep, seen := Function.update s.seen i s.owed }
  | statementUndoes {s} : s.pc i = .statement → ¬ (s.left i = 0 ∧ s.owed = 0) →
      Act P i s { s with
        pc := Function.update s.pc i .unapply, seen := Function.update s.seen i s.owed }
  | keepLands {s} : s.pc i = .keep → s.head = s.held i → P.room s.head →
      Act P i s { s.push ⟨.writtenOff, s.seen i, (s.revs (s.held i)).episode, s.key i⟩ with
        pc := Function.update s.pc i .read }
  | keepMisses {s} : s.pc i = .keep → ¬ (s.head = s.held i ∧ P.room s.head) →
      Act P i s { s with pc := Function.update s.pc i .read }
  | lookupRetires {s} : s.pc i = .lookup → s.memo (s.key i) = .none →
      Act P i s { s with
        memo := Function.update s.memo (s.key i) .retired,
        pc := Function.update s.pc i .closing }
  | lookupFinds {s} : s.pc i = .lookup → s.memo (s.key i) = .posted →
      Act P i s { s with pc := Function.update s.pc i .unapply }
  | lookupVoid {s} : s.pc i = .lookup →
      s.memo (s.key i) = .reversed ∨ s.memo (s.key i) = .retired →
      Act P i s { s with pc := Function.update s.pc i .closing }
  | unapplyRestores {s} : s.pc i = .unapply → s.applied (s.key i) = .applied →
      Act P i s { s with
        owed := s.owed + s.matched (s.key i),
        applied := Function.update s.applied (s.key i) .undone,
        pc := Function.update s.pc i .reverse }
  | unapplyClaims {s} : s.pc i = .unapply → s.applied (s.key i) ≠ .applied →
      Act P i s { s with
        applied := Function.update s.applied (s.key i) .undone,
        pc := Function.update s.pc i .reverse }
  | unapplyRefused {s} : s.pc i = .unapply → s.refusals < P.maxRefusals →
      Act P i s { s with pc := Function.update s.pc i .strand, refusals := s.refusals + 1 }
  | reverseLands {s} : s.pc i = .reverse → s.memo (s.key i) = .posted →
      Act P i s { s with
        memo := Function.update s.memo (s.key i) .reversed,
        pc := Function.update s.pc i .closing }
  | reverseReplayed {s} : s.pc i = .reverse → s.memo (s.key i) ≠ .posted →
      Act P i s { s with pc := Function.update s.pc i .closing }
  | reverseRefused {s} : s.pc i = .reverse → s.refusals < P.maxRefusals →
      Act P i s { s with pc := Function.update s.pc i .strand, refusals := s.refusals + 1 }
  | closing {s} : s.pc i = .closing →
      Act P i s { s with
        pc := Function.update s.pc i .close, seen := Function.update s.seen i s.owed }
  | closeLands {s} : s.pc i = .close → s.head = s.held i → P.room s.head →
      Act P i s { s.push (observed (s.seen i) (s.revs (s.held i)).episode) with
        pc := Function.update s.pc i .read }
  | closeMisses {s} : s.pc i = .close → ¬ (s.head = s.held i ∧ P.room s.head) →
      Act P i s { s with pc := Function.update s.pc i .read }
  | strand {s} : s.pc i = .strand →
      Act P i s { s with
        stranded := fun m => m = s.held i ∨ s.stranded m,
        pc := Function.update s.pc i .breach }
  | breachLands {s} : s.pc i = .breach → s.head = s.held i → P.room s.head →
      Act P i s { s.push ⟨.breached, (s.revs (s.held i)).owed, (s.revs (s.held i)).episode,
            (s.revs (s.held i)).keys⟩ with
        pc := Function.update s.pc i .doneStranded }
  | breachMisses {s} : s.pc i = .breach → ¬ (s.head = s.held i ∧ P.room s.head) →
      Act P i s { s with pc := Function.update s.pc i .doneStranded }

/-- A dead collector after its step in flight landed or was lost: it takes no step again. -/
def State.halt (s : State ι) (i : ι) : State ι :=
  { s with pc := Function.update s.pc i .dead }

/-- Whether `_revised` writes over the revision the settlement read: never over a `writingOff`
one. -/
def Writes (s : State ι) : Prop :=
  ((s.revs s.seenRev).state = .opened
      ∧ (s.seenOwed ≠ (s.revs s.seenRev).owed ∨ s.seenOwed = 0))
    ∨ ((s.revs s.seenRev).state = .discharged ∧ 0 < s.seenOwed)

/-- The revision `_revised` writes: a discharged obligation owing again reopens in a new episode. -/
def settled (s : State ι) : Rev :=
  observed s.seenOwed
    (if (s.revs s.seenRev).state = .discharged then (s.revs s.seenRev).episode + 1
     else (s.revs s.seenRev).episode)

/-- Nothing runs or waits to run, and nothing is left for a collector to take up. -/
def Quiet (P : Params ι) (s : State ι) : Prop :=
  (∀ i, (s.pc i).live = false ∧ ¬ P.canSpawn s i)
    ∧ (s.credit = .posted ∨ s.credit = .unposted)
    ∧ ¬ (s.top.state = .discharged ∧ 0 < s.owed)
    ∧ s.top.state ≠ .writingOff

/-- A step that is no collector's: a death, a spawn, the settlement, the customer, the bank. -/
inductive Env (P : Params ι) : State ι → State ι → Prop
  | crashSent {s} (i : ι) : s.gone i = false → (s.pc i).sends = true →
      s.crashes < P.maxCrashes →
      Env P s { s with gone := Function.update s.gone i true, crashes := s.crashes + 1 }
  | crashDead {s} (i : ι) : s.gone i = false → (s.pc i).live = true →
      s.crashes < P.maxCrashes →
      Env P s { s with pc := Function.update s.pc i .dead, crashes := s.crashes + 1 }
  | spawn {s} (i : ι) : P.canSpawn s i → s.pc i = .idle →
      Env P s { s with
        pc := Function.update s.pc i .read, ep := Function.update s.ep i s.top.episode }
  | creditCheckWrittenOff {s} : s.credit = .pending → s.top.state = .writtenOff →
      Env P s { s with credit := .unposted, disputed := false }
  | creditCheck {s} : s.credit = .pending → s.top.state ≠ .writtenOff →
      Env P s { s with credit := .checked }
  | creditLands {s} : s.credit = .checked → P.credit ≤ s.owed →
      Env P s { s with
        owed := s.owed - P.credit, credit := .recording,
        creditAfterWriteOff := s.top.state = .writtenOff ∨ s.creditAfterWriteOff }
  | creditRefused {s} : s.credit = .checked → s.owed < P.credit ∨ s.refusals < P.maxRefusals →
      Env P s { s with
        credit := .refused,
        refusals := if s.owed < P.credit then s.refusals else s.refusals + 1 }
  | settleRead {s} : s.credit = .recording →
      Env P s { s with seenRev := s.head, seenOwed := s.owed, credit := .statement }
  | settleNothing {s} : s.credit = .statement → ¬ Writes s →
      Env P s { s with credit := .posted, disputed := false }
  | settleOffered {s} : s.credit = .statement → (s.revs s.seenRev).state = .opened →
      Env P s { s with credit := .posted, disputed := false }
  | settleLands {s} : s.credit = .statement → Writes s → s.head = s.seenRev → P.room s.head →
      Env P s { s.push (settled s) with credit := .posted, disputed := false }
  | settleMoved {s} : s.credit = .statement → Writes s →
      ¬ (s.head = s.seenRev ∧ P.room s.head) →
      Env P s { s with credit := .recording }
  | resolveByPerson {s} : s.credit = .refused → s.disputed = true →
      Env P s { s with disputed := false }
  | retryAgain {s} : s.credit = .refused → s.attempts < P.maxAttempts →
      Env P s { s with credit := .pending, attempts := s.attempts + 1 }
  | retryEnds {s} : s.credit = .refused → ¬ s.attempts < P.maxAttempts →
      Env P s { s with credit := .unposted, disputed := false }
  | remit {s} : s.remitted = false → 0 < s.owed →
      Env P s { s with owed := 0, remitted := true }
  | chargeback {s} : s.chargedBack = false → s.top.state ≠ .writtenOff →
      s.top.state ≠ .breached → (∀ j, s.pc j ≠ .keep) →
      Env P s { s with owed := s.owed + P.back, chargedBack := true }
  | repass {s} : s.credit = .posted → s.top.state = .discharged → 0 < s.owed →
      Env P s { s with credit := .recording }

/-- One step of the model. A dead collector's step in flight lands (`late`) or is lost (`lost`),
and either way the collector takes no step after it. -/
inductive Step (P : Params ι) : State ι → State ι → Prop
  | live {s s'} (i : ι) : s.gone i = false → Act P i s s' → Step P s s'
  | late {s s'} (i : ι) : s.gone i = true → Act P i s s' → Step P s (s'.halt i)
  | lost {s} (i : ι) : s.gone i = true → Step P s (s.halt i)
  | env {s s'} : Env P s s' → Step P s s'
  | stutter {s} : Quiet P s → Step P s s

/-- The model's first state, with any collectors reading and the rest unspawned. -/
structure Init (P : Params ι) (s : State ι) : Prop where
  revs : s.revs 0 = ⟨.opened, P.invoice, 0, 0⟩
  head : s.head = 0
  approved : ∀ m, ¬ s.approved m
  stranded : ∀ m, ¬ s.stranded m
  disputed : s.disputed = true
  owed : s.owed = P.invoice
  memo : ∀ k, s.memo k = .none
  applied : ∀ k, s.applied k = .none
  pc : ∀ i, s.pc i = .idle ∨ s.pc i = .read
  gone : ∀ i, s.gone i = false
  credit : s.credit = .pending
  creditAfterWriteOff : ¬ s.creditAfterWriteOff

/-- What a run reaches. -/
def Reachable (P : Params ι) (s : State ι) : Prop :=
  ∃ s₀, Init P s₀ ∧ Relation.ReflTransGen (Step P) s₀ s

/-! ## The invariant

Each clause is a definition, and each clause's `act` theorem names the clauses it rests on, so the
theorems' signatures are the dependency graph of the induction. -/

/-- A `writingOff` revision is keyed by a revision at or before it, never the first. -/
def KeysLe (s : State ι) : Prop :=
  ∀ m, m ≤ s.head → (s.revs m).state = .writingOff →
    1 ≤ (s.revs m).keys ∧ (s.revs m).keys ≤ m

/-- A `writingOff` revision follows an open revision a person approved, keyed by itself, or a
`writingOff` revision, keyed as it: the model's `approvedWriteOffs`. -/
def ApprovedWriteOffs (s : State ι) : Prop :=
  ∀ m, m < s.head → (s.revs (m + 1)).state = .writingOff →
    (s.approved m ∧ (s.revs m).state = .opened ∧ (s.revs (m + 1)).keys = m + 1)
      ∨ ((s.revs m).state = .writingOff ∧ (s.revs (m + 1)).keys = (s.revs m).keys)

/-- Nothing follows a `writtenOff` or a `breached` revision. -/
def Terminal (s : State ι) : Prop :=
  ∀ m, m < s.head → (s.revs m).state ≠ .writtenOff ∧ (s.revs m).state ≠ .breached

/-- A `writtenOff` revision records a statement owing nothing. -/
def KeptOwesNothing (s : State ι) : Prop :=
  ∀ m, m ≤ s.head → (s.revs m).state = .writtenOff → (s.revs m).owed = 0

/-- A `breached` revision is a refused write-off's, under no write-off's keys, or is keyed as a
revision recorded stranded. -/
def BreachedStranded (s : State ι) : Prop :=
  ∀ m, m ≤ s.head → (s.revs m).state = .breached → (s.revs m).keys = 0 ∨
    ∃ j, j ≤ s.head ∧ s.stranded j ∧ (s.revs j).keys = (s.revs m).keys

/-- No memo is sent under key 0, which no write-off has. -/
def ZeroUnused (s : State ι) : Prop :=
  s.memo 0 = .none

/-- A revision recorded stranded is on the chain, and its key is not unused. -/
def StrandedSent (s : State ι) : Prop :=
  ∀ j, s.stranded j → j ≤ s.head ∧ s.memo (s.revs j).keys ≠ .none

/-- The revision a collector asked a write-off of is open. -/
def AskedOpen (s : State ι) : Prop :=
  ∀ i, (s.pc i).asking = true → s.asked i ≤ s.head ∧ (s.revs (s.asked i)).state = .opened

/-- Past the ask, that revision is approved. -/
def AskedApproved (s : State ι) : Prop :=
  ∀ i, s.pc i = .check ∨ s.pc i = .claim → s.approved (s.asked i)

/-- The revision a successor reclaims is `writingOff`. -/
def ReclaimHead (s : State ι) : Prop :=
  ∀ i, s.pc i = .reclaim → s.asked i ≤ s.head ∧ (s.revs (s.asked i)).state = .writingOff

/-- A collector holds a `writingOff` revision keyed as its ERP steps are. -/
def Holds (s : State ι) : Prop :=
  ∀ i, (s.pc i).holding = true →
    s.held i ≤ s.head ∧ (s.revs (s.held i)).state = .writingOff
      ∧ (s.revs (s.held i)).keys = s.key i

/-- No two collectors hold one revision. -/
def HoldsApart (s : State ι) : Prop :=
  ∀ i j, (s.pc i).holding = true → (s.pc j).holding = true → s.held i = s.held j → i = j

/-- The collector that claimed a write-off holds the revision that keys it. -/
def ClaimerKey (s : State ι) : Prop :=
  ∀ i, (s.pc i).claiming = true → s.held i = s.key i

/-- Past the memo's step, or a lookup that found an entry, the key is not unused. -/
def MemoSent (s : State ι) : Prop :=
  ∀ i, (s.pc i).sent = true → s.memo (s.key i) ≠ .none

/-- A collector closes only over a key whose entry is reversed, or that is retired. -/
def MemoGone (s : State ι) : Prop :=
  ∀ i, s.pc i = .closing ∨ s.pc i = .close →
    s.memo (s.key i) = .reversed ∨ s.memo (s.key i) = .retired

/-- A reverse is sent only after its unapply landed. -/
def ReverseAfterUnapply (s : State ι) : Prop :=
  ∀ i, s.pc i = .reverse → s.applied (s.key i) = .undone

/-- A breach is sent only after its strand landed. -/
def BreachStranded (s : State ι) : Prop :=
  ∀ i, s.pc i = .breach → s.stranded (s.held i)

/-- While the claimer's revision is the head, its memo stands. -/
def HeadMemoStands (s : State ι) : Prop :=
  ∀ i, (s.pc i).applying = true → s.held i = s.head → s.memo (s.key i) = .posted

/-- No key past the head is used. -/
def FreshKeys (s : State ι) : Prop :=
  ∀ k, s.head < k → s.memo k = .none

/-- While the claimer's revision is the head, its key is unused or its memo stands: no other
collector retired the key or reversed the memo. -/
def MemoOpen (s : State ι) : Prop :=
  ∀ i, s.pc i = .memo → s.held i = s.head →
    s.memo (s.key i) = .none ∨ s.memo (s.key i) = .posted

/-- While the claimer's revision is the head, an apply that left nothing to match matched the memo
in full. -/
def Residual (s : State ι) : Prop :=
  ∀ i, s.pc i = .statement → s.held i = s.head → s.left i = 0 →
    s.applied (s.key i) = .applied ∧ s.matched (s.key i) = s.memoAmount (s.key i)

/-- A keep records a statement that owed nothing. -/
def KeptSeen (s : State ι) : Prop :=
  ∀ i, s.pc i = .keep → s.seen i = 0

/-- While a keep's revision is the head, its memo is matched in full and nothing is owed. -/
def KeepReady (s : State ι) : Prop :=
  ∀ i, s.pc i = .keep → s.held i = s.head →
    s.applied (s.key i) = .applied ∧ s.matched (s.key i) = s.memoAmount (s.key i) ∧ s.owed = 0

/-- A match stands only under a memo that stands. -/
def AppliedPosted (s : State ι) : Prop :=
  ∀ k, s.applied k = .applied → s.memo k = .posted

/-- A `writingOff` revision whose key is unused is continued to the head by `writingOff` revisions
keyed as it. -/
def UnsentHeld (s : State ι) : Prop :=
  ∀ m, m ≤ s.head → (s.revs m).state = .writingOff → s.memo (s.revs m).keys = .none →
    s.top.state = .writingOff ∧ s.top.keys = (s.revs m).keys

/-- A memo stands only under the head's key, and only while the head is `writingOff`, `writtenOff`
or `breached`: at most one memo stands. -/
def PostedHead (s : State ι) : Prop :=
  ∀ k, s.memo k = .posted →
    s.top.keys = k ∧ (s.top.state = .writingOff ∨ s.top.state = .writtenOff
      ∨ s.top.state = .breached)

/-- Under a `writtenOff` head the memo stands matched in full, nothing is owed, and no collector
holds a revision of its key. -/
def WrittenOffHead (s : State ι) : Prop :=
  s.top.state = .writtenOff →
    s.memo s.top.keys = .posted ∧ s.applied s.top.keys = .applied
      ∧ s.matched s.top.keys = s.memoAmount s.top.keys ∧ s.owed = 0
      ∧ ∀ i, (s.pc i).holding = true → s.key i ≠ s.top.keys

/-- No credit landed on a written-off obligation: the model's `nothingAfterWriteOff`. -/
def NoCreditAfter (s : State ι) : Prop :=
  ¬ s.creditAfterWriteOff

/-- What every reachable state satisfies, quiet or not: the chain's shape, what each collector's
stage says of the revision it asked or holds and of its key in the ERP, and the facts the
properties rest on, `AppliedPosted`, `PostedHead` and `WrittenOffHead`. -/
structure Inv (s : State ι) : Prop where
  keysLe : KeysLe s
  approvedWriteOffs : ApprovedWriteOffs s
  terminal : Terminal s
  keptOwesNothing : KeptOwesNothing s
  breachedStranded : BreachedStranded s
  zeroUnused : ZeroUnused s
  strandedSent : StrandedSent s
  askedOpen : AskedOpen s
  askedApproved : AskedApproved s
  reclaimHead : ReclaimHead s
  holds : Holds s
  holdsApart : HoldsApart s
  claimerKey : ClaimerKey s
  memoSent : MemoSent s
  memoGone : MemoGone s
  reverseAfterUnapply : ReverseAfterUnapply s
  breachStranded : BreachStranded s
  headMemoStands : HeadMemoStands s
  freshKeys : FreshKeys s
  memoOpen : MemoOpen s
  residual : Residual s
  keptSeen : KeptSeen s
  keepReady : KeepReady s
  appliedPosted : AppliedPosted s
  unsentHeld : UnsentHeld s
  postedHead : PostedHead s
  writtenOffHead : WrittenOffHead s
  noCreditAfter : NoCreditAfter s

/-! ## Preservation of the invariant by each step -/

theorem Pc.holding_of_applying {p : Pc} : p.applying = true → p.holding = true := by
  cases p <;> simp [Pc.applying, Pc.holding]

theorem Pc.claiming_of_applying {p : Pc} : p.applying = true → p.claiming = true := by
  cases p <;> simp [Pc.applying, Pc.claiming]

theorem Pc.holding_of_claiming {p : Pc} : p.claiming = true → p.holding = true := by
  cases p <;> simp [Pc.claiming, Pc.holding]

theorem Pc.holding_of_sent {p : Pc} : p.sent = true → p.holding = true := by
  cases p <;> simp [Pc.sent, Pc.holding]

theorem Memo.eq_cases (m : Memo) : m = .none ∨ m = .posted ∨ m = .reversed ∨ m = .retired := by
  cases m <;> simp

/-- Closes a goal about a state after one step, the clauses it rests on unfolded in context. -/
syntax "wo_close" : tactic
macro_rules
  | `(tactic| wo_close) => `(tactic |
      ((try simp only [State.push, State.top, State.halt, Writes, settled,
          Function.update_apply] at *) <;>
        grind only [Pc.holding, Pc.claiming, Pc.applying, Pc.sent, Pc.asking, observed,
          → Pc.holding_of_applying, → Pc.claiming_of_applying, → Pc.holding_of_claiming,
          → Pc.holding_of_sent]))

variable {P : Params ι} {s s' : State ι} {i : ι}

/-! ### A collector's step, alive or landing late -/

theorem KeysLe.act (h0 : KeysLe s) (h1 : ReclaimHead s)
    (a : Act P i s s') : KeysLe s' := by
  unfold KeysLe ReclaimHead at *
  cases a <;> wo_close

theorem ApprovedWriteOffs.act (h0 : ApprovedWriteOffs s) (h1 : AskedOpen s) (h2 : AskedApproved s)
    (h3 : ReclaimHead s)
    (a : Act P i s s') : ApprovedWriteOffs s' := by
  unfold ApprovedWriteOffs AskedOpen AskedApproved ReclaimHead at *
  cases a <;> wo_close

theorem Terminal.act (h0 : Terminal s) (h1 : AskedOpen s) (h2 : ReclaimHead s) (h3 : Holds s)
    (a : Act P i s s') : Terminal s' := by
  unfold Terminal AskedOpen ReclaimHead Holds at *
  cases a <;> wo_close

theorem KeptOwesNothing.act (h0 : KeptOwesNothing s) (h1 : KeptSeen s)
    (a : Act P i s s') : KeptOwesNothing s' := by
  unfold KeptOwesNothing KeptSeen at *
  cases a <;> wo_close

theorem BreachedStranded.act (h0 : BreachedStranded s) (h1 : BreachStranded s)
    (a : Act P i s s') : BreachedStranded s' := by
  unfold BreachedStranded BreachStranded at *
  cases a <;> wo_close

theorem ZeroUnused.act (h0 : ZeroUnused s) (h1 : Holds s) (h2 : KeysLe s)
    (a : Act P i s s') : ZeroUnused s' := by
  unfold ZeroUnused Holds KeysLe at *
  cases a <;> wo_close

theorem StrandedSent.act (h0 : StrandedSent s) (h1 : Holds s) (h2 : MemoSent s)
    (a : Act P i s s') : StrandedSent s' := by
  unfold StrandedSent Holds MemoSent at *
  cases a <;> wo_close

theorem AskedOpen.act (h0 : AskedOpen s)
    (a : Act P i s s') : AskedOpen s' := by
  unfold AskedOpen at *
  cases a <;> wo_close

theorem AskedApproved.act (h0 : AskedApproved s)
    (a : Act P i s s') : AskedApproved s' := by
  unfold AskedApproved at *
  cases a <;> wo_close

theorem ReclaimHead.act (h0 : ReclaimHead s)
    (a : Act P i s s') : ReclaimHead s' := by
  unfold ReclaimHead at *
  cases a <;> wo_close

theorem Holds.act (h0 : Holds s)
    (a : Act P i s s') : Holds s' := by
  unfold Holds at *
  cases a <;> wo_close

theorem HoldsApart.act (h0 : HoldsApart s) (h1 : Holds s)
    (a : Act P i s s') : HoldsApart s' := by
  unfold HoldsApart Holds at *
  cases a <;> wo_close

theorem ClaimerKey.act (h0 : ClaimerKey s)
    (a : Act P i s s') : ClaimerKey s' := by
  unfold ClaimerKey at *
  cases a <;> wo_close

theorem MemoSent.act (h0 : MemoSent s)
    (a : Act P i s s') : MemoSent s' := by
  unfold MemoSent at *
  cases a <;> wo_close

theorem MemoGone.act (h0 : MemoGone s) (h1 : MemoSent s)
    (a : Act P i s s') : MemoGone s' := by
  unfold MemoGone MemoSent at *
  have hm := fun k => Memo.eq_cases (s.memo k)
  cases a <;> wo_close

theorem ReverseAfterUnapply.act (h0 : ReverseAfterUnapply s)
    (a : Act P i s s') : ReverseAfterUnapply s' := by
  unfold ReverseAfterUnapply at *
  cases a <;> wo_close

theorem BreachStranded.act (h0 : BreachStranded s)
    (a : Act P i s s') : BreachStranded s' := by
  unfold BreachStranded at *
  cases a <;> wo_close

theorem HeadMemoStands.act (h0 : HeadMemoStands s) (h1 : Holds s) (h2 : HoldsApart s)
    (h3 : ClaimerKey s) (h4 : KeysLe s)
    (a : Act P i s s') : HeadMemoStands s' := by
  unfold HeadMemoStands Holds HoldsApart ClaimerKey KeysLe at *
  cases a <;> wo_close

theorem FreshKeys.act (h0 : FreshKeys s) (h1 : Holds s) (h2 : KeysLe s)
    (a : Act P i s s') : FreshKeys s' := by
  unfold FreshKeys Holds KeysLe at *
  cases a <;> wo_close

theorem MemoOpen.act (h0 : MemoOpen s) (h1 : Holds s) (h2 : HoldsApart s) (h3 : ClaimerKey s)
    (h4 : KeysLe s) (h5 : FreshKeys s)
    (a : Act P i s s') : MemoOpen s' := by
  unfold MemoOpen Holds HoldsApart ClaimerKey KeysLe FreshKeys at *
  cases a <;> wo_close

theorem Residual.act (h0 : Residual s) (h1 : HeadMemoStands s) (h2 : Holds s) (h3 : HoldsApart s)
    (h4 : ClaimerKey s) (h5 : KeysLe s)
    (a : Act P i s s') : Residual s' := by
  unfold Residual HeadMemoStands Holds HoldsApart ClaimerKey KeysLe at *
  cases a <;> wo_close

theorem KeptSeen.act (h0 : KeptSeen s)
    (a : Act P i s s') : KeptSeen s' := by
  unfold KeptSeen at *
  cases a <;> wo_close

theorem KeepReady.act (h0 : KeepReady s) (h1 : Residual s) (h2 : AppliedPosted s)
    (h3 : PostedHead s) (h4 : Holds s) (h5 : HoldsApart s) (h6 : ClaimerKey s) (h7 : KeysLe s)
    (a : Act P i s s') : KeepReady s' := by
  unfold KeepReady Residual AppliedPosted PostedHead Holds HoldsApart ClaimerKey KeysLe at *
  cases a <;> wo_close

theorem AppliedPosted.act (h0 : AppliedPosted s) (h1 : ReverseAfterUnapply s)
    (a : Act P i s s') : AppliedPosted s' := by
  unfold AppliedPosted ReverseAfterUnapply at *
  cases a <;> wo_close

theorem UnsentHeld.act (h0 : UnsentHeld s) (h1 : AskedOpen s) (h2 : Holds s) (h3 : MemoSent s)
    (h4 : MemoGone s) (h5 : StrandedSent s)
    (a : Act P i s s') : UnsentHeld s' := by
  unfold UnsentHeld AskedOpen Holds MemoSent MemoGone StrandedSent at *
  cases a <;> wo_close

theorem PostedHead.act (h0 : PostedHead s) (h1 : UnsentHeld s) (h2 : Holds s) (h3 : MemoGone s)
    (h4 : AskedOpen s)
    (a : Act P i s s') : PostedHead s' := by
  unfold PostedHead UnsentHeld Holds MemoGone AskedOpen at *
  cases a <;> wo_close

theorem WrittenOffHead.act (h0 : WrittenOffHead s) (h1 : PostedHead s) (h2 : AppliedPosted s)
    (h3 : KeepReady s) (h4 : AskedOpen s) (h5 : Holds s) (h6 : HoldsApart s) (h7 : ClaimerKey s)
    (h8 : KeysLe s)
    (a : Act P i s s') : WrittenOffHead s' := by
  unfold WrittenOffHead PostedHead AppliedPosted KeepReady AskedOpen Holds HoldsApart ClaimerKey
    KeysLe at *
  cases a <;> wo_close

theorem NoCreditAfter.act (h0 : NoCreditAfter s)
    (a : Act P i s s') : NoCreditAfter s' := by
  unfold NoCreditAfter at *
  cases a <;> wo_close

/-- A collector's step keeps the invariant. -/
theorem Inv.act (h : Inv s) (a : Act P i s s') : Inv s' where
  keysLe := KeysLe.act h.keysLe h.reclaimHead a
  approvedWriteOffs := ApprovedWriteOffs.act h.approvedWriteOffs h.askedOpen h.askedApproved
      h.reclaimHead a
  terminal := Terminal.act h.terminal h.askedOpen h.reclaimHead h.holds a
  keptOwesNothing := KeptOwesNothing.act h.keptOwesNothing h.keptSeen a
  breachedStranded := BreachedStranded.act h.breachedStranded h.breachStranded a
  zeroUnused := ZeroUnused.act h.zeroUnused h.holds h.keysLe a
  strandedSent := StrandedSent.act h.strandedSent h.holds h.memoSent a
  askedOpen := AskedOpen.act h.askedOpen a
  askedApproved := AskedApproved.act h.askedApproved a
  reclaimHead := ReclaimHead.act h.reclaimHead a
  holds := Holds.act h.holds a
  holdsApart := HoldsApart.act h.holdsApart h.holds a
  claimerKey := ClaimerKey.act h.claimerKey a
  memoSent := MemoSent.act h.memoSent a
  memoGone := MemoGone.act h.memoGone h.memoSent a
  reverseAfterUnapply := ReverseAfterUnapply.act h.reverseAfterUnapply a
  breachStranded := BreachStranded.act h.breachStranded a
  headMemoStands := HeadMemoStands.act h.headMemoStands h.holds h.holdsApart h.claimerKey h.keysLe a
  freshKeys := FreshKeys.act h.freshKeys h.holds h.keysLe a
  memoOpen := MemoOpen.act h.memoOpen h.holds h.holdsApart h.claimerKey h.keysLe h.freshKeys a
  residual := Residual.act h.residual h.headMemoStands h.holds h.holdsApart h.claimerKey h.keysLe a
  keptSeen := KeptSeen.act h.keptSeen a
  keepReady := KeepReady.act h.keepReady h.residual h.appliedPosted h.postedHead h.holds
      h.holdsApart h.claimerKey h.keysLe a
  appliedPosted := AppliedPosted.act h.appliedPosted h.reverseAfterUnapply a
  unsentHeld := UnsentHeld.act h.unsentHeld h.askedOpen h.holds h.memoSent h.memoGone
      h.strandedSent a
  postedHead := PostedHead.act h.postedHead h.unsentHeld h.holds h.memoGone h.askedOpen a
  writtenOffHead := WrittenOffHead.act h.writtenOffHead h.postedHead h.appliedPosted h.keepReady
      h.askedOpen h.holds h.holdsApart h.claimerKey h.keysLe a
  noCreditAfter := NoCreditAfter.act h.noCreditAfter a

/-! ### A dead collector, its step landed or lost

`halt` takes a collector out of every stage, and each clause speaks of a collector only at a
stage. -/

/-- A halt keeps the invariant. -/
theorem Inv.halt (h : Inv s) (i : ι) : Inv (s.halt i) := by
  constructor
  · have h0 := h.keysLe; unfold KeysLe at *; wo_close
  · have h0 := h.approvedWriteOffs; unfold ApprovedWriteOffs at *; wo_close
  · have h0 := h.terminal; unfold Terminal at *; wo_close
  · have h0 := h.keptOwesNothing; unfold KeptOwesNothing at *; wo_close
  · have h0 := h.breachedStranded; unfold BreachedStranded at *; wo_close
  · have h0 := h.zeroUnused; unfold ZeroUnused at *; wo_close
  · have h0 := h.strandedSent; unfold StrandedSent at *; wo_close
  · have h0 := h.askedOpen; unfold AskedOpen at *; wo_close
  · have h0 := h.askedApproved; unfold AskedApproved at *; wo_close
  · have h0 := h.reclaimHead; unfold ReclaimHead at *; wo_close
  · have h0 := h.holds; unfold Holds at *; wo_close
  · have h0 := h.holdsApart; unfold HoldsApart at *; wo_close
  · have h0 := h.claimerKey; unfold ClaimerKey at *; wo_close
  · have h0 := h.memoSent; unfold MemoSent at *; wo_close
  · have h0 := h.memoGone; unfold MemoGone at *; wo_close
  · have h0 := h.reverseAfterUnapply; unfold ReverseAfterUnapply at *; wo_close
  · have h0 := h.breachStranded; unfold BreachStranded at *; wo_close
  · have h0 := h.headMemoStands; unfold HeadMemoStands at *; wo_close
  · have h0 := h.freshKeys; unfold FreshKeys at *; wo_close
  · have h0 := h.memoOpen; unfold MemoOpen at *; wo_close
  · have h0 := h.residual; unfold Residual at *; wo_close
  · have h0 := h.keptSeen; unfold KeptSeen at *; wo_close
  · have h0 := h.keepReady; unfold KeepReady at *; wo_close
  · have h0 := h.appliedPosted; unfold AppliedPosted at *; wo_close
  · have h0 := h.unsentHeld; unfold UnsentHeld at *; wo_close
  · have h0 := h.postedHead; unfold PostedHead at *; wo_close
  · have h0 := h.writtenOffHead; unfold WrittenOffHead at *; wo_close
  · have h0 := h.noCreditAfter; unfold NoCreditAfter at *; wo_close

/-! ### The settlement, the customer, the bank, a death, and a spawn -/

theorem KeysLe.env (h0 : KeysLe s)
    (e : Env P s s') : KeysLe s' := by
  unfold KeysLe at *
  cases e <;> wo_close

theorem ApprovedWriteOffs.env (h0 : ApprovedWriteOffs s)
    (e : Env P s s') : ApprovedWriteOffs s' := by
  unfold ApprovedWriteOffs at *
  cases e <;> wo_close

theorem Terminal.env (h0 : Terminal s)
    (e : Env P s s') : Terminal s' := by
  unfold Terminal at *
  cases e <;> wo_close

theorem KeptOwesNothing.env (h0 : KeptOwesNothing s)
    (e : Env P s s') : KeptOwesNothing s' := by
  unfold KeptOwesNothing at *
  cases e <;> wo_close

theorem BreachedStranded.env (h0 : BreachedStranded s)
    (e : Env P s s') : BreachedStranded s' := by
  unfold BreachedStranded at *
  cases e <;> wo_close

theorem ZeroUnused.env (h0 : ZeroUnused s)
    (e : Env P s s') : ZeroUnused s' := by
  unfold ZeroUnused at *
  cases e <;> wo_close

theorem StrandedSent.env (h0 : StrandedSent s)
    (e : Env P s s') : StrandedSent s' := by
  unfold StrandedSent at *
  cases e <;> wo_close

theorem AskedOpen.env (h0 : AskedOpen s)
    (e : Env P s s') : AskedOpen s' := by
  unfold AskedOpen at *
  cases e <;> wo_close

theorem AskedApproved.env (h0 : AskedApproved s)
    (e : Env P s s') : AskedApproved s' := by
  unfold AskedApproved at *
  cases e <;> wo_close

theorem ReclaimHead.env (h0 : ReclaimHead s)
    (e : Env P s s') : ReclaimHead s' := by
  unfold ReclaimHead at *
  cases e <;> wo_close

theorem Holds.env (h0 : Holds s)
    (e : Env P s s') : Holds s' := by
  unfold Holds at *
  cases e <;> wo_close

theorem HoldsApart.env (h0 : HoldsApart s)
    (e : Env P s s') : HoldsApart s' := by
  unfold HoldsApart at *
  cases e <;> wo_close

theorem ClaimerKey.env (h0 : ClaimerKey s)
    (e : Env P s s') : ClaimerKey s' := by
  unfold ClaimerKey at *
  cases e <;> wo_close

theorem MemoSent.env (h0 : MemoSent s)
    (e : Env P s s') : MemoSent s' := by
  unfold MemoSent at *
  cases e <;> wo_close

theorem MemoGone.env (h0 : MemoGone s)
    (e : Env P s s') : MemoGone s' := by
  unfold MemoGone at *
  cases e <;> wo_close

theorem ReverseAfterUnapply.env (h0 : ReverseAfterUnapply s)
    (e : Env P s s') : ReverseAfterUnapply s' := by
  unfold ReverseAfterUnapply at *
  cases e <;> wo_close

theorem BreachStranded.env (h0 : BreachStranded s)
    (e : Env P s s') : BreachStranded s' := by
  unfold BreachStranded at *
  cases e <;> wo_close

theorem HeadMemoStands.env (h0 : HeadMemoStands s) (h1 : Holds s)
    (e : Env P s s') : HeadMemoStands s' := by
  unfold HeadMemoStands Holds at *
  cases e <;> wo_close

theorem FreshKeys.env (h0 : FreshKeys s)
    (e : Env P s s') : FreshKeys s' := by
  unfold FreshKeys at *
  cases e <;> wo_close

theorem MemoOpen.env (h0 : MemoOpen s) (h1 : Holds s)
    (e : Env P s s') : MemoOpen s' := by
  unfold MemoOpen Holds at *
  cases e <;> wo_close

theorem Residual.env (h0 : Residual s) (h1 : Holds s)
    (e : Env P s s') : Residual s' := by
  unfold Residual Holds at *
  cases e <;> wo_close

theorem KeptSeen.env (h0 : KeptSeen s)
    (e : Env P s s') : KeptSeen s' := by
  unfold KeptSeen at *
  cases e <;> wo_close

theorem KeepReady.env (h0 : KeepReady s) (h1 : Holds s)
    (e : Env P s s') : KeepReady s' := by
  unfold KeepReady Holds at *
  have hc := P.credit_pos
  cases e <;> wo_close

theorem AppliedPosted.env (h0 : AppliedPosted s)
    (e : Env P s s') : AppliedPosted s' := by
  unfold AppliedPosted at *
  cases e <;> wo_close

theorem UnsentHeld.env (h0 : UnsentHeld s)
    (e : Env P s s') : UnsentHeld s' := by
  unfold UnsentHeld at *
  cases e <;> wo_close

theorem PostedHead.env (h0 : PostedHead s)
    (e : Env P s s') : PostedHead s' := by
  unfold PostedHead at *
  cases e <;> wo_close

theorem WrittenOffHead.env (h0 : WrittenOffHead s) (_h1 : PostedHead s) (_h2 : AppliedPosted s)
    (_h3 : Holds s) (_h4 : KeysLe s)
    (e : Env P s s') : WrittenOffHead s' := by
  unfold WrittenOffHead PostedHead AppliedPosted Holds KeysLe at *
  have hc := P.credit_pos
  cases e <;> wo_close

theorem NoCreditAfter.env (h0 : NoCreditAfter s) (h1 : WrittenOffHead s)
    (e : Env P s s') : NoCreditAfter s' := by
  unfold NoCreditAfter WrittenOffHead at *
  have hc := P.credit_pos
  cases e <;> wo_close

/-- A step that is no collector's keeps the invariant. -/
theorem Inv.env (h : Inv s) (e : Env P s s') : Inv s' where
  keysLe := KeysLe.env h.keysLe e
  approvedWriteOffs := ApprovedWriteOffs.env h.approvedWriteOffs e
  terminal := Terminal.env h.terminal e
  keptOwesNothing := KeptOwesNothing.env h.keptOwesNothing e
  breachedStranded := BreachedStranded.env h.breachedStranded e
  zeroUnused := ZeroUnused.env h.zeroUnused e
  strandedSent := StrandedSent.env h.strandedSent e
  askedOpen := AskedOpen.env h.askedOpen e
  askedApproved := AskedApproved.env h.askedApproved e
  reclaimHead := ReclaimHead.env h.reclaimHead e
  holds := Holds.env h.holds e
  holdsApart := HoldsApart.env h.holdsApart e
  claimerKey := ClaimerKey.env h.claimerKey e
  memoSent := MemoSent.env h.memoSent e
  memoGone := MemoGone.env h.memoGone e
  reverseAfterUnapply := ReverseAfterUnapply.env h.reverseAfterUnapply e
  breachStranded := BreachStranded.env h.breachStranded e
  headMemoStands := HeadMemoStands.env h.headMemoStands h.holds e
  freshKeys := FreshKeys.env h.freshKeys e
  memoOpen := MemoOpen.env h.memoOpen h.holds e
  residual := Residual.env h.residual h.holds e
  keptSeen := KeptSeen.env h.keptSeen e
  keepReady := KeepReady.env h.keepReady h.holds e
  appliedPosted := AppliedPosted.env h.appliedPosted e
  unsentHeld := UnsentHeld.env h.unsentHeld e
  postedHead := PostedHead.env h.postedHead e
  writtenOffHead := WrittenOffHead.env h.writtenOffHead h.postedHead h.appliedPosted h.holds
      h.keysLe e
  noCreditAfter := NoCreditAfter.env h.noCreditAfter h.writtenOffHead e

/-- Every step keeps the invariant. -/
theorem Inv.step (h : Inv s) (st : Step P s s') : Inv s' := by
  cases st with
  | live i _ a => exact h.act a
  | late i _ a => exact (h.act a).halt i
  | lost i _ => exact h.halt i
  | env e => exact h.env e
  | stutter _ => exact h

/-! ## The invariant over reachable states -/

omit [DecidableEq ι] in
/-- The first state satisfies the invariant: one open revision, no key used, no collector past its
first read. -/
theorem Inv.init (h : Init P s) : Inv s := by
  obtain ⟨hrevs, hhead, happroved, hstranded, -, -, hmemo, happlied, hpc, -, -, hcredit⟩ := h
  constructor <;>
    grind only [KeysLe, ApprovedWriteOffs, Terminal, KeptOwesNothing, BreachedStranded,
      ZeroUnused, StrandedSent, AskedOpen, AskedApproved, ReclaimHead, Holds, HoldsApart, ClaimerKey, MemoSent,
      MemoGone, ReverseAfterUnapply, BreachStranded, HeadMemoStands, FreshKeys, MemoOpen, Residual,
      KeptSeen, KeepReady, AppliedPosted, UnsentHeld, PostedHead, WrittenOffHead, NoCreditAfter,
      State.top, Pc.holding, Pc.claiming, Pc.applying, Pc.sent, Pc.asking]

/-- **The invariant holds of every reachable state**, for any collectors, bounds and spawning
rule, whether or not a collector watches its episode. -/
theorem Reachable.inv (h : Reachable P s) : Inv s := by
  obtain ⟨s₀, h₀, hrun⟩ := h
  -- `Inv` is an invariant of the step relation (`Inv.step`), so it holds along the run
  have keeps : Effective.Run.Invariant (Step P) Inv := fun _ _ hinv hstep => hinv.step hstep
  exact keeps.along hrun (Inv.init h₀)

/-! ## The model's properties

Each is stated as the Quint model states it. Only `memosAccounted` needs the run to be quiet, and
of quiet only that the head is not `writingOff`. -/

/-- The memo keys of the `writingOff` revisions recorded stranded: the model's `strandedKeys`. -/
def StrandedKey (s : State ι) (k : Nat) : Prop :=
  ∃ j, j ≤ s.head ∧ s.stranded j ∧ (s.revs j).keys = k

/-- Every memo posted is reversed, matched in full under a `writtenOff` head, or recorded stranded
under a `breached` head; a retired key posted none. -/
def MemosAccounted (s : State ι) : Prop :=
  ∀ k, s.memo k = .none ∨ s.memo k = .reversed ∨ s.memo k = .retired
    ∨ (s.applied k = .applied ∧ s.matched k = s.memoAmount k ∧ s.top.state = .writtenOff)
    ∨ (StrandedKey s k ∧ s.top.state = .breached)

/-- A `writtenOff` head's memo stands, applied under its keys. -/
def WrittenOffHeld (s : State ι) : Prop :=
  s.top.state = .writtenOff →
    s.memo s.top.keys = .posted ∧ s.applied s.top.keys = .applied

/-- A write-off is kept only on a statement that owed nothing, and a debt a memo forgave is not
recorded as discharged. -/
def WriteOffsRecorded (s : State ι) : Prop :=
  (∀ k, 1 ≤ k → k ≤ s.head → (s.revs k).state = .writtenOff → (s.revs k).owed = 0)
    ∧ (s.top.state = .discharged → ∀ k, s.applied k ≠ .applied ∨ s.memo k = .reversed)

omit [DecidableEq ι] in
/-- A memo unaccounted for stands only under a `writingOff` head, and then under the head's key
alone. -/
theorem Inv.memosAccounted (h : Inv s) (hq : s.top.state ≠ .writingOff) : MemosAccounted s := by
  intro k
  have hm := Memo.eq_cases (s.memo k)
  have hp := h.postedHead k
  have hw := h.writtenOffHead
  have hb := h.breachedStranded s.head (Nat.le_refl _)
  have hz := h.zeroUnused
  unfold ZeroUnused at hz
  unfold StrandedKey WrittenOffHead State.top at *
  grind only

omit [DecidableEq ι] in
theorem Inv.writtenOffHeld (h : Inv s) : WrittenOffHeld s :=
  fun hw => ⟨(h.writtenOffHead hw).1, (h.writtenOffHead hw).2.1⟩

omit [DecidableEq ι] in
theorem Inv.writeOffsRecorded (h : Inv s) : WriteOffsRecorded s := by
  refine ⟨fun k _ hk hw => h.keptOwesNothing k hk hw, fun hd k => ?_⟩
  have ha := h.appliedPosted k
  have hp := h.postedHead k
  grind only

omit [DecidableEq ι] in
/-- At most one memo stands. -/
theorem Inv.one_memo_stands (h : Inv s) {k k' : Nat} (hk : s.memo k = .posted)
    (hk' : s.memo k' = .posted) : k = k' :=
  (h.postedHead k hk).1.symm.trans (h.postedHead k' hk').1

omit [DecidableEq ι] in
/-- A match stands only under the head's key: a head that is open or discharged has no match
standing against the invoice. -/
theorem Inv.applied_head (h : Inv s) {k : Nat} (hk : s.applied k = .applied) :
    s.top.keys = k ∧ (s.top.state = .writingOff ∨ s.top.state = .writtenOff
      ∨ s.top.state = .breached) :=
  h.postedHead k (h.appliedPosted k hk)

omit [DecidableEq ι] in
/-- A claimer whose memo is refused, its entry reversed or its key retired, no longer holds the
head: what it lands after that refusal lands nothing. -/
theorem Inv.refused_memo_moved (h : Inv s) {i : ι} (hpc : s.pc i = .memo)
    (hr : s.memo (s.key i) = .reversed ∨ s.memo (s.key i) = .retired) : s.held i < s.head := by
  have ho := h.memoOpen i hpc
  have hh := (h.holds i (by simp [hpc, Pc.holding])).1
  grind only

/-- The model's `memosAccounted`. -/
theorem memosAccounted (h : Reachable P s) (hq : Quiet P s) : MemosAccounted s :=
  h.inv.memosAccounted hq.2.2.2

/-- The model's `writtenOffHeld`, of every reachable state. -/
theorem writtenOffHeld (h : Reachable P s) : WrittenOffHeld s := h.inv.writtenOffHeld

/-- The model's `writeOffsRecorded`, of every reachable state. -/
theorem writeOffsRecorded (h : Reachable P s) : WriteOffsRecorded s := h.inv.writeOffsRecorded

/-- The model's `approvedWriteOffs`. -/
theorem approvedWriteOffs (h : Reachable P s) : ApprovedWriteOffs s := h.inv.approvedWriteOffs

/-- The model's `nothingAfterWriteOff`. -/
theorem nothingAfterWriteOff (h : Reachable P s) : ¬ s.creditAfterWriteOff := h.inv.noCreditAfter

/-- The model's `accounted` and `approvedWriteOffs` together: `safe` without `withinBound`, which
is a statement about one bound. Only `memosAccounted` waits for a quiet state, as in the model;
the rest hold of every reachable state. -/
theorem safe (h : Reachable P s) :
    (Quiet P s → MemosAccounted s) ∧ WriteOffsRecorded s ∧ WrittenOffHeld s
      ∧ ¬ s.creditAfterWriteOff ∧ ApprovedWriteOffs s :=
  ⟨memosAccounted h, writeOffsRecorded h, writtenOffHeld h, nothingAfterWriteOff h,
    approvedWriteOffs h⟩

/-! ## A witness against vacuity

`safe` speaks of every reachable state, so it says something only if the states it speaks of are
reached. With one collector, an invoice of 10, and room for every revision, the witness reaches a
written-off head: the settlement's credit is refused once and a person resolves the dispute, then
the collector reads, asks, is approved, claims, posts the memo, matches it in full, keeps it, and
writes the
obligation off. -/

/-- The witness's parameters: one refusal allowed, room for every revision, no watching. -/
def witnessParams : Params Unit where
  invoice := 10
  credit := 1
  credit_pos := by decide
  back := 0
  maxCrashes := 0
  maxRefusals := 1
  maxAttempts := 0
  room := fun _ => True
  watch := false
  canSpawn := fun _ _ => True

/-- The witness's first state: the invoice open and disputed, the collector reading. -/
def witnessStart : State Unit where
  revs := fun _ => ⟨.opened, 10, 0, 0⟩
  head := 0
  approved := fun _ => False
  stranded := fun _ => False
  disputed := true
  owed := 10
  memo := fun _ => .none
  memoAmount := fun _ => 0
  applied := fun _ => .none
  matched := fun _ => 0
  chargedBack := false
  remitted := false
  pc := fun _ => .read
  gone := fun _ => false
  ep := fun _ => 0
  asked := fun _ => 0
  key := fun _ => 0
  held := fun _ => 0
  left := fun _ => 0
  seen := fun _ => 0
  crashes := 0
  refusals := 0
  credit := .pending
  seenRev := 0
  seenOwed := 0
  attempts := 0
  creditAfterWriteOff := False

theorem witnessStart_init : Init witnessParams witnessStart where
  revs := rfl
  head := rfl
  approved := fun _ h => h
  stranded := fun _ h => h
  disputed := rfl
  owed := rfl
  memo := fun _ => rfl
  applied := fun _ => rfl
  pc := fun _ => Or.inr rfl
  gone := fun _ => rfl
  credit := rfl
  creditAfterWriteOff := fun h => h

/-- **A written-off head is reachable**, with its memo posted and matched in full: `safe`'s
    `writtenOffHeld` and `memosAccounted` are about states some run reaches. -/
theorem a_writeOff_is_reachable :
    ∃ s, Reachable witnessParams s ∧ s.top.state = .writtenOff ∧ s.memo 1 = .posted := by
  have nostop : ∀ s : State Unit, ¬ Stops witnessParams s () := by
    intro s h; exact absurd h.1 (by decide)
  refine ⟨_, ⟨witnessStart, witnessStart_init,
    ((((((((((Relation.ReflTransGen.single
      (Step.env (Env.creditCheck (s := witnessStart) rfl (by simp [witnessStart, witnessParams, State.top, State.push]))))
      |>.tail (Step.env (Env.creditRefused rfl (Or.inr (by decide)))))
      |>.tail (Step.env (Env.resolveByPerson rfl rfl)))
      |>.tail (Step.live () rfl (Act.readAsk (by simp [witnessStart, witnessParams, State.top, State.push]) (nostop _) (by simp [witnessStart, witnessParams, State.top, State.push])
          rfl (by simp [witnessStart, witnessParams, State.top, State.push]))))
      |>.tail (Step.live () (by simp [witnessStart, witnessParams, State.top, State.push]) (Act.ask (by simp [witnessStart, witnessParams, State.top, State.push]))))
      |>.tail (Step.live () (by simp [witnessStart, witnessParams, State.top, State.push]) (Act.checkClaim (by simp [witnessStart, witnessParams, State.top, State.push]) (by simp [witnessStart, witnessParams, State.top, State.push]) rfl
          (by simp [witnessStart, witnessParams, State.top, State.push]))))
      |>.tail (Step.live () (by simp [witnessStart, witnessParams, State.top, State.push]) (Act.claimLands (by simp [witnessStart, witnessParams, State.top, State.push]) (by simp [witnessStart, witnessParams, State.top, State.push]) trivial)))
      |>.tail (Step.live () (by simp [witnessStart, witnessParams, State.top, State.push]) (Act.memoPosts (by simp [witnessStart, witnessParams, State.top, State.push]) (by simp [witnessStart, witnessParams, State.top, State.push]))))
      |>.tail (Step.live () (by simp [witnessStart, witnessParams, State.top, State.push]) (Act.applyMatches (by simp [witnessStart, witnessParams, State.top, State.push]) (by simp [witnessStart, witnessParams, State.top, State.push]) (by simp [witnessStart, witnessParams, State.top, State.push])
          (by simp [witnessStart, witnessParams, State.top, State.push]))))
      |>.tail (Step.live () (by simp [witnessStart, witnessParams, State.top, State.push]) (Act.statementKeeps (by simp [witnessStart, witnessParams, State.top, State.push]) (by simp [witnessStart, witnessParams, State.top, State.push])
          (by simp [witnessStart, witnessParams, State.top, State.push]))))
      |>.tail (Step.live () (by simp [witnessStart, witnessParams, State.top, State.push]) (Act.keepLands (by simp [witnessStart, witnessParams, State.top, State.push]) (by simp [witnessStart, witnessParams, State.top, State.push]) trivial))⟩,
    by simp [witnessStart, State.top, State.push], by simp [witnessStart, State.push]⟩

/-! ## Trust check -/

#print axioms Inv.act
#print axioms Inv.halt
#print axioms Inv.env
#print axioms Inv.step
#print axioms Inv.init
#print axioms Reachable.inv
#print axioms a_writeOff_is_reachable
#print axioms memosAccounted
#print axioms writtenOffHeld
#print axioms writeOffsRecorded
#print axioms approvedWriteOffs
#print axioms nothingAfterWriteOff
#print axioms safe
#print axioms Inv.one_memo_stands
#print axioms Inv.applied_head
#print axioms Inv.refused_memo_moved

end AgentFirm.WriteOff
