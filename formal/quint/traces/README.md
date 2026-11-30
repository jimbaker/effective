# From a model's counterexample to a test of the code

A specification, the code, and the tests can check one another. This page shows how, with one
example from this repository: two agents claiming credit against one shared cap. A model checker
finds the schedule that breaks the cap in the model; a test runs the production code through that
same schedule; and a third check confirms, as the model changes, that the test's schedule is still
a run of it.

## The problem

A customer is entitled to at most
$12,000 of service credit for a period. Two agents, `a` and `b`, each process a claim for that customer at the same time: `a` claims $30,000
and `b` claims
$5,000. Each agent reads the credit already granted, proposes what its claim adds up to the entitlement, and commits the proposal (`admitted` in `src/examples/agentfirm/sla/claim.py`). The property is: together, the agents never post more than $12,000.

Whether it holds depends on how the two agents' steps interleave, and a test that only starts two
threads seldom produces the interleaving that breaks it.

## The model and its counterexample

`formal/quint/sla_cap.qnt` models the two claimants as a state machine in Quint. Each claimant
has two actions, `read` and `commit`, and the property is an invariant:

```quint
invariant capHolds: bool = CLAIMANTS.fold(0, (s, c) => s + posted.get(c)) <= ENTITLED
```

The design is a field, `design.atomic`: with it, a commit claims the chain's next revision, so of
two commits to one revision one holds it and the other reads again. The checker explores every
interleaving. With the guard, `capHolds` holds in every reachable state. Set `atomic: false` and
the checker returns the run that breaks it, with the model's unit of $1,000:

| step | action | what happens | posted (a, b) |
|---|---|---|---|
| 0 | start | `a` claims 30, `b` claims 5 | 0, 0 |
| 1 | `a` reads | nothing granted yet: `a` proposes 12 at revision 1 | 0, 0 |
| 2 | `b` reads | still nothing granted: `b` proposes 5 at revision 1 | 0, 0 |
| 3 | `a` commits | revision 1 is `a`'s 12 | 12, 0 |
| 4 | `b` commits | unguarded, `b` takes its 5 as landed | 12, 5 |

Seventeen is posted against an entitlement of twelve. The model records each action it takes in
a variable, `last`, so the run is also a schedule: read `a`, read `b`, commit `a`, commit `b`.
`just formal-traces` writes it to `sla_cap_unguarded.itf.json` in this directory, in the
Informal Trace Format (ITF), a JSON list of the run's states.

## The test

Two tests in `tests/test_agentfirm_cap_schedules.py` run the production claim code, `admitted`,
as two tasks on two worker threads, and hold each thread at its ledger reads and writes until the
schedule says it may go:

| test | the code's commit | the test requires |
|---|---|---|
| `test_the_checkers_counterexample_replays_against_the_code_without_its_guard` | appends the credit row and takes the credit as landed | at each step, the rows the agent's tape gains being the model's (a read of each revision of the chain, a commit's row as the ledger keeps it), the action, its agent, and a commit's answer the model gives; and each agent posting what the model posted, 12 and 5, over the entitlement |
| `test_the_checkers_counterexample_keeps_the_cap_with_the_guard_in_place` | `committed`, which claims the revision | at most $12,000 in total: `b`'s commit finds revision 1 held, reads again, and finds the entitlement spent |

Both require that the code took the schedule's steps in the schedule's order, so a pass cannot
come from a different interleaving.

The run without the guard is a replay in the sense of `tests/_replay.py`. A run of the model is its
small-step semantics followed along one path: each state is reached from the one before by one
step. The replay takes each step on the code and then compares what the code shows with what the
model's state says it should show, after every step, so a disagreement names the step where code
and model part.

What the code shows at each step is first the segment of the agent's tape the step appends: its
checkpoints, the durable handler's record of each ledger read and append. The two tasks run at
once, so the replay reads each task's tape after the run and splits it where each op the schedule
orders begins. The turnstile orders a scan's first read of the chain alone, so the split holds
while each scan is one read of an absent revision and each claim commits once, as in this run;
the adapter refuses a run where a scan reads more. `b`'s unguarded commit at revision 1 records
the row the ledger keeps there, which is `a`'s 12, as the model's chain holds it. That `b` takes
its 5 as landed is its task's result, not on the tape, so the commit's answer stays an
observation beside it.

With the guard left in the code under the unguarded run, the replay reports

    step 4, ('commit', 'b'): the model expects ('tape', {('b',
    'ledger;credit:bob,api,sep-2026,rev=1'): 12}), the code shows ('tape', {('b',
    'ledger;credit:bob,api,sep-2026,rev=1'): 12.0, ('b',
    'ledger-read;credit:bob,api,sep-2026,rev=1#2'): 12.0, ('b',
    'ledger-read;credit:bob,api,sep-2026,rev=2'): None})

since `b`'s commit finds revision 1 held and reads the chain again, rows the model's unguarded
commit never writes. A ledger that handed a losing append its own row back leaves the run's
answers as they are, and fails the replay at the same step on the row:

    step 4, ('commit', 'b'): the model expects ('tape', {('b',
    'ledger;credit:bob,api,sep-2026,rev=1'): 12}), the code shows ('tape', {('b',
    'ledger;credit:bob,api,sep-2026,rev=1'): 5.0})

```mermaid
sequenceDiagram
  participant A as agent a
  participant L as credit ledger
  participant B as agent b
  A->>L: read: nothing granted, propose 12 at revision 1
  B->>L: read: nothing granted, propose 5 at revision 1
  A->>L: commit 12 at revision 1
  alt the guard removed
    B->>L: commit 5, taken as landed
    Note over A,B: 17 posted, as the model predicts
  else the guard in place
    B->>L: commit at revision 1: held by a
    B->>L: read again: 12 granted, nothing left
    Note over A,B: at most 12 posted, the cap holds
  end
```

The run without the guard shows the code without its guard fails the way the model does, to the
dollar. The second test shows that the guard in the code stops that failure on that schedule.
Together they say that the guard the model needs is the guard the code has.

## How the model, the code, and the tests check one another

```mermaid
flowchart LR
  M["model: sla_cap.qnt"] -->|"the checker explores every interleaving"| V["verdict: capHolds holds with the guard"]
  M -->|"guard removed: the checker finds the breaking run"| T["trace: sla_cap_unguarded.itf.json"]
  T -->|"the test schedules the code's threads by it"| C["code: admitted, committed"]
  C -->|"guard removed: posts 17, as the model does"| R["test result"]
  C -->|"guard in place: posts 12"| R
  T -->|"just formal: is the trace still a run of the model?"| M
  R -.->|"a mismatch: the code or the model is wrong"| M
```

| from | to | how |
|---|---|---|
| the specification | the tests | the checker chooses the schedule. It is a corner case found by exhausting the model, not one a person thought to write |
| the tests | the code | the replay runs the production code through that schedule, with the guard removed and in place |
| the code | the specification | a replay that disagrees with the model, or a counterexample the code cannot reach, shows one of them is wrong. A model has been the wrong one here: an early `erp_claim.qnt` let a late ledger row overwrite an earlier one, and a review reading it against the code caught it. [What the formal work has found](../../coverage.md#what-the-formal-work-has-found) lists each such defect |
| the specification | the tests, again | `just formal` checks that each committed trace is still a run of the current model, so a test cannot go on replaying a schedule the model no longer allows |

## What a replay shows

A replay shows the code agrees with the model on that run. It says nothing about the code on other
runs: the checker covers every run of the model, and the replay covers the runs the checker picked.
The translation from a model action to a code step is written by hand, as each model's adapter in
its test (`scheduled` maps `("read", "a")` to `a`'s first read of the credit chain), and is
trusted; the comparison at each step covers part of it.

Another model with replayed runs is `branch_bounded_wait.qnt`, a timed wait inside a parallel
`gather`: five runs, each ending with every wait answered, replayed on both workflow engines by
`test_each_run_of_the_bounded_wait_model_answers_as_the_model_on_both_engines` in
`tests/test_conformance.py`. One of them, `sibling_wake`, is a bug a review found and the checker
then reproduced; the replay keeps it a test of the code. At every step the replay compares the
segment of the run's tape the step appends, each wait's recorded decision as the claim that makes
it appends it, with the segment the model's step implies, any other checkpoint failing; the rows
an engine writes for its own suspension are left out, as every task reader leaves them. Off the
tape it compares the event the task is parked on, as the engine's own reader of parked tasks
reports it, and once the run is done, the task's completion and its answers.

A third is `revocation.qnt`, the gate's check of an approval's revocation, outside a gather
(`revocation_seq`) and in a branch (`revocation_branch`): its runs each end with the walk over and
are replayed on both engines by
`test_each_run_of_the_revocation_model_checks_as_the_model_on_both_engines` in
`tests/test_revocation.py`. Its steps fall inside one claim: a revocation can be emitted, or a
worker die, between a branch's read and its record. So its adapter holds the walk: a ctx stops each
thread at the call a model step begins with (the engine's wait, a branch's read of its record and
its settle, the approved op), and the replay releases one per step, or kills the held threads for a
death. Off the tape it compares the engine's attempt count, one more than the model's deaths, since
a death that lands before anything is recorded shows nowhere else; where the walk is held; and the
task's state. A run's two approvals are emitted before its first claim, so neither op parks for
one, a park the model leaves out. A replay that passes shows, among others, the late refusal
outside a gather, where a worker dies inside the claim its deadline woke and the next run, with no
wake, finds the revocation; a gate that let a revoked op run fails each refusing run at the step
that refuses, and a branch that answered a found revocation without recording it fails the two runs
that read one.

The bounded wait's adapter also shows that a correspondence need not be one step to one step, as
long as it says where it is not. The model wakes a timed park in a step of its own, `fire`, so that
an event can land between the deadline and the wake; on both engines a park is claimable from the
instant the clock reaches its deadline, so the adapter takes `fire` as no step and projects a park
past its deadline as parked no longer. And a model claim that ends in a repark is one engine claim,
but the claim after it waits out the engine's repark margin, a delay the model leaves out.

## What the checker contributes, and what the test does

Comparing the bounded-wait replay after every step, not only after each claim, found a gap in the
tests' harness: its reader of parked tasks on one engine
did not see the tests' clock, so a park past its deadline read as parked on Absurd and as due on
SQLite. The model's runs had crossed that deadline from the start, and the comparison had never
looked at that state. The model checker and the test each contributed something the other did not.

| from | what it gave |
|---|---|
| the model checker | the runs: corner situations found by exhausting the model, such as a deadline passing while a run is parked |
| the model | an expected value at every state of a run, so a disagreement says which side departs from the specification, not only that two engines differ |
| the model, read against the code | the places where the two take different steps: the model's `fire` and the engine's repark margin, stated in the adapter instead of hidden in a test helper |
| the test | the comparison after every step, which checks each state the run passes through and not its last
state alone |

So the model checker's part in the witness runs was generation: no property failed. What made its
runs worth running is treating each as a path through the model's small-step semantics and checking
the correspondence with the code at every state along it. A replay of that kind checks, along one
path, that the code refines the model. A specification whose runs are executed against the code
this way is part of how the code is tested.

Stately's model-based testing for XState (https://stately.ai/docs/model-based-testing) does the
same comparison: it drives the system under test along paths through a state machine, sending
each event and reading the system back against a projection of the machine's state after each
step. There the machine is explicit, and it is the application's own, so its graph gives the
paths. Here the code's machine is implicit. A combinator's states are its generator's
suspension points, each `yield` of an op that a handler interprets as an algebraic effect, and
`yield from` composes combinators into a product that depends on the data: how many branches a
gather has, how many attempts a retry takes. One combinator's states can be read from its body;
the product's path in one run is on that run's tape. So the model is a separate abstraction of
the code, and its runs come from a model checker exhausting it rather than from walking the
code's graph.

To support replay, the model records each step's action as `last` and a step that changes nothing
as `stutter`, so a run is a schedule the code can follow.

## The files

| file | what it is |
|---|---|
| `sla_cap_unguarded.itf.json` | the counterexample above |
| `branch_bounded_wait_*.itf.json` | the bounded wait's witness runs, each answering every wait, and `branch_bounded_wait_unwoken`, its counterexample on a ctx without the engine's deadline wake |
| `revocation_*.itf.json` | the revocation check's runs, outside a gather and in a branch, each ending with the walk over |
| `scripts/quint_traces.py` | registers each trace with the test that replays it and the model's observations its last state reaches, writes it (`just formal-traces`), and checks it is still a run of its model reaching them (`just formal`); each replay adapter lists the observations it replays, and `tests/test_quint_traces.py` requires a registered trace of its model reaching each |
| `tests/_itf.py` | reads an ITF trace as Python values, refusing a file beside the committed traces that no registration names; a replaying test parametrizes over `replays`, the traces registered for it, and `tests/test_quint_traces.py` requires every committed trace registered and, in a run that collects the replaying test's file, a collected case of that test for each |
| `tests/_replay.py` | replays a run on the code through a model's adapter, comparing at each step the segment the tape gained and what the code shows off it |
