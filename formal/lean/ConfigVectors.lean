import Effective.Config
import Effective.ConfigFamily
import Effective.ConfigValue
import Vectors.Json

/-!
Emit the config combinator's conformance vectors as JSON: each row an operation on finite configs
and the outcome the Lean model (`Effective/Config.lean`) gives it, evaluated by the pointwise
`bothAt`/`overAt` the laws are proved of.

    lake exe config_vectors > ../config_vectors.json   (see `just formal-vectors`)

The Python conformance test (`tests/test_config_conformance.py`) runs the live
`effective.config.combinator` against these rows. The states below put each name absent,
declared, or bound with a history, so clashes, mistyped layers, undeclared names, prefix
collisions and history merges all occur. The `value` rows encode nested values in several field
orders with `tag` (`Effective/ConfigValue.lean`), a secret reference among them, and the `join`
rows bind one name to two values. The `over_family` rows apply layers to a base with a family
(`Effective/ConfigFamily.lean`): members added and rebound, a member at another schema or two
segments below, and a change declaring a family the base lacks.

Every config a row starts from names each path once, and `main` refuses to emit a row that does
not: `lookupF` reads the first of two entries for one name, where the Python decoder refuses the
row. Each outcome is then valid too (`bothF_valid`, `overF_valid`, `withinF_valid` in
`Effective/ConfigRefine.lean`).
-/

open Effective.Config
open Vectors.Json

abbrev E := Entry Sch Val
abbrev C := FConfig Sch Val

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

/-- A row's JSON, the configs it starts from, and the prefixes it puts them under. -/
structure Row where
  json : String
  inputs : List C
  heads : List Path

/-- Each segment is one `segmentOk` (`Effective/ConfigValue.lean`) accepts, as Python's `path`
    requires. Holding every name to it keeps `name`'s dotted spelling one-to-one, so `["a.b"]` and
    `["a", "b"]` never meet as one Python name. -/
def pathOk (p : Path) : Bool := !p.isEmpty && p.all segmentOk

/-- A config Python's constructor admits, as far as names go: each a path of valid segments,
    named once, and none the prefix of another. A row starting from any other config would be
    refused by the decoder before the operation under test ran. -/
def admissible (c : C) : Bool :=
  decide (c.map (·.1)).Nodup && c.all (pathOk ·.1) &&
    c.all fun (p, _) => c.all fun (q, _) => p == q || !p.isPrefixOf q

def bothRow (parts : List C) : Row :=
  ⟨obj [kv "op" (str "both"), kv "parts" (arr (parts.map configJson)),
    kv "outcome" (outcomeJson (bothF parts))], parts, []⟩

/-- Updates applied in turn; the first refusal ends the chain. -/
def overChain (base : C) : List (Layer × C) → Outcome Sch Val
  | [] => .ok base
  | (l, c) :: rest => (overF admitsV l base c).bind (overChain · rest)

def overRow (base : C) (updates : List (Layer × C)) : Row :=
  ⟨obj [kv "op" (str "over"), kv "base" (configJson base),
    kv "updates" (arr (updates.map fun (l, c) => obj [kv "layer" (str l), kv "change" (configJson c)])),
    kv "outcome" (outcomeJson (overChain base updates))], base :: updates.map (·.2), []⟩

def withinRow (head : Path) (c : C) : Row :=
  ⟨obj [kv "op" (str "within"), kv "prefix" (name head), kv "config" (configJson c),
    kv "outcome" (outcomeJson (.ok (withinF head c)))], [c], [head]⟩

def canonicalRow (c : C) : Row :=
  ⟨obj [kv "op" (str "canonical"), kv "config" (configJson c),
    kv "canonical" (arr ((canonicalF c).map fun (p, v) => arr [arr (p.map str), valJson v]))], [c], []⟩

def recordRow (orders : List (List (String × Int))) : Row :=
  ⟨obj [kv "op" (str "record"),
    kv "orders" (arr (orders.map fun o => arr (o.map fun (k, v) => arr [str k, toString v]))),
    kv "canonical" (arr ((sortKeys orders.head!).map fun (k, v) => arr [str k, toString v]))], [], []⟩

/-- A value as a row spells it: a record as an object in its own field order, a secret
    reference as the one-field object Python's decoder turns back into one. -/
def valueJson : Value → String
  | .null => "null"
  | .bool b => if b then "true" else "false"
  | .int n => toString n
  | .str t => str t
  | .list xs => arr (xs.map valueJson)
  | .record kvs => obj (kvs.map fun f => kv f.1 (valueJson f.2))
  | .secret sc n p => obj [kv "$secret" (obj [kv "scope" (str sc), kv "name" (str n),
      kv "purpose" (str p)])]
decreasing_by
  all_goals first
    | decreasing_tactic
    | (rename_i h; have := List.sizeOf_lt_of_mem h; cases f; simp_all; omega)

def jsonText : Json → String
  | .null => "null"
  | .bool b => if b then "true" else "false"
  | .int n => toString n
  | .str t => str t
  | .arr xs => arr (xs.map jsonText)
  | .obj kvs => obj (kvs.map fun f => kv f.1 (jsonText f.2))
decreasing_by
  all_goals first
    | decreasing_tactic
    | (rename_i h; have := List.sizeOf_lt_of_mem h; cases f; simp_all; omega)

/-- One value in several field orders, and the canonical form the model gives the first. -/
def valueRow (orders : List Value) : Row :=
  ⟨obj [kv "op" (str "value"), kv "orders" (arr (orders.map valueJson)),
    kv "canonical" (jsonText (tag (orders.headD .null)))], [], []⟩

/-- Two values of one schema bound to one name: a `union` takes them exactly when the model encodes
    them alike, which by `tag_inj` is when they are one value up to field order. -/
def joinRow (left right : Value) : Row :=
  ⟨obj [kv "op" (str "join"), kv "left" (valueJson left), kv "right" (valueJson right),
    kv "joins" (flag (jsonText (tag left) == jsonText (tag right)))], [], []⟩

def pairs : List Row :=
  states.flatMap fun x => states.map fun y => bothRow [at1 a x, at1 a y]

def triples : List Row :=
  states3.flatMap fun x => states3.flatMap fun y => states3.map fun z =>
    bothRow [at1 a x, at1 a y, at1 a z]

def int1 : E := bound .int (.int 1)
def int2 : E := bound .int (.int 2)

/-- Several names at once: prefix collisions, and refusals at two names in one composition. -/
def multiBoth : List Row :=
  [ bothRow [[(["a"], decl .int)], [(["a", "b"], decl .int)]],
    bothRow [[(["a", "b"], int1)], [(["a", "c"], int2)]],
    bothRow [[(["a"], int1)], [(["a", "b"], int1)]],
    bothRow [[(["a"], int1), (["b"], decl .int)], [(["a"], int2), (["b"], decl .optInt)]],
    bothRow [[(["a"], decl .int)], [(["a", "b"], decl .int)], [(["c"], int1)], [(["c"], int2)]],
    bothRow [[(["b"], int1)], [(["a"], int1)], [(["b"], int1)]],
    bothRow [] ]

def overs : List Row :=
  states.flatMap fun x => states.map fun y => overRow (at1 a x) [("L", at1 a y)]

def chains : List Row :=
  let base : C := [(["a"], int1), (["b"], int1), (["c"], int1)]
  let updates : List C := [[], [(["a"], int2)], [(["b"], int2)], [(["a"], int2), (["b"], int2)],
    [(["a"], bound .int (.int 3))], [(["c"], decl .int)]]
  updates.flatMap fun u => updates.map fun v => overRow base [("B", u), ("C", v)]

def multiOver : List Row :=
  [ overRow [(["a"], int1)] [("L", [(["b"], int1), (["c"], decl .int)])],
    overRow [(["a"], int1)] [("L", [(["a"], bound .optInt .null), (["b"], int1)])],
    overRow [(["a"], int1), (["b"], int1)] [("L", [(["a"], bound .optInt .null), (["b"], bound .optInt .null)])],
    overRow [] [("L", [(["a"], int1)])],
    overRow [(["a"], int1), (["b"], int1)] [("L", [(["b"], int2)]), ("L", [(["b"], int2)])] ]

def withins : List Row :=
  [ withinRow ["n"] [],
    withinRow ["n"] [(["a"], int1), (["b"], decl .int)],
    withinRow ["h", "k"] [(["a", "b"], bound .int (.int 1) ["L"]), (["c"], decl .optInt)],
    withinRow ["n"] [(["paths", "count"], decl .int), (["seed"], bound .int (.int 7))] ]

def canonicals : List Row :=
  [ canonicalRow [(["x"], int1), (["y"], int2), (["z"], bound .int (.int 3))],
    canonicalRow [(["z"], bound .int (.int 3)), (["x"], int1), (["y"], int2)],
    canonicalRow [(["x"], int1), (["y"], decl .int)],
    canonicalRow [(["x"], bound .optInt (.int 1) ["L", "M"])],
    canonicalRow [(["l"], bound .listInt (.ints [1, 2]))],
    canonicalRow [(["l"], bound .listInt (.ints [2, 1]))],
    canonicalRow [(["b", "c"], int1), (["a"], int2), (["b", "a"], bound .optInt .null)] ]

def records : List Row :=
  [ recordRow [[("p", 1), ("q", 2)], [("q", 2), ("p", 1)]],
    recordRow [[("c", 3), ("a", 1), ("b", 2)], [("a", 1), ("b", 2), ("c", 3)],
      [("b", 2), ("c", 3), ("a", 1)]] ]

def odoo : Value := .secret "firm" "odoo" "erp"

/-- Nested records reordered at every depth, a list of records, a secret reference, and keys that
    tell code-point order from other orders (`a0 < a_ < aa < z`), each a value Python's `given`
    infers a schema for: lists hold one kind of item. Each list is out of sorted order, so a
    serializer that sorted lists would fail its row. -/
def values : List Row :=
  [ valueRow [.record [("b", .record [("y", .list [.int 2, .int 1]), ("x", .str "s")]), ("a", odoo)],
      .record [("a", odoo), ("b", .record [("x", .str "s"), ("y", .list [.int 2, .int 1])])]],
    valueRow [.list [.record [("q", .int 4), ("p", .int 3)], .record [("p", .int 1), ("q", .int 2)]],
      .list [.record [("p", .int 3), ("q", .int 4)], .record [("q", .int 2), ("p", .int 1)]]],
    valueRow [odoo],
    valueRow [.record [("on", .bool true), ("key", odoo), ("n", .int 3)],
      .record [("n", .int 3), ("key", odoo), ("on", .bool true)]],
    valueRow [.record [("z", .int 1), ("aa", .int 2), ("a_", .int 3), ("a0", .int 4)],
      .record [("a_", .int 3), ("z", .int 1), ("a0", .int 4), ("aa", .int 2)]] ]

/-- Values `union` must take for one another, and values that differ in one place. -/
def joins : List Row :=
  [ joinRow (.record [("p", .int 1), ("q", .int 2)]) (.record [("q", .int 2), ("p", .int 1)]),
    joinRow (.record [("p", .int 1), ("q", .int 2)]) (.record [("p", .int 2), ("q", .int 1)]),
    joinRow (.record [("b", .record [("y", .int 1), ("x", .int 2)])])
      (.record [("b", .record [("x", .int 2), ("y", .int 1)])]),
    joinRow (.list [.int 1, .int 2]) (.list [.int 2, .int 1]),
    joinRow (.list [.int 1, .int 1]) (.list [.int 1]),
    joinRow odoo odoo,
    joinRow odoo (.secret "firm" "odoo" "read"),
    joinRow odoo (.secret "odoo" "firm" "erp"),
    joinRow (.str "1") (.str "01"),
    joinRow (.bool true) (.bool false) ]

/-! ## Families -/

abbrev F := FFamilies Sch

def familiesJson (f : F) : String :=
  arr (f.map fun (p, s) => obj [kv "name" (name p), kv "schema" (schJson s)])

/-- A family table and a config Python's constructor admits together: each name a path of valid
    segments, named once in either, and a name the prefix of another only as a family is of a
    member one segment below it, at its members' schema (`FWF`). -/
def famAdmissible (fam : F) (c : C) : Bool :=
  let names := c.map (·.1) ++ fam.map (·.1)
  decide names.Nodup && names.all pathOk &&
    names.all fun p => names.all fun q => p == q || !p.isPrefixOf q ||
      (q.length == p.length + 1 && (lookupFam fam p).isSome &&
        lookupFam fam p == (lookupF c q).map (·.schema))

/-- Updates in turn over a base with families: each change brings its own families, and the
    base's stay. -/
def overFamChain (fam : F) (base : C) : List (Layer × F × C) → Outcome Sch Val
  | [] => .ok base
  | (l, fc, c) :: rest => (overFamF admitsV fam fc l base c).bind (overFamChain fam · rest)

structure FamilyRow where
  json : String
  pairs : List (F × C)

def familyRow (fam : F) (base : C) (updates : List (Layer × F × C)) : FamilyRow :=
  ⟨obj [kv "op" (str "over_family"), kv "families" (familiesJson fam),
    kv "base" (configJson base),
    kv "updates" (arr (updates.map fun (l, fc, c) =>
      obj [kv "layer" (str l), kv "families" (familiesJson fc), kv "change" (configJson c)])),
    kv "outcome" (outcomeJson (overFamChain fam base updates))],
    (fam, base) :: updates.map fun (_, fc, c) => (fc, c)⟩

def ax : Path := ["a", "x"]
def ay : Path := ["a", "y"]
def fam0 : F := [(["a"], .int)]

def families : List FamilyRow :=
  [ familyRow fam0 [] [("L", [], [(ax, int1)])],
    familyRow fam0 [(ax, bound .int (.int 1) ["L"])] [("M", [], [(ay, int2)])],
    familyRow fam0 [] [("L", [], [(ax, bound .optInt .null)])],
    familyRow fam0 [] [("L", [], [(["a", "x", "y"], int1)])],
    familyRow fam0 [] [("L", [(["b"], .int)], [])],
    familyRow fam0 [] [("L", [(["a"], .optInt)], [])],
    familyRow fam0 [] [("L", [(["a"], .int)], [(ax, int1), (ay, int2)])],
    familyRow fam0 [(["c"], int1)] [("L", [], [(ax, int1)]), ("M", [], [(ax, int2), (ay, int1)])],
    familyRow fam0 [] [("L", [(["b"], .int)], [(["c"], int1)])],
    familyRow fam0 [] [("L", [], [(ax, decl .int)])],
    familyRow fam0 [] [("L", [], [])],
    familyRow [] [(["a"], int1)] [("L", [], [(["a"], int2)])] ]

def main : IO Unit := do
  let rows := pairs ++ triples ++ multiBoth ++ overs ++ chains ++ multiOver ++ withins ++
    canonicals ++ records ++ values ++ joins
  if let some row := rows.find? (fun r => !(r.inputs.all admissible && r.heads.all pathOk)) then
    throw (IO.userError s!"a row starts from a config Python cannot hold: {row.json}")
  if let some row := families.find? (fun r => !r.pairs.all fun (f, c) => famAdmissible f c) then
    throw (IO.userError s!"a row starts from a config Python cannot hold: {row.json}")
  IO.println (Vectors.Json.rows ((rows.map (·.json) ++ families.map (·.json)).map ("  " ++ ·)))
