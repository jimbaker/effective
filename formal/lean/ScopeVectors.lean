import Effective.Scopes
import Vectors.Json

/-!
Emit the stored-key model's conformance vectors as JSON: the arm set the frame rule reads, and
for each fixture (frames, identity) the string `flatten` stores it under and whether the model
counts the pair well-formed (`Effective/Scopes.lean`'s `WF`). The fixtures sample the key families
the code stores; they are a finite sample, held to the code by the test below.

    lake exe scope_vectors > ../scope_vectors.json   (see `just formal-vectors`)

The Python test (`tests/test_scope_conformance.py`) holds the arm set to `effective.keys.frame`'s
`ARM_TAGS` less `FRAME_ARMS`, checks that a pair the code composes is well-formed and stored as
here, that each well-formed pair is split back into itself, and that one key of each family the
code stores splits into a well-formed row.
-/

open Effective.Scopes
open Vectors.Json

def frameRow (frames : List String) (identity : String) : String :=
  let s := frames.map String.toList
  let n := identity.toList
  obj [kv "frames" (arr (frames.map str)), kv "identity" (str identity),
    kv "stored" (str (String.ofList (flatten s n))), kv "wf" (flag (decide (WF s n)))]

/-- Fixtures: each key family the code stores, split as `split_frames` splits it, then the shapes
    frames compose into, then one breach of each rule. `tests/test_scope_conformance.py` requires
    each family's split to be a row here that the model counts well-formed. -/
def fixtures : List (List String × String) :=
  [ ([], "step;tool:act"),
    ([], "step;tool;event;q"),
    ([], "event;e"),
    ([], "ledger;x"),
    ([], "ledger-read;x"),
    ([], "artifact:application/json,sha256-a0da1fce57d0e4f9"),
    ([], "sleep:3"),
    ([], "step;tool:act#2"),
    (["refusal"], "step;tool:act"),
    (["gated"], "step;tool:act"),
    (["race:2"], "choice"),
    (["race:2"], "endings"),
    ([], "governed"),
    ([], "respawn:r1,2"),
    (["gather:0,1", "refusal"], "step;tool:act"),
    (["gather:0", "wake-race:0"], "ev:r1"),
    (["gather:0", "wake-race:1", "approve"], "r1"),
    (["gather:0"], "wake-race:0,epoch-1767225600.0"),
    ([], "step;tool:x"),
    (["rec:0"], "step;tool:x"),
    (["gather:0,1", "race:2,0"], "ledger;e1"),
    (["d:1", "state:draft"], "step;tool:apply_fix#2"),
    (["gather:0,0"], "sleep:3"),
    (["race:0"], "choice"),
    ([], "event;gather:0,0;ev:r1"),
    (["sleep:3"], "step;tool:y"),
    ([], "sleep:3;step;tool:y"),
    (["a;b"], "step;tool:x"),
    ([""], "step;tool:x"),
    (["rec:0"], "choice;extra") ]

def main : IO Unit := do
  IO.println (obj [kv "arms" (arr (arms.map (fun a => str (String.ofList a)))),
    kv "rows" (Vectors.Json.rows (fixtures.map (fun (f, n) => "  " ++ frameRow f n)))])
