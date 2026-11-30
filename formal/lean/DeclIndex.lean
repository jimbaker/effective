import Effective
import AgentFirm

/-!
# The declaration index

Print every declaration of `Effective` and `AgentFirm`, one per line as `<module> <full name>`,
sorted. A document citing a proof by name (`scripts/link_check.py`'s symbol rule) is checked
against this index, which Lean wrote, rather than against a reading of the source text: a name in
a comment, a proof's case or a docstring is not a declaration. The names Lean derives (recursors,
equation lemmas, `match_` helpers) are declarations too, and stay in.

    lake exe decl_index > declarations.txt   (see `just formal-vectors`)
-/

open Lean

/-- The libraries the index covers. -/
def roots : List Name := [`Effective, `AgentFirm]

def main : IO Unit := do
  initSearchPath (← findSysroot)
  let env ← importModules (roots.toArray.map ({ module := · })) {}
  let mut lines : Array String := #[]
  for (n, _) in env.constants.map₁.toList do
    let some idx := env.getModuleIdxFor? n | continue
    let some module := env.header.moduleNames[idx.toNat]? | continue
    unless roots.contains module.getRoot do continue
    lines := lines.push s!"{module} {n}"
  for line in lines.qsort (· < ·) do
    IO.println line
