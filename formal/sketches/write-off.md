# A write-off stays accounted for when its collector dies

**Needs.** [`run-induction`](run-induction.md), [`cap-maximum`](cap-maximum.md).

**What can go wrong.** A collector writes off what an invoice still owes. With a person's approval it
claims a revision of the obligation, posts a credit memo, and applies the memo to the invoice. It dies
with the apply in flight. Its successor, finding the write-off half done, could finish it under the
same keys, and then the customer pays and the successor undoes it. The first apply then lands. The
books hold a forgiven debt that no record explains.

**Claim.** Take any number of collectors, deaths, revisions, ERP refusals, and retries, with each dead
collector's one step in flight landing late or never. In every reachable state:
- a write-off is kept only on a statement that owed nothing, with its memo applied;
- a write-off is claimed only on a revision a person approved, or held again by a successor under
  the same keys;
- no credit lands on an obligation written off.

Once nothing runs and no write-off is under way, every memo posted is reversed, or matched in full
under a write-off that was kept, or recorded as stranded. The debt a memo forgave is never recorded as
paid. The chain of revisions is bounded, by a number that grows with the deaths and the refusals and
with nothing else.

**Why it holds.** A successor never finishes another's write-off. It first lands a revision of its own,
so a ledger write the dead collector had in flight follows a revision that is no longer the latest, and
lands nothing. It then retires the memo's key at the ERP, which answers with the memo the key posted, or
closes the key so that none can post under it. Then it undoes what stands. The properties are not
inductive alone; the proof adds what each collector's stage says of the revision it holds and of its
key, such as that a memo is reversed only after its match is undone. The added clauses and the
properties are kept by every step together, so they hold along every run
([`run-induction`](run-induction.md)).

The chain is bounded since a write-off is taken back only for a cause, and the causes are few. The
invoice owes another amount than the one approved, the ERP refuses a step, or the collector dies. A
measure holds what each of these may still add, and each revision that lands lowers it. An episode
starts when the obligation opens or reopens, and a collector watches one. The bound needs one collector
of an episode to run at a time, since two can take back each other's write-offs, each taking back the
last.

**Where it stops.** A crash here ends a collector for good; the engine's retry of the same one, which
replays its record, is the tests'. The proof takes an approval, each ledger read or write, and each ERP
call as one step, and no chargeback once a write-off is being kept. The bound is of runs where one
collector of an episode runs at a time, and the code can start a second beside one that a settlement
spawned and did not record. That every write-off under way is
taken up in the end rests on the settlement spawning the next collector, and is not proved. Lean's model
and Quint's are related by reading them side by side.

**Basis.** `safe` and `Inv.step` in `formal/lean/AgentFirm/WriteOff.lean`, and `head_le` in
`formal/lean/AgentFirm/WriteOffBound.lean`;
`formal/quint/write_off.qnt` checks the same properties on bounded instances, with a tooth for each
design rule, and liveness of the settlement. No run of either is replayed on the code. The code is
`src/examples/agentfirm/qtc/collect.py`, and `_owed` in `src/examples/agentfirm/settle.py`.
`tests/test_agentfirm_collect.py` kills a collector at its steps and lands its call late. The rest is
on the [correspondence page](../correspondence/write-off.md).
