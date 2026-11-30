# A run overshoots its budget by at most one call

**Rests on.** *Requires* [`replay`](../sketches/replay.md): a replay rules the same way only if a
ruling is a function of its inputs, read from the tape. Each ruling here is a Lean function, so
identical inputs give identical rulings, with no theorem needed beyond being a function.

**Claim.** The **measured budget trip** refuses or parks a metered model call once the run's spend
reaches its ceiling. With an overall budget enabled, the sequential driver invokes it before each
metered model-call step (`AskLLM` or `Judge`), so a run of sequential calls ends at most one call
past the ceiling, however many calls it makes. A flat gather's branches each check their own share,
and the total is bounded by the room plus one call per branch.

**Example.** A run under a ceiling of 3 that has spent 2 makes one more call costing 5 and
ends at 7, one call past the ceiling.

**Statement.** The trip is `enforce limit meter fail granted trips gs`, where $gs$ answers the trips
from `trips` on:

- `run_bounded_by_limit_grants_and_one_call`: a run from zero spend that trips before each call,
  carrying what each trip granted and consumed, ends within `limit + total gs + c` when every call
  costs at most $c$, where `total gs` is what the answers grant;
- `enforce_more_answers`: a trip that clears on the answers delivered so far clears alike once more
  are delivered;
- `enforce_resumes`: where a trip clears at one spend, checking a larger spend from what it carried,
  against the answers it did not consume, gives what checking that spend from the start gives;
- `refuses_at_an_answer_that_adds_nothing`: a `stop`, a zero grant, or a value that is no grant
  refuses;
- `no_ceiling_clears`: a budget with no overall ceiling clears every spend;
- `run_overshoot_bound`: under a fixed ceiling, as a branch runs under its share, a run that starts
  within `ceiling + c` ends within `ceiling + c`.

`gather_within_room_and_one_call_per_branch` extends it to a flat gather: if $n$ branches, each a
sequential list of calls starting from zero spend, have shares $s$ with $n \cdot s$ within the
room, and every call costs at most $c$, the total is at most the room plus one call per branch. A
recursive bound for nested gathers is not proved.

**Proof.** `cleared_grants_what_it_consumed` is an induction on the answers: a cleared trip leaves
the spend under `limit + granted'`, and `granted'` with the `total` of the answers left is what
`granted + total gs` was. The run's bound is an induction on the calls that keeps that sum: a call is
admitted only when the spend is under a ceiling no larger than `limit + total gs`, and a refused call
changes nothing. `enforce_resumes` is an induction on
the answers the cleared trip consumed, each of which the larger spend consumes too. The gather bound
sums the per-branch bound.

Three rejected designs are told apart: `enforceBad_diverges` (a trip that consults grants before
failing), `restart_counts_a_grant_twice` (a driver that carries what was granted and starts its trips
over), and `a_non_grant_answers_the_park` (a trip that parks again at a name already answered).
For a positive ceiling, `run_overshoot_is_tight` reaches one unit below the bound.

**Anchors.** `formal/lean/Effective/EnforceMeasured.lean`: `enforce`, `under_ceiling_clears`,
`fail_refuses_before_grants`, `cleared_grants_what_it_consumed`, `enforce_resumes`,
`enforce_more_answers`,
`run_bounded_by_limit_grants_and_one_call`, `run_overshoot_bound`,
`gather_within_room_and_one_call_per_branch`, and the counterexamples above.

**Code.** `enforce_measured` (`src/effective/budget.py`) classifies the spend and grants it is
handed. The durable handler invokes it before a `Step` whose op is a metered `AsksModel`
(`_enforce_measured` in `src/effective/handlers/durable.py`), and so does the in-process fork
(`trip_at` in `src/effective/fork.py`). A gather branch checks its own share on a separate path.

| the model | the code |
|---|---|
| `limit` is `none` | `MeasuredBudget.overall` is `None` |
| `granted`, `trips` carried | `DurableHandler._grants` and `_trips`; the fork's state |
| the answers from `trips` on | the events named `budget-grant:{run_id},{trip}` |
| an `other` answer | in the fork, a value that is no `Grant`; the durable driver decodes the answer first, and one that does not decode raises `RecordedValueRejected` |

**Tests.** `tests/test_enforce_measured_conformance.py` runs the Lean rows through the live
`enforce_measured` and both drivers (`test_interpreter_matches_the_lean_model`), except that the
durable driver gets no row with an `other` answer
(`test_the_durable_driver_decodes_an_answer_before_the_trip_reads_it`). `tests/test_budget.py` holds
a spend that is not finite to every ceiling (`test_a_spend_that_is_not_finite_is_over_every_ceiling`). `tests/test_conformance.py`'s
`test_measured_trip_just_sufficient_grant_respects_the_overshoot_bound` samples the sequential
bound on both engines, and `tests/test_gate_meter.py` exercises the branches' shares. The vector
file is the Lean model's own output, and `just formal-vectors-check` fails when it is stale.

**Totality.** `enforce` is recursion on the grants it is handed and returns cleared, parked, or
refused; `runSpend` terminates by consuming its list of calls. The Python annotates the same
codomain, `type TripOutcome = Cleared | Parked | Exceeded` (`src/effective/budget.py`). Waiting for
a further grant after a park is the driver's protocol, outside the function.

**Assumptions.**
- Money is a natural number in abstract units; that the code's floats round as the model's
integers add is sampled by the vectors, not proved (`EnforceMeasured.lean`'s `(A-money)`). The
vectors run at a scale that is a power of two, so a sum that lands on the ceiling is exact.
- The bound assumes a finite limit and finite grants. In the code a ceiling of positive infinity admits
every finite spend, and a consumed grant of it, or a ceiling whose sum passes a float's range, does the
same.

**Exclusions.**
- Per-branch shares in a gather bound the total only when the shares fit the room, the
premise of `gather_within_room_and_one_call_per_branch`.

**Leads to.** [`budget-branches`](../sketches/budget-branches.md) asks which ops run when each
branch has a share of its own.
