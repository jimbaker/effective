import Effective.Step
import Vectors.Json

/-!
Emit the append table's conformance vectors as JSON: sequences of appends under one id, each by a
task at a placement, a plain append or a claim, and what `Effective/Step.lean`'s `appendStep`
answers each, carrying the ledger from one to the next, and whose payload the ledger then holds.

    lake exe ledger_vectors > ../ledger_vectors.json   (see `just formal-vectors`)

`tests/test_ledger_conformance.py` makes each sequence of appends to both engines' ledgers, a
claim with no writer as `DurableHandler._handle` makes it, and requires each store to answer and
hold as here, or to refuse with `PlacedWriterCollision` where this refuses.
-/

open Effective Effective.Step
open Vectors.Json

/-- One append: the task, the placement, whether it is a claim. Its payload is its position in
    the sequence. -/
structure Write where
  task : Task
  place : Name
  claim : Bool

def start : State :=
  { C := fun _ => none, L := fun _ => none, E := fun _ => none, woke := fun _ => false }

/-- Each append's answer, the ledger carried from one to the next; a refusal leaves it. -/
def answers : State → Nat → List Write → List String
  | _, _, [] => []
  | σ, i, a :: rest =>
    match appendStep a.task σ a.place 0 i a.claim with
    | .next (.v x) σ' => s!"{x}" :: answers { σ' with C := fun _ => none } (i + 1) rest
    | _ => "refused" :: answers σ (i + 1) rest

/-- The payload the ledger holds after the sequence. -/
def holds : State → Nat → List Write → String
  | σ, _, [] => match σ.L 0 with | some r => s!"{r.payload}" | none => "none"
  | σ, i, a :: rest =>
    match appendStep a.task σ a.place 0 i a.claim with
    | .next _ σ' => holds { σ' with C := fun _ => none } (i + 1) rest
    | _ => holds σ (i + 1) rest

def plain (task : Task) (place : Name) : Write := ⟨task, place, false⟩
def claim (task : Task) (place : Name) : Write := ⟨task, place, true⟩

/-- The cases: each holder an append meets (none, another task's, this placement's own, another
    placement's of this task, a claim's with no writer), for a plain append and a claim. -/
def fixtures : List (String × List Write) :=
  [ ("a free id", [plain 0 3]),
    ("a free id, claimed", [claim 0 3]),
    ("another task's row", [plain 1 3, plain 0 3]),
    ("another task's row, claimed", [plain 1 3, claim 0 3]),
    ("this placement's own row", [plain 0 3, plain 0 3]),
    ("another placement's row", [plain 0 5, plain 0 3]),
    ("another placement's row, claimed", [plain 0 5, claim 0 3]),
    ("a claimed row", [claim 0 5, plain 0 3]),
    ("a claimed row, claimed again", [claim 0 5, claim 0 3]),
    ("a refused append leaves the row", [plain 0 5, plain 0 3, plain 1 3]) ]

def appendJson (a : Write) : String :=
  obj [kv "task" (s!"{a.task}"), kv "place" (s!"{a.place}"), kv "claim" (flag a.claim)]

def main : IO Unit :=
  IO.println (rows (fixtures.map (fun (name, as) =>
    "  " ++ obj [kv "name" (str name), kv "appends" (arr (as.map appendJson)),
      kv "answers" (arr ((answers start 0 as).map str)), kv "holds" (str (holds start 0 as))])))
