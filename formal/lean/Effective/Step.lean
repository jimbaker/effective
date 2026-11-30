import Effective.Core.Tape

/-!
# Effective: the durable handler's rules for one op

The rules `DurableHandler` applies to a task's ops (`src/effective/handlers/durable.py`). Each op
carries its placed name, the key `Keys.walk` gives it; a step, an append, a read, and a bounded wait
record their answers at that name, and an unbounded await reads the delivered events. The
checkpoint store `C` is read first: an op whose name `C` holds replays what `C` holds and reads
nothing else (`_checkpoint`). An op with no checkpoint yet:

* a step runs its effect, an oracle `ω` fixed for the run, and records the value;
* an unbounded await answers the event's payload, read by the event's name, or parks
  (`ctx.await_event`): it records nothing at its placement, since a delivered event never changes
  and so answers every attempt alike;
* a bounded wait settles once, recorded at its placement (the engines' `await_until`): `expired`
  when the clock woke this attempt, else the event's payload when it is stored, else it parks; a
  wait whose clock woke it expires even if the event has since landed, as the reference engine
  decides on its wake reason;
* an append writes the ledger `L` and records what the store answers (`_record_ledger`, the
  stores' `append`): the row lands when its id is free; otherwise the store answers the row on
  record when the append is a claim, or the row's writer is unknown or another task, or the row
  is this placement's own (a retry of the window between the write and the checkpoint), and
  refuses it when another placement of this task wrote the id (`refuse_placed_writer_collision`);
  a claim reaches the store with no writer, so its row has none;
* a read records the payload on record under its id, or `absent` (`_read_ledger`).

`step_deterministic`: given `ω`, at most one rule fires. `replay_stable`: an op whose name is
recorded replays it, whatever `ω`, the ledger, and the events hold. `Ledger.lean` takes these
rules along a run with crashes.
-/

namespace Effective.Step

abbrev Val := Nat
abbrev Event := Nat
/-- A ledger row's `event_id`. -/
abbrev Eid := Nat
/-- A task: the writer `refuse_placed_writer_collision` compares. -/
abbrev Task := Nat

/-- What a checkpoint holds: a step's value, an event's or a row's payload, a wait the clock
    ended (`Expired`), or a read that found no row (`None`). -/
inductive Ans where
  | v (x : Val)
  | expired
  | absent
deriving DecidableEq, Repr

/-- A ledger row: the task and the placement that wrote it (`Writer`), or none for a writer the
    store does not know, and its payload. -/
structure Row where
  writer : Option (Task × Name)
  payload : Val
deriving DecidableEq, Repr

/-- The writer an append hands the store: none for a claim (`DurableHandler._handle`), else the
    task and the append's placement. -/
def writerOf (task : Task) (n : Name) (claim : Bool) : Option (Task × Name) :=
  if claim then none else some (task, n)

/-- The durable state one task's ops read and write: its checkpoints `C`, the ledger `L` (shared
    with other tasks, one row per id), the delivered events `E`, and the bounded waits the clock
    woke in this attempt (`woke`, the engine's wake reason, which a new attempt does not keep). -/
structure State where
  C : Tape Ans
  L : Eid → Option Row
  E : Event → Option Val
  woke : Name → Bool

/-- The ops the model covers, each at its placed name. -/
inductive Op where
  | step (n : Name)
  | await (n : Name) (e : Event) (bounded : Bool)
  | append (n : Name) (eid : Eid) (payload : Val) (claim : Bool)
  | read (n : Name) (eid : Eid)
deriving DecidableEq, Repr

/-- The op's placed name, the key it records its answer under, when it records one. -/
def Op.name : Op → Name
  | .step n | .await n _ _ | .append n _ _ _ | .read n _ => n

/-- What one op does: answer and go on, park, or refuse. -/
inductive Outcome where
  | next (a : Ans) (σ : State)
  | parked
  | refused

/-- Record `a` under `n`. -/
def State.answer (σ : State) (n : Name) (a : Ans) : State := { σ with C := σ.C.record n a }

/-- Write `r` under `eid`. -/
def State.write (σ : State) (eid : Eid) (r : Row) : State :=
  { σ with L := Function.update σ.L eid (some r) }

/-- Whether a row's writer leaves it to an append at `n` by `task`: an unknown writer, another
    task, or this placement. -/
def Leaves (task : Task) (n : Name) : Option (Task × Name) → Prop
  | none => True
  | some (t, m) => t ≠ task ∨ m = n

instance (task : Task) (n : Name) (w : Option (Task × Name)) : Decidable (Leaves task n w) := by
  cases w with
  | none => exact isTrue trivial
  | some w => unfold Leaves; infer_instance

/-- Whether an append at `n` by `task` takes the row on record: a claim takes any row, and an
    append a row its writer leaves to it (`refuse_placed_writer_collision`'s table). -/
def Takes (task : Task) (n : Name) (claim : Bool) (r : Row) : Prop :=
  claim = true ∨ Leaves task n r.writer

instance (task : Task) (n : Name) (claim : Bool) (r : Row) : Decidable (Takes task n claim r) := by
  unfold Takes; infer_instance

/-- What a read records: the payload on record, or `absent`. -/
def readAns : Option Row → Ans
  | some r => .v r.payload
  | none => .absent

/-- The rules, for task `task` and the effect oracle `ω`. Each constructor is one rule, its
    hypotheses the rule's guard. -/
inductive Step (ω : Name → Val) (task : Task) : Op → State → Outcome → Prop where
  | replay {op σ a} (h : σ.C op.name = some a) : Step ω task op σ (.next a σ)
  | run {n σ} (h : σ.C n = none) :
      Step ω task (.step n) σ (.next (.v (ω n)) (σ.answer n (.v (ω n))))
  | resume {n e σ x} (h : σ.C n = none) (he : σ.E e = some x) :
      Step ω task (.await n e false) σ (.next (.v x) σ)
  | park {n e σ} (h : σ.C n = none) (he : σ.E e = none) :
      Step ω task (.await n e false) σ .parked
  | arrive {n e σ x} (h : σ.C n = none) (hw : σ.woke n = false) (he : σ.E e = some x) :
      Step ω task (.await n e true) σ (.next (.v x) (σ.answer n (.v x)))
  | expire {n e σ} (h : σ.C n = none) (hw : σ.woke n = true) :
      Step ω task (.await n e true) σ (.next .expired (σ.answer n .expired))
  | wait {n e σ} (h : σ.C n = none) (hw : σ.woke n = false) (he : σ.E e = none) :
      Step ω task (.await n e true) σ .parked
  | land {n eid p c σ} (h : σ.C n = none) (hl : σ.L eid = none) :
      Step ω task (.append n eid p c) σ
        (.next (.v p) ((σ.write eid ⟨writerOf task n c, p⟩).answer n (.v p)))
  | held {n eid p c σ r} (h : σ.C n = none) (hl : σ.L eid = some r) (ht : Takes task n c r) :
      Step ω task (.append n eid p c) σ (.next (.v r.payload) (σ.answer n (.v r.payload)))
  | refuse {n eid p σ r} (h : σ.C n = none) (hl : σ.L eid = some r)
      (ht : ¬ Takes task n false r) : Step ω task (.append n eid p false) σ .refused
  | readRow {n eid σ} (h : σ.C n = none) :
      Step ω task (.read n eid) σ (.next (readAns (σ.L eid)) (σ.answer n (readAns (σ.L eid))))

/-- **Determinism.** Given `ω`, one op in one state has one outcome: the guards of an op's rules
    exclude each other (a checkpoint held or not, a bounded wait or not, the clock's wake or not,
    an event delivered or not, an id free or held and taken or not), and each rule's outcome is a function of its
    inputs. -/
theorem step_deterministic (ω : Name → Val) (task : Task) {op σ o₁ o₂}
    (h₁ : Step ω task op σ o₁) (h₂ : Step ω task op σ o₂) : o₁ = o₂ := by
  cases h₁ <;> cases h₂ <;> simp_all [Op.name]

/-- **Replay stability.** An op whose name the checkpoints hold replays what they hold, whatever
    `ω`, the ledger and the events: a recorded run replays without running an effect, waiting or
    writing. -/
theorem replay_stable (ω : Name → Val) (task : Task) {op σ a o}
    (hrec : σ.C op.name = some a) (h : Step ω task op σ o) : o = .next a σ :=
  step_deterministic ω task h (.replay hrec)

/-- The store's decision on an append with no checkpoint yet, as a function: what the rules
    `land`, `held` and `refuse` answer (`appendStep_steps`), which `LedgerVectors.lean` prints. -/
def appendStep (task : Task) (σ : State) (n : Name) (eid : Eid) (p : Val) (c : Bool) : Outcome :=
  match σ.L eid with
  | none => .next (.v p) ((σ.write eid ⟨writerOf task n c, p⟩).answer n (.v p))
  | some r => if Takes task n c r then .next (.v r.payload) (σ.answer n (.v r.payload)) else .refused

/-- `appendStep` is the step the rules take. -/
theorem appendStep_steps (ω : Name → Val) (task : Task) {σ : State} {n : Name} {eid : Eid}
    {p : Val} {c : Bool} (h : σ.C n = none) :
    Step ω task (.append n eid p c) σ (appendStep task σ n eid p c) := by
  unfold appendStep
  split
  · exact .land h ‹_›
  · rename_i r hl
    split
    · exact .held h hl ‹_›
    · rename_i ht
      have hc : c = false := by
        cases c
        · rfl
        · exact absurd (Or.inl rfl) ht
      subst hc
      exact .refuse h hl ht

end Effective.Step
