# An append survives the gap between its write and its checkpoint

**Needs.** [`replay`](replay.md).

**What can go wrong.** An append writes its row under `e7`, and the worker dies before the
append's checkpoint is written. Refusing the retry would fail the recovery; taking any held row as
its own would let another append of the task under `e7` take the first one's row and lose its own.

**Claim.** A *plain* append gives the store its task and placement as the row's writer; a *claim*
gives no writer and takes whatever row its id holds. In the model, after a crash in the window the
retried append answers the row it wrote. And no op is refused if all of a program's plain appends
under one event id share one placement, and every row the starting ledger attributes to this task
has the id and placement of one of the program's plain appends. The two stores are assumed to
decide a held id as the model does.

**Why it holds.** The store takes a held row for a claim, or when its writer is unknown, another
task, or this task at this placement, and refuses a plain append whose task wrote the row at
another placement. So a plain retry finds its own row and a claim takes the row held, and
determinism fixes that answer. [`run-induction`](run-induction.md) keeps the invariant that every
row this task wrote has the id and placement of one of the program's plain appends; a refusal
would need two placements for one id, which the premise rules out.

**Where it stops.** A row whose writer the store does not know, a fork's or one older than the
writer columns, is taken either way. An attempt superseded while still running, whose late append
the engine fences, is outside this model, and no model states it: `tests/test_ledger_fence.py` checks it.

**Basis.** `retry_answers_the_written_row` and `never_refused` in
`formal/lean/Effective/Ledger.lean`, over the store's table `appendStep` in
`formal/lean/Effective/Step.lean`. In the code, `SqliteLedger.append`
(`src/effective/engines/sqlite.py`) and `PostgresLedger.append` (`src/effective/ledger.py`)
insert with `ON CONFLICT DO NOTHING` and read back the holder, and `refuse_placed_writer_collision`
decides. `tests/test_ledger_conformance.py` runs `LedgerVectors.lean`'s sequences of appends
through both stores. The rest is on the [correspondence page](../correspondence/ledger-window.md).
