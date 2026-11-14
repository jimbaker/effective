import Effective.Config

/-!
Emit the config combinator's conformance vectors as JSON: each row an operation on finite configs
and the outcome the Lean model (`Effective/Config.lean`) gives it, evaluated by the pointwise
`bothAt`/`overAt` the laws are proved of.

    lake exe config_vectors > ../config_vectors.json   (see `just formal-vectors`)

The Python conformance test (`tests/test_config_conformance.py`) runs the live
`effective.config.combinator` against these rows. The states below put each name absent,
declared, or bound with a history, so clashes, mistyped layers, undeclared names, prefix
collisions and history merges all occur.
-/

open Effective.Config

abbrev E := Entry Sch Val
abbrev C := FConfig Sch Val

def q : String := "\""
def str (s : String) : String := q ++ s ++ q
def kv (k v : String) : String := q ++ k ++ q ++ ": " ++ v
def obj (fields : List String) : String := "{" ++ String.intercalate ", " fields ++ "}"
def arr (xs : List String) : String := "[" ++ String.intercalate ", " xs ++ "]"

def name (p : Path) : String := str (String.intercalate "." p)

def schJson : Sch → String
  | .int => str "int"
  | .optInt => str "optional_int"
  | .listInt => str "list_int"

def valJson : Val → String
  | .null => "null"
  | .int n => toString n
  | .ints l => arr (l.map toString)

def entryJson (pe : Path × E) : String :=
  let (p, e) := pe
  match e.bound with
  | none => obj [kv "name" (name p), kv "schema" (schJson e.schema)]
  | some b => obj [kv "name" (name p), kv "schema" (schJson e.schema), kv "value" (valJson b.value),
      kv "history" (arr (b.history.map str))]

def configJson (c : C) : String := arr (c.map entryJson)

def refusalJson : Refusal → String
  | .mistyped => str "mistyped"
  | .conflict => str "conflict"
  | .undeclared => str "undeclared"
  | .collision => str "collision"

def outcomeJson : Outcome Sch Val → String
  | .ok c => obj [kv "ok" (configJson c)]
  | .error fs => obj [kv "refused" (arr (fs.map fun (p, r) =>
      obj [kv "name" (name p), kv "kind" (refusalJson r)]))]

/-! ## States -/

def decl (s : Sch) : E := ⟨s, none⟩
def bound (s : Sch) (v : Val) (h : History := []) : E := ⟨s, some ⟨v, h⟩⟩

/-- One name's states: absent, declared, or bound, with histories that agree or differ. -/
def states : List (Option E) :=
  [none, some (decl .int), some (decl .optInt), some (bound .int (.int 1)),
   some (bound .int (.int 2)), some (bound .int (.int 1) ["L"]),
   some (bound .int (.int 1) ["M", "L"]), some (bound .optInt .null),
   some (bound .optInt (.int 1)), some (bound .listInt (.ints [1, 2])),
   some (bound .listInt (.ints [2, 1]))]

/-- A smaller set for three-part rows. -/
def states3 : List (Option E) :=
  [none, some (decl .int), some (bound .int (.int 1)), some (bound .int (.int 2)),
   some (bound .int (.int 1) ["L"]), some (bound .int (.int 1) ["M", "L"])]

def at1 (p : Path) : Option E → C
  | none => []
  | some e => [(p, e)]

def a : Path := ["a"]

/-! ## Rows -/

def bothRow (parts : List C) : String :=
  obj [kv "op" (str "both"), kv "parts" (arr (parts.map configJson)),
    kv "outcome" (outcomeJson (bothF parts))]

/-- Updates applied in turn; the first refusal ends the chain. -/
def overChain (base : C) : List (Layer × C) → Outcome Sch Val
  | [] => .ok base
  | (l, c) :: rest => (overF admitsV l base c).bind (overChain · rest)

def overRow (base : C) (updates : List (Layer × C)) : String :=
  obj [kv "op" (str "over"), kv "base" (configJson base),
    kv "updates" (arr (updates.map fun (l, c) => obj [kv "layer" (str l), kv "change" (configJson c)])),
    kv "outcome" (outcomeJson (overChain base updates))]

def withinRow (head : Path) (c : C) : String :=
  obj [kv "op" (str "within"), kv "prefix" (name head), kv "config" (configJson c),
    kv "outcome" (outcomeJson (.ok (withinF head c)))]

def canonicalRow (c : C) : String :=
  obj [kv "op" (str "canonical"), kv "config" (configJson c),
    kv "canonical" (arr ((canonicalF c).map fun (p, v) => arr [arr (p.map str), valJson v]))]

def recordRow (orders : List (List (String × Int))) : String :=
  obj [kv "op" (str "record"),
    kv "orders" (arr (orders.map fun o => arr (o.map fun (k, v) => arr [str k, toString v]))),
    kv "canonical" (arr ((canonRecord orders.head!).map fun (k, v) => arr [str k, toString v]))]

def pairs : List String :=
  states.flatMap fun x => states.map fun y => bothRow [at1 a x, at1 a y]

def triples : List String :=
  states3.flatMap fun x => states3.flatMap fun y => states3.map fun z =>
    bothRow [at1 a x, at1 a y, at1 a z]

def int1 : E := bound .int (.int 1)
def int2 : E := bound .int (.int 2)

/-- Several names at once: prefix collisions, and refusals at two names in one composition. -/
def multiBoth : List String :=
  [ bothRow [[(["a"], decl .int)], [(["a", "b"], decl .int)]],
    bothRow [[(["a", "b"], int1)], [(["a", "c"], int2)]],
    bothRow [[(["a"], int1)], [(["a", "b"], int1)]],
    bothRow [[(["a"], int1), (["b"], decl .int)], [(["a"], int2), (["b"], decl .optInt)]],
    bothRow [[(["a"], decl .int)], [(["a", "b"], decl .int)], [(["c"], int1)], [(["c"], int2)]],
    bothRow [[(["b"], int1)], [(["a"], int1)], [(["b"], int1)]],
    bothRow [] ]

def overs : List String :=
  states.flatMap fun x => states.map fun y => overRow (at1 a x) [("L", at1 a y)]

def chains : List String :=
  let base : C := [(["a"], int1), (["b"], int1), (["c"], int1)]
  let updates : List C := [[], [(["a"], int2)], [(["b"], int2)], [(["a"], int2), (["b"], int2)],
    [(["a"], bound .int (.int 3))], [(["c"], decl .int)]]
  updates.flatMap fun u => updates.map fun v => overRow base [("B", u), ("C", v)]

def multiOver : List String :=
  [ overRow [(["a"], int1)] [("L", [(["b"], int1), (["c"], decl .int)])],
    overRow [(["a"], int1)] [("L", [(["a"], bound .optInt .null), (["b"], int1)])],
    overRow [(["a"], int1), (["b"], int1)] [("L", [(["a"], bound .optInt .null), (["b"], bound .optInt .null)])],
    overRow [] [("L", [(["a"], int1)])],
    overRow [(["a"], int1), (["b"], int1)] [("L", [(["b"], int2)]), ("L", [(["b"], int2)])] ]

def withins : List String :=
  [ withinRow ["n"] [],
    withinRow ["n"] [(["a"], int1), (["b"], decl .int)],
    withinRow ["h", "k"] [(["a", "b"], bound .int (.int 1) ["L"]), (["c"], decl .optInt)],
    withinRow ["n"] [(["paths", "count"], decl .int), (["seed"], bound .int (.int 7))] ]

def canonicals : List String :=
  [ canonicalRow [(["x"], int1), (["y"], int2), (["z"], bound .int (.int 3))],
    canonicalRow [(["z"], bound .int (.int 3)), (["x"], int1), (["y"], int2)],
    canonicalRow [(["x"], int1), (["y"], decl .int)],
    canonicalRow [(["x"], bound .optInt (.int 1) ["L", "M"])],
    canonicalRow [(["l"], bound .listInt (.ints [1, 2]))],
    canonicalRow [(["l"], bound .listInt (.ints [2, 1]))],
    canonicalRow [(["b", "c"], int1), (["a"], int2), (["b", "a"], bound .optInt .null)] ]

def records : List String :=
  [ recordRow [[("p", 1), ("q", 2)], [("q", 2), ("p", 1)]],
    recordRow [[("c", 3), ("a", 1), ("b", 2)], [("a", 1), ("b", 2), ("c", 3)],
      [("b", 2), ("c", 3), ("a", 1)]] ]

def main : IO Unit :=
  let rows := pairs ++ triples ++ multiBoth ++ overs ++ chains ++ multiOver ++ withins ++
    canonicals ++ records
  IO.println ("[\n" ++ String.intercalate ",\n" (rows.map ("  " ++ ·)) ++ "\n]")
