# A run overshoots its budget by at most one call

**Needs.** Nothing earlier.

**What can go wrong.** A run has a spending ceiling for model calls, and a call's cost is known
only once it returns. A run already at its ceiling must refuse its next call, but a run below it
can still cross it with that call, by as much as the call costs.

**Claim.** The measured trip admits a call while the run's spend is under its ceiling, the limit and
what has been granted. Once the spend reaches it, the trip refuses, parks for a person's answer, or
takes a delivered grant, which raises the ceiling, and checks again. A sequential run starts from zero
spend and trips before each call. If every call costs at most $c$, the run ends with its spend at
most one $c$ past its limit and what the answers delivered to it grant, however many calls it makes.
Each grant counts once. After a trip clears, checking a larger spend from what the trip carried,
against the answers it left, rules as checking that spend from the start against them all. Answers
delivered later change no trip that cleared, so a replay that reads every delivered answer admits
the calls the run admitted. For a flat gather of $n$ branches, each a sequence of calls
from zero spend, whose equal shares together fit the room left, the total is at most the room
plus $n \cdot c$: one call past its share per branch.

**Why it holds.** A trip that clears leaves the spend under the raised ceiling, and moves what it
consumed from the grants not yet taken to those taken, so the sum of the two never changes. The
bound proceeds by induction on the calls: an admitted call starts under a ceiling no larger than
the limit and that sum, so it ends at most $c$ past them; a refused call changes nothing. A trip
resumes because the spend only grows, so each grant a smaller spend consumed, a larger one
consumes too. The gather's bound adds the branches' own.

**Where it stops.** No bound is proved for nested gathers. Money is a whole number of units in the
model. The vectors sample whether the code's floating-point spend adds as those units do; no proof
covers it. The model has no infinity and no NaN. The code treats a spend that is not finite, or any
spend under a ceiling that is no number, as at its ceiling; a ceiling of positive
infinity, or a grant of it, admits every finite spend. The proofs speak of a fixed list of answers, and a park that waits for one is the driver's
protocol. The function classifies the spend and grants it is handed; the handler decides when to
call it: with an overall budget, before each metered model-call step (`AskLLM` or `Judge`).

**Basis.** `run_bounded_by_limit_grants_and_one_call`, `enforce_resumes`, `enforce_more_answers`, and
`gather_within_room_and_one_call_per_branch` in `formal/lean/Effective/EnforceMeasured.lean`, with
`restart_counts_a_grant_twice`, a driver that forgets how many trips it took. The code is `enforce_measured`
(`src/effective/budget.py`), called by the durable handler (`src/effective/handlers/durable.py`)
and the in-process fork (`src/effective/fork.py`). `tests/test_enforce_measured_conformance.py` runs
the model's single-call rows through it and both drivers; `tests/test_conformance.py`'s
`test_measured_trip_just_sufficient_grant_respects_the_overshoot_bound` samples the sequential
bound, and `tests/test_gate_meter.py` the branches' shares. Neither establishes the general bounds.
The rest is on the [correspondence page](../correspondence/budget-trip.md).
