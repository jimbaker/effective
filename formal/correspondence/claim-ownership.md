# One invocation runs the work behind a claim

**Rests on.**
- *Uses* [`ledger-window`](../sketches/ledger-window.md): the first append of a row keeps it, and a
  later one reads the holder back.
- *Uses* [`replay`](../sketches/replay.md): a recorded step's answer, here the token, is the same on
  every attempt.

**Model.** TLC checks [`cash_ownership.qnt`](../quint/cash_ownership.qnt) over every reachable state of
three invocations under one executor, two of one settlement and one of another, and at most two
crashes. [`quint/README.md`](../quint/README.md) states its invariants.

| step       | in the code                                                                          |
|------------|--------------------------------------------------------------------------------------|
| `claim`    | a `claim_ledger` of the attempt or the supervisor (`settle_cash`, `_supervisor`), or |
|            | of the generation (`posted`), and the comparison of the holder's token with the      |
|            | invocation's                                                                         |
| `work`     | what the holder then does, as one step                                               |
| `crash`    | the worker dies; the engine's retry runs the invocation again from its start         |

| the design                                             | breaks             |
|--------------------------------------------------------|--------------------|
| `attemptByToken`, `generationByToken`, and             | `ownedWork`        |
| `successorByToken` false: a row's holder named by its  |                    |
| executor                                               |                    |
| `tokenRecorded` false: a token minted again on a retry | `holderNotRefused` |

**Code.** `settle_cash` and `_supervisor` (`src/examples/agentfirm/settle.py`) mint their tokens as
`Minted` steps; `posted` (`src/examples/agentfirm/sla/posting.py`) compares the attempt's.

**Tests.** No run of the model is replayed. A code form of each tooth fails the firm's tests:
- `attemptByToken`: `test_another_task_under_the_same_executor_is_not_the_attempts_owner`;
- `successorByToken`: `test_two_branches_finding_one_collector_ended_spawn_one_successor`, on both
  engines;
- `generationByToken`: `test_a_filing_under_the_same_executor_finds_anothers_generation_held`, on both
  engines;
- `tokenRecorded`: tests that resume a settlement after its approval, which then answers `in-flight`
  to its own claim.

**Exclusions.**
- A supervisor's claim taken over after its task ended (`obligation-supervisor-takeover`).
- The second supervisor check of a settlement, the attempt's ending, and the read of a posting's
  holder before an attempt opens (`posting.holder`).
- A generation left open by a compensation the ERP rejected (`saga.UndoRejected`): its invocation's
  task has failed, every later invocation answers `InFlight`, and a person closes it.
- A ledger write a crashed attempt had sent, which the engine's fence refuses. It would land under
  its invocation's own token, which changes neither invariant.
