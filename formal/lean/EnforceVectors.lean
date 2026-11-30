import Effective.EnforceMeasured
import Vectors.Json

/-!
Emit `Effective.EnforceMeasured.conformanceVectors` as JSON — the machine-derived conformance
matrix for the measured trip. Every row is `decide`-verified against the Lean model
(`conformance_vectors_hold`), so this output is a projection of the transition, not a hand table.

    lake exe enforce_vectors > ../enforce_vectors.json   (see `just formal-vectors`)

The Python conformance test (`tests/test_enforce_measured_conformance.py`) runs the LIVE
`enforce_measured` against these rows: the reference made executable.
-/

open Effective.EnforceMeasured
open Vectors.Json

def grantJson : Grant → String
  | Grant.stop => obj [kv "stop" "true"]
  | Grant.add n => obj [kv "add" (toString n)]
  | Grant.other => obj [kv "other" "true"]

def grantsJson (gs : List Grant) : String :=
  arr (gs.map grantJson)

def outcomeJson : Outcome → String
  | Outcome.cleared g t => obj [kv "kind" (str "cleared"), kv "granted" (toString g),
      kv "trips" (toString t)]
  | Outcome.parked tr => obj [kv "kind" (str "parked"), kv "trip" (toString tr)]
  | Outcome.refused s c => obj [kv "kind" (str "refused"), kv "spent" (toString s),
      kv "ceiling" (toString c)]

def rowJson (vo : Vec × Outcome) : String :=
  "  " ++ obj [kv "limit" ((vo.1.limit.map toString).getD "null"), kv "meter" (toString vo.1.meter),
    kv "fail" (toString vo.1.fail), kv "grants" (grantsJson vo.1.grants),
    kv "granted" (toString vo.1.granted), kv "trips" (toString vo.1.trips),
    kv "outcome" (outcomeJson vo.2)]

def main : IO Unit :=
  IO.println (rows (conformanceVectors.map rowJson))
