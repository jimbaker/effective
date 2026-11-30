# A bounded wait in a branch answers as the engine's own wait would

**Rests on.**
- *Uses* [`replay`](../sketches/replay.md): a settled record is read back on every replay, so a
  wait a branch or the barrier has answered keeps its answer.
- *Uses* [`distinct-names`](../sketches/distinct-names.md): each branch's names carry its gather
  frame, so two branches' waits of one short name are two waits.

**Claim.** A gather branch's bounded wait is answered as the engine's own `await_until` would
answer it outside a gather, though the round cannot park mid-round. The engine's rows, which both
engines follow (`wiki/concepts/bounded-wait.md`), are tried in order:

| the wait                           | the engine's answer                                         |
|------------------------------------|-------------------------------------------------------------|
| its record is settled              | that answer                                                 |
| its own timer woke this claim      | `Expired`: the reference raises from the wake first         |
| its event is stored                | `Arrived`                                                   |
| otherwise                          | the run parks on the event and the deadline, even one past, |
|                                    | which its timer then wakes at once                          |

The branch decides every row but the second (`_branch_await_until`), and answers a passed
deadline with no event at once, which the engine would answer `Expired` on its next claim. The
second row, and a wait still open, park the branch as a value. The barrier then makes the engine's
own call for each parked branch, first the one whose deadline woke the claim and then in branch
order, until one parks the run (`_rearm`); if none parks, it reparks the task and the replay reads
the records (`_join`).

**Model.** TLC checks [`branch_bounded_wait.qnt`](../quint/branch_bounded_wait.qnt) over every
reachable state of one instance: branch 0 waits twice in a row (waits 0 and 1, deadlines 1 and 4),
branch 1 once (wait 2, deadline 2), and a clock of four ticks. Its actions:

| action     | in the code                                                                      |
|------------|----------------------------------------------------------------------------------|
| `tick`     | the clock moves                                                                  |
| `fire`     | a timed park whose deadline has come makes the run claimable, woken by its timer |
| `emit(i)`  | wait `i`'s event lands; it wakes a run parked on it only while the deadline is   |
|            | ahead (`absurd.emit_event`, SQLite's `_deliver`)                                 |
| `claim`    | one claim: the round's decisions in the branches, then the barrier, as one step, |
|            | since a branch's decision reads only the store and its own record                |

Its properties, each broken by a tooth from a design the code rejects:

| property                    | it says                                         | the tooth that breaks it          |
|-----------------------------|-------------------------------------------------|-----------------------------------|
| `arrivedMeansEmitted`       | `Arrived` only for a wait whose event was       | `eventByPosition`: an event named |
|                             | emitted                                         | without the gather's frame, so    |
|                             |                                                 | waits 0 and 2 share one           |
| `neverExpiresEarly`         | no `Expired` before the deadline                | `wakeUnnamed`: the barrier reads  |
|                             |                                                 | that a timer woke the claim, not  |
|                             |                                                 | whose                             |
| `inTimeArrives`             | an event emitted before its deadline is never   | `deadlineFirst`: a branch reads   |
|                             | answered `Expired`                              | the deadline before the event     |
| `timerWakeExpires`          | a wait its own timer woke is never answered     | `wokenFirst=false`,               |
|                             | `Arrived` by a late event                       | `wakeGuard=false`, and            |
|                             |                                                 | `branchPeeks=true`                |
| `doneAnswersAll`            | a finished round answered every wait            | `doneAtBarrier`: a barrier that   |
|                             |                                                 | parks on nothing ends the round   |
| `neverSuspendsPastDeadline` | the barrier never parks on a deadline already   | `branchDecides=false`: a branch   |
|                             | past                                            | leaves every open wait to the     |
|                             |                                                 | barrier                           |
| `answersEveryWait`          | under fairness every wait is answered           | `plainRearm=true`: a re-arm       |
|                             |                                                 | without its deadline              |

`wokenFirst=false` is the defect a review found in `_rearm`, which the checker reproduces once a
branch waits twice; a model with one wait per branch passed it. The observations `reachedDone`,
`reachedArrived`, `reachedExpired`, `reachedTimerWoke`, and `reachedLateEvent` are reached, so
the properties are checked over runs that answer each way, wake on a timer, and take a late event.

**Code.** `DurableHandler._branch_await_until` decides in the branch, reading the engine's
`deadline_woke` to leave its own wake to the barrier; `_rearm` orders the parked branches by that
wake and calls `await_until` for each; `_join` reparks when every condition is met
(`src/effective/handlers/durable.py`). `_PrefixedCtx` adds the gather frame to every name a
branch reads. On SQLite, `SqliteTaskContext.await_until` and `_clock_woke_us`
(`src/effective/engines/sqlite.py`) are the engine's rows; on Absurd, the SDK's.

**Tests.**
- *Replay*: `just formal-traces` writes five runs, one per `neverDone…` witness, each ending with
  every wait answered, and
  `test_each_run_of_the_bounded_wait_model_answers_as_the_model_on_both_engines`
  (`tests/test_conformance.py`) drives both engines through each. At every step it compares the
  tape's segment, each wait's decision as the claim that makes it appends it, and, off the tape,
  the event the task is parked on; a run that ends done must complete with the recorded answers.
- *Mutants*: a code form of each tooth fails the replay, on both engines but where said:
  - `eventByPosition`: `_PrefixedCtx.peek_event` drops the gather's prefix. The branch then reads
    an event no one emits, so the replay shows the missed read; the sibling's alias is the
    model's alone;
  - `wakeUnnamed`: `_rearm` re-arms in branch order, and SQLite's `_clock_woke_us` takes any wake
    as the wait's, spent once per claim. On SQLite a wait expires before its deadline; on Absurd
    the order alone fails the replay. `_clock_woke_us` taking any wake passes it alone, since
    the woken wait is re-armed first, and
    `test_the_checkers_counterexample_replays_on_a_ctx_without_its_deadline_wake` kills that half;
  - `deadlineFirst`: `_branch_await_until` reads the deadline before the event;
  - `doneAtBarrier`: `_join` returns the slots after `_rearm`;
  - `branchDecides=false`: `_branch_await_until` decides nothing from the store.
- *Conformance*: `test_every_history_in_the_bounded_wait_table_answers_alike_on_both_engines`
  holds the table above in a branch, and
  `test_a_deadline_wake_survives_a_siblings_next_park_on_both_engines` the defect `wokenFirst`
  names.
