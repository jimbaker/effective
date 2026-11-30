import Mathlib.Logic.Function.Basic

/-!
# The tape: what a run has recorded, by name

A durable run records each op's result under the op's name. The record is a partial map from names
to values, the checkpoints `C` of `Step`, the tape `Retry` reads and the `Run.C` of `Secrets`.
Recording writes one name and leaves every other name as it was: the two laws below. `record`
replaces whatever the name held; the rules that call it (`Step`'s `run`, `Secrets.exec`) do so
only for a name the tape does not hold yet.

In the code the tape is the checkpoint store `DurableHandler` reads before it runs an op
(`src/effective/handlers/durable.py`).
-/

namespace Effective

/-- An op's name: the key a durable run records its result under. In the code a key is an op's
    placed identity within the run, its position and occurrence (`DurableHandler._step_name`);
    the model represents it by a natural number, and whether the runtime's naming keeps distinct
    ops apart is outside this abstraction (`Keys.walk_nodup` is that question's theorem). -/
abbrev Name := Nat

/-- A tape of values of type `α`: each name holds a recorded value, or nothing yet. -/
abbrev Tape (α : Type) := Name → Option α

namespace Tape

variable {α : Type}

/-- Record `v` under `n`. -/
def record (t : Tape α) (n : Name) (v : α) : Tape α := Function.update t n (some v)

@[simp] theorem record_same (t : Tape α) (n : Name) (v : α) : t.record n v n = some v := by
  simp [record]

@[simp] theorem record_other (t : Tape α) {n m : Name} (v : α) (h : m ≠ n) :
    t.record n v m = t m := by
  simp [record, h]

end Tape

end Effective
