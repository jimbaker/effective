import Effective.Keys
import Vectors.Json

/-!
Emit the walk's conformance vectors as JSON: for each fixture workflow tree, the tree and the
stored strings `Effective/Keys.lean`'s `walk` places, in its order.

    lake exe key_vectors > ../key_vectors.json   (see `just formal-vectors`)

`tests/test_key_walk_conformance.py` builds each tree as a workflow, records it with
`RecordingHandler`, replays the trace with `ReplayHandler`, and runs it durably on both engines.
It requires each run's keys to be distinct, to be keys the walk places, and to include the keys
every run places (`required`: the walk of the tree with each contested race's branches cut,
`settled`).
-/

open Effective.Keys
open Vectors.Json

/-- The tree as JSON: `{"step": identity}`, `"sleep"`, `{"gather": [...]}`, `{"race": [...]}`,
    `{"scoped": [atom, [...]]}`. -/
partial def opJson : Op → String
  | .step n => obj [kv "step" (str n)]
  | .sleep => str "sleep"
  | .gather bs => obj [kv "gather" (arr (bs.map (fun b => arr (b.map opJson))))]
  | .race bs => obj [kv "race" (arr (bs.map (fun b => arr (b.map opJson))))]
  | .scoped a body => obj [kv "scoped" (arr [str a, arr (body.map opJson)])]

/-- The tree with each contested race's branches cut: a race of two or more branches stops its
    losers at their next admission, so a run may place none of a branch's keys; a race of one
    branch runs it whole. The keys `walk` places for this tree are the ones every run places,
    since a cut branch is a fresh thread and the race still takes its ordinal and records. -/
partial def settled : Op → Op
  | .gather bs => .gather (bs.map (·.map settled))
  | .race [b] => .race [b.map settled]
  | .race bs => .race (bs.map (fun _ => []))
  | .scoped a body => .scoped a (body.map settled)
  | o => o

/-- A tool step, `step;tool:{name}`. -/
def tool (name : String) : Op := .step ("step;tool:" ++ name)

/-- Fixtures: each rule of the walk, alone and composed. -/
def fixtures : List (String × List Op) :=
  [ ("a step repeated", [tool "a", tool "a", tool "a"]),
    ("two gathers", twoGathers),
    ("a gather beside a repeated step",
      [tool "a", .gather [[tool "a", tool "a"], [tool "a"]], tool "a"]),
    ("a scope entered twice",
      [.scoped "s" [tool "a", .gather [[tool "a"]]], .scoped "s" [tool "a", .gather [[tool "a"]]]]),
    ("nested gathers", [.gather [[.gather [[tool "a"], [tool "a"]]], [tool "a"]]]),
    ("a race", [.race [[tool "a"], [tool "b"]]]),
    ("sleeps", [.sleep, .sleep, tool "a", .gather [[.sleep, tool "a"]]]),
    ("a race in a scope", [.scoped "s" [.race [[tool "a"], [tool "a"]]], tool "a"]),
    ("races in a row", [.race [[tool "a"]], .race [[tool "a"]], tool "a"]),
    ("a scope entered twice around a race",
      [.scoped "s" [.race [[tool "a"]]], .scoped "s" [.race [[tool "a"], [tool "b"]]]]),
    ("scopes, gathers and races composed",
      [.gather [[.scoped "t" [tool "a", tool "a"]], [.race [[tool "a"]]]],
        .scoped "t" [tool "a"], .race [[.gather [[tool "a"]]]]]) ]

def main : IO Unit :=
  IO.println (rows (fixtures.map (fun (name, ops) =>
    "  " ++ obj [kv "name" (str name), kv "tree" (arr (ops.map opJson)),
      kv "keys" (arr ((walk [] Pos.fresh ops).2.map (fun k => str k.stored))),
      kv "required" (arr ((walk [] Pos.fresh (ops.map settled)).2.map (fun k => str k.stored)))])))
