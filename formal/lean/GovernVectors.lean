import Effective.Govern
import Vectors.Json

/-!
Emit `Effective.Govern.conformanceVectors` as JSON — the machine-derived conformance matrix for
the `govern` gate's ruling. Every row is `decide`-verified against the Lean model
(`conformance_vectors_hold`), so this output is a projection of the transition, not a hand table.

    lake exe govern_vectors > ../govern_vectors.json   (see `just formal-vectors`)

The Python conformance test (`tests/test_govern_conformance.py`) runs the LIVE `govern.combine`
against these rows. The sibling of `EnforceVectors.lean` (the measured trip) and `DecideVectors.lean` (the
permission cascade) — three transitions, one method.
-/

open Effective.Govern
open Vectors.Json

def tags (ns : List Nat) : String :=
  arr (ns.map toString)

def verdictJson : Verdict → String
  | .proceed => obj [kv "kind" (str "proceed")]
  | .park a => obj [kv "kind" (str "park"), kv "asks" (tags a)]
  | .refuse r spent => obj [kv "kind" (str "refuse"), kv "reasons" (tags r),
      kv "spent" ((spent.map toString).getD "null")]

def rowJson (vo : List Verdict × Verdict) : String :=
  "  " ++ obj [kv "verdicts" (arr (vo.1.map verdictJson)),
    kv "ruling" (verdictJson vo.2)]

def main : IO Unit :=
  IO.println (rows (conformanceVectors.map rowJson))
