import AgentFirm
import Vectors.Json

/-!
Emit the agent firm's models' answers on a fixed set of inputs as JSON, which the Python tests run
against `examples.agentfirm`:

    lake exe firm_vectors > ../firm_vectors.json   (`just formal-vectors`)

| part          | the model                          | the code it is checked against                 |
|---------------|------------------------------------|------------------------------------------------|
| `entitlement` | `Entitlement.entitlement`, `lines` | `examples.agentfirm.sla.contract.entitlement`  |
| `cap`         | `Cap.credits`, gated or not        | `examples.agentfirm.sla.claim.admitted`,       |
|               |                                    | behind `positive` or not                       |

The inputs include the paper's contract and others, so a row checks the code on terms the paper
never states.
-/

open AgentFirm
open Vectors.Json

/-! ## Entitlement -/

open Entitlement in
def enterpriseTiers : List Tier := [⟨9995, 10⟩, ⟨9990, 25⟩, ⟨9900, 50⟩]

open Entitlement in
def enterprise (covered : Int) : Contract :=
  ⟨covered, enterpriseTiers, 15, 5, 480, 10, 50⟩

open Entitlement in
def standard : Contract := ⟨600000, [⟨9990, 10⟩, ⟨9900, 20⟩], 15, 0, 480, 0, 20⟩

open Entitlement in
def oneTier : Contract := ⟨600000, [⟨9990, 10⟩], 15, 5, 480, 10, 50⟩

def month : Int := 720 * 60

open Entitlement in
def entitlementInputs : List (Contract × Telemetry) :=
  [ (enterprise 4000000, ⟨month, [⟨10000, 10360, 40⟩]⟩),
    (enterprise 4000000, ⟨month, []⟩),
    (enterprise 4000000, ⟨month, [⟨0, 15, 10⟩, ⟨100, 115, 10⟩]⟩),
    (enterprise 4000000, ⟨month, [⟨0, 360, 40⟩]⟩),
    (enterprise 4000000, ⟨month, [⟨0, 180, 40⟩, ⟨1000, 1180, 90⟩]⟩),
    (enterprise 4000000, ⟨month, [⟨0, 540, 10⟩]⟩),
    (enterprise 4000000, ⟨month, [⟨100, 400, 5⟩, ⟨200, 300, 20⟩, ⟨350, 500, 1⟩]⟩),
    (enterprise 4000000, ⟨month, [⟨500, 600, 0⟩, ⟨0, 50, 0⟩]⟩),
    (enterprise 333, ⟨month, []⟩),
    (enterprise 333, ⟨month, [⟨0, 1, 16⟩]⟩),
    (enterprise 999999, ⟨month, [⟨0, 43, 16⟩]⟩),
    (standard, ⟨month, [⟨10000, 10360, 40⟩]⟩),
    (standard, ⟨month, [⟨0, 600, 40⟩]⟩),
    -- availability exactly at a tier, and a response and a restoration exactly at their deadlines
    (standard, ⟨month, [⟨0, 432, 10⟩]⟩),
    (oneTier, ⟨month, [⟨0, 480, 15⟩]⟩) ]

open Entitlement in
def tierJson (t : Tier) : String :=
  obj [kv "below_bp" (toString t.belowBp), kv "percent" (toString t.percent)]

open Entitlement in
def incidentJson (i : Incident) : String :=
  obj [kv "start" (toString i.start), kv "end" (toString i.stop),
    kv "responded" (toString i.responded)]

open Entitlement in
def entitlementJson (v : Contract × Telemetry) : String :=
  let (c, t) := v
  let up := t.minutes - down t
  "    " ++ obj [
    kv "contract" (obj [kv "covered" (toString c.covered),
      kv "tiers" (arr (c.tiers.map tierJson)),
      kv "response_minutes" (toString c.responseMinutes),
      kv "response_percent" (toString c.responsePercent),
      kv "restoration_minutes" (toString c.restorationMinutes),
      kv "restoration_percent" (toString c.restorationPercent),
      kv "cap_percent" (toString c.capPercent)]),
    kv "telemetry" (obj [kv "minutes" (toString t.minutes),
      kv "incidents" (arr (t.incidents.map incidentJson))]),
    kv "down" (toString (down t)),
    kv "lines" (arr ((lines c t).map toString)),
    kv "percent" (toString (percent c up t.minutes (lateResponse c t) (lateRestoration c t))),
    kv "cents" (toString (entitlement c t))]


/-! ## The shared cap -/

/-- Filings on the paper's $12,000 entitlement (one, partial, split, duplicated, restated,
negative) and on two others, so a row checks the chain on an entitlement the paper never states. -/
def capInputs : List (Int × List Int) :=
  [ (1200000, [3000000]),
    (1200000, [3000000, 3000000]),
    (1200000, [500000, 3000000]),
    (1200000, [400000, 400000, 400000]),
    (1200000, [300000, 200000, 100000]),
    (1200000, [600000]),
    (1200000, [500000, 500000]),
    (1200000, [500000, -500000, 3000000]),
    (1200000, [0, 1200000]),
    (1200000, [1300000, 1, 1]),
    (1200000, [500000, 700000]),
    (1200000, [700000, 500000]),
    (60000, [100000, 100000]),
    (60000, [20000, -20000, 90000]),
    (0, [5000]) ]

def capJson (gated : Bool) (v : Int × List Int) : String :=
  let (e, cs) := v
  "    " ++ obj [kv "gated" (flag gated), kv "entitled" (toString e),
    kv "claims" (arr (cs.map toString)),
    kv "credits" (arr ((Cap.credits gated e 0 cs).map toString)),
    kv "granted" (toString (Cap.granted gated e cs)),
    kv "paid" (toString (Cap.paid gated e cs))]

def part (name : String) (rows : List String) : String :=
  kv name ("[\n" ++ String.intercalate ",\n" rows ++ "\n  ]")

def main : IO Unit :=
  IO.println ("{\n  " ++ part "entitlement" (entitlementInputs.map entitlementJson) ++ ",\n  " ++
    part "cap" (capInputs.map (capJson true) ++ capInputs.map (capJson false)) ++ "\n}")
