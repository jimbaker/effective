import Effective.Secrets

/-!
Emit the secret flow's conformance vectors as JSON: each row a value written to one surface, or a
run of credentialed calls and writes over a tape, with the outcome the Lean model
(`Effective/Secrets.lean`) gives it.

    lake exe secret_vectors > ../secret_vectors.json   (see `just formal-vectors`)

The Python conformance test (`tests/test_secret_conformance.py`) runs `effective.config.secrets`,
the serializers and a durable run against these rows. A reference `r`'s credential is the canary
`1000 + r`, and the service answers an even reference with the number and an odd one with the
`Secret` itself, so a run both uses a credential and tries to record one.
-/

open Effective.Secrets

def q : String := "\""
def str (s : String) : String := q ++ s ++ q
def kv (k v : String) : String := q ++ k ++ q ++ ": " ++ v
def obj (fields : List String) : String := "{" ++ String.intercalate ", " fields ++ "}"
def arr (xs : List String) : String := "[" ++ String.intercalate ", " xs ++ "]"

def canary (r : Ref) : Cred := 1000 + r
def service (r : Ref) (c : Cred) : Val := if r % 2 = 0 then .nat r else .secret r c

def valJson : Val → String
  | .nat n => obj [kv "nat" (toString n)]
  | .ref r => obj [kv "ref" (toString r)]
  | .secret r c => obj [kv "secret" (toString r), kv "cred" (toString c)]
  | .revealed c => obj [kv "revealed" (toString c)]
  | .pair a b => obj [kv "pair" (arr [valJson a, valJson b])]

def atomJson : Atom → String
  | .nat n => obj [kv "nat" (toString n)]
  | .ref r => obj [kv "ref" (toString r)]
  | .cred c => obj [kv "cred" (toString c)]

def atomsJson (xs : List Atom) : String := arr (xs.map atomJson)

def surfaceJson : Surface → String
  | .checkpoint => str "checkpoint"
  | .ledger => str "ledger"
  | .result => str "result"
  | .event => str "event"
  | .cache => str "cache"
  | .failure => str "failure"
  | .telemetry => str "telemetry"
  | .prompt => str "prompt"

def surfaceRow (s : Surface) (v : Val) : String :=
  match write s v with
  | some out => obj [kv "surface" (surfaceJson s), kv "value" (valJson v), kv "written" (atomsJson out)]
  | none => obj [kv "surface" (surfaceJson s), kv "value" (valJson v),
      kv "refused" (atomsJson (recorded s v))]

def secret (r : Ref) : Val := .secret r (canary r)

def values : List Val :=
  [ .nat 7, .ref 2, secret 3, .pair (.nat 1) (.ref 4), .pair (.nat 1) (secret 5),
    .pair (secret 5) (.nat 1), .pair (.pair (secret 1) (.nat 2)) (.ref 3),
    .pair (.pair (.nat 2) (secret 1)) (.nat 3), .pair (.pair (secret 1) (.nat 2)) (secret 3),
    .pair (.ref 3) (.pair (.nat 9) (secret 7)) ]

def surfaces : List Surface :=
  [.checkpoint, .ledger, .result, .event, .cache, .failure, .telemetry, .prompt]

def exprJson : Expr → String
  | .lit v => obj [kv "lit" (valJson v)]
  | .result n => obj [kv "result" (toString n)]
  | .pair a b => obj [kv "pair" (arr [exprJson a, exprJson b])]

def instrJson : Instr → String
  | .call n r => obj [kv "call" (toString n), kv "ref" (toString r)]
  | .write s e => obj [kv "write" (surfaceJson s), kv "expr" (exprJson e)]

def empty : Run := ⟨fun _ => none, [], [], false⟩

/-- A run over a tape: `tape` lists the calls a first run recorded, and the row is the second run
    of `prog` over what it recorded. -/
def runRow (tape : List Instr) (prog : List Instr) : String :=
  let first := exec canary service tape empty
  let start : Run := { first with log := [], asked := [] }
  let ρ := exec canary service prog start
  obj [kv "tape" (arr (tape.map instrJson)), kv "program" (arr (prog.map instrJson)),
    kv "asked" (arr (ρ.asked.map toString)), kv "failed" (if ρ.failed then "true" else "false"),
    kv "log" (arr (ρ.log.map atomsJson))]

def runs : List String :=
  [ runRow [] [.call 0 2, .write .ledger (.result 0)],
    runRow [.call 0 2] [.call 0 2, .write .ledger (.result 0)],
    runRow [] [.call 0 2, .call 1 4, .write .ledger (.pair (.result 0) (.result 1))],
    runRow [.call 0 2] [.call 0 2, .call 1 4, .write .ledger (.pair (.result 0) (.result 1))],
    runRow [.call 0 2, .call 1 4] [.call 0 2, .call 1 4, .write .prompt (.result 1)],
    runRow [] [.call 0 3, .write .ledger (.result 0)],
    runRow [] [.write .ledger (.lit (.ref 2)), .write .prompt (.lit (secret 5))],
    runRow [] [.call 0 2, .write .cache (.lit (secret 1)), .write .ledger (.lit (.nat 4))],
    runRow [] [.call 0 2, .write .cache (.result 0), .write .ledger (.lit (secret 1)),
      .write .cache (.lit (.nat 6))],
    runRow [] [.call 0 2, .write .ledger (.lit (secret 1)), .call 1 4] ]

def main : IO Unit :=
  let rows := (surfaces.flatMap fun s => values.map (surfaceRow s)) ++ runs
  IO.println ("[\n" ++ String.intercalate ",\n" (rows.map ("  " ++ ·)) ++ "\n]")
