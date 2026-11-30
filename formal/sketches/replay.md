# A recorded answer is replayed unchanged

**Needs.** [`run-induction`](run-induction.md), [`distinct-names`](distinct-names.md).

**What can go wrong.** The handler records `search`'s answer, and the worker dies. Calling
`search` again on restart could answer differently, and the restarted run would then go on
differently from the run it is recovering.

**Claim.** In the model of the durable handler, an op whose name the record holds returns the
recorded answer and does nothing else: it runs no effect, waits for nothing, and writes nothing,
whatever the world would now answer. With the answers of fresh effects fixed, an op in a state has
at most one outcome. Along any run, crashes included, a recorded answer stays recorded and a
delivered event stays delivered. Distinct ops have distinct names
([`distinct-names`](distinct-names.md)), and that the workflow yields the same ops when handed the
same answers is assumed, not modeled.

**Why it holds.** The rule for a name the record holds returns the answer; every rule that does
fresh work requires that the record lacks it. So the rules' premises exclude each other, and each
rule fixes its result. An answer is recorded only under a name that has none, and an event
delivered only once, so [`run-induction`](run-induction.md) keeps both. An unbounded wait records
nothing; it answers again from its event, which stays delivered.

**Where it stops.** Replay does not make an effect run once. A worker can die after a call
returns and before its answer is recorded, and then the replay calls again; idempotency keys make
that second call safe. A bounded wait the clock woke, whose attempt died before settling it, is
decided afresh. Compound ops (`gather`, `race`, a scope) are outside this model, and an append cut
off between its write and its checkpoint is the [next sketch](ledger-window.md).

**Basis.** `step_deterministic` and `replay_stable` in `formal/lean/Effective/Step.lean`, and
`answers_stay` and `events_stay` in `formal/lean/Effective/Ledger.lean`. In the code,
`DurableHandler._handle` sends a step through `ctx.step(name, thunk)`, which returns the stored
checkpoint when one exists. `tests/test_replay_crash.py` crashes a run before each op in turn and
checks that the replay ends as the run did; `tests/test_conformance.py`'s
`test_post_thunk_crash_re_runs_a_landed_effect` shows the second call. The rest is on the
[correspondence page](../correspondence/replay.md).
