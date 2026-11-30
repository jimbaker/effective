# A race keeps one choice, and stops losers only for it

**Rests on.**
- *Uses* [`replay`](../sketches/replay.md): a settled record is read back on every replay, so a
  saved choice is the choice.
- *Uses* [`distinct-names`](../sketches/distinct-names.md): each race's choice and endings have
  names of their own, apart from its branches'.

**Statement.** `decide` is handed the earlier batches' successes, this batch's successes and
losses, the number of branches in no batch yet, and whether the deadline has arrived. Lean proves
each statement of every input that meets the hypothesis it lists:

| theorem | statement |
|---|---|
| `decide_winners`, `decide_timeout`, `decide_impossible`, `decide_waits` | the rows, tried in order |
| `shortUnlessWinners` | any other choice is short of `want` |
| `earlierKept` | every earlier success wins |
| `lowestOfBatch` | of a winning choice, when no success of the batch was an earlier success: one chosen has no greater index than one not chosen |
| `exactlyWanted` | `want` winners, while the earlier successes number at most `want` |
| `earlierThenLeast` | the winners are the earlier successes, then the batch's least, up to `want` |
| `decide_ignores_order` | the order of each input list changes nothing |
| `run_winners_least` | over batches, the winners are the `want` least successes by batch, then by index |

Five of these names are invariants of `race_choice.qnt` too, each the same rule in another setting. Lean's
are of one call of `decide` on any lists that meet the hypotheses; Quint's are of a choice that a run has
saved, against the read that decided it:

| name | Lean, of a call | Quint, of a saved choice |
|---|---|---|
| `earlierKept` | `x ∈ earlier` wins | a success in time of an earlier batch wins |
| `lowestOfBatch` | no greater index, where the batch's successes and the earlier ones are disjoint | a lower index, of two branches of the deciding batch, which no earlier batch holds |
| `exactlyWanted` | `want` winners, where the earlier successes number at most `want` | `want` winners, each ended in success; a race reads a batch only while it is undecided |
| `earlierThenLeast` | the two lists' sorted form, with at least `want` successes | the two sets' union |
| `shortUnlessWinners` | the lists' lengths | the count of the deciding read |

**Models.** TLC checks two models over every reachable state, each of three branches and at most one
crash. [`race_choice.qnt`](../quint/race_choice.qnt) races for `want` winners, 0 to 3, with a clock from
0 through 3 and the deadline at 2, and reads which choice is saved.
[`race_stop.qnt`](../quint/race_stop.qnt) has two ops per branch and a race nested in one of them, and
reads what follows from a choice: it lets the parent propose, at any read, any choice whose winners have
ended. [`quint/README.md`](../quint/README.md) states each invariant, and why what holds of the second
holds of the race. Each has a tooth from a design the code rejects, in `scripts/formal_checks.sh`.

| step                        | in the code                                                           |
|-----------------------------|-----------------------------------------------------------------------|
| `end`                       | a branch's execution returns                                          |
| `wake`                      | `Racing.before_any_branch`, then `Racing.read` for each batch         |
| `propose`                   | the same read, of any choice                                          |
| `save`, `publish`           | `RaceState.publish`: seal every cursor, settle the choice, install it |
| `admit`                     | `DurableHandler._admit`, the walk's check before any layer sees the   |
|                             | op                                                                    |
| `commitRow`                 | the engine's guard, then the op's thunk                               |
| `commitCheckpoint`          | the step's commit                                                     |
| `stop`                      | `Stopping`, raised at the admission or at the guard                   |
| `innerDecide`               | the same for a race inside a branch, under the tree's lock            |
| `barrier`                   | `Racing.concurrently` ends once every branch has; `_leave_race` folds |
|                             | the branches' spend in index order                                    |
| `crash`                     | the worker dies; `_run_race` reads the choice before it starts a      |
|                             | branch                                                                |

**Properties, the code, and the tests.** Each test runs chosen schedules on the engines named.

- `choiceStable`: `settle` keeps the first write. On both engines,
  `test_D3_a_retry_after_the_choice_serves_it`; on SQLite,
  `test_A5_the_handler_acts_on_the_choice_the_store_returned`.
- `everyStopHasItsChoice`, `noWinnerWasStopped`: `RaceState.publish` settles the choice and then
  installs it. On both engines,
  `test_D4_a_crash_between_the_save_and_the_flag_serves_the_saved_choice`; on SQLite,
  `test_D4_a_loser_stops_only_for_a_choice_the_store_holds`.
- `exactlyWanted`, `earlierKept`, `lowestOfBatch`, `decidedAtFirstChance`, `earlierThenLeast`,
  `shortUnlessWinners`, `impossibleOnlyWhenHopeless`: `choice.decide`, by the vectors.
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
reaches a handler: `test_a_quorum_of_none_starts_no_branch`. The models run every schedule of
their instances, and no test replays one of them.

**Vectors.** `formal/lean/ChoiceVectors.lean` writes `formal/choice_vectors.json`, and
`tests/test_choice_conformance.py` runs each call row through `decide`, with its earlier and
successful branches in every order, and each reading row through `Racing.before_any_branch` and
`Racing.read`.

**Where the model and the code part.**
- Two incarnations of one race may read different batches, since a batch is whatever has ended.
- `race_choice.qnt` treats a branch's final checkpoint as its completion and keeps that time across a crash.
  The code stamps a branch when its execution returns, on each attempt. A branch that completed at
  time 1 under a deadline of 2, whose worker died before the choice, is late in the code when its
  replay returns at 2, and can win in the model. The model does not check that case.
- A retry can call `_admit` within the horizon its choice saved, the ops a loser had been admitted
  to when the choice was made, before it stops at the guard. `race_stop.qnt` folds that replay into
  recovery.
- A race its first read decides, a deadline already gone, runs each branch's body up to its first op
  in the code. A branch that returns there ends `Unchosen`, and one that raises fails the attempt.
- A branch's error, and a store call that fails, are outside the model:
  [`race-errors`](race-errors.md) takes the first.
- A barrier that gives up on a branch still running after the race's own loop raised
  (`IncompleteJoin`, `tests/test_race_barrier.py`) is outside it too.

## Replaying the models' runs: the design

No run of either model is replayed yet. This section says what an adapter
needs; agreement between the models and the code is unchecked by one.

Replaying the runs on the code, as the revocation model's are (`tests/test_revocation.py`, a ctx that
holds the walk at each step's call), needs a code step for each model step. The places in
`DurableHandler._run_race`, `Racing` (`src/effective/handlers/base.py`), `choice.decide`, and
`branch_slot` decide what that step is, or where the replay restricts the runs it takes.

- **Which model, and which of its runs.** `race_stop.qnt` holds the schedules, and lets the parent propose
  more choices than the code's reads make, so a replay module restricts its proposals to those that are.
  A choice of winners is a race for as many, where those branches succeed and the others that ended are
  refused; its proposal follows a read that holds them. After a crash with no choice saved, the code's
  first read has an empty batch, so a winning proposal waits for a later one, once the branches have
  replayed, and the adapter says which recovery steps it takes as one. A choice of none, in a race that
  wants some, is a timeout, at a deadline the adapter's clock reaches at that read.
- **The parent's reads.** The parent reads at a wake, a branch's end or the deadline. A batch is whatever
  has ended when the event loop runs, and the loop makes no ctx call there, so the adapter cannot hold
  the wake. It holds the parent where it makes ctx calls: at its `settle` of the choice, inside
  `RaceState.publish`, and after it, before the flag goes up. Those are `save` and `publish`. The
  proposal comes before the seal, and the replay holds the parent at its save once it has proposed, so in
  the replay no branch admits between the two; a trace must place no admission there.
- **The deadline.** Tests hold every clock the code reads: the engines' (`HeldClock`, on both) and the
  race's (`handlers.base.race_time`). `HeldClock.on_races` ends the race's wait when the held clock
  reaches the instant its timeout was computed for. A branch may still move first, so the adapter waits
  for the parent's read.
- **Branch concurrency.** `_run_race` runs branches concurrently on a `concurrent_safe` ctx. The handler
  adapts every Absurd ctx it is handed into `ConcurrentAbsurdCtx` (`_adapt_ctx`), which is, and `SdkCtx`,
  which declines concurrency, is an opt-out. So both engines provide what the replay needs.
- **A worker's death.** `branch_slot` turns any exception in a branch into `BranchRaised`, so a
  `FaultInjected` raised in a held branch thread is the branch failing, and the race goes on. A death
  raised where the parent is held, at its save or before its flag, fails the attempt. A death anywhere,
  as the model allows, needs the worker in a process of its own that the test kills, as
  `tests/_death.py` does.
- **The nested race.** It sits at one place in branch INNER's body, between its two ops, so a trace takes
  `innerDecide` there, and INNER's second op only after it.
- **Admission.** A loser stops at its next admission: `DurableHandler._admit`, the walk check inside a
  race branch, before any op layer sees the op and before any ctx call. So the hold for `admit(i)` is in
  the branch's own body, before each op it yields; a replay after a crash passes the holds of the ops
  already checkpointed. The holds for `commitRow` and `commitCheckpoint` are the step's thunk, where the
  row is written, and the step's commit after it.
- **The meter** (`loserSpendReachesMeter`) is an off-tape observation at the barrier: the race's folded
  meter against the model's `meter`.
- **The action taken.** A module of its own imports `race_stop.qnt` and steps each action together with
  its name, so the traces are schedules and the gate's state space is unchanged.
