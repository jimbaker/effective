import Effective.Choice
import Vectors.Json

/-!
Emit `Effective.Race.calls` and `Effective.Race.readings` as JSON: the race's choice evaluated on
every small input, by `decide` for one call and by `run` for a sequence of batches.

    lake exe choice_vectors > ../choice_vectors.json   (see `just formal-vectors`)

The Python conformance test (`tests/test_choice_conformance.py`) runs the live `choice.decide`
on each call, and the live `Racing.read` on each reading's batches in turn.
-/

open Effective.Race
open Vectors.Json

def nats (l : List ℕ) : String := arr (l.map toString)

def kindJson : Kind → String
  | .winners => str "winners"
  | .timeout => str "timeout"
  | .impossible => str "impossible"

def choiceJson : Option Choice → String
  | none => "null"
  | some c => obj [kv "kind" (kindJson c.kind), kv "winners" (nats c.winners),
      kv "batch" (nats c.batch)]

def callJson (c : Call) : String :=
  "  " ++ obj [kv "want" (toString c.want), kv "earlier" (nats c.earlier),
    kv "succeeded" (nats c.succeeded), kv "failed" (nats c.failed),
    kv "running" (toString c.running), kv "expired" (flag c.expired),
    kv "choice" (choiceJson (decide c.want c.earlier c.succeeded c.failed c.running c.expired))]

def batchJson (b : Batch) : String :=
  obj [kv "succeeded" (nats b.succeeded), kv "failed" (nats b.failed),
    kv "running" (toString b.running), kv "expired" (flag b.expired)]

def readingJson (r : Reading) : String :=
  "  " ++ obj [kv "want" (toString r.want), kv "branches" (toString r.branches),
    kv "batches" (arr (r.batches.map batchJson)),
    kv "choice" (choiceJson (run r.want [] r.batches))]

def main : IO Unit :=
  IO.println (obj [kv "calls" (rows (calls.map callJson)),
    kv "readings" (rows (readings.map readingJson))])
