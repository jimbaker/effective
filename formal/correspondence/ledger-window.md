# An append survives the gap between its write and its checkpoint

**Rests on.** *Uses* [`replay`](replay.md)'s rules and `step_deterministic`, and
[`run-induction`](run-induction.md)'s `Invariant.along`. The model, its state, and its rules are
on [`replay`](replay.md)'s page; this page takes the ledger's theorems.

**Claim.** When a crash falls between an append's write and its checkpoint, the retried append
answers the row it wrote. And a program is never refused when its plain appends under one event id
share one placement, and every row the starting ledger attributes to this task matches one of those
appends.

**Example.** A workflow appends a row under the id `e7` at the name $m$: the ledger takes the row,
and the worker dies before $m$'s checkpoint is written. On restart the workflow yields the same
ops. At $m$ the ledger already holds `e7`, written by this task at $m$, so the store answers that
row and the handler records it, as the first attempt would have. Had another placement of the task
appended `e7` first, the store would refuse $m$'s append (`PlacedWriterCollision`): its row would
be lost.

**Statement.** (The rules $\textsf{Land}$, $\textsf{Held}$, and $\textsf{Refuse}$, $\mathsf{takes}$
and the moves, `crash` among them, are on [`replay`](replay.md)'s page.)

1. *The window's retry* (`retry_answers_the_written_row`): after a `crash` at $n$ wrote
   $\langle w_c, p\rangle$, the append at $n$ answers $p$, as $\textsf{Land}$ would have.
2. *No refusal* (`never_refused`): if $P$'s plain appends write each id at one placement, and every
   row $t$ wrote in the starting ledger was written by a plain append of $P$ at its placement, no
   op of $P$ is refused at the end of any run.

**Proof.**

1. The crash leaves $C(n) = \bot$ and $L(i) = \langle w_c, p\rangle$, a row $\mathsf{takes}$
   accepts (a claim takes any, and a plain append its own writer), so $\textsf{Held}$ answers $p$,
   and determinism (`step_deterministic`) makes it the only outcome.
2. "Every row $t$ wrote was written by a plain append of $P$ at its placement" (`OwnRows`) is kept
   by every move (`move_ownRows`): $\textsf{Land}$ and `crash` write $t$ as the writer only for a
   plain append, at its own name, and another task's row is not $t$'s. $\textsf{Refuse}$ needs a
   row $t$ wrote at a placement $m \ne n$; by the invariant a plain append of $P$ at $m$ writes the
   same id as the one at $n$, against the premise.

The witnesses break the store's table, each checked by `decide`: `TakesNotOwn`, which refuses this
task's row at its own placement, refuses the window's retry; `TakesAny`, which takes every row of
the task, answers a second placement with the first's payload, so the second's row is lost.

**Anchors.** `formal/lean/Effective/Step.lean`: `appendStep`, `appendStep_steps`, `Takes`,
`Leaves`, `writerOf`. `formal/lean/Effective/Ledger.lean`: `retry_answers_the_written_row`,
`OnePlacement`, `OwnRows`, `move_ownRows`, `never_refused`, `TakesNotOwn`, `TakesAny`.

**Code.** An append's thunk is `_record_ledger`, which writes the ledger and returns what the store
answers. The handler writes the checkpoint after it, and the time between the two writes is the
window. `SqliteLedger.append` (`src/effective/engines/sqlite.py`) and `PostgresLedger.append`
(`src/effective/ledger.py`) insert with `ON CONFLICT (event_id) DO NOTHING` and read back the
holder, and `refuse_placed_writer_collision` (`src/effective/ops.py`) decides the conflict
($\textsf{Held}$, $\textsf{Refuse}$); a claim reaches the store with no writer. A trigger on each
engine refuses `UPDATE` and `DELETE`.

**Tests.** `tests/test_ledger_conformance.py` reads `LedgerVectors.lean`'s vectors: sequences of
appends under one id, plain or claims, by tasks at placements, which `appendStep` answers one after
another (over each holder: none, another task's, this placement's own, another placement's, a
claim's with no writer). It makes each sequence to both engines' ledgers and requires each store to
answer and hold as the table does, or to refuse where it refuses.
`tests/test_absurd_integration.py`: `test_ledger_is_append_only` checks the idempotent append and
the refused update and delete. `tests/test_conformance.py`:
`test_two_sequential_appends_of_one_event_id_are_refused` refuses the collision through a workflow
on both engines.

**Assumptions.**
- The two stores decide a conflict as `appendStep` does: held on both engines by the committed
  append sequences, not proved of the SQL.

**Exclusions.**
- A writer the store does not know (a fork's genesis and seal, rows older than the writer columns)
  is allowed either side, and a fork's hypothetical rows are refused across lineages
  (`refuse_a_lineage_collision`); the model's rows may have a known writer or none, all in one
  lineage.
- An attempt superseded while still running, whose late append the engine refuses
  (`LedgerClaimLost`, `tests/test_ledger_fence.py`), is outside the model: its crash ends an
  attempt, and the next attempt is the only one writing.

**Leads to.** A retry reads the same tape as an effect:
[`futile-retry`](../sketches/futile-retry.md).
