import Effective.Decide
import Vectors.Json

/-!
Emit `Effective.Permission.conformanceVectors` as JSON — the machine-derived conformance matrix
for the permission cascade's decision. Every row is `decide`-verified against the Lean model
(`conformance_vectors_hold`), so this output is a projection of the transition, not a hand table.

    lake exe decide_vectors > ../decide_vectors.json   (see `just formal-vectors`)

The Python conformance test (`tests/test_decide_conformance.py`) runs the live `permission.decide`,
the `cascade` driver, and `as_policy` against these rows; `parking_policy` is what the model's
`policy` rules where it parks.
The sibling of `EnforceVectors.lean`, which does the same for the measured trip.
-/

open Effective.Permission
open Vectors.Json

def verdictJson : Verdict → String
  | .allow => obj [kv "kind" (str "allow")]
  | .deny r => obj [kv "kind" (str "deny"), kv "reason" (toString r)]
  | .escalate => obj [kv "kind" (str "escalate")]

def verdictsJson (vs : List Verdict) : String :=
  arr (vs.map verdictJson)

def decisionJson : Decision → String
  | .allow => obj [kv "kind" (str "allow")]
  | .deny r => obj [kv "kind" (str "deny"), kv "reason" (toString r)]

def askedJson : Asked → String
  | .decided d => decisionJson d
  | .park => obj [kv "kind" (str "park")]

def rowJson (vd : Vec × Decision) : String :=
  "  " ++ obj [kv "verdicts" (verdictsJson vd.1.verdicts),
    kv "default" (verdictJson vd.1.fallback), kv "decision" (decisionJson vd.2),
    kv "parking_policy" (askedJson (policy true vd.1.verdicts vd.1.fallback))]

def main : IO Unit :=
  IO.println (rows (conformanceVectors.map rowJson))
