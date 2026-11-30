import Effective
import AgentFirm

/-!
# The axiom audit

Every declaration this file imports from `Effective` and `AgentFirm` rests on at most Lean's
three standard axioms: `propext`, `Classical.choice` and `Quot.sound`. A `sorry` (`sorryAx`), a
`native_decide` (the axiom it generates) or a new `axiom` adds a name outside that set, and this
file then fails to build, so `lake build` fails with it. The `#print axioms` lines in the modules
print what one theorem rests on; this is the check that holds for all of them. A module neither
library imports is outside the audit.
-/

open Lean Elab Command

/-- The axioms a proof here may rest on. -/
def standardAxioms : List Name := [``propext, ``Classical.choice, ``Quot.sound]

/-- The libraries the audit covers. -/
def auditedRoots : List Name := [`Effective, `AgentFirm]

/-- Require standard axioms of every audited declaration, and some declarations of each library. -/
elab "#audit_axioms" : command => do
  let env ← getEnv
  let mut bad : Array (Name × Name) := #[]
  let mut seen : List Name := []
  for (decl, _) in env.constants.map₁.toList do
    let some idx := env.getModuleIdxFor? decl | continue
    let some module := env.header.moduleNames[idx.toNat]? | continue
    unless auditedRoots.contains module.getRoot do continue
    unless seen.contains module.getRoot do seen := module.getRoot :: seen
    for ax in ← liftCoreM (collectAxioms decl) do
      unless standardAxioms.contains ax do
        bad := bad.push (decl, ax)
  for root in auditedRoots do
    unless seen.contains root do
      throwError "#audit_axioms found no declarations of {root}: is it imported?"
  unless bad.isEmpty do
    let lines := bad.toList.map fun (decl, ax) => m!"\n  {decl} rests on {ax}"
    throwError m!"declarations rest on axioms outside {standardAxioms}:{MessageData.joinSep lines ""}"

#audit_axioms
