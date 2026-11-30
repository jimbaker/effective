import Effective.Retry
import Vectors.Json

/-!
Emit `Effective.Retry.labelVectors` as JSON: each reason the transition table gives for a `world`
read staying sound, by its name in the code, with whether `edgeSilent` leaves a run's counts at
zero across it.

    lake exe retry_label_vectors > ../retry_label_vectors.json   (see `just formal-vectors`)

`tests/test_retry_conformance.py` holds the rows to `src/effective/handlers/transitions.py`.
-/

open Effective.Retry
open Vectors.Json

def rowJson (v : String × Bool) : String :=
  "  " ++ obj [kv "kept_by" (str v.1), kv "silent" (flag v.2)]

def main : IO Unit :=
  IO.println (rows (labelVectors.map rowJson))
