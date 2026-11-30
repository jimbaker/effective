# The order of a race's branches does not decide whether it answers

**Needs.** [`race-choice`](race-choice.md), [`futile-retry`](futile-retry.md).

**What can go wrong.** A race of two branches holds one that succeeds and one that raises a
programming error. If an error fails the race as soon as it is read, the race answers when the good
branch is read first and fails when the bad one is. The same question comes up after the choice: a
loser may raise an error that a retry would clear, and if the race answers with that error as the
loser's ending, the record keeps an ending that another attempt would not have reached.

**Claim.** Take three branches racing for `k` winners, each one of six programs: it succeeds, its
call fails once and then succeeds, it raises before its op, it raises a typed error before its op,
it is refused, or it raises after its op. Let the task attempt the race up to three times. In every
reachable state:
- the order the branches are written in, and whether they are read one at a time or as they end,
  change neither whether the task answers, nor which kind of choice it answers with, nor the
  attempt on which a choice of winners is saved;
- with `k` branches that always succeed, the task answers with winners;
- the task answers impossible only when fewer than `k` branches succeed on any attempt, and
  a choice of no winners is saved only once every branch has ended;
- no race answers while it holds an error read after the choice that a retry would clear;
- a choice of winners holds `k` branches, each of which succeeded.

**Why it holds.** An error read before the choice counts as a loss while a sibling can still win, so
no error ends the race by being read early. A choice of no winners waits for every branch to end,
so no branch is stopped before it could raise, and the race fails if any did. An
error read after a choice of winners is an ending only if a retry would raise it again, which the
handler reads from what the branch did: a branch that ran nothing fresh on this attempt
([`futile-retry`](futile-retry.md)) is handed the same values again. Any other error fails the
attempt. On the retry, a loser whose call failed stops at the op the record does not hold, and one
whose op is recorded replays it and raises again, which is then its ending.

**Where it stops.** The schedule the branches run and are read on can change which branches win,
which attempt answers, and how a loser ends: a loser read before the choice ends `Raised`, where
another schedule stops it at an unrecorded op. The model leaves out the deadline, crashes, the store's own errors, and the
worker's early end of an error every retry raises again, and it checks three branches and three
attempts.

**Basis.** `formal/quint/race_errors.qnt`: `safe`, with a tooth for each of its invariants. No run
of it is replayed on the code. The code is `Racing.read`, `race_errors`, and `transient_errors`
(`src/effective/handlers/base.py`), and `_Unreplayed` and `DurableHandler._run_race`
(`src/effective/handlers/durable.py`).
`test_a_race_of_no_winners_holding_an_error_fails_its_task_in_every_order`
(`tests/test_race_durable.py`) checks listed orders of a race of no winners, on both engines and
with both readers. The rest is on the [correspondence page](../correspondence/race-errors.md).
