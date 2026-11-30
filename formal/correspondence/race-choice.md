# A race keeps one choice, and stops losers only for it

**Rests on.**
- *Uses* [`replay`](../sketches/replay.md): a settled record is read back on every replay, so a
  saved choice is the choice.
- *Uses* [`distinct-names`](../sketches/distinct-names.md): each race's choice and endings have
  names of their own, apart from its branches'.

**Statement.** `decide` is handed the earlier batches' successes, this batch's successes and
losses, the number of branches in no batch yet, and whether the deadline has arrived. Lean proves
each statement of every input that meets the hypothesis it lists:

| theorem                                                | statement                                    |
|--------------------------------------------------------|----------------------------------------------|
| `decide_winners`, `decide_timeout`,                    | the rows, tried in order                     |
| `decide_impossible`, `decide_waits`                    |                                              |
| `decide_short_of_want`                                 | any other choice is short of `want`          |
| `decide_keeps_earlier`                                 | every earlier success wins                   |
| `decide_takes_least`                                   | of a winning choice, when no success of the  |
|                                                        | batch was an earlier success: one chosen has |
|                                                        | no greater index than one not chosen         |
| `decide_winners_length`                                | `want` winners, while the earlier successes  |
|                                                        | number at most `want`                        |
| `decide_ignores_order`                                 | the order of each input list changes nothing |
| `run_winners_least`                                    | over batches, the winners are the `want`     |
|                                                        | least successes by batch, then by index      |

**Model.** TLC checks [`race.qnt`](../quint/race.qnt) over every reachable state of one instance:
three branches of two ops racing for `k` winners, `k` from 0 to 3, a clock from 0 through 3 with
the deadline at 2, a race nested in one branch, and at most one crash. [`quint/README.md`](../quint/README.md)
states each invariant. Each has a tooth from a design the code rejects, in
`scripts/formal_checks.sh`.

| step                   | in the code                                                                |
|------------------------|----------------------------------------------------------------------------|
| `admit`                | `DurableHandler._admit`, the walk's check before any layer sees the op     |
| `commitRow`            | the engine's guard, then the op's thunk                                    |
| `commitCheckpoint`     | the step's commit                                                          |
| `stop`                 | `Stopping`, raised at the admission or at the guard                        |
| `wake`                 | `Racing.before_any_branch`, then `Racing.read` for each batch              |
| `decide`, `publish`    | `RaceState.publish`: seal every cursor, settle the choice, install it      |
| `innerDecide`          | the same for a race inside a branch, under the tree's lock                 |
| `barrier`              | `Racing.concurrently` ends once every branch has; `_leave_race` folds the  |
|                        | branches' spend in index order                                             |
| `crash`                | the worker dies; `_run_race` reads the choice before it starts a branch    |

**Properties, the code, and the tests.** Each test runs chosen schedules on the engines named.

- `choiceStable`: `settle` keeps the first write. On both engines,
  `test_D3_a_retry_after_the_choice_serves_it`; on SQLite,
  `test_A5_the_handler_acts_on_the_choice_the_store_returned`.
- `everyStopHasItsChoice`, `noWinnerWasStopped`: `RaceState.publish` settles the choice and then
  installs it. On both engines,
  `test_D4_a_crash_between_the_save_and_the_flag_serves_the_saved_choice`; on SQLite,
  `test_D4_a_loser_stops_only_for_a_choice_the_store_holds`.
- `exactlyK`, `earlierKept`, `lowestOfBatch`, `decidedAtFirstChance`, `choiceIsDecide`,
  `timeoutOnlyShortOfK`, `impossibleOnlyWhenHopeless`: `choice.decide`, by the vectors.
- `noLoserAdmitsAfterChoice`: the cursors sealed from before the save to the flag, then `_admit`. The
  seal is `tests/test_race_publish_seal.py`'s; a loser's next admission after the flag is
  `test_D6_D7_a_loser_admits_nothing_after_the_flag`'s, on both engines.
- `noLoserEffectAfterFlag`: the engine's guard, for an op admitted before the flag. No test holds an
  op between its admission and the guard.
- `admittedRecordedAtBarrier`, `returnsQuiescent`: the barrier waits for every branch. On both
  engines, `test_D6_D7_a_loser_admits_nothing_after_the_flag`; on SQLite,
  `test_A13_an_op_admitted_before_the_choice_finishes_through_its_layers`.
- `loserSpendReachesMeter`: `_leave_race` folds every branch's meter. On SQLite,
  `test_D8_a_losers_spend_and_ledger_row_reach_the_record`.
- `noInnerChoiceInALoser`: the race tree's lock. On both engines,
  `test_D9_a_race_inside_a_flagged_loser_settles_nothing`; on SQLite,
  `test_an_inner_races_save_in_flight_lands_before_the_outer_flag`.
- `launchChoiceStartsNothing`: `Racing.before_any_branch`. On both engines,
  `test_D26_a_deadline_already_behind_the_race_stops_it_before_a_branch_runs`.
- `noInnerBeforeLaunch`: the same read comes before any branch runs. No test nests a race there.
- `deadlineNotExtended`: the op holds the deadline as an instant. On both engines,
  `test_D29_a_crash_before_the_choice_meets_its_deadline_already_gone`.
- `winnersBeforeDeadline`, `timeoutOnlyAtDeadline`: `Racing.in_time` and `Racing.expired`. On the
  recorder and its replay,
  `test_a_branch_that_ends_at_the_deadline_is_late_to_the_microsecond`.

`zeroStartsNothing` is of `quorum(0, ...)`, which yields no op (`src/effective/api.py`) and so never
reaches a handler: `test_a_quorum_of_none_starts_no_branch`. The model runs every schedule of its
instance, and no test replays one of them.

**Vectors.** `formal/lean/ChoiceVectors.lean` writes `formal/choice_vectors.json`, and
`tests/test_choice_conformance.py` runs each call row through `decide`, with its earlier and
successful branches in every order, and each reading row through `Racing.before_any_branch` and
`Racing.read`.

**Where the model and the code part.**
- Two incarnations of one race may read different batches, since a batch is whatever has ended.
- The model treats a branch's final checkpoint as its completion and keeps that time across a crash.
  The code stamps a branch when its execution returns, on each attempt. A branch that completed at
  time 1 under a deadline of 2, whose worker died before the choice, is late in the code when its
  replay returns at 2, and can win in the model. The model does not check that case.
- A retry can call `_admit` within the horizon its choice saved, the ops a loser had been admitted
  to when the choice was made, before it stops at the guard. The model folds that replay into
  recovery.
- A race its first read decides, a deadline already gone, runs each branch's body up to its first op
  in the code. A branch that returns there ends `Unchosen`, and one that raises fails the attempt.
- A branch's error, and a store call that fails, are outside the model:
  [`race-errors`](race-errors.md) takes the first.
- A barrier that gives up on a branch still running after the race's own loop raised
  (`IncompleteJoin`, `tests/test_race_barrier.py`) is outside it too.

## Replaying the model's runs: the design

No run of `race.qnt` is replayed yet. This section describes an adapter that would replay them;
agreement between the two is unchecked.

Replaying the race model's runs on the code, as the revocation model's are
(`tests/test_revocation.py`, a ctx that holds the walk at each step's call), needs a code step for
each model step. The places in `DurableHandler._run_race`, `Racing`
(`src/effective/handlers/base.py`), `choice.decide`, and `branch_slot` decide what that step is, or
where the replay restricts the runs it takes. Each section names one.

### 1. Which winners: the code's batch rule

The parent reads branches in batches: each wake of `Racing.concurrently` reads the branches that
ended since the last, and a success read in an earlier batch stays a winner. `choice.decide`
chooses every success read in an earlier batch, then the lowest of this batch's, until `k`; so
with `k = 2` and batches `[2]` then `[0, 1]` it chooses `{0, 2}`.

The model's `wake` reads the batch into the parent's memory (lost on a crash) and proposes what
`choice.decide` does: the earlier batches' successes and then the batch's lowest in time, up to
`k`; else a timeout, once the deadline has arrived or a success in the batch ended at or past it;
else impossible, once no branch is unread. `decide` saves the proposal. The first wake, before any
branch runs, reads only the deadline, as `Racing.before_any_branch` does.

### 2. When the parent reads: at a wake the event loop takes

The parent reads at a wake: a branch's end, or the deadline. In the code a batch is whatever has
ended when the event loop runs, and the loop makes no ctx call there, so the adapter cannot hold
the wake. It holds the parent where it makes ctx calls: at its `settle` of the choice, inside
`RaceState.publish`, and after it, before the flag goes up. Those are the model's `decide` and
`publish`. `RaceState.publish` seals every branch's cursor before the save and holds the race
tree's lock until the flag, so no branch admits an op and no nested race chooses from the save to
the flag; `race.qnt` holds that interval. The proposal comes before the seal, and the replay holds
the parent at its save once it has proposed, so in the replay no branch admits between the two.

**In the replay.** The adapter would wait for the parent's read before
it takes its next step, and `race_traced` (in `race.qnt`) holds the traces to it: after a branch ends,
or the clock crosses the deadline, while the parent is idle after its first read, the wake is next,
a restart's included. So each batch the replay drives holds one branch. Batches of several, which
the code reads when branches end together, are checked by `race_all` and not replayed.

### 3. The deadline: on the tests' clock

Tests hold every clock the code reads, so no test waits in real time for a deadline: the engines'
clock (`HeldClock`, on both engines) and the race's (`handlers.base.race_time`). The race's wake is
`asyncio.wait(timeout=deadline - race_time())`, and `HeldClock.on_races` holds that wait too: it
ends when the held clock reaches the instant the timeout was computed for. So the replay's `tick`
across the deadline is the clock's move, which makes the waiting race's wake runnable at once; a
branch may still move first, so the adapter waits for the parent's read, as in section 2.

### 4. Branch concurrency on both engines

`_run_race` runs branches concurrently on a `concurrent_safe` ctx. The handler adapts every Absurd
ctx it is handed into `ConcurrentAbsurdCtx` (`_adapt_ctx`), the ctx a deployed worker runs, and it
is `concurrent_safe`; `SdkCtx`, which declines concurrency, is an opt-out. So both
engines provide the branch concurrency the replay needs.

### 5. Worker death in the replay

`branch_slot` turns any exception in a branch into `BranchRaised`, so a `FaultInjected` raised in a
held branch thread is the branch failing, and the race goes on. The model's `crash` loses every
ephemeral bit at once, the parent's included. A gather branch's error fails the attempt, which is
why the revocation replay's deaths work; a race branch's does not.

**In the replay.** The replay would raise a death where the parent is
held, at its save or before its flag, where an exception fails the attempt, and `race_traced`
allows `crash` only there, and only while at most one branch has ended: a crash loses the batches
the parent read, so the first batch read after the restart's empty first wake holds every branch
ended before it. A death anywhere, as the model allows, needs the worker in a process of its own
that the test kills, as `tests/_death.py` does.

### What else the adapter needs

- **`last`.** `race_traced` imports `race` and steps each action together with `last' = (…)`, so
  the traces are schedules and the gate's state space is unchanged.
- **The nested race.** It sits at one place in branch INNER's body, between its two ops, so
  `race_traced` takes `innerDecide` there, and INNER's second op only after it.
- **Admission.** A loser stops at its next admission: `DurableHandler._admit`, the walk check
  inside a race branch, before any op layer sees the op and before any ctx call. So the hold for
  `admit(i)` is in the branch's own body, before each op it yields, as the revocation replay's
  `finish` is; a replay after a crash passes the holds of the ops already checkpointed. The holds
  for `commitRow` and `commitCheckpoint` are the step's thunk, where the row is written, and the
  step's commit after it.
- **The meter** (`loserSpendReachesMeter`) is an off-tape observation at the barrier: the race's
  folded meter against the model's `meter`.
