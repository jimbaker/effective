# A property that every step keeps holds along every run that starts with it

**Needs.** Nothing earlier.

**What can go wrong.** A worker appends row $r$ to the ledger under event id `e7`, then
crashes. A later step that deleted or replaced the row would lose that record. A crash can come
between any two steps of a run of any length, so checking runs one by one cannot settle it.

**Claim.** A model is a set of states and the steps allowed between them. If a property $P$
holds at a state $s$, and every allowed step from a state where $P$ holds keeps $P$, then $P$
holds at every state a run from $s$ reaches.

A property kept by every step is an *invariant*. "The ledger holds $r$ under `e7`" is one: a write
goes only to an id the ledger does not hold, and every other move leaves the rows as they are. So
the row is there at the end of every run that starts with it.

**Why it holds.** The proof proceeds by induction on the run's length. With no steps the run ends
at $s$, where $P$ holds. With $n+1$ steps, the first $n$ end where $P$ holds, by induction, and the
last step keeps $P$.

Using the lemma means finding a $P$ every step keeps, from every state where $P$ holds, including
states no run from the start reaches. A property true along every actual run can fail that test.
Then one adds facts that hold at the start and are kept together with $P$, which rule the
offending states out: the [write-off](write-off.md) proof is strengthened this way.

**Where it stops.** It covers every state a run reaches in finitely many steps, so every state an
endless execution visits too. That a run ends, or that something eventually happens, needs another
argument.

**Basis.** `Invariant.along` in `formal/lean/Effective/Core/Run.lean`; in
`formal/lean/Effective/Ledger.lean`, `move_keeps` proves the ledger's one-step fact, and
`rows_stay` that the row stays along a run. In the code, `DurableHandler._record_ledger` appends
through the SQLite or Postgres ledger, and `tests/test_ledger_conformance.py` checks that each
answers appends as Lean's table does, keeping the first row under an id. The lemma itself has no
Quint model or test of its own. Its other uses are on its [correspondence
page](../correspondence/run-induction.md).
