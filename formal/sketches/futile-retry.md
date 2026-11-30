# A retry that cannot succeed fails now

**Needs.** [`replay`](replay.md).

**What can go wrong.** A task raises a `ValueError` from two values it read from the record. A
retry reads the same values and raises the same error, so immediate retries spend every attempt
left on an error that cannot change.

**Claim.** Fix the program, the record, the starting values, and a bound on the run's steps. If a
run finishes with every read answered from the record, then under any other environment it ends
with the same values, raising or not. The handler counts, per attempt, the domain calls that ended
other than refused and the reads whose outcome a retry could change. With both counts zero and no
engine signal in the failure (an exception by which the engine ends the walk, such as a park), it
marks the failure's exceptions, refusals aside, *rederived*.

A failure can group exceptions; its *leaves* are the single ones inside. The decision fails a task
on the first leaf that a retry would raise again: a rederived leaf when the retry is immediate, or
an `Unretryable` leaf, of a type declared persistent, outside a race whose branches raised before
any choice and left none to win. Otherwise it fails on the first leaf when every leaf is a
*refusal*, a policy's denial, or the attempt is the last; the rest retry. That each uncounted read
answers as the record would is assumed, as is a domain that refuses again an op it refused.

**Why it holds.** The proof proceeds by induction on the step bound. A run with a step bound of
zero cannot finish. Above zero, the program either ends, the same way from the same values, or
reads; that read was answered from the record, so it answers the same under any environment, and a
shorter run is left for induction.

**Where it stops.** An attempt with either count above zero is not claimed to raise again. A
delayed retry keeps further attempts for a rederived error alone, leaving time to deploy a fix. A
refusal is taken to come again on every later attempt, with the same type, reason, and fields,
the contract `govern.REFUSALS` states: a condition meant to clear within a task's retries parks or
raises a retryable error instead. A domain that breaks the contract is outside both the proof and
the model.

**Basis.** `replay_without_fresh_or_unrecorded_reraises` and `futile_leaf_fails_now` in
`formal/lean/Effective/Retry.lean`. `formal/quint/retry.qnt` checks the consequences of the
counting rule, `noRecoverableTaskFailedEarly` and `noFutileAttemptBurned`, over two ops and three
attempts. In the code, `failing_leaf` (`src/effective/handlers/base.py`) decides and
`_Unreplayed` (`src/effective/handlers/durable.py`) counts. `tests/test_retry_conformance.py` runs
the decision's rows through `failing_leaf`; `tests/test_retry_replay.py` replays witness traces of
two steps with immediate retries on both engines, comparing behavior, not counts, and leaving out
races, wake races, crashes, and delayed retries. The rest is on the
[correspondence page](../correspondence/futile-retry.md).
