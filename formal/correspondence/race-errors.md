# The order of a race's branches does not decide whether it answers

**Rests on.**
- *Uses* [`race-choice`](../sketches/race-choice.md): the choice rule, and a loser's stop at an op
  the record does not hold.
- *Uses* [`futile-retry`](../sketches/futile-retry.md)'s count: a frame that ran nothing fresh and
  read nothing the record does not hold raises the same error on a retry.

**Model.** TLC checks [`race_errors.qnt`](../quint/race_errors.qnt) over every reachable state of
three branches, each any of six programs, racing for one to three winners over up to three
attempts. It runs the race twice: on the programs in a canonical order with the in-order reader,
then on a permutation of them with either reader. [`quint/README.md`](../quint/README.md) states
each invariant.

| program     | in the code                                                                     |
|-------------|---------------------------------------------------------------------------------|
| `ok`        | an op that succeeds                                                             |
| `transient` | an op whose call raises once: counted `ran`, so its error is not one that       |
|             | replays (`_Unreplayed`)                                                         |
| `code`      | an error before the first op: both counts zero, so it replays                   |
| `typed`     | an `Unretryable` error before the first op                                      |
| `refuse`    | an op the domain refuses with `Refused`, whose refusal is recorded              |
| `late`      | an op that runs, then an error: it replays only on a retry, which serves the op |

| step            | in the code                                                                   |
|-----------------|-------------------------------------------------------------------------------|
| `read`          | `Racing.read` on one batch, which marks a raise before the choice             |
|                 | (`before_choice`)                                                             |
| `failing`       | `race_errors`: no choice of winners is left, and a branch raised              |
| `finishAttempt` | `transient_errors` at the barrier, then the engine's retry                    |

Its teeth, each a rule the code rejects:

| tooth                                           | breaks                                            |
|-------------------------------------------------|---------------------------------------------------|
| `earlierRule`: an error fails the race at once  | `orderIndependent`, `aSucceedingBranchWins`       |
| `impossibleAtOnce`: impossible before every     | `orderIndependent`,                               |
| branch has ended                                | `impossibleOnlyOnceEveryBranchEnded`              |
| `clearableIsEnding`: an error a retry would     | `noClearableErrorIsAnEnding`                      |
| clear is kept as an ending                      |                                                   |
| `everySuccessWins`: every success read wins     | `winnersSucceeded`                                |
| `retryableIsLoss`: an error a retry would clear | `impossibleOnlyWhenHopeless`                      |
| is a loss before the choice                     |                                                   |

`reachedAnsweringAttemptMoved` and `reachedEndingsMoved` are reached, so two stronger claims are
false: that the order never moves the attempt that answers, and that it never moves an ending.

**Code.** `Racing.read` and `race_errors` before the choice, `fails_the_attempt` and
`transient_errors` after it (`src/effective/handlers/base.py`); `_Unreplayed`,
`DurableHandler._replays`, and `_mark_replayed_losers` for which errors a retry raises again
(`src/effective/handlers/durable.py`).

**Tests.** No run of the model is replayed. In `tests/test_race_durable.py`:
- `test_a_race_of_no_winners_holding_an_error_fails_its_task_in_every_order` runs listed orders of
  races that choose no winners, on both engines and with both readers;
- `test_a_transient_error_after_the_choice_retries_the_attempt` runs a `transient` loser whose call
  spans the choice, on SQLite;
- `test_D12_a_losers_code_raising_on_its_recorded_value_after_the_choice_is_its_ending` runs a
  `late` loser, on both engines;
- `test_a_served_refusal_keeps_the_count_of_its_name` runs a recorded refusal on a retry, on SQLite.

In `tests/test_race.py`, `test_replay_answers_a_race_whose_branch_raised_before_the_choice_as_the_recorder_did`
runs a `late` branch read before the choice, on the recorder and its replay.

**Exclusions.**
- The deadline, the flag, and crashes, which are `race_choice.qnt`'s and `race_stop.qnt`'s.
- A store call's own error, and an engine signal, which the code's count reads.
- The worker's early end of a task on an error every retry raises again: the model spends its
  attempts. `retry.qnt` takes that rule.
- A refusal of a subclass of `Refused`, which the code calls the domain for again.
- A `RefusalDiverged`, which the code fails the task for.
