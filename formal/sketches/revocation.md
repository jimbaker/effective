# A revocation the check finds stops the approved op

**Needs.** [`replay`](replay.md), [`branch-wait`](branch-wait.md).

**What can go wrong.** An approver can revoke an approval, before or after giving it, and the
revocation lands at any moment. Before an approved op runs, the gate checks whether the approval's
revocation has been emitted. A check that reads the store and records nothing can answer one way
on the first run and the other on a replay: the op runs, a revocation lands, the worker dies, and
the replay refuses an op whose effect is already done. A check in a gather branch that waits as a
check outside a gather does would park the round mid-round, which a round cannot do.

**Claim.** Take two approved ops, each with one approval, in a run with `Feature.REVOCATION`,
walked one after the other or in one gather round. Let a revocation be emitted at any moment and
the worker die once, on the walk or inside the claim that resumes a parked run. In every
reachable state:
- an op whose check is on record as revoked never runs;
- every check of an op, on the first run or a replay, gives the first answer;
- no replay refuses an op that already ran;
- an op whose revocation the read behind its check's first record found never runs;
- a gather round never parks mid-round.

In a branch, a revocation emitted after the check's answer is recorded never refuses the op.
Outside a gather it can, in one run only: the check parks, the revocation lands, and the worker
dies inside the claim that resumes the run, so the next run, given no wake, asks the store.

**Why it holds.** The check is a bounded wait on the revocation's event with a deadline already
past, `ON_RECORD`, so it asks only what is stored now, and its answer is recorded: by the engine's
own wait outside a gather, and in a branch by the branch, which decides a passed deadline at once
([`branch-wait`](branch-wait.md)). The record is written by `settle`, which keeps the first write
under a name and returns it, so a replay reads the first answer back ([`replay`](replay.md)) and
a revocation emitted later changes nothing. The read decides the answer, and the settle makes it
durable: in a branch, a revocation that lands between the read and its record does not stop the
op. The one exception outside a gather comes before the answer settles: the claim's wake answers
`Expired` only while the claim lives, and a death inside it, before the claim's walk settles that
answer, leaves the next run to ask the store. Once settled, the answer survives a death.

**Where it stops.** The model leaves out an op guarded by two approvals, which the code checks in
turn; a run without the feature, which checks nothing; a fork; who may revoke; how the event is
named; and the op's own exactly-once: the model excludes the interval between an op's effect and
its checkpoint, running both in one step, and `Step.lean` proves that an existing checkpoint is
replayed without running the effect. SQLite's check outside a gather is a read and then a park, where
the model takes Absurd's one transaction. It allows one death and checks safety only.

**Basis.** `formal/quint/revocation.qnt`, at two instances, `revocation_seq` and
`revocation_branch`: `safe` (`neverRunsRevoked`, `firstAnswerKept`, `noRunThenRefuse`,
`revokedFirstNeverRuns`, `branchNeverParks`) and `noLateRefusal` in a branch, each broken by a
tooth from a design the code rejects. In the code, `_unrevoked` (`src/effective/govern.py`) makes
the check. `test_each_run_of_the_revocation_model_checks_as_the_model_on_both_engines`
(`tests/test_revocation.py`) replays the model's runs on both engines. The rest is on the
[correspondence page](../correspondence/revocation.md).
