# Effective: the Quint models

Quint models Effective's transition systems for model checking. TLC checks a model's invariants
over every reachable state of a bounded instance, Apalache searches its runs to a bounded depth,
and a liveness property is checked under fairness; the models take some facts the Lean proofs
establish (a deterministic step, distinct names) as modeling choices instead of re-deriving them in
every state. Lean, in `../lean/`, proves properties for every input, invariants of interleaved
transition systems among them (`Budget.lean`, `WriteOff.lean`). The coverage map, `../coverage.md`,
says which properties each covers, and "Model and code" below says what ties each model to the
code.

## Models

Each model the Quint index (`declarations.txt`) names, with the first sentence of its header
comment and the sketches whose sketch or correspondence page cites it. `just docs-check` fails when
the table is stale; `just formal-modules` writes it.

<!-- modules: written by scripts/formal_modules.py from declarations.txt -->
| model | about | cited by |
|---|---|---|
| `branch_bounded_wait.qnt` | A bounded wait inside a gather branch (`DurableHandler._branch_await_until` and `_join`) | branch-wait |
| `budget_confluence.qnt` | a measured budget under gather, each branch held to its share | budget-branches |
| `cash_ownership.qnt` | who runs a claim's work in `settle_cash`, across invocations that share an executor | claim-ownership |
| `clearing_authority.qnt` | who holds a clearing's ask, and where escalation ends |  |
| `clearing_books.qnt` | what a clearing may record of a posting generation its settlement left open |  |
| `common.qnt` | Pure list and set functions more than one model uses, imported with `import common.* from "./common"` |  |
| `erp_claim.qnt` | a settlement's apply and its undo at the ERP, across two attempts and two rounds | erp-claim |
| `gather.qnt` | A gather round and its barrier, as the durable handler runs them (`DurableHandler._run_gather`, `_join`, and `_rearm`, `handlers/base.py`'s `branch_slot` and `barrier_errors`) | replay, budget-branches |
| `govern_park.qnt` | a `govern` gate's park, absorbed by replay | cascade, council |
| `operating_pipe.qnt` | `approval list \| approval approve -`, two approvers and a cancel on one approval | decision-outcome |
| `plan_license.qnt` | an approval licenses what a settlement sends, across crashes, deploys, and rounds | plan-license |
| `race_choice.qnt` | the choice a race saves, read against the batches its branches ended in | race-choice, race-errors |
| `race_errors.qnt` | a race's branch errors, before and after the choice, across task retries | race-errors |
| `race_stop.qnt` | what a race does to its losers, whatever choice it saves | race-choice, race-errors |
| `retry.qnt` | retries | futile-retry, race-errors |
| `revocation.qnt` | Revoking an approval: the gate's check, before an approved op runs, of whether the approval's revocation has been emitted | revocation |
| `sla_cap.qnt` | The shared cap: two claims on one entitlement, each admitted by examples.agentfirm.sla.claim.admitted | cap-maximum, concurrent-claims |
| `write_off.qnt` | a collector's write-off of an invoice's obligation across its death, its successors, collectors of a later episode, and a filing's settlement beside them (`qtc/collect.py`'s write-off; `settle.py`'s credit and `_owed`) | write-off |
<!-- /modules -->

## Status

**`gather.qnt`**: a gather round and its barrier, as `DurableHandler._run_gather`, `_join`, and
`_rearm` run them. Its workflow is a step, a gather of two branches, and a step; each branch
steps, waits for its own event, refuses when the event denies, and steps again. A claim walks the
task from the top: a step with a checkpoint replays it, and each branch runs to its end in the
round, its await peeking. A missing event ends the branch as a park, a value at the barrier,
while its sibling runs on. The barrier then follows the code's rules:

| the round's slots | the barrier |
|---|---|
| an error other than a refusal, a park beside it or not | fails the attempt; the engine's retry replays the record |
| refusals and no park | throws them into the workflow, which catches and returns them |
| refusals beside a park, or parks alone | re-arms the branches' events in branch order: the first one missing parks the task on it |
| every parked branch's event stored at the re-arm (the wake race) | re-queues the task with no attempt spent (`repark`) |
| values only | joins them, and the walk goes on |

An emit wakes a task parked on its event. A late event (one that lands after a branch's peek
missed it, before the re-arm) reaches the wake race. One step may fail once.

| Property | What | Tooth (`scripts/formal_checks.sh`) |
|---|---|---|
| `effectsOnce` | each step's effect runs once | `commitEach = false`: branch checkpoints held in memory until the gather completes |
| `awaitHonored` | a branch's step after its await is recorded only once its event approved it | `parkEndsBranch = false`: a park answered as the await's value |
| `joinedWhole` | the walk passes the gather only once every branch has run to its end | `onRace = "join"`: the wake race joins |
| `refusalsWhole` | the refusals the workflow catches are those of every branch that refuses | `refusalsWait = false`: refusals thrown beside a park |
| `raceSpendsNoAttempt` | only a failed step spends an attempt | `onRace = "retry"`: `GatherWakeRace`, the fallback on a ctx without `repark` |
| `noDeadlock` | a parked task waits on an event still to be emitted, which wakes it | `parkByName = false`: a park under a name no emit composes, as a re-arm that drops a scope's frames would |
| `liveness` | under fairness (a ready task is claimed, each event is emitted) every run ends done or refused | `parkByName = false` |

TLC checks the complete state graph. `nonVacuityWitness` is expected to be violated, by a fair run
that ends, so `fairness` is satisfiable. The tie to the code is a replay: each `neverEnds*` witness
is a trace (`scripts/quint_traces.py`), and
`test_each_run_of_the_gather_model_runs_as_the_model_on_both_engines` takes each of its steps on
both engines, comparing the tape, the event the task is parked on, the attempts, each effect's
count, and the result after every step. The checker's counterexample to `raceSpendsNoAttempt`
replays the same way on a ctx with `repark` hidden. The observations reach a park, the wake race, a
refusal waiting beside a park, a failure beside a park, a replayed branch step, both branches
parked, and both endings.

The environment is restricted: a claim brings at most one late event, which approves, and a
claim with a failing step brings none. Two late events in one claim, a late denial, and an event
landing in a claim whose step fails are outside this instance.

Out of scope: the window between an effect and its checkpoint
([`ledger-window`](../sketches/ledger-window.md)); bounded waits and sleeps in a branch
(`branch_bounded_wait.qnt`); a nested gather; the names
([`distinct-names`](../sketches/distinct-names.md)); the meter's fold (`budget_confluence.qnt`); a
barrier that abandons branches still running (`IncompleteJoin`); and the engines' attempt limit.
Branch interleaving inside a round is one step: a branch reads only the store and its own record,
and the branches write disjoint checkpoints.

**`govern_park.qnt`**: a `govern` gate's park, as `gate_layer` and the durable handler run it.
A claim runs the task from the top, and each gated op builds a fresh `GateState`, asks every
policy, and combines. `Proceed` runs the op or replays it from its checkpoint; `Refuse` raises
`Refused` into the workflow; a `Park` awaits `GateState.park_name`. A decision stored
under that name is refused as `Unbound` when it names another effect than the op's, and else is
absorbed and the gate asks again; with none stored, the task parks on the name. The gate refuses
once `max_passes` decisions are absorbed. A claim keeps only checkpoints and events, so the next
claim reads every decision again by its name, and the protocol's safety rests on what the name
holds.

The workflow calls one tool twice, each call gated by two policies: `budget`, run-scoped, which
proceeds once the run's grants total `NEED`, the threshold, and `permission`, which reads the op's latest answer.
An approver answers the name the task is parked on with a grant and an approval or a rejection, on
the op's effect or on another, and the gate files each answer only under a policy that asked
(`Feature.ROUTED_ANSWERS`, held by a run this release spawns).

| Property | What | Tooth (`scripts/formal_checks.sh`) |
|---|---|---|
| `grantsCountedOnce` | when an op runs, the grants the gate counted are no more than the approvers gave | `nameHasPass = false`: a name without `pass_n`, where the gate reads its first decision again as its second |
| `approvalSettlesItsOwnOp` | an op runs on an approval asked for that op | `nameHasOp = false`: the run-wide name `govern:{gate}:{run_id}:{pass_n}`, where one approval settles the later call |
| `rejectionStands` | no op runs after a decision rejected it while `permission` asked | `routedAnswers = false` with `refuseDominates = false`: a park outranking a refusal, and the next decision's approval filed |
| `decidedOnItsEffect` | an op runs only on decisions made for its effect | `effectChecked = false`: a gate that absorbs a decision on another effect as one on its own |
| `noDecisionStranded` | a parked task never waits on a question already answered under another name | `passFromRecord = false`: `pass_n` from a counter in the gate's closure, which a second claim advances past the first decision's name |
| `liveness` | under fairness (a ready task is claimed, a parked one answered) the gate settles | none registered: removing `max_passes` makes the state graph infinite, and the counter design's stall comes from `CAP`'s cutoff |

Either the routing or the refusal's rank alone keeps a rejection standing: the checker finds no
violation of `rejectionStands` with one of them flipped. TLC checks the complete state graph, and
`nonVacuityWitness` is expected to be violated. The tie to the code is a replay: each `neverEnds*`
witness is a trace, and `test_each_run_of_the_govern_model_runs_as_the_model_on_both_engines` takes
each step on both engines, comparing the tape, the name the task is parked on, the effect's count,
and the result after every step. The observations reach both endings, a refusal at `max_passes`, a
refusal of a decision on another effect, an op that absorbed two decisions, a park for the second
call, and a submitted rejection for a policy that did not ask, which the gate discards. An unasked
grant changes nothing the replay observes in this instance: `budget` asks no more once satisfied.

The checked instance has two calls, a grant threshold of 2, at most two decisions absorbed per op,
and grants of 0 or 1. A decision answers every asking policy, and its answers name one effect. The
counter design's runs are cut at `CAP = 4`.

Out of scope: the run and generation coordinates of the name, held by
`test_two_runs_under_distinct_gates_are_isolated_on_both_engines` and `respawn`'s tests; the
revocation check (`revocation.qnt`); the ledger's `approval_requested` and
`approval_decided` rows; a decision that leaves an asking policy unanswered
(`Feature.PENDING_REQUESTS`); a run spawned before
`Feature.ROUTED_ANSWERS`; a claim that dies part way
([`ledger-window`](../sketches/ledger-window.md)); the engine's wake race at a top-level await; and
a gated op in a gather branch.

**`budget_confluence.qnt`** (a measured budget under gather, each branch held to its share): a run
spends $4, gathers two branches under a ceiling of $14, and makes a last call. Each branch's share
is $5, half of what the run had left when the gather began; branch 0 catches its refusal and calls
a tool, and branch 1 does not catch, so the round raises, and the barrier folds the branches' spend
into the run's meter before the run's last call. `formal/lean/Effective/Budget.lean` proves for
every program and every share that each branch does what it does alone (`drained_run_eq_alone`);
this model checks the rules around the gather on one instance. `branchesDecideAlone` holds on every
interleaving, and the tooth `sharedMeter` breaks it, with one meter every branch reads;
`lastUnderCeiling` holds, and the tooth `foldRefused: false` breaks it, with a raised round's spend
left out of the run's meter, as a run spawned before branch shares. Its three witness schedules
replay on both engines (`tests/test_budget_replay.py`).

**`race_choice.qnt`** and **`race_stop.qnt`** (race and quorum): two halves of one race of three
branches, with at most one crash of the whole run. `race_choice.qnt` has what decides the choice: the
branches' outcomes, the batches they end in, a clock from 0 to 3 with the deadline at 2, and `want`
winners, 0 to 3, chosen at init. `race_stop.qnt` has what the choice does: two ops per branch, admitted
by the walk (`DurableHandler._admit`), passed by the engine's guard, and checkpointed; the seal, the
flag, and the stops; a race nested in one branch; and the meter.

The halves meet at the choice. `race_stop.qnt` lets the parent propose, at any read, a choice whose
winners are any branches that have ended. `race_choice.qnt` checks that a saved choice's winners have
ended (`exactlyWanted`), so each run of a race, with its batches, its clock, and its outcomes left out,
is a run of `race_stop.qnt`, and what holds there holds of the race. That step is argued here and not
checked. A proposal can be saved at
once, with no branch's ending changed, so a proposal's winners have ended too. No property names both a
batch and an admission, so each is checked whole in one half.

That the race returns, under weak fairness of its steps taken together, is argued from the two, since
each half's fairness is of its own steps. After the last crash only finitely many steps can come before
a choice is proposed and saved: the branches' ops, the clock's ticks, and the reads that decide nothing
are bounded, and `race_choice.qnt` has no state where none of its steps is left and no choice is made.
After it, only finitely many come before the barrier, and `race_stop.qnt` has no state where none is left
and the race has not returned.

| model | states | what it leaves out |
|---|---|---|
| `race_choice.qnt` | 159,260 | a branch's ops, the flag, and the stops: a branch ends in one step |
| `race_stop.qnt` | 135,661 | the outcomes, the batches, the clock, and the rule that chooses |

A model of both at once had 23,763,344 states, and its `liveness` took three checks of 7 to 9 million.
Fixing each dimension in turn showed what carried them: 21 times as many states with the crash as
without it, 8 with every outcome as with one, 7 with two ops per branch as with one, 4 with the clock
to 3 as with the clock to 1, and 3 with the nested race as without it. The split keeps every dimension, and stops multiplying the ops by the batches.

Both models assume that op calls and checkpoint writes succeed unless a crash interrupts them, and leave
a branch's error to `race_errors.qnt`. `race_stop.qnt` collapses the replay of a saved walk prefix into
recovery: `admit` stands for a new op, while a retry can still call `_admit` within its saved horizon
before stopping at the guard.

| Invariant of `race_choice.qnt` | the rule it checks |
|---|---|
| `choiceStable` | once saved, the choice never changes |
| `exactlyWanted` | exactly `want` winners, each a branch that ended in success |
| `earlierThenLeast`, `earlierKept`, `lowestOfBatch`, `decidedAtFirstChance` | the winners are `choice.decide`'s, read against the batches the deciding incarnation read: every success in time of an earlier batch, then the lowest of the deciding batch's; the race proposes winners at the first read that brings `want`, its first read for `want = 0` |
| `impossibleOnlyWhenHopeless` | the race is impossible only when, at the decision, every branch had ended with fewer than `want` successes |
| `shortUnlessWinners` | a timeout or an impossible race is answered only when the deciding read had fewer than `want` successes in time |
| `deadlineNotExtended`, `winnersBeforeDeadline`, `timeoutOnlyAtDeadline` | a restart never moves the deadline, a winner ends before it, and a timeout comes at or after it |
| `liveness` | the race chooses, under weak fairness |

`earlierKept`, `lowestOfBatch`, `exactlyWanted`, `earlierThenLeast`, and `shortUnlessWinners` are
theorems of `Choice.lean` under those names, each of one call of `decide` and its hypotheses; the
[correspondence page](../correspondence/race-choice.md) sets the two side by side.

| Invariant of `race_stop.qnt` | the rule it checks |
|---|---|
| `everyStopHasItsChoice`, `noWinnerWasStopped` | a loser stops only for the choice on record, and no winner is stopped |
| `zeroStartsNothing` | a race for none starts nothing |
| `noLoserAdmitsAfterChoice`, over every incarnation; `noLoserEffectAfterFlag`; `admittedRecordedAtBarrier` | no loser admits an op once the choice is saved; no op of a branch the flag names passes the guard; every op that passed the guard in the returning incarnation has its checkpoint |
| `launchChoiceStartsNothing` | a race its first read decides, before any branch runs, admits no op and runs no inner race |
| `returnsQuiescent` | the race returns only when no loser has an op in flight or can still admit one |
| `loserSpendReachesMeter` | every checkpointed op, a loser's included, is folded into the meter at the barrier |
| `noInnerChoiceInALoser`, `noInnerBeforeLaunch` | an inner race never saves a choice once the saved outer choice names its branch a loser, nor before the parent's first read |
| `liveness` | the race returns, under weak fairness |

Two stronger readings are broken by reached observations: every op admitted in any incarnation has
its checkpoint at the barrier (`everyAdmittedRecordedAtBarrier`, broken by `reachedAdmittedLost`),
and every ledger row has its checkpoint (`everyRowHasItsCheckpoint`, the orphan row, broken by
`reachedRowWithoutCheckpoint`). A crash after the choice, with a loser's op in flight, breaks both,
and under the model's assumption that calls and writes succeed neither breaks without a crash.
`reachedStoppedAtGuard` is a run where a loser the walk admitted before the flag stops at the guard.
`reachedHigherBeatsLower`, of the choice, is a run where a branch wins over a lower one that succeeded
in time and was read. Each teeth toggle is a rejected design.

**`retry.qnt`** (retries): the durable handler's count of an attempt (`_Unreplayed`) and the retry
decision on what it raised (`failing_leaf`). An attempt counts `ran`, each thunk that ended other
than refused, and `read`, each value the substrate read that the record does not hold: a store
error, a race's clock before its deadline, a gather's wake race. The handler marks an error
rederived when both are zero, and the retry decision fails the task at once on a rederived error
when the retry runs at once, on a refusal the workflow did not catch, and otherwise on the last
attempt.

The workflow is two ops chosen at init, each a step, a race with a deadline whose branch thunks
stand as one, or a wake race, and four choices held fixed across attempts, which is how the model
states determinism:
- `bug`: user code raises, after the last op, on a bad value it was handed for op 0: its own,
  a refusal it caught, or a layer's fallback;
- `catches`: user code catches a refusal;
- `layered`: an op layer over each step answers a fallback for any error but a refusal, so a
  counted store error is followed by more of the workflow;
- `delayed`: the engine's retry waits before it runs, as Absurd's retry strategies do.

Each read of the tape is an effect whose outcome the environment chooses among the rows that read
has in `src/effective/handlers/transitions.py`: a hit, a miss whose thunk writes, raises, is
refused, or loses its write, a store error, a park, a race failing before its deadline or answering
late, and a wake race lost. A crash can end any run, and a store error any read, of a recorded op
too, since the store looks the checkpoint up first. A race's fresh branch error is counted with the
clock it read before its deadline. A fresh thunk hands user code its value and stores it or its
twin, an equal value the tape gives back otherwise, such as a dict with its keys in another order.
Both engines give back what the handler handed over, so the replay's store makes the twin. A refusal
leaves no checkpoint, and a retry calls the domain again. The model assumes the domain refuses
again, with the same type, reason, and fields, the contract `govern.REFUSALS` states and by which
the table labels a refusal `record`; a condition meant to clear within a task's retries parks or
raises a retryable error instead, and a domain that breaks the contract is outside the model's
safety claim. TLC enumerates the whole graph, and `just formal-verify` prints its size.

| Invariant | the rule it checks | tooth |
|---|---|---|
| `noRecoverableTaskFailedEarly` | the edge fails a task early only on user code's own error, every value of which a retry is handed again | `staticWalkMark`, `compareSignatures`, `readMarksItsError`, `storeErrorsUncounted`, `raceClockUncounted`, `wakeRaceUncounted`, `successfulThunkUncounted` |
| `noFutileAttemptBurned` | no retry follows an error every retry raises again: a refusal the workflow did not catch, or user code's own on values a retry is handed again from a run that ran no thunk, while the retry runs at once | `noFutileRule`, `thunkErrorCounted`, `refusalsRetried` |

Each tooth is a discarded design:
- **`noRecoverableTaskFailedEarly`**: a mark from the static walk alone; two attempts' errors
  compared; a read that marks only the error it raised; the count without store errors, without
  the race clock, or without the wake race; a successful thunk left uncounted. Each fails a
  recoverable task early.
- **`noFutileAttemptBurned`**: no futile rule while the retry runs at once; a thunk's error,
  a refusal among them, counted as a store read; a refusal retried. Each spends an attempt on an
  error the retry raises again.

`readMarksItsError` needs a counted read followed by more of the workflow, which only `layered`
gives; `thunkErrorCounted` needs a caught refusal. The observations show each run reached: a task
that fails early, completes, is refused, and spends every attempt; a retry after a store error,
after a counted read a layer answered, and after a rederived error on a retry that waits; and a
task failed early on a caught refusal.

**The tie to the code.** Runs over two steps whose retry runs at once, written from the
model's witnesses, are replayed on both engines by
`test_each_run_of_the_retry_model_retries_as_the_model_on_both_engines`
(`tests/test_retry_replay.py`): each read scripted on the tool and the store, and at each step
the tape, the attempt, the task's state, and the values user code holds are compared with the
model's.

**Checked instance.** Two ops, three attempts. Out of scope: a race's and a gather's branches as
frames of their own, which `race_errors.qnt` models; a typed `Unretryable` error and an undecided
race's hold on one, which `failing_leaf`'s rows in `Retry.lean` cover; a refusal beside another
error; an engine signal; a respawn. The replay leaves out the race, the wake race, a crash, and a
retry that waits.

**`race_errors.qnt`** (a race's branch errors across retries): three branches race for `k`
winners, each one of six programs (`ok`; `transient`, whose op's call raises the first time it
runs; `code`, raising before its op; `typed`, raising an `Unretryable` error; `refuse`; `late`,
raising after its op). For these programs a branch's error is classified as the code's count
classifies it: a branch that ran an op fresh in this attempt and then raised is retryable, and one
that raised having run nothing fresh replays and raises again (`DurableHandler._replays`). So
`late` is retryable on the attempt whose op ran and replays on a retry, which serves the op from
the record. A transient call can start before the choice and raise after it; the barrier fails
that attempt, and the retry stops the unrecorded loser. `refuse` raises a bare `Refused`, and later
attempts serve its recorded refusal, a loser's included. The model omits the count's unrecorded
substrate reads and engine signals, and schedules up to three attempts after each failed round:
it does not model the worker's early end of a rederived failure. The in-order
reader runs one branch at a time and reads each as it ends; the concurrent reader reads whatever
has ended at each wake. A loser reaching an op the record does not hold, after the choice, stops
there, while one whose op is on record replays it; a choice of no winners waits until every
branch has ended. A failed attempt retries, up to three,
keeping the saved choice. The model races the programs in a canonical order with the in-order
reader, then a permutation of them with either reader, so an invariant compares the two runs. TLC
enumerates the whole graph.

| Invariant | the rule it checks |
|---|---|
| `orderIndependent` | the order and the reader change neither whether the task answers, nor the kind of choice it answers with, nor the attempt that saves a choice of winners; which of several branches succeeding on that attempt wins is the reader's |
| `aSucceedingBranchWins` | with `k` branches that always succeed, the task answers with winners |
| `impossibleOnlyWhenHopeless` | impossible only when fewer than `k` branches succeed on any attempt |
| `impossibleOnlyOnceEveryBranchEnded` | a choice of no winners is saved only when no branch runs |
| `noClearableErrorIsAnEnding`, `winnersSucceeded` | no race answers holding a retryable loser error read after the choice, while one read before a winning choice stays a `Raised` ending; winners are `k` branches that succeeded |

`sameAnsweringAttempt` and `sameEndings`, the strongest readings, are broken by the observations
`reachedAnsweringAttemptMoved` and `reachedEndingsMoved`: the in-order reader can answer one
attempt later, and a loser read before the choice ends `Raised` where one read after it ends
`Stopped`. Each teeth toggle is a discarded rule: an error failing the race at once, which moves
the choice and fails a task a branch would win; impossible decided before every branch has ended,
which stops a `late` branch short of its raise in one order and not the other; a retryable error
after the choice kept as an ending; every success read winning, which answers more than `k`; and a
retryable error read as a loss, which answers impossible where a retry wins. The race's deadline,
its flag, and crashes are `race_choice.qnt`'s and `race_stop.qnt`'s.

**`erp_claim.qnt`** (a settlement's apply and its undo at the ERP): two rounds of one case,
each settled by up to two attempts. A round sends an Apply under its key, decides to keep the
match or compensate, and compensating sends an Unapply naming the Apply it undoes; keeping sends a
reminder. The reminder, the one retriable leg, can run out, ending the round unlanded with its match
kept. Each ending is a ledger row: round 1 opens once round 0 has ended compensated, and an unlanded round is
continued by its next attempt under its own key. An attempt's lease can expire anywhere, and a
call already sent lands whenever the network delivers it. The ERP keeps a claim on each round's
key, in the transaction of the match it records: an Apply finding its key claimed lands nothing,
and otherwise claims it as applied and records the match it made or found standing; an Unapply
finding its key undone lands nothing, and otherwise claims it so and removes the match when its
claim was the last live one recording it. The run may start with a match a person made. Assumed,
as the engine's question: an attempt whose lease expired writes no checkpoint, and, as the ERP's,
a landing is one whole fence run, which the fence serializes per invoice. TLC enumerates the whole
graph.

| Invariant | the rule it checks |
|---|---|
| `booksAreTheDecision` | once every open round is done and nothing is in flight, the match stands exactly when a round kept it |
| `liveClaimHasMatch` | every live applied claim's match stands |
| `noRoundBeforeEnded` | round 1 opens only after round 0's ending is a row |
| `creditedOnce` | at most one round keeps its credit |
| `endingsAreTheDecision` | once settled (every open round done, no ERP call in flight), each open round's latest ending is its decision's: completed when it kept the match, compensated when it undid it |

The observations `reachedStaleLanded`, `reachedCompensated`, `reachedForeignUndone`,
`reachedSecondRound`, and `reachedContinued` are each reached, so the invariants are checked over runs
where a stale call lands, a compensation removes a match, the match removed is a person's, a second
round settles, and an unlanded round is continued. Each field of `design` set false is a
rejected rule, and a tooth:

| rejected | breaks |
|---|---|
| no claim, so no count | `booksAreTheDecision`: a stale Apply lands after the Unapply |
| an uncounted Unapply, with rounds that overlap | `liveClaimHasMatch`: one round's Unapply removes the match the other holds |
| an uncounted Unapply, with a new round after an unlanded one | `liveClaimHasMatch`, the same way |
| a round that opens whenever | `noRoundBeforeEnded`; `creditedOnce`, a completed case credited again |
| a new round after an unlanded one | `creditedOnce` |
| an ending keyed by its round and not its continuation (`keyedByContinuation`) | `endingsAreTheDecision`: a continued round's first ending holds the key, so a round that kept its match reads as unlanded |

The model holds one match at a time, one claim per round, and one ending row per round and
continuation: a lease's expiry retries the same continuation, and continuing an unlanded round
advances it. Installments, a match a person replaces, and how often the customer is told are the
tests' to check, on the scripted and live Odoo.

The count and the ending are two layers. With rounds waiting for the earlier ending and unlanded
rounds continued, an uncounted Unapply still keeps every live claim's match, since no two rounds'
claims are ever live at once; the count is what keeps the match when they are.

**`plan_license.qnt`** (an approval licenses what a settlement sends): one case in up to two
rounds, resolved by two workers. A worker derives its terms under the code its process runs, which
carry the plan's digest, and parks on the round's approval; the approver decides once per round, on
the plan shown, another plan, no plan, a rejection, or the proposer's own approval. The gate passes
an approval naming the plan the worker derived; the first worker past it claims the round and
records its plan, and the other finds the round claimed. The holder sends the memo, the payment's
apply, and the memo's apply, each with an undo, the notice, past which nothing compensates, and the
reminder, which can run out and leave the round unlanded for one later continuation. A crash drops
a worker's place, keeps the round's checkpoints, and restarts the worker on whatever code is
deployed, which derives and passes the gate again; the other worker keeps the code it started with.
A deploy can find the case clean: its terms ask nobody and pass the gate unasked, so the claim,
which records the plan it was taken for, is the check that stands between the clean plan and the
exception's approved round. Assumed: a leg and its answer are one step, and a leg sent twice across
a crash is `erp_claim.qnt`'s question. TLC enumerates the whole graph.

| Invariant | the rule it checks |
|---|---|
| `licensed` | every act, undo, and continuation sends the plan the round's claim recorded and, for an exception, the plan the decision named; every act and undo is sent by the claim's holder |
| `approvedByAnother` | an exception's round is claimed only on an approval, never on a rejection or the proposer's own |

The observations `reachedSent`, `reachedCompensated`, `reachedRefusedOnReplay`, `reachedReplanned`,
`reachedContinuedLanded`, `reachedSecondRoundSent`, `reachedSuperseded`, `reachedRefusedAtClaim`,
and `reachedCleanSent` are each reached, so the invariants are checked over runs where a leg is
sent, a rejection is compensated, a restart under a changed plan is refused at the gate, a
continuation under one is refused, a continuation lands, a second round sends, a worker finds its
round claimed, a restart that finds the case clean is refused at its own claim, and a clean plan
claimed first is sent. Each field of `design` set false is a rejected rule:

An undo the ERP rejects fails the run for good. Two more teeth break `approvedByAnother`: a gate
that takes the proposer's own approval (`anotherDecides` false), and one that reads a decision's
plan and not its answer, which claims a rejected round.

| rejected | breaks `licensed` by |
|---|---|
| a gate that ignores the plan a decision names | sending the derived plan under a decision naming another |
| a continuation that compares no plan | a restarted worker continuing a round claimed under the earlier plan |
| an executor mapping arguments outside the plan | code deriving the approved plan and sending another |
| a claim that compares no plan | a restart finding the case clean, passing the gate unasked, and sending the clean plan under the exception's claim |

The model checks the property the tests sample: the restart refused at the gate is the trace of
`test_a_settlement_resumed_under_another_plan_is_refused_before_any_leg`, the refused continuation
is `test_a_continuation_under_another_plan_is_refused_before_its_leg`'s, and a decision on one plan
reaching a worker deriving another is
`test_a_resume_deriving_other_terms_is_refused_naming_its_approver`'s. The executor is trusted, as
the ERP adapter is: the third tooth shows what the approval cannot see.

**`cash_ownership.qnt`** (who runs a claim's work in `settle_cash`): three invocations under one
executor's name, two branches of one settlement's gather and a second settlement of the same
invoice. Each claims its settlement's attempt, then the obligation's supervisor successor, then the
credit's posting generation, the last two shared between the settlements. The first claim of a row
holds it and a later one reads the holder back. Holding it runs the work behind it; finding the
attempt held answers `InFlight`, finding the successor held spawns none and goes on, and finding
the generation held leaves the credit `Unposted`, naming its holder. The model stops there: the
obligation's next revision, the supervisor's second check, and the attempt's ending are outside it.
A crash loses an invocation's place and keeps its token, a recorded step, so its retry claims again
as itself. Assumed: a claim and the read of its holder are one step; the work behind a claim is one
step, its legs' recovery being the saga's; an invocation keeps one token where the code mints one
per claim, each kept by the engine's retry. TLC exhausts the reachable graph for three invocations and
at most two crashes.

| Invariant | the rule it checks |
|---|---|
| `ownedWork` | only the holder's invocation, or the engine's retry of it, runs the work behind a row |
| `holderNotRefused` | an invocation is never refused at an attempt or a generation it holds |

The observations `reachedInFlight`, `reachedHeldPosting`, `reachedAllWorked`, the three
`reachedResumed` ones are each reached, so the invariants are checked over runs where a claimant finds an attempt or the generation another holds, every claim's work
runs, and a retry runs the attempt, spawns the successor, and posts the generation its invocation held
when it crashed. The three `...ByToken` fields of
`design` set false name a row's holder by the executor rather than the token, and break `ownedWork`
by admitting a non-holder to that row's work. `tokenRecorded` set false mints the token again on a
retry, which is then refused at the row its invocation holds, breaking `holderNotRefused`. A claim's work
here stands for the ledger writes behind it; an ERP call already sent is the saga's. A ledger write a
crashed attempt had sent is the engine's fence to refuse, and it would land under the invocation's own
token, which breaks neither property. Neither property counts work one invocation runs twice: `ran` records each row and
invocation once. The tests sample each row:
`test_another_task_under_the_same_executor_is_not_the_attempts_owner`,
`test_two_branches_finding_one_collector_ended_spawn_one_successor`, and
`test_a_filing_under_the_same_executor_finds_anothers_generation_held`.

**`write_off.qnt`** (a write-off across its collector's death): a collector writes off an invoice's
obligation while a filing's settlement posts a credit beside it. The obligation is a chain of
revisions, each landing only on the head it follows, and each belonging to an episode that a
reopening starts. A person rules on a write-off of the head's revision: refused, it breaches the
obligation. Approved, the collector lands a
`writing-off` revision on it, the lock: the settlement records nothing over it, and only a
collector of its episode moves it on. Keyed by that revision, the collector posts and applies a
memo of what was approved, keeps the write-off (`written-off`) only when the memo has nothing left
to match and the statement owes nothing, and otherwise unapplies, reverses, and records what is
owed. A step the ERP will not take back records the revision stranded, then breaches it.

A collector dies between any two steps, for good, and the ERP call or ledger write it had sent may
land later. Both engines refuse a superseded attempt's next checkpoint and its ledger writes, holding the
check through the write, and neither can refuse an ERP call already sent; the model lets a ledger write
land late too, so its checks hold without that fence. A successor finding a `writing-off` head never keeps that write-off: it
first lands a `writing-off` revision of its own on the head, keyed as the head is, so a late write
lands nothing; it retires the memo's key, an ERP step that answers the entry the key names or,
naming none, claims the key so that no memo lands under it later; it takes back what stands,
records what is owed, and asks again. A collector stops when the head belongs to another episode,
so the collector of an episode a reopening ended does not work beside the new one's. The settlement
holds a dispute open until it ends, posts its credit unless the obligation is written off, and
records what the statement shows; a person may resolve the dispute of a refused credit. The
customer may pay the rest, and the customer's bank may take back an earlier payment.

| the model's ERP | lands | a replay of its key | refused |
|---|---|---|---|
| memo | an entry of the amount | answers the entry | the entry reversed, the key retired, or by the ERP's choice; the collector then retires the key |
| retire | claims a key naming no entry | answers the entry | never |
| apply | matches the lesser of the memo and what is owed | answers from its claim | its undo claimed, the memo reversed, nothing owed |
| unapply | claims the apply's key, restores its match | moves nothing | by the ERP's choice |
| reverse | the entry reversed | moves nothing | by the ERP's choice |
| credit | a payment of 1 where the invoice owes it | the settlement's saga | by the ERP's choice, or nothing owed |

Assumed or left out, each a limit on what the properties say:

| the model | the code |
|---|---|
| an approval, the settlement's read of the head and statement, and each ERP call are one step | each is several; the reads are ordered as `_owed` orders them |
| an open revision stands for the code's `open` and `offered`, and the settlement may leave one as it is | the settlement records nothing over an offered obligation, and no write-off is asked of one |
| `Retire` is one ERP step | posting and retiring compete for the key's one `ir.model.data` row, unique by module and name: a retirement's row, naming no record, keeps the post from landing, and a post's row lets the retirement finish posting that move and answer it |
| amounts are whole units, the credit 1 and the invoice 2 | amounts are cents, and a credit may match in part |
| a chargeback lands before any write-off is kept, and not after a breach | one after a kept write-off leaves a written-off debt owed again, which nothing reopens; the properties speak of the statement a write-off was kept on |
| four collectors, one death (two for the witnesses and most teeth, none for the teeth of `withinBound` and `lone`), one ERP refusal, one retry of the credit | unbounded; a run that spends the collectors with a write-off in flight is not judged, since the settlement would spawn another |

| Property | the rule it checks |
|---|---|
| `memosAccounted` | once nothing runs, every memo posted is reversed, matched in full under a written-off head, or stranded under a breached head |
| `writeOffsRecorded` | a written-off revision records a statement owing nothing, and, once nothing runs, a debt a memo forgave is not recorded as discharged |
| `writtenOffHeld` | once nothing runs, a written-off head's memo stands, applied under its keys |
| `approvedWriteOffs` | a `writing-off` revision follows an open revision a person approved, or a successor's hold on a `writing-off` revision, keyed as it |
| `nothingAfterWriteOff` | no credit lands on a written-off obligation |
| `withinBound` | the chain lands at most the instance's bound after its first revision, so no write is dropped for room |
| `liveness` | under weak fairness of the settlement's steps, an admitted credit's settlement ends |

The properties hold of the runs that end quiet; nothing here shows that every write-off in flight
is eventually taken up, which rests on the settlement spawning the next collector.

Lean's `AgentFirm/WriteOff.lean` proves every property above but `withinBound` and `liveness` for
any number of collectors, deaths, and revisions, by an invariant `Inv` that every step keeps; its
`Step` takes every step this model takes. `AgentFirm/WriteOffBound.lean` proves the bound (`head_le`):
a run lands at most `17 + 7 * MAX_CRASHES + 2 * MAX_REFUSALS` revisions after the first, by a measure
that each step lowers by what it lands. Between them the proofs have all of `safe` for any number of
deaths, and the instances with a death take Lean's bound for their chain's room, so no run of theirs is
cut short. An exhaustive check of `safe` with two deaths had 141,738,662 states; none is run.

| instance | deaths | the bound | what runs on it |
|---|---|---|---|
| `write_off_one` | 1 | 26, Lean's | `safeAndInv` (`safe` and `leanInv`, twelve of `Inv`'s clauses and the bound's `Lone`, written in Quint) and `liveness`: 3,232,864 states, whose longest chain lands 11 revisions |
| `write_off_none` | 0 | 8, where Lean's is 19 | `safeAndInv`, which checks the 8: 47,639 states; the teeth of `withinBound` and `lone` |
| `write_off_all` | 2 | 33, Lean's | the witnesses, and the other teeth |

The observations `reachedWrittenOff`, `reachedUnpostedAfterWriteOff`, `reachedTookBack`,
`reachedLate`, `reachedLateLedger`, `reachedSuperseded`, `reachedDenied`, `reachedRetired`, and
`reachedStrandedMemo` are each reached
on `write_off_all`, with up to two deaths: runs are reached where a write-off is kept, a credit's
attempt finds its obligation written off, a successor finds a posted memo another left to take
back, a dead collector's call lands late, a dead collector's ledger write lands late, an older
episode's collector stops, a refused write-off breaches the obligation, a key is retired with nothing
posted, and a posted memo stands stranded under a breached head. Each field of
`design` set false is a rejected design, registered against the property it breaks: a claim on a
moved head writes off a revision no one approved; a settlement recording over a write-off in flight
records a forgiven debt as discharged; a successor resuming another's write-off, or a lookup that
leaves an unused key open, leaves a late memo standing; a successor taking a write-off back on the
head as it stands lets the dead collector's late keep land over the memo it reversed; a write-off
kept without its residual or its statement leaves a memo unmatched or a written-off debt owed, to which
a credit can then land (`nothingAfterWriteOff`); and
a collector spawned beside one of its episode runs beside it (`lone`, on `write_off_none`), which is
what the bound rests on; and an older episode's collector working beside the new one's takes back the
other's write-offs, each taking back the last, until the chain runs out of room (`withinBound`, on
`write_off_none`). Without the watch the memos are still accounted for: the
watch is what makes the collectors stop.

**`clearing_books.qnt`** and **`clearing_authority.qnt`** (clearing a posting generation its
settlement left open): a design, for code not yet written, whose case study is
[`../case-studies/clearing.md`](../case-studies/clearing.md). In the first, a generation's settlement
may fail or die with the generation open, and a clearing records its ending when the ERP's state is
evidence of the one approved. Calls land late or twice, and a clerk changes the memo. In the second,
the clearing's ask is held by one principal, who rules or escalates. `Clearing.lean` proves that any
number of generations leave at most one credit in a state with five facts checked here, and that
escalation ends over finitely many principals when each move climbs a rank. The case study says
what carries the facts from these instances, and what does not.

| Property | the rule it checks |
|---|---|
| `compensatedIsOff` | a generation that ended compensated leaves no credit, then or later |
| `completedIsOn` | one that ended completed has its memo posted as approved, unreversed, and matched |
| `creditedOnce` | the generations leave at most one credit |
| `endingStands` | a recorded ending is never replaced by the other one |
| `startsAfterCompensated`, `compensatedStarted`, `unstartedIsOff`, `atMostOne` | with `compensatedIsOff`, the hypotheses of Lean's `creditedOnce` |
| `clearedByAuthority` | whoever approved an ask did not propose the credit, and their limit covered it when asked |
| `noAskReachesNobody` | while the top's limit has not changed, no ask reaches nobody |
| `neverLostSilently` | an ask is held by a principal, and each that reached nobody is on record |
| `climbs`, `covers`, `keeps` | the hypotheses of Lean's `buck_stops` on `up` |
| `everyAskEnds` | under fairness of the holder's steps, every ask is ruled on or recorded as unheld |

`clearing_one` is one generation, `clearing_seen` the same keeping what it reaches for the
observations, and `clearing_two` two. Each allows two clearings and two corrections by a clerk.
Assumed or left out: a clerk changes a memo, other than by matching it, only once its settlement is
gone and no clearing of it is past its approval; a reversal is reversed at most once, and a credit is
one unit whatever its amount; a clearing's call and its answer are one step, and
clearings run one at a time; partial matches, revoked approvals, and the round's settlement are not
modeled. No run is replayed, since the code is not written.

**`branch_bounded_wait.qnt`** (a bounded wait in a gather branch): two branches share a
round, one waiting twice in a row and one once, each wait with its own event and deadline; a clock
ticks, events land at any moment, and a deadline wakes a parked run. A branch decides what the
reference would (its record, a stored event, a passed deadline), except a wait its own deadline
woke; that one and any still open park, and the barrier runs the reference's decision order for
each, the one whose deadline woke the claim first. Both engines follow one decision order, which
parks even on a deadline already past.

| Property | What | Checked |
|---|---|---|
| `safe` | an arrival was emitted; no expiry before its deadline; an event in time never expires; a wait its own timer woke expires, whatever lands late; a finished round answered every wait | ✅ TLC, complete state space |
| `answersEveryWait` | under fairness every wait is answered | ✅ TLC |
| `neverSuspendsPastDeadline` | the barrier never parks on a deadline already past, so a branch spares the engines' extra claim | ✅ TLC |

Teeth: `wokenFirst=false` (re-arm in branch order) lets a sibling's next park overwrite the
deadline's wake, and a late event then answers `Arrived`; `wakeGuard=false` (a branch decides a
wait its own deadline woke) and `branchPeeks=true` (a branch takes any stored event) do the same
without a sibling; `plainRearm=true` leaves a wait no event answers
parked for good. The first was found by review and then by the checker, once a branch waited
twice: a model with one wait per branch passed it. Each of `safe`'s other properties, and
`neverSuspendsPastDeadline`, has a tooth from a design the code rejects:

| tooth | the design | breaks |
|---|---|---|
| `eventByPosition` | a wait's event named without the gather's prefix, so the first waits of the two branches share one | `arrivedMeansEmitted` |
| `wakeUnnamed` | the barrier reads that a timer woke the claim and not whose, and takes it as the first parked wait's | `neverExpiresEarly` |
| `deadlineFirst` | a branch reads the deadline before the event | `inTimeArrives` |
| `doneAtBarrier` | a barrier that parks on no wait ends the round, where the code replays it | `doneAnswersAll` |
| `branchDecides=false` | a branch leaves every open wait to the barrier | `neverSuspendsPastDeadline` |

A mutant of the code for each of the five fails the replayed runs:

| tooth | the mutant | its replay fails on |
|---|---|---|
| `eventByPosition` | `_PrefixedCtx.peek_event` drops the gather's prefix, so a branch reads an event no one emits; it shows the missed read, and the sibling's alias is the model's alone | both engines |
| `wakeUnnamed` | `_rearm` re-arms in branch order, and SQLite's `_clock_woke_us` takes any wake as the wait's, spent once per claim | SQLite, where a wait expires before its deadline; on Absurd the order alone fails it |
| `deadlineFirst` | `_branch_await_until` reads the deadline before the event | both engines |
| `doneAtBarrier` | `_join` returns the slots after `_rearm` | both engines |
| `branchDecides=false` | `_branch_await_until` decides nothing from the store | both engines |

Re-arming in branch order fails the replay by itself. `_clock_woke_us` taking any wake passes it
by itself, since the woken wait is re-armed first;
`test_the_checkers_counterexample_replays_on_a_ctx_without_its_deadline_wake` kills that half.
`just formal-traces` writes five runs of the
model, one per `neverDone…` witness, each ending with every wait answered, and
`tests/test_conformance.py` replays each on both engines (below).

**`sla_cap.qnt`** (two claims on one entitlement, the agent firm's shared cap): each claimant reads
the credit chain's head and what it has granted. Its proposal is its claimed total, capped at the
entitlement, less what was granted; when that is positive, it commits the proposal at the next
revision. With the guard (`design.atomic`), a commit claims its revision: of two commits to one
revision, one holds it and the other finds its proposal stale and reads again, up to `ATTEMPTS`
times. A read is a snapshot of the chain as it stood. The model is checked at two instances,
`sla_cap_paper` (an entitlement of 12, claims of 5, 12, and 30) and `sla_cap_seven` (7; 3, 7, and
9).

| Property | the rule it checks |
|---|---|
| `capHolds` | what the claimants post, together, never exceeds the entitlement |

The observations `reachedStale` and `reachedBothDone` are reached at each instance, so `capHolds`
is checked over runs where a claim finds its revision held and retries, and where both claims end.
The teeth set `atomic: false` at each instance: a commit appends its row, which the ledger keeps
once per revision, and the claimant takes its credit as landed, so two claims post above the
entitlement. `just formal-traces` writes that counterexample to
`traces/sla_cap_unguarded.itf.json`, and `tests/test_agentfirm_cap_schedules.py` replays it on the
code (below).

**`revocation.qnt`** (the gate's revocation check): before an approved op runs, the gate
waits on its approval's revocation event with the deadline `ops.ON_RECORD`, an instant already
past (`_unrevoked`, `src/effective/govern.py`). An event already there answers `Arrived`, and the
gate refuses the op as `Revoked`. With none, outside a gather the wait parks the run on either
engine, and on the next claim the deadline's wake answers `Expired`, even when the revocation has
landed since. In a gather branch, which cannot park mid-round, the branch reads the store and then
records its answer, in two calls. Two approved ops, each with one approval, each need the check,
one after the other (`revocation_seq`) or in one gather round (`revocation_branch`); a revocation
may be emitted at any moment, and the worker may die once, during the walk or inside the claim
that resumes a parked run. TLC enumerates the whole graph. The sketch,
[`../sketches/revocation.md`](../sketches/revocation.md), states the claims, and its
correspondence page, [`../correspondence/revocation.md`](../correspondence/revocation.md), gives
the states, the sequences on each engine, and where the check runs in Effective's other contexts.

| Property | the rule it checks |
|---|---|
| `neverRunsRevoked` | an op whose check is on record as revoked never runs |
| `firstAnswerKept` | every check of an op, on the first run or a replay, gives the first answer |
| `noRunThenRefuse` | a replay never refuses an op that already ran |
| `revokedFirstNeverRuns` | an op whose revocation the read behind its check's first record found never runs |
| `branchNeverParks` | a gather round never parks mid-round |
| `noLateRefusal` (branch) | a revocation emitted after the check's answer is recorded never refuses the op |

`safe` bundles the first five, checked on both instances. `noLateRefusal` holds in a branch, where
the gate names it, and `revocation_seq` declares its breach, `reachedLateRefusal`, outside a
gather, where a park, not an answer, is the check's first record: the run that breaks it parks,
takes the revocation, and loses its worker inside the resuming claim, so the next run, given no
wake (`fail_run` on Absurd), asks the store and finds it. `revocation_branch` declares
`reachedRefusedAfterLostRead`: a read that found no revocation dies before its record, and the
replay's read finds one emitted since and refuses, as it should, since the check had not happened.
`reachedArrivedOnRecord`, `reachedRevokedFirst`, and `reachedDone` are reached on both instances,
so the properties are checked over runs where a check records a revocation, a revocation precedes
its check, and an approved op runs. Each field of `design` set false is a rejected rule: a branch's
answer left unrecorded, as a bare peek of the store would be, lets a replay refuse an op that
already ran (`noRunThenRefuse`); a branch that waits as a sequential check does parks the round
(`branchNeverParks`); and the same unrecorded answer lets a revocation emitted after it refuse the
op (`noLateRefusal`). Each field of `flaws` set true is one too, checked where the model can show
it:

| tooth | the design | breaks |
|---|---|---|
| `settleOverwrites` | a check decides again from the store and writes over the answer on record, where `settle` keeps the first write and returns it | `neverRunsRevoked` and `firstAnswerKept`, in a branch |
| `deadlineFirst` | a first call settles `Expired` from its past deadline before it reads the store | `revokedFirstNeverRuns`, outside a gather |

`settleOverwrites` is checked in a branch only. Outside a gather, `claim` stores `Expired` in the
slot and the next `check` reads it, so a check that ignored its record would change that first
check after a claim as well, which is the claim's own answer and no replay.

A mutant of the code for each tooth fails the replayed runs:

| tooth | the mutant | its replay fails on |
|---|---|---|
| `settleOverwrites` | `_branch_await_until` reads its record and then ignores it, and SQLite's `settle` is an upsert. The run `run_then_reread`, in which a branch's check records `Expired`, the op runs, the revocation lands, the worker dies, and the replay checks again, catches the handler's half when the settled check attempts another settle; the comparison stops before the write | both engines, by the handler's half |
| `deadlineFirst` | SQLite's `await_until` settles `Expired` from a past deadline before it reads the events table | SQLite |
| `recorded: false` | `_branch_await_until` returns its answers without `settle` | both engines |

The upsert by itself passes these runs; `test_a_retry_reads_the_value_its_crashed_attempt_settled`
(`tests/test_settle.py`) kills it.

`tests/test_revocation.py` pins both placements and the late emit, and
`tests/test_governed_fork.py` a fork's tail. The model leaves out an op guarded by two approvals, a
run without `Feature.REVOCATION`, a fork, who may revoke, how the event is named, and the op's own
exactly-once. The model excludes the interval between an op's effect and its checkpoint, since
it runs both in one step, so a property counting the effects would restate that step's guard;
`Step.lean` proves that an existing checkpoint is replayed without running the effect.

## Shared definitions

`common.qnt` holds the list and set facts more than one model states, as pure functions:
`nonEmptyIndices` for a gather's branches with work left, and `lowest` for a race's winners. A
model imports it with `import common.* from "./common"` and keeps its own name for the fact over
its own state. Both gates' teeth copy `common.qnt` beside the mutated model.

The liveness pattern stays in each model. `gather.qnt`, `govern_park.qnt`, `race_choice.qnt`, and
`race_stop.qnt` each state `liveness` as `fairness implies eventually(T)` and register `nonVacuityWitness`,
`fairness implies always(not(T))`, to be violated. Its counterexample is a run that satisfies
`fairness` and reaches `T`, so `liveness` is not true merely because no run is fair. Their
`fairness` definitions assume different things:

| model | `fairness` |
|---|---|
| `gather.qnt` | weak fairness of `claim` with no late event and no failure, and of each branch's emit |
| `govern_park.qnt` | weak fairness of `claim` and of the approver's `answerAny`; a worker's death is not fair |
| `race_choice.qnt`, `race_stop.qnt` | weak fairness of the aggregate `progress` action; crashes, bounded by `MaxCrash`, are not fair |

A shared temporal definition would take both the fairness assumption and `T` as arguments without
clarifying either formula, so each model keeps its own, and the pattern is named here.

## Run

Toolchain: **pinned per-machine via `just formal-setup`** (idempotent, and installed locally):
see `infra/formal/PIN.txt` for the co-versioning record and the supply-chain procedure.
Quint 0.34.0 installs into `infra/formal/node_modules` by `npm ci --ignore-scripts`
(lockfile sha512 integrity); `verify` auto-fetches **Apalache 0.62.4** (symbolic
checker → SMT/Z3; needs a Java runtime ≥ 21) into `~/.quint/`. `formal-image` checks
`apalache.jar` against the PIN's sha256 while building the image `formal-verify` runs, and
`formal-setup` and `formal-verify-host` check the installed jar before running it.

```sh
just formal-setup    # install + hash-verify the pinned toolchain on this machine
just formal          # fast gate: lake build + quint typecheck (seconds)
just formal-image    # build the sandbox image once per device (hash-gated build)
just formal-verify   # every registered entry, sandboxed by default: --network=none,
                     #   read-only /spec, tmpfs workdir; entries run side by side, as many
                     #   as available memory and cores allow or FORMAL_JOBS, each container
                     #   held to FORMAL_MEMORY (default 3g)
just formal-verify-host   # bare-metal fallback (no Podman; run-time hash guard)
```

A successful run of `just formal` or of a `formal-verify` recipe appends each step's time to
`formal/.timings.tsv` (untracked, one file per checkout), under the recipe's name, with
`:<registry>` added when `FORMAL_REGISTRY` names another list. The run prints its total against the median of up to five
earlier runs of that name on this host with the same job count (the container gate's resolved
count; 1 for `formal` and the host gate), and names each step more than 25% and at least 10
seconds above its own median (`scripts/formal_timing.py`). The timings are advisory: a checker's
time moves with the host's other load, so a slow run, or a log that cannot be written, is printed
and fails nothing.

The registered checks are listed in one place, `scripts/formal_checks.sh`, which both the sandboxed
gate and the host fallback source. That file
is the one list, and this page does not repeat it: a second list could drift from the first, and a
host fallback running a subset would print the same green line as the sandboxed run.

A model declares what it claims and what it reaches: each property it checks at every
instance is an `invariant` definition, and each situation those properties quantify over is an
`observation`, a state predicate the gate requires some reachable state to satisfy. `quint
verify` checks the main module's invariants, those it imports unqualified (`import M.*`)
included, and with `--search-observations` looks for each of its observations. A property of
one instance alone is named on its entry (`--invariant=`), and an observation of one instance is
declared in that instance's module.

The registry holds the kinds of entry below, and the gate enforces each:

| kind | must |
|---|---|
| `FORMAL_CHECKS` | pass; with `--search-observations`, reach every observation the main module declares, and with `--observation=X`, reach X |
| `FORMAL_EXPECT_VIOLATION` | **fail with a counterexample**: a `nonVacuityWitness` proving `fairness` satisfiable, a temporal formula that no observation can state |
| `FORMAL_TEETH` | **fail with a counterexample**: a design toggle flipped to its known-buggy value must still produce it |

A run that exits non-zero without quint's counterexample line fails the gate, since an unknown
name or a model that does not parse exits non-zero too. Every model registers at least one
`FORMAL_CHECKS` entry and one run that reaches its states, which `tests/test_formal_registry.py`
holds.

Every guard and tooth is registered there, so each one runs; `formal/.timings.tsv` records
what each costs on this host.

`/_apalache-out` (run output) is gitignored.

## The states each check explores

[`wiki/concepts/state-space.md`](../../wiki/concepts/state-space.md) gives each large check's count, what stands
in place of a larger one, and what that rests on.

## Imported Lean assumptions

A model names the pure facts it takes as given from Lean rather than re-deriving them, each in an
`assume` that cites its Lean theorem and states how the model relies on it:

| model | assumption | the theorem |
|---|---|---|
| `gather.qnt` | `Step_replayStable`, `Keys_walkNodup` | `Step.replay_stable`, `Keys.walk_nodup` |
| `cash_ownership.qnt`, `erp_claim.qnt`, `plan_license.qnt` | `Ledger_rowsStay` | `Ledger.rows_stay`: the row a key first holds is the row it holds after |

Nothing checks an assumption against its theorem.

## Coverage gaps

- **Nested gather.** A branch holding a gather, whose barrier hands its lowest park to its
  parent's (`DurableHandler._join`), is outside `gather.qnt`.

## Model and code

Two kinds of check meet here: those that connect a model to the code, and those that validate the
model itself. `../README.md`'s table of the kinds of testing lists them with their files.

| check | what it establishes |
|---|---|
| trace replay | a test drives the code through a run the checker wrote and compares what its adapter observes. `traces/sla_cap_unguarded.itf.json` is replayed by `tests/test_agentfirm_cap_schedules.py`: the code with the guard removed posts what the counterexample posts, each step appending to its agent's tape the ledger reads and the row the model's chain holds, and with the guard kept, the same schedule keeps the cap. The `traces/branch_bounded_wait_*` runs are replayed by `tests/test_conformance.py`: on both engines, its adapter checks at each step the segment the run's tape gains, each wait's decision as the claim that makes it appends it, and off the tape that a model claim ending parked leaves the task parked on the model's event and one ending done completes it with the recorded answers; a ready claim may drain further. The `traces/revocation_*` runs are replayed by `tests/test_revocation.py` on both engines: a ctx holds the walk at each step's call, so a revocation or a worker's death lands between a check and its record as the model's run places it, and each step's tape segment, the engine's attempt count, where the walk is held, and the task's state are compared. `just formal` checks that each committed trace is still a run of its model |
| a test a model names | a test samples the scenario a property is about, as `plan_license.qnt` and `cash_ownership.qnt` name theirs |
| a tooth | the model breaks without the rule it keeps: the design the code rejected, kept as a toggle the checker must break; it says nothing of the code by itself |
| a witness | a run of the model reaches a state meeting the witness's condition, so the invariants are exercised there |

A replayed trace shows the code agrees with the model on that run, in what the adapter observes:
the checker picks the runs. A model gains replayed runs through an adapter from its actions to the
code's operations, as `test_conformance.py`'s adapter maps a tick, an emit, and a claim of
`branch_bounded_wait.qnt`. The rest of the correspondence is held by the recording and replay
tests, the crash-at-every-op tests on both engines, and review.

## Invariants no tooth breaks

An invariant only says something about the code if some other design would break it. A tooth
supplies that design: it flips one rule and names the invariants the checker must then find
violated. `scripts/formal_teeth.py`, run by `just docs-check`, reads each invariant the registered
checks verify down to its conjuncts, and requires each to be named by a tooth of its own or listed
here with its reason. A `settled` row states why the invariant needs no tooth, for review to judge.

<!-- untoothed: invariants no tooth breaks, each with its reason -->
| model | invariant | disposition | reason |
|---|---|---|---|
| `write_off.qnt` | `appliedPosted` | settled | a clause of `WriteOff.lean`'s inductive `Inv`, checked so the two models agree; Lean proves it of its model |
| `write_off.qnt` | `freshKeys` | settled | as for `appliedPosted` |
| `write_off.qnt` | `holds` | settled | as for `appliedPosted` |
| `write_off.qnt` | `holdsApart` | settled | as for `appliedPosted` |
| `write_off.qnt` | `keepReady` | settled | as for `appliedPosted` |
| `write_off.qnt` | `memoGone` | settled | as for `appliedPosted` |
| `write_off.qnt` | `memoOpen` | settled | as for `appliedPosted` |
| `write_off.qnt` | `postedHead` | settled | as for `appliedPosted` |
| `write_off.qnt` | `reverseAfterUnapply` | settled | as for `appliedPosted` |
| `write_off.qnt` | `terminal` | settled | as for `appliedPosted` |
| `write_off.qnt` | `unsentHeld` | settled | as for `appliedPosted` |
| `write_off.qnt` | `writtenOffHead` | settled | as for `appliedPosted` |
| `clearing_books.qnt` | `unstartedIsOff` | settled | a hypothesis of `Clearing.lean`'s `creditedOnce`, checked so the two models agree: no design rule sends a call before the generation starts |
<!-- /untoothed -->
