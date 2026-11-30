# A race keeps one choice, and stops losers only for it

**Needs.** [`distinct-names`](distinct-names.md), [`replay`](replay.md).

**What can go wrong.** A race runs branches at once and takes the first `k` that succeed. Suppose it
told the losers to stop and then saved which branches won. A worker that dies in between leaves no
record of the winners, and its successor may read another branch first and crown one the dead
worker stopped. Suppose instead it ranked every success it had read by branch index. A branch that
succeeded in an early batch would lose its place to a lower branch that ended later.

**Claim.** A race reads its branches in batches, each the branches that have ended since the last.
The rule that chooses tries three answers in order: winners, once `k` branches have succeeded
strictly before the deadline; timeout, once the deadline has arrived; impossible, once every branch
has ended. The winners are every such success of an earlier batch, then the lowest branch indices
among the deciding one's, until there are `k`. In the checked instances, with one crash of the whole
run at any moment:
- a saved choice never changes, and a loser stops only for the choice that is saved;
- no loser is admitted to new work once the choice is saved, and none the flag names runs an effect
  its guard has not yet passed;
- a winner ended before the deadline, which no restart moves;
- the race returns only once every branch is at rest, and its meter counts every checkpointed op, a
  loser's included.

Under fairness the race returns.

**Why it holds.** The choice is settled under one name before any loser is told of it, and `settle`
keeps the first write, so a successor reads the choice back ([`replay`](replay.md)) and tells the
losers again before it drives a branch. From the moment before the save until the losers are told,
every branch's admissions are held, so no loser slips through between the two. The choice rule is
proved of every input: over batches, the winners are the `k` least successes by batch and then by
index, whatever order each batch's branches are listed in.

**Where it stops.** Which branch ends in which batch belongs to the threads' timing, so two runs of
one race can choose differently; only a saved choice is kept. A crash after the choice can leave a
loser's ledger row with no checkpoint, which the meter does not count. The model keeps the time a
branch completed across a crash, where the code stamps the branch again when its replay returns, so
a crash can make a branch that completed in time late. Two models divide the race.
`race_choice.qnt` checks which choice is saved, and takes a branch's end as one step. `race_stop.qnt`
checks admissions, stops, and the return, with two ops per branch and a nested race, whatever choice of
branches that ended is saved. That every race is a run of the second, and that their liveness is the
race's, are argued and not checked. Both instances have three branches and one crash, with every op and
checkpoint write succeeding: a branch's error is [`race-errors`](race-errors.md)'s. Code a branch runs
before its first op is outside the models.

**Basis.** `run_winners_least`, `earlierKept`, and `decide_ignores_order` in
`formal/lean/Effective/Choice.lean`, whose vectors run through the code's `decide` and batch loop
(`tests/test_choice_conformance.py`). `formal/quint/race_choice.qnt` and
`formal/quint/race_stop.qnt`: `safe` and `liveness` of each, with a tooth for each invariant of
`safe`. No run of either is replayed on the code yet. The code is
`choice.decide` (`src/effective/choice.py`), `Racing` (`src/effective/handlers/base.py`),
`RaceState.publish` (`src/effective/handlers/admission.py`), and `DurableHandler._run_race`
(`src/effective/handlers/durable.py`). The rest is on the [correspondence
page](../correspondence/race-choice.md).
