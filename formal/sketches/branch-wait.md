# A bounded wait in a branch answers as the engine's own wait would

**Needs.** [`replay`](replay.md), [`distinct-names`](distinct-names.md).

**What can go wrong.** A bounded wait answers from its settled record, then from its timer's
wake, then from a stored event; otherwise it parks on the event and the deadline. Outside a
gather the engine's own wait answers it: an event stored answers `Arrived`; a claim the
deadline's timer woke answers `Expired`, even when the event has landed since, because the
reference engine raises its timeout from the wake before it reads the events table; and an open
wait parks the run. A gather round cannot park mid-round, so a branch must decide its wait without
that call, and the barrier then makes the round's one real wait. Each of three shortcuts gives an
answer the engine would not:
- a branch that decides from the store alone answers `Arrived` for a wait whose timer woke the
  claim, once a late event has landed;
- a barrier that re-arms its parked branches in branch order can park a sibling's next wait over
  the wake a deadline set, and the wait that deadline ended is then answered by a late event;
- a barrier that ends the round when it parks on nothing leaves a branch's later wait unasked.

**Claim.** Take a round of two branches, one waiting twice in a row and one once, each wait with
its own event and deadline. Let the clock tick, events land at any moment, and a deadline wake a
parked run. In every reachable state of this instance:
- a wait is answered `Arrived` only when its own event was emitted;
- no wait is answered `Expired` before its deadline, and none whose event landed in time;
- a wait its own timer woke is never answered `Arrived` by an event that landed late;
- a finished round has answered every wait;
- the barrier never parks the run on a deadline already past.

Under fairness of the claim, the timer, and the clock, every wait is answered.

**Why it holds.** The branch decides exactly the cases in which the engine's answer is already
fixed by what is stored: a settled record, a stored event, and a passed deadline with no event.
It leaves the one case that turns on the run's wake, a wait its own deadline woke, to the barrier,
whose call is the engine's own wait under the branch's record name, so the engine decides it as
it would outside a gather. The run holds one wake, so the barrier asks first for the wait whose
deadline woke the claim; any other park would replace the wake. A barrier that finds every parked
branch answered reparks and replays the round, so each branch meets its next wait. The branch's
event carries its gather frame, so a sibling's event of the same short name answers nothing here.

**Where it stops.** A worker that dies inside a claim drops the wake, which is the engine's own
window outside a gather as well; the model leaves deaths out. It leaves out the payload and the
names, which the conformance tests and [`distinct-names`](distinct-names.md) hold, and the
claim is checked over the one instance above, with a clock of four ticks.

**Basis.** `formal/quint/branch_bounded_wait.qnt`: `safe` (`arrivedMeansEmitted`,
`neverExpiresEarly`, `inTimeArrives`, `timerWakeExpires`, `doneAnswersAll`),
`neverSuspendsPastDeadline`, and the temporal `answersEveryWait`, each broken by a tooth from a
design the code rejects. In the code, `DurableHandler._branch_await_until` decides in the branch,
and `_rearm` and `_join` (`src/effective/handlers/durable.py`) make the barrier's wait and its
repark. `test_each_run_of_the_bounded_wait_model_answers_as_the_model_on_both_engines`
(`tests/test_conformance.py`) replays the model's runs on both engines. The rest is on the
[correspondence page](../correspondence/branch-wait.md).
