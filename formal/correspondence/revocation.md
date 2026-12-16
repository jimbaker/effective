# A revocation the check finds stops the approved op

**Rests on.**
- *Uses* [`replay`](../sketches/replay.md): a settled record is read back on every replay.
- *Uses* [`branch-wait`](../sketches/branch-wait.md): a branch answers a bounded wait whose
  deadline has passed at once, as the engine would on its next claim, and records the answer.

An approver can revoke an approval, before or after giving it, until the gate checks it. This page
gives the check's states, what each engine does, where it composes with Effective's other
contexts, and what the checker says of it, with the command behind each verdict. The model is
[`revocation.qnt`](../quint/revocation.qnt); the code is `_unrevoked` in
`src/effective/govern.py`.

## The check, in the gate

For one gated op the gate yields, in order (`govern` in `src/effective/govern.py`):

1. `AppendLedgerRow(approval_requested)`, the request row, when the governance layer announces it;
2. `AwaitEvent(govern:…)`, the park, with no deadline;
3. `AppendLedgerRow(approval_decided)`, once a decision arrives;
4. the policies again, which return `Proceed`;
5. **the revocation check**, once for each park settled for this op: `AwaitEvent` on the park's
   `revoke:` name, with the deadline `ops.ON_RECORD`, the epoch;
6. the gated op.

The check asks whether the park's revocation event is present; it may have been emitted before the
approval or after (`parked.revoke` takes an approval still to be given). `Arrived` means yes, and
the gate refuses the op as `Revoked`, naming the revoker; `Expired` means no. The deadline is one
fixed instant already past, the same on every replay, so the wait asks only what is on record. It
runs only in a run that holds `Feature.REVOCATION`, and only for an op that parked at this gate: an
op let through on an answer the run already held is not checked.

## States

The check's durable state, which the model calls `slot`:

```mermaid
stateDiagram-v2
  direction LR
  [*] --> Unsettled
  Unsettled --> Arrived: the revocation is stored
  Unsettled --> Expired: in a gather branch, none stored
  Unsettled --> Parked: outside a gather, none stored
  Parked --> Expired: the claim the deadline wakes, even if emitted since
  Parked --> Arrived: the resuming worker died first and it is stored by then
  Arrived --> [*]: the op is refused, Revoked
  Expired --> [*]: the op runs
```

Once `Arrived` or `Expired` is written, every replay reads it back. The revocation itself goes
from absent to present once and never back: both engines keep the first write under a name, so
approving again takes a new request.

| the model's variable | in the code |
|---|---|
| `slot` | the wait's durable state and its settled outcome together: on the engines a park lives in the run's wait state (its `wake_event` on Absurd, `waiting_event` on SQLite), and the answer in the settled record (`decided`), read by `peek_step` |
| `revoked` | the events table, under the park's `revoke:` name |
| `opDone` | the gated op's checkpoint |
| `pc`, `alive` | the walk: the generator's place, lost when the worker dies |

## Sequences

### Outside a gather, on Absurd (the reference)

```mermaid
sequenceDiagram
  participant W as worker (gate)
  participant A as Absurd
  participant O as revoker
  W->>A: await_event(revoke-name, timeout 0)
  alt the revocation is stored
    A-->>W: payload, settled Arrived, op refused
  else none stored
    A-->>W: the run parks, claimable at once
    O-->>A: emit revoke-name (may land here)
    A->>W: the claim its deadline wakes, and the run replays
    W->>A: the wake names this wait, so a timeout
    W->>A: settled Expired, op runs
  end
```

The claim answers `Expired` because the SDK raises its timeout from the run's wake before it
reads the events table, so an emit after the park changes nothing. A worker that dies inside
that claim is the exception: `fail_run` gives the next run no wake, so it asks the store, and
answers `Arrived` if the revocation is there by then. SQLite does the same: a reclaim of a
running task clears its `waiting_event`.

### Outside a gather, on SQLite

`SqliteTaskContext.await_until` (`src/effective/engines/sqlite.py`) decides by the same rows: a
settled wait answers what it settled; a wait the clock woke answers `Expired`; a stored event
answers `Arrived`; otherwise the run parks, and a deadline already passed parks too, due at once.
So both engines park on an absent revocation and answer on the next claim, and the op runs one
claim after its check. `test_a_revocation_emitted_after_the_gate_checked_is_too_late` pins that
window on both.

### In a gather branch

```mermaid
sequenceDiagram
  participant B as branch (thread)
  participant E as engine
  B->>E: peek_step(decided)
  E-->>B: not settled
  B->>E: peek_event(revoke-name)
  Note over B,E: after an absent read, a death here leaves no answer, and the replay reads again
  alt found
    B->>E: settle(decided, Arrived), op refused
  else not found, the deadline has passed
    B->>E: settle(decided, Expired), op runs
  end
```

A gather round cannot park mid-round, so a branch decides a bounded wait itself whenever the
reference's answer is already fixed by what is stored (`_branch_await_until`,
`src/effective/handlers/durable.py`). With the deadline past and no event, the reference parks
and answers `Expired` on the next claim, which the branch answers at once. It does so in two
calls, a read and then a settle. An emit between a read that found no revocation and its settle
does not change that answer, and once the settle is on record a late emit changes nothing, with
no claim in between for a death to fall into. A worker that dies after an absent read and before
the settle leaves no answer on record, and the replay's read sees whatever has been emitted since:
the check had not happened. (A present read is different on Absurd, whose `peek_event` freezes
the payload as a checkpoint before it returns.)

### A crash, and the replay after it

A worker that dies after the check replays from the top, and the settled answer is read back.
After the op's checkpoint commits, the replay serves its result. Before that checkpoint exists,
the replay may run the op, even if a revocation has landed since: the decision was fixed when the
answer settled. The model makes the op's effect and its checkpoint one step, so it excludes a
death between them.

## Where the check runs

| context | what the check does |
|---|---|
| outside a gather, either engine | parks on an absent revocation; the next claim answers |
| a gather branch | answered at once from the store and recorded |
| a race branch | does not arise: a race branch may not park, so no op there has a settled park to check |
| a fork's prefix | the base's record of the wait answers, as a seeded step does |
| a fork's tail | answered: `ON_RECORD` is the one deadline a tail accepts, since it asks only what is on record now (`refuse_a_deadline_in_the_tail`); `test_a_forks_tail_checks_an_approval_given_in_a_gather_branch` |
| the in-process drivers (`sandbox.inspect_only`) | answered from the delivered answers: `Arrived` with one, else `Expired` |
| the recorder | answered from the fixture's canned `Arrived` or `Expired`; without one, the gate's injected wait raises `NotImplementedError` |
| replay | the check's trace entry is checked and passed over without running the gate again, and the gated op's recorded result or error is served |

## The model

Two approved ops, each with one approval, each need the check before they run, in a run with
`Feature.REVOCATION`. `revocation_seq` walks op 1 only once op 0 has ended; `revocation_branch`
puts both in one gather round, where their checks interleave. A revocation may be emitted at any
moment, and the worker may die once: during the walk (`crashAndReplay`), which in a branch may
fall between a read and its record, or inside the claim that resumes a parked run
(`dieInResume`).

| action | in the code |
|---|---|
| `emit(i)` | an approver emits the park's `revoke:` event (`parked.revoke`) |
| `check(i)` | the gate's wait: a settled answer is read back; in a branch, the read (`peek_event`); outside a gather, one step that answers `Arrived` if stored, else parks: on Absurd one transaction returns the payload or parks the run, and a death before it commits leaves the check unbegun |
| `record(i)` | a branch's settle of what its read found |
| `claim(i)` | the claim the deadline wakes: `Expired`, whatever has landed since |
| `dieInResume(i)` | that claim's worker dies; the next run, with no wake, asks the store |
| `runOp(i)` | the gated op and its checkpoint, one step |
| `crashAndReplay` | a death on the walk; the replay starts from the top |

The ghost variables, state the model keeps only to check its properties, `firstAnswer`,
`onRecord`, `revokedAtCheck`, and `lostRead` order an emit against a
check's read and its first record, which a condition on the final state cannot. A check's first
record is its recorded answer, or outside a gather its park.

## Verdicts

Each passing verdict is TLC over the complete state graph: 210 distinct states for
`revocation_seq`, 829 for `revocation_branch`. Each command runs from `formal/quint`; a property
is checked as an invariant, and an observation is looked for:

    quint verify revocation.qnt --main=<instance> --invariant=<property> --backend=tlc
    quint verify revocation.qnt --main=<instance> --observation=<observation> --backend=tlc

| property | it says | `revocation_seq` | `revocation_branch` |
|---|---|---|---|
| `neverRunsRevoked` | an op whose check is on record as revoked never runs | holds (in `safe`) | holds (in `safe`) |
| `firstAnswerKept` | every check of an op gives the first answer | holds (in `safe`) | holds (in `safe`) |
| `noRunThenRefuse` | a replay never refuses an op that already ran | holds (in `safe`) | holds (in `safe`) |
| `revokedFirstNeverRuns` | an op whose revocation the read behind its check's first record found never runs | holds (in `safe`) | holds (in `safe`) |
| `branchNeverParks` | a gather round never parks mid-round | holds (in `safe`) | holds (in `safe`) |
| `noLateRefusal` | a revocation emitted after the check's first record never refuses the op | **violated**: `reachedLateRefusal` is reached | holds |
| `reachedRefusedAfterLostRead` | an op is refused after a read that found no revocation died unrecorded | not declared | **reached** |

The model declares `safe` an invariant, and each witness an observation, reached on both
instances, so every property is checked over runs that reach its case: `reachedArrivedOnRecord`
(a check records a revocation), `reachedRevokedFirst` (a revocation precedes its check), and
`reachedDone` (an approved op runs). The gate runs both instances with `--search-observations`,
and names `noLateRefusal` on the branch's entry.

## Teeth

Each field of `design` set false, and each field of `flaws` set true, is a design the code
rejects, and the checker must break the property it names:

| the design                                               | instance            | breaks                  |
|----------------------------------------------------------|---------------------|-------------------------|
| `recorded: false`: a branch's answer left unrecorded, as | `revocation_branch` | `noRunThenRefuse`, and  |
| a bare `peek_event` would be                             |                     | `noLateRefusal`         |
| `branchAtOnce: false`: a branch that waits as a          | `revocation_branch` | `branchNeverParks`      |
| sequential check does                                    |                     |                         |
| `settleOverwrites: true`: a check decides again from    | `revocation_branch` | `neverRunsRevoked`, and |
| the store and writes over the answer on record, where    |                     | `firstAnswerKept`       |
| `settle` keeps the first write and returns it            |                     |                         |
| `deadlineFirst: true`: a first call settles `Expired`    | `revocation_seq`    | `revokedFirstNeverRuns` |
| from its past deadline before it reads the store         |                     |                         |

`settleOverwrites` is checked in a branch only. Outside a gather, `claim` stores `Expired` in the
slot and the next `check` reads it, so a check that ignored its record would change that first
check after a claim as well, which is the claim's own answer and no replay.

A code form of each tooth fails the replayed runs (below):

| the tooth          | the mutant                                                   | fails on     |
|--------------------|--------------------------------------------------------------|--------------|
| `settleOverwrites` | `_branch_await_until` reads its record and then ignores it,  | both         |
|                    | and SQLite's `settle` is an upsert. The `run_then_reread`    | engines, by  |
|                    | trace catches the handler's half when a settled check        | the          |
|                    | attempts another settle; the comparison stops before the     | handler's    |
|                    | write                                                        | half         |
| `deadlineFirst`    | SQLite's `await_until` settles `Expired` from a past         | SQLite       |
|                    | deadline before it reads the events table                    |              |
| `recorded: false`  | `_branch_await_until` returns its answers without `settle`   | both engines |

The upsert by itself passes these runs; `test_a_retry_reads_the_value_its_crashed_attempt_settled`
(`tests/test_settle.py`) kills it.

## The traces of the revocation's timing

**The late refusal outside a gather** (`revocation_seq`, `noLateRefusal`):

1. `check(0)`: no revocation stored, so the run parks, the check's first record;
2. `emit(0)`: the revocation lands;
3. `dieInResume(0)`: the claim's worker dies, and the next run, with no wake, finds the
   revocation;
4. `check(0)`: the op is refused.

Without the death the claim answers `Expired` and the op runs. This is the one run in which a
revocation emitted after the check's first record counts.

**The lost read in a branch** (`revocation_branch`, `reachedRefusedAfterLostRead`):

1. `check(0)`: the branch reads the store and finds no revocation;
2. `crashAndReplay`: the worker dies before the settle, so nothing is recorded;
3. `emit(0)`;
4. `check(0)`, `record(0)`: the replay reads the revocation, records `Arrived`, and refuses.

The replay is right to refuse: the first read was never recorded, so the check had not happened.

**The unrecorded branch check** (the `recorded: false` tooth, `noRunThenRefuse`):

1. `check(0)`, `record(0)`: no revocation stored; the branch answers "not revoked" and records
   nothing;
2. `emit(0)`;
3. `runOp(0)`: the op runs and its checkpoint is written;
4. `crashAndReplay`;
5. `check(0)`, `record(0)`: the branch reads the revocation and answers `Arrived`, unrecorded
   again, refusing an op whose effect is already on record.

So the branch settles its answer, recording it, and a replay reads the same answer back.

**The recorded answer read back** (`revocation_branch`, `neverEndsRunThenReread`: after an op
has run and its revocation has landed, a replayed check reads the recorded answer back). The
committed trace takes this order:

1. `check(0)`, `record(0)`: no revocation stored; the branch records `Expired`;
2. `runOp(0)`: the op runs;
3. `emit(0)`: the revocation lands;
4. `crashAndReplay`;
5. `check(0)`: the replay reads `Expired` back, and the op is not refused.

A check that decided again from the store would find the revocation here and refuse an op whose
effect is already done.

## The runs replayed on the code

`just formal-traces` writes seven runs from the model's `neverEnds…` targets, each ending with the
walk over: in each placement, one where a revocation emitted before its check refuses an op and
the other runs, one where both run after a worker's death, and the placement's own (the late
refusal outside a gather; in a branch, the refusal after a lost read and the recorded answer read
back). `tests/test_revocation.py`
replays each on both engines, holding the walk at the call each step begins with, and compares
at every step the tape's segment, the engine's attempt count (one more than the model's deaths,
since a death before anything is recorded shows nowhere else), where the walk is held, and the
task's state.

## What the model leaves out

- an op guarded by two approvals, which the code checks in turn
  (`test_a_revocation_of_either_of_two_parks_refuses_the_op`), and a run without
  `Feature.REVOCATION`, which checks nothing
  (`test_a_run_spawned_before_the_feature_records_no_check`);
- a fork's tail and prefix, which the tests cover;
- who may revoke: on a store with a root, only an approver the root registers can emit a revocation
  (`test_only_an_approver_the_root_registers_can_revoke`);
- how the event is named under its frames;
- the op's own exactly-once: the model excludes the interval between an op's effect and its
  checkpoint, running both in one step, and `Step.lean` proves that an existing checkpoint is
  replayed without running the effect;
- SQLite's sequential check as two operations: its read and the park it registers are separate,
  where the model takes Absurd's one transaction;
- more than one death, and liveness: the model is safety only.
