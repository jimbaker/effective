# A retry that cannot succeed fails now

**Rests on.** *Uses* [`replay`](../sketches/replay.md)'s `Step.replay_stable`: a step the record
holds reads its value under any environment.

**Claim.** A program that reads only what the record holds is handed the same values on every
attempt, so once it has raised, a retry raises again whatever the world now answers. The handler
sees this through two counts per attempt (`_Unreplayed`): the domain calls that ended other than
refused, and the reads whose outcome a retry could change. With both zero and no engine signal in
the failure (an exception by which the engine ends the walk, such as a park), it marks the
failure's exceptions, refusals aside, *rederived*, and the retry decision then fails the task at
once instead of spending attempts that cannot succeed. A retry that waits keeps further attempts
for a rederived error alone, since the wait leaves time to deploy a fix to the code that raised.

A raised error is a tree of exceptions, and its *leaves* are the exceptions inside every group. The
decision fails on the first leaf a retry would raise again: a rederived one when the retry runs at
once, or an `Unretryable` one (an error type marked persistent) outside an *undecided race*, one
that ended without its winners after branches raised before any choice. Failing that, it fails on
the first leaf when every leaf is a refusal or the attempt is the last, and otherwise retries. It
is defined for every raised error and every attempt.


**Proof.** In [`Retry.lean`](../lean/Effective/Retry.lean), where `failingLeaf` is the decision:

| theorem | what it says | by |
|---|---|---|
| `replay_without_fresh_or_unrecorded_reraises` | a run that finished with every read answered from the record finishes the same way, raising or not, on the same values, under any other environment | induction on the step bound: a bound of zero contradicts finishing; the record hands the same value, and the hypothesis takes the rest |
| `futile_leaf_fails_now` | the first leaf a retry would raise again is the one the task fails of | unfolding `failingLeaf` |
| `refusals_fail_now` | a failure of refusals alone fails this attempt | a case split |
| `final_fails_first` | on the last attempt, with no such leaf, the task fails of its first leaf | unfolding |
| `delayed_fails_only_typed` | before the last attempt, a retry that waits fails nothing but an `Unretryable` leaf outside an undecided race, or refusals alone | a waiting retry takes no leaf as rederived |
| `undecided_typed_waits` | before the last attempt, a failure of one leaf inside an undecided race, neither rederived nor a refusal, retries | unfolding |

**Model.** The proof is of a run against the record; the handler decides from its counts. TLC
checks [`retry.qnt`](../quint/retry.qnt), a model of those counts and the decision, over every
reachable state of a finite instance: two ops and three attempts, each read's outcomes as
`transitions.py` lists them, a store error at any read, a layer's fallback, a caught refusal, a
crash, and a retry that waits. `Unretryable` errors and a branch as a frame of its own are outside
it ([the retry model in the Quint README](../quint/README.md#status)). Its invariants, each broken
by a tooth:
- `noRecoverableTaskFailedEarly`: a task fails early only on user code's own error, every value
  of which a retry is handed again;
- `noFutileAttemptBurned`: no retry follows a refusal the workflow did not catch, nor, while the
  retry runs at once, user code's own error on the record's values from an attempt whose domain
  calls all ended refused.

**Code.** `failing_leaf` (`src/effective/handlers/base.py`) makes the decision; `_Unreplayed`
(`src/effective/handlers/durable.py`) keeps the counts; `src/effective/handlers/transitions.py`
labels each read the handler makes.

**Tests.**
- *Vectors*: `failingLeaf`'s rows, emitted as `formal/retry_vectors.json`, are run through the
  live `failing_leaf` (`tests/test_retry_conformance.py`).
- *Labels*: the conformance tests compare `labelVectors`' reasons with the table's `World.kept_by`,
  and which reasons the proof treats as leaving both counts unchanged with which rows name no
  counting site.
- *Replay*: the model's witness runs over two steps, with a retry that runs at once, are replayed
  on both engines, comparing after each step the tape, the attempt, the task's state and error,
  and the values user code holds (`tests/test_retry_replay.py`): the code's behavior, not its
  counts. They leave out races, wake races, crashes, and a retry that waits.

**Assumptions.**
- The workflow is deterministic: [`replay`](../sketches/replay.md)'s assumption.
- Each uncounted read answers as the record would, the argument `transitions.py` gives for its row.
  This assumption joins the proof's reads answered from the record to the handler's zero counts.
- The domain refuses again an op it refused, with the same type, reason, and fields, the contract
  `govern.REFUSALS` states: a condition meant to clear within a task's retries parks or raises a
  retryable error instead. A domain that breaks the contract is outside both the proof and the
  model.

**Exclusions.** An attempt with either count above zero is not claimed to raise again on
retry.

**Leads to.** The [`write-off`](../sketches/write-off.md) model follows a collector's write-off
through retries, collector deaths, and late answers.
