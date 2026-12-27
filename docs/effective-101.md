# Effective 101: the core concepts

**Read this first.** The wiki tells you *where* things are; this tells you *what they
are*. The other docs and the code's design rest on its concepts, so a claim here that
disagrees with source is a bug (see the currency contract in [`docs/README.md`](README.md)).

**Want to run something first?** [`docs/first-workflow.md`](first-workflow.md) records and replays a workflow in one
command; this page is the concepts behind it.

Written for two readers at once. A human skims the tables and diagrams; an agent
greps the names. So every concept gets **a name, a one-line contract, and a
greppable symbol**, and structure is carried by classification tables (flat
choices), ASCII decision trees (branching ones), and Mermaid sequences (temporal
ones) rather than by prose you have to hold in your head.

---

## 1. The two seams

A workflow is an ordinary Python generator that **yields typed op descriptions**. It
performs no I/O. A swappable **handler** interprets the op stream, and the same
generator therefore has as many meanings as you have handlers: record (perform each op and
record its result), **replay** (re-run the generator from a recording, with no I/O), and durable
(record to a store, so a run that stops resumes by replaying what it recorded).

Two axes are reified, deliberately:

| axis | what it reifies | where | the payoff |
|---|---|---|---|
| **control** | *what the workflow does*: ops as inert frozen data | [`src/effective/ops.py`](../src/effective/ops.py), [`src/effective/api.py`](../src/effective/api.py), and [`src/effective/domain.py`](../src/effective/domain.py) for the step payloads `AskLLM` and `CallTool` | swap the interpreter: tests replay without an LLM; production runs durably |
| **data** | *the I/O boundary*: a prompt is a `t"..."` whose interpolations are typed channels | [`src/effective/channels.py`](../src/effective/channels.py) | inputs render in, `Field`/`Gated` outputs declare the parse schema and run guardrails |

The design goal is **reasonable, not just readable**: a reader, human or agent,
should be able to *reason about* what a workflow will do without running it,
because the op stream is data and the handler is the only thing with effects.

**Function coloring is the partition, and it is the algebraic-effects payoff.** The
workflow is **colorless**: no `async`, no `await`. Sync/async color lives in the
*handler*. Coloring propagates through the interpreter, never through the
interpreted. This is why a `gather` inside a workflow needs no `async def`, and why
a web framework picking the color for you is a hazard rather than a convenience.

---

## 2. The op set: the whole abstract syntax

Ten members. `type WorkflowOp` in [`src/effective/ops.py`](../src/effective/ops.py) is the complete alphabet;
everything a workflow can ask for is one of these.

| op | one-line contract |
|---|---|
| `Step` | run a named unit of work; its result is checkpointed and replayed |
| `AwaitEvent` | **park**, suspending the task and freeing its worker, until a named event arrives; resolves by replay, not by resuming a captured generator (§4.1) |
| `AppendLedgerRow` | append one row to the canonical, append-only ledger |
| `ReadLedgerRow` | read the ledger's row under an event id, or `None`; the answer is recorded, so a replay reads what the first attempt read |
| `StoreArtifact` | put a blob in content-addressed storage, get back a reference |
| `SleepUntil` | park until a wall-clock time |
| `Gather` | run branches concurrently; the applicative shape: parallel reads, serialized writes |
| `Race` | run branches concurrently, record which `want` of them succeeded first, and stop the rest at their next op |
| `Scoped` | run a body under a name scope; the handler applies the prefix, not the author |
| `Respawn` | end this task and start the next **generation** with a bounded replay history |

That is the whole syntax. If you find yourself wanting an eleventh, treat it as a
falsification attempt on the closed set: a forced op is a boundary finding and
earns its own design decision, not a quiet addition.

---

## 3. The author surface: what you actually call

[`src/effective/api.py`](../src/effective/api.py) holds the functions a workflow calls. Each yields one op and returns
its answer, so a workflow writes `x = yield from step(...)`. (A **layer** sits between a
workflow and its handler: it forwards each op, and may yield ops of its own, as the permission
cascade in [`src/effective/permission.py`](../src/effective/permission.py) yields an `AwaitEvent` to ask a person.) The
callables:

| you call | you get | note |
|---|---|---|
| `step(name, op)` | the step's result, replayed on re-execution | the workhorse. `op` is an inert `DomainOp` **value**, not a callable, which is what makes it recordable. `idempotency_key=Minted()` asks the handler to mint the tool's key from the task and the step's placement. The name is an **identity**, so it must be deterministic: one atom or a minter's `Key`, keyed under the op's kind (`step("x", CallTool(...))` is `step;tool:x`, `ask_llm("x", ...)` is `step;llm:x`); text holding key structure is refused, and context goes in `scoped`. An op stopped while it ran raises `OpCancelled` here; catch it in the scope that yielded the step |
| `step(name, op, idempotency_key=Named(fact))` | the tool's result | the receiver gets `idempotency;` and the fact as text under `idempotency_key`, the same in every run that names the fact; `Minted()` keys by the task and the step's place instead |
| `ask_llm(name, messages, schema)` | the model's response, parsed to `schema` | the first argument is the step **name** (an identity), not the prompt; `messages` carries the channel template, the data axis |
| `call_tool(name, args, schema)` | the tool's result | accrues no spend today: the cost layer meters only `AskLLM`, so a budget test asserting a carry must use `ask_llm` |
| `store_artifact(value, content_type)` | an artifact reference | for anything too big or too binary to sit in a checkpoint |
| `sleep_until(when)` | resumes after `when` | durable; the worker may die meanwhile |
| `await_event(name, schema, addressing)` | the event's payload | the suspension primitive (§4.1). `name` is a composed `Key` or one atom; text holding key structure is refused. `addressing` defaults to RELATIVE (§5.3) |
| `append_ledger(row)` | nothing | idempotent by `event_id` |
| `claim_ledger(row)` | the payload on record under the row's id, as a dict: `row`, or the one another run appended first | validate it into your type and use it for what follows, such as the approval and the send, so every run acts on the first proposal |
| `judge(name, template, output)`, `select(name, template, candidates)` | typed answers to the questions a t-string asks | a `Judge` op; `select` picks one candidate or none |
| `await_until(name, schema, *, deadline)` | the payload, or that the deadline passed | a wait with a deadline, answered as a `WaitOutcome` |
| `gather(a, b)`, `gather(branches)` | all results: a tuple, typed position by position for up to five branches, or a list | each branch is a thunk. Give a few branches one by one, and a list when the data says how many there are. Each branch gets its own frame (§5.2) |
| `quorum(want, branches, *, deadline)`, `race(branches, *, deadline)` | the first `want` winners (one for `race`), as an `Answer` | the rest stop at their next op; `race` is `quorum(1, ...)` |
| `scoped(scope, body)` | the body's result | `scope` is a **`Key`**, composed by `compose_key`, never a string (§6). The handler applies the prefix, not the author |
| `respawn_generation(*, task, generation, state, params, run_id)` | does not return here | **not the author surface**: you call `combinators.respawn`, which `yield from`s this. Ends the task; the next generation replays nothing |
| `qualified_event_name(...)` | a completed event name | what an emitter uses to address a scoped await |

**Determinism boundary.** Between two yields there is no I/O, no clock, no random.
All of it goes through a yielded op. `just lint` enforces this over the registered
workflow-role files (`WORKFLOW_ROLE_SRCS` in [`src/effective/lint.py`](../src/effective/lint.py)); keep it passing.

### 3.1 Pass a tool what can be read more than once

An op's arguments have several readers: the gate that shows them to an approver, the digest an
approval names, the tool, and any retry of the tool. An iterator or a generator is empty after the
first of them. Build the list where the workflow makes the op:

<!-- source: examples/pass_a_tool.py -->
```python
def pay(payments: Iterable[dict[str, Any]]) -> Effect[Receipt]:
    ...
    receipt = yield from call_tool("pay", {"batch": list(payments)}, Receipt)
```

`CallTool` refuses an iterator, even an empty one, where the workflow makes the call, and says where
it is and what to pass. [`examples/pass_a_tool.py`](../examples/pass_a_tool.py) makes each call on
this page; a call holding `map(dict, rows)` prints:

<!-- output: examples/pass_a_tool.py#refused -->
```text
CompositionRefused: the tool call 'pay' cannot hold an iterator: args['batch'][0]['rows'] is a map,
which is empty once it is read, so an approver or a retry would find nothing in it. Where the op is
made, pass list(...) of it.
```
<!-- /output -->

`store_artifact` refuses one the same way, and so does a gate that asks for approval, for any op.

`itertools.tee` does not help: each copy it returns is an iterator too, so it is refused. A
copy that served every reader would have to keep every item, which is what the list does.

When the items come from somewhere that changes, such as a database cursor or a page of search
results, read them in a step before. The step's result is recorded, so a resumed run pays the batch
that was approved:

<!-- source: examples/pass_a_tool.py -->
```python
def pay_due() -> Effect[Receipt]:
    ...
    due = yield from call_tool("payments_due", {"by": "2026-12-31"}, Due)
    receipt = yield from call_tool("pay", {"batch": due.payments}, Receipt)
```

| the argument | pass |
|---|---|
| an iterator, a generator, `map(...)`, `filter(...)`, or `zip(...)` | `list(...)` of it |
| rows still to be fetched from a live source | the result of an earlier step that fetched them |
| an open file or a connection | its path or name, which the tool opens |
| a large value that several ops read | the reference `store_artifact` returns: the value is recorded once |
| data too large to record at all | the reference returned by a step of your own that stores it elsewhere |

An approval covers an argument as its model serializes it, so a serializer you write must read its
value without changing it, and write equal values alike. Where a field's serializer masks an
account number, or the field is kept out of the dump, the approver does not see the full value, and
the approval does not depend on it: a payment to another account with the same last four digits
passes. Show the approver something that identifies the account, such as its id in your system.

---

## 4. Waiting, forking, and ending a task

Three shapes a workflow takes over time, drawn because a table cannot show an order of events. The
algebra in §5 uses each of them.

### 4.1 Park and resume: why resume is replay

A park is where a run stops to wait, for an event (`await_event`) or a time (`sleep_until`).
The task is suspended, and its worker is free to take other work or to die. When the event
arrives, a worker runs the task again. The name a run awaits is **qualified** by the frames around
the await: by default, each scope or gather branch it sits in puts a prefix in front of the name
(§5.2), so two branches awaiting one name wait for two different events. A name that already holds
its whole address has rules of its own (§5.3). This is the invariant readers most often
import wrongly from other engines:

```mermaid
sequenceDiagram
    participant W as workflow
    participant H as handler
    participant E as emitter

    W->>H: await_event(name), name qualified by the frame stack
    H-->>W: park: the engine suspends the task, and the worker may now die
    E->>H: emit the SAME composed name
    Note over H: a fresh worker picks the task up
    Note over W: the parked generator is GONE, not resumed
    H->>W: RE-EXECUTE from the top, replaying recorded results
    W->>H: await_event(name), RE-DERIVED, matched by name
    H-->>W: the recorded payload
```

**There is no captured continuation.** The await is re-derived by re-running the deterministic
computation and matched *by name*, which is why the name must be an identity, and why `call/cc` is
refused on principle (see §8).

### 4.2 `fork`: the counterfactual

A **fork** asks what would have happened had one recorded answer been different. `spawn_fork`
names the base task, the last checkpoint to copy, the fork point, and the substitute answer; it
spawns a **child**, a new task that reads the base's checkpoints up to that point (its **seed**),
replays the base workflow over them, swaps in the substitute at the fork point, and runs the rest
live. The parent joins the child by awaiting its **done event**, which the child emits when it ends.

The child runs inside four **fences**, restrictions that make it a counterfactual and keep it from
touching the base's world: `SeedingCtx` answers the replayed prefix from the seed, `DryRun` supplies
canned tool answers, forwards the read-only tools on its allow-list, and refuses every other tool
call, `ForkLedger` keeps the child's ledger rows apart from the
base's, and `RenamedAwaitCtx` gives the child its own event world (below).

```mermaid
sequenceDiagram
    participant P as parent
    participant C as child (base workflow)
    participant F as four per-task fences

    P->>C: spawn_fork(base, fork point, substitute)
    Note over F: SeedingCtx · RenamedAwaitCtx · ForkLedger · DryRun
    C->>C: re-run the BASE workflow over the seeded prefix
    C->>C: cross the fork point (Seeding → Live)
    C->>C: tail runs live
    alt normal
        C->>P: emit done_event carrying Returned
    else a runtime refusal in fork.REFUSALS escapes
        C->>P: emit done_event carrying Refusal
    else the child is cancelled
        C->>P: emit done_event carrying Cancelled
    else the worker observes a terminal failure
        C->>P: the worker emits done_event carrying Failed
    end
    P->>P: join_fork wakes
```

Two beats worth drawing: the **phase crossing** (`Seeding → Live`), and the **answer paths**: the
child answers a runtime refusal or a cancellation, and a worker that observes a terminal failure
answers `Failed`, which keeps the parent from waiting forever. A worker that dies on the last
attempt leaves the parent waiting (§4.4).

The fences are per task. One matters to §5: `RenamedAwaitCtx` gives the child its own **event
world**, its namespace for waits. The child re-runs the base workflow, so it awaits the same event names the base did, and without the
fence the base's answers would answer the child. So every name the child awaits is renamed into
its world: an await for `review:m1` in child `c1` parks on `fork:c1;review:m1`.

### 4.3 `respawn`: the generation boundary

A long-running loop would replay a longer history at every resume. `respawn` ends the task and
starts the next generation as a new task with fresh checkpoints, so a replay walks one generation.
The loop chooses the state that survives, its **carry**; the handler passes along the chain's
parameters, governance, accumulated spend, and any done event. A **chain** is the sequence of generations. Each
generation calls the loop's step function once, which returns `Again(state)` to ask for another
generation or `Done(value)` to finish the chain.

```mermaid
sequenceDiagram
    participant S as spawner
    participant W as workflow (gen 0)
    participant H as handler
    participant Q as task queue
    participant L as ledger

    S->>H: spawn the chain
    W->>H: step returns Again
    W->>H: Respawn op
    H->>Q: spawn gen 1 (deterministic idempotency key)
    H->>L: append the boundary row
    H-->>W: task COMPLETES, generator abandoned
    H-->>S: generation 0's result: a marker naming its successor
    Note over W: nothing resumes. A finally here cannot be trusted
    Q->>H: gen 1 starts
    Note over H: replays NOTHING, bounded history is the feature
```

The fact worth drawing loudly: **generation 0's task completes** with a marker naming its
successor, and its generator is abandoned. A parent that spawned the chain with `spawn_child`, run
through `run_child`, still hears it once: each generation passes the same done event to the next, and the generation
that returns `Done` answers it, so `join_answer` returns the chain's final value.

`effective.smol` is the shape in use: one generation per user turn, the transcript the carry, and
the wait for the next line a park named `user:{n}` inside the conversation's scope, so an emitter
sends the line to `smol:{run_id};user:{n}`. A replay walks only the turn in progress,
however long the conversation has run.

### 4.4 How a spawned child ends

**A parent hears how its child ended, in the kind it ended in.** The answer is a `ChildAnswer`,
whose variant says how the child's program stopped; the engine records the task's state apart:

| the child's task ends by | its state | its parent hears | `join_answer` raises |
|---|---|---|---|
| returning | completed | `Returned` | nothing: the value |
| a runtime refusal: `spawning.REFUSALS`, and `fork.REFUSALS` for a fork child | completed | `Refusal` | `ChildRefused` |
| an `ops.Unretryable` error: a `CompositionRefused`, or an uncaught `ChildFailed` | failed, on one attempt | `Failed` | `ChildFailed` |
| a crash on its last attempt | failed | `Failed`, unless the child answered first | `ChildFailed` |
| a cancellation its program stopped at (`OpCancelled`) | completed | `Cancelled` | `OpCancelled` |
| the engine cancelling the task | cancelled | `Cancelled`, unless it answered first | `OpCancelled` |
| a crash with attempts left, where a retry could change the outcome | retried | nothing yet | |
| its worker dying on its last attempt | failed | nothing | |

`run_child` (or `run_fork_as_task`) answers a value, a refusal, or a cancellation. The worker that fails a task for
good answers `Failed`, since it is the one place a park is told from a crash: SQLite's `work_batch`,
and on Absurd the hook `absurd_worker` installs. An uncaught `ChildFailed` is unretryable too, so a
failure climbs to the root, each task naming the child it joined; a parent that catches it
supervises. The last row is the ending no parent hears: the engine fails the task where it claims
it, and no body runs there.

**The type decides which row an error takes, and the worker qualifies it.** A bare `ValueError` is
a crash; whether it is retried also turns on whether replay would only reproduce it
(`ops.futile_leaf`), whether the retry is delayed, and whether it arose in a race not yet decided. A refusal a retry
re-derives, which the child should complete on, joins `REFUSALS`; a programming error subclasses
`CompositionRefused`. `CompositionRefused` and its subclasses mark composition errors, and several `refuse_*`
functions in [`src/effective/ops.py`](../src/effective/ops.py) raise the base itself.

---

## 5. The combinator algebra

A combinator composes workflows, and the algebra says which compositions are safe, which are
refused, and why. Tests that run the compositions measure what §5.5 lists, in
[`tests/_composition.py`](../tests/_composition.py), [`tests/test_composition.py`](../tests/test_composition.py), and durable tests; §5.5 also names the one ruling no test runs.

### 5.1 Composition is substitution into a hole

There is no `Workflow` protocol. There is only:

<!-- source: src/effective/api.py -->
```python
type Effect[T] = Generator[WorkflowOp, Any, T]
```

A **hole** is a parameter through which a combinator takes a body to run: `gather`'s branches,
`scoped`'s body, and `recurse`'s leaf (`recurse` splits its input into chunks, runs a leaf on each
in parallel, and combines the results in rounds). Every combinator with a hole is `Effect[T]`-valued with holes of shape
`Callable[..., Effect[T]]`, so **`A ∘ B` means "B substituted into A's hole"**: the algebra is over
*ordered pairs*, not a wrapper stack, and order is the whole subject. `A ∘ B` and `B ∘ A` are
different questions with different answers.

### 5.2 Frames, and the frame law

A hole runs its body under zero or more **frames**: the handler puts them in front of the key of
every op the body yields, so two branches' steps of one name get two keys. A step named `leaf` in
the first branch of a gather is keyed `gather:0,0;step;tool:leaf`; under a scope, `s:0;step;tool:leaf`;
`route` and `hoisted` add none. The key of a composition is the frames of each member in nesting
order, then the step's own key, `step;tool:leaf` (`·` is concatenation):

```
frames(A ∘ B) = frames(A) · frames(B)
```

It is a monoid homomorphism into the free monoid on frame atoms, and it holds over
**strictly-nested spines**, a single path of nested calls, which is the precondition that matters.
A gather's ordinal is *positional*: it counts the gathers before it in its thread of control, a
scope continues the count, and each branch starts its own. The tests compute every expected
key (`expected_keys`) and park name (`expected_park`) from the members' frames.

The algebra is indexed by hole, not by combinator. The table registers two of `recurse`'s holes,
`leaf` and `combine`, calling the second `recurse@fold`, and a body sees a different frame path in
each:

| member | a body in it sees |
|---|---|
| `recurse` (its `leaf` hole), chunk `i` | `gather:{g},{i};rec:{i}` |
| `recurse@fold` (its `combine` hole), group `k` in round `lv` | `gather:{g+1+lv},{k};fold:{lv},{k}` |

Here `g` is the ordinal of the leaves' gather, and each round of combining is a gather of its own,
so one sibling gather ahead of `recurse@fold` moves its fold from `gather:1,0` to `gather:2,0`.

A table indexed by combinator cannot state that difference, which is how the fold frames once went
undeclared and untested.

### 5.3 Names across frames: relative and absolute

An event's name is composed where the emitter knows it and awaited where the workflow parks, and
frames may stand between the two. **`Addressing`** ([`src/effective/ops.py`](../src/effective/ops.py)) says whether
the frames complete the name, as a current directory completes a path:

```
Is the whole address already in the string?
├── no  → RELATIVE   (the default; covers everything an author writes)
│           completed by the handler's frame stack, exactly as a relative
│           path is completed by the current directory
└── yes → ABSOLUTE   (the emitter is outside the frames, e.g. a fork's
            done event). Prepending to one is precisely the defect
            Addressing exists to stop.
```

For an absolute name, each frame that can stand between composing and awaiting it has a ruling:

```
a name is composed here … and awaited there.
What frames stand between?

├── a GATHER BRANCH ──────► REFUSE
│      a branch coordinate is a concurrency slot.
│      There is nothing to reroute to.
│
├── a SCOPE ─────────────► REROUTE
│      a scope completes RELATIVE names; an absolute
│      one needs no completing, so the await skips it.
│
└── a FORK CHILD's event world ──► REFUSE
       the rename (§4.2) and the absolute name both hold,
       and they disagree; unless the caller emits the
       answer under the renamed name and lists the
       original name in `transplanted` (§5.7).
```

A gather branch also refuses a `Respawn`, for a different reason. The handler refuses an absolute
join in a branch because the branch would change its address; it refuses a `Respawn` there because
the generation boundary would end the siblings' task too. The tests predict both refusals from one
property of the outer member, `is_branch`.

### 5.4 Two points where the law is measured

The frame law is measured at checkpoint keys **and** at park names. A park's name travels by a
different mechanism from a step's key, and **that is where every historic frame defect actually
lived**, so a green key law alone says much less than it looks. A `race` has no second point: a
branch that awaits is refused, whatever encloses the race and whatever the branch nests.

### 5.5 The composition table and its dispositions

The recorder runs every ordered pair of the holes and classifies each by its result, its
**disposition**: the leaf's value is `OK`, an exception is `LOUD`, and a silent wrong value fails
the law. Other tests check keys, park names, what a refusal says, and cost, and the triple test
checks both frame laws directly:

| disposition | meaning |
|---|---|
| `OK` | composes; the key is exactly `frames(A) · frames(B)` followed by the step's own key |
| `LOUD` | raises at the seam, with a message naming the culprit **and the fix** |
| `COSTLY` | composes, but pays a price worth stating: `gather ∘ hoisted` runs the hoisted work once per branch, where `hoisted ∘ gather` runs it once |

There is **no `SILENT`, by construction**. A pair that composes, gives a wrong answer, and raises
nothing is a *defect*, not a classification, so its absence from the enum is the law.
(`Disposition` in [`tests/_composition.py`](../tests/_composition.py) says this in its own docstring.)

The tests construct members in three ways, because members have three shapes:

| registry | members | shape |
|---|---|---|
| holes, the frames grid (`BUILDERS`) | `gather`, `scoped`, `recurse`, `recurse@fold`, `route`, `descend`, `mutual`, `hoisted`, `race` | each takes a body and returns a value, so it can be the outer or the inner of a pair |
| **terminals** (`TERMINALS`) | `fork`, `respawn` | no hole: `fork` **leaves** the task (spawns a child and parks on its done event), and `respawn` **ends** it. Each acts on a task rather than a frame, so with a hole it can only be the inner |
| **a generation as the outer** (the builder `generation_outer()`) | `respawn`'s body | runs its body in a fresh task and contributes no frames; it can only be the outer |

A terminal has no hole, so a cell with a terminal on the outside means the inner runs inside what
the terminal makes: `fork ∘ fork` is a fork made inside a fork child, and `respawn ∘ respawn` a
chain run inside a generation of another chain.

| what | measured by |
|---|---|
| every pair and triple of holes | the recorder, in `tests/test_composition.py` |
| each hole with each terminal inside it, and a generation with each hole inside it | the same file |
| `respawn ∘ respawn` | a recorder test of its own |
| `fork ∘ fork` and `fork ∘ respawn` | durable tests, in `tests/test_fork_durable.py` and `tests/test_fork_sweep.py`, since a fork child exists only on the durable path |
| `respawn ∘ fork` | a ruling (§5.8), with no test that runs it |

A member in the wrong registry hides a refusal. A `respawn` whose step returns `Done` never
reaches a generation boundary, so placed in the frames grid it composes cleanly **in exactly the
cells that are refused**, and the table reads green and wrong. The split is what makes the
refusals expressible at all.

### 5.6 Depth buys shapes a pair cannot reach

Three gathers one inside another, or a race between two gathers, put a body under frames no pair
does, so the laws are checked over every ordered triple as well as every pair. `shapes` counts the
distinct paths by the kind of each frame, the basis the law cares about, since an ordinal is
positional. To count them:

```
uv run python -c "import sys; sys.path.insert(0, 'tests')
from _composition import pairs, shapes, triples
for chains in (pairs(), triples()):
    found = shapes(chains)
    print(len(chains), 'chains', len(found), 'shapes', max(map(len, found)), 'frames at most')"
```

A pair reaches `gather(scoped(gather(…)))`: `recurse ∘ gather` does.

### 5.7 The diagonal: a member composed with itself

The **diagonal** of the table is its cells `A ∘ A`: a gather inside a gather, a scope inside a
scope. Self-composition can repeat a frame kind, so the diagonal is a natural place to look for
collisions. For the holes there is none: every hole's diagonal returns the leaf's value (a race
still refuses a branch that waits, as it does under any outer). Two silent defects lay instead on
the diagonal of the terminals, the members that act on a task.

**`fork ∘ fork`**, a fork child that forks a child of its own:

1. The parent forks child `c1`. Its fence renames every event `c1` awaits into its event world
   (§4.2): an await for `review:m1` parks on `fork:c1;review:m1`.
2. `c1`, allowed by its `DryRun` to spawn, forks a grandchild, `g1`. The handler composes `g1`'s
   done event, call it *D*, from the spawning task and the spawn's placement, and gives *D* to both
   tasks: `g1` will emit it, and `c1` joins `g1` by awaiting it. *D* is an absolute name (§5.3).
3. The fence renames that await too: `c1` parks on `fork:c1;` followed by *D*.
4. `g1` ends and emits *D*. Nothing awaits *D*, and nothing will ever emit the renamed name, so
   `c1` waits forever, and no error is raised.

The await is now refused (`ops.refuse_absolute_await_under_a_rename`), and the message names the
fix: spawn the grandchild from the base run, which owns the event world. The refusal stops the
join, not the spawn, so `g1` still runs on its own. A caller that emits the answer under `fork:c1;`
followed by *D*, and lists the original *D* in `run_fork(transplanted=...)`, is allowed the await. A correct
composition would need `g1`'s done event to carry `c1`'s rename, composed at the spawn, where the
handler knows both `c1`'s prefix and `g1`'s done event.

**`respawn ∘ respawn`**, a chain inside a chain in one task:

1. The outer chain's generation calls its step, which starts an inner chain in the same task.
2. The inner step returns `Again`. The handler starts the successor the inner chain names, and the
   generation boundary ends the whole task, the outer generation with it.
3. The outer step never returns, so it never asks for a successor of its own. The task that runs
   next carries the inner chain's name, run id, and carry: the outer loop is gone, and no error
   was raised.

It is now refused (`ops.refuse_nested_respawn`), and the message names what the author wanted:
one chain whose carry holds both loops' state.

**Neither defect could be written down as a cell of the table until `fork` and `respawn` were
members of it.** A table of holes alone has a diagonal that is all `OK`, which reads as "a member
composed with itself is safe". That holds for members that act on a frame and fails for members
that act on a task, and it is the argument for having terminals in the table at all.
(`fork ∘ fork` needs a fork child's context, which exists only on the durable path, so its cell is
measured in `tests/test_fork_durable.py`.)

### 5.8 The rulings for the terminals, each naming what the author wanted

| composition | ruling | the message names |
|---|---|---|
| `fork ∘ respawn` | **LOUD** | **promotion**, explicitly starting a real, long-lived interaction from a counterfactual: every fence that makes a counterfactual a counterfactual is per-*task*, and a respawn ends the task |
| `respawn ∘ respawn` | **LOUD** | the **product carry**, one state containing both loops' state: one task, one lifecycle; nesting is mis-factored, not missing |
| `respawn ∘ fork` | **OK**, *ruled; no test runs it* | the order that composes. The three LOUD cells each have an executed refusal; this one is backed by the ruling in [`src/effective/ops.py`](../src/effective/ops.py) and by the refusal message that names it, not by a test that runs a fork inside a generation |
| `fork ∘ fork` | LOUD | the fork child waiting forever for its grandchild (§5.7) |

The pattern to imitate: **a refusal that only says "no" has failed at its job.**

### 5.9 Transitivity, and the two mechanisms that deliver it

A refusal must hold *through* intervening combinators. Both do; they get there differently, and
the difference is the instructive part.

| chain | how it is transitive |
|---|---|
| `fork ∘ A ∘ fork` | **by construction.** The fence lives on the task's context (`RenamedAwaitCtx`), `_root_ctx` retains it, and `scoped`/`route`/`descend` reuse the same handler |
| `respawn ∘ A ∘ respawn` | **by a `ContextVar`, `ops.CHAIN_DEPTH`, set and checked by the combinator.** A handler cannot see "we are inside a respawn": the combinator is ordinary workflow code until its step returns `Again`, so unguarded, the interpreter would observe only the *inner* `Respawn`. So `respawn` checks `CHAIN_DEPTH` before it calls its step, and refuses the nesting there. (The variable is *declared* in `ops.py` so a handler need not import a combinator; the guard is the combinator's.) |

The `ContextVar` also holds across concurrent branches: each branch inherits a copy of the
enclosing chain state (`BranchThreads`), where a plain global would race.

### 5.10 The general rule those two instantiate

**A fact lives where it is KNOWN.**

| fact | lives in | because |
|---|---|---|
| "we are in a gather branch" | the handler | it maintains the frame stack |
| "we are inside a respawn" | the combinator (via `ops.CHAIN_DEPTH`) | no op announces entry into a chain, so the combinator checks the depth before it calls its step |
| "we are in a fork child" | the task's context | the fences are per task, and the context is the task |

This is the reusable principle, and it is why the three guards live in three different places
rather than being unified into one.

### 5.11 Two corollaries that each cost real defects

**Per-run control state is held by the task run, never by the combinator that sets it.** A park, a
task-level error, or a refusal the step lets unwind leaves the step unfinished, so the
combinator's own reset may never run. `ops.chain_held` holds it:

| where | the chain state held |
|---|---|
| a walk's run, on entry | no chain |
| a walk's run, on exit | the caller's, as it was found |
| a recorder's resumed park | the position the run parked at |
| a gather branch | the run's, inherited: a branch is not a task boundary |

**Check that a refusal's recommended remedy is reachable from where the author stands.** This rule
was broken twice in a row, the second time *after* the first had been found and written up. A
message naming an escape hatch the author cannot reach is a defect, not a courtesy.

### 5.12 Loops in constant stack: `fixpoint` and `mutual`

`fixpoint` and `mutual` are each `descend` with a judge already written, so each iteration is a
level under `d:{n}`, the loop runs in constant stack, and a grant extends it as it extends a
descent.

| combinator | each level | it ends |
|---|---|---|
| `fixpoint(initial, step, budget=...)` | `step` applied to the value so far | `Converged` when `converged(value, step(value))`; `Unconverged` with its cause: `"levels"` when the budget and every grant run out, `"governed"` when a step or the ask for more levels is refused for its spend |
| `mutual(start, roles, budget=...)` | the role a `Hand` names, under `d:{n};state:{role}` | when a role answers; a role handing off at its final level raises `DescendedPastBudget` |

Give a `fixpoint` the `kind` that says why it takes another pass:

| another pass runs because | `kind` | a loop that goes well takes | its run's story escalates it when |
|---|---|---|---|
| the last try failed | `"retry"` | one pass | three tries in a row fail, or its budget runs out |
| the last pass changed something | `"reconcile"` | two passes or more, the last to confirm | its budget runs out |
| the awaited event is still to come | `"watch"` | as many passes as the wait lasts | its budget runs out |
| of anything else | leave it out | as many as the work takes | three tries in a row fail, or its budget runs out |

The kind describes the loop; `budget`, `converged`, and any grants decide how it runs. The span of a
call carries the kind of the innermost loop around it, where that loop declares one, with the pass and
the budget the loop began with. A pass that makes no traced call leaves no span. Give each budget a name. For a call that can fail, three tries in all is a
good first value: it is the default of the
[AWS SDKs' `standard` mode](https://docs.aws.amazon.com/sdkref/latest/guide/feature-retry-behavior.html).

Two calls of either in one scope both start at `d:0`; where the second places the same op under
the same frames as the first, the walk numbers it as a second occurrence (`#2`), so its names
depend on how far the first ran. Give each its own
`scoped`, as the firm scopes its passes under the books. A step that runs a `fixpoint` gets its
`Unconverged` back as a value, and returning the inner value unchecked can hand the outer loop the
same value twice, which reads as convergence. The AR firm is a `fixpoint` over the books: each pass
advances every open case, and the firm stops when two passes leave the books unchanged apart from
the pass count and no open case can advance, or when its budget of passes runs out
([ADR-0027](adr/0027-how-the-firm-settles.md)).

---

## 6. The four t-string grammars

PEP 750 `t"..."` is used at four boundaries, and they share one rule.

| grammar | module | what the interpolations are |
|---|---|---|
| **SQL** | [`src/effective/sql.py`](../src/effective/sql.py) | query parameters: Bobby Tables proper |
| **prompts** | [`src/effective/channels.py`](../src/effective/channels.py) | typed I/O channels; `Gated` runs a constraint and returns `Repair` |
| **keys** | `compose_key` in `effective.keys` | identity segments, injective by construction |
| **markup** | [`src/effective/graph/layout/svg.py`](../src/effective/graph/layout/svg.py) | escaped text nodes, on tdom |

**The shared rule: the static spans are delimiters, the interpolations are data, and
a processor that can still tell which is which does not need escaping as a patch.**

A `Template` has **no `__str__`**, by design, so you cannot flatten it by accident.
Immediate flattening (`"".join(...)` on arrival, asking only "static or hole?") throws
away position, arity, and each hole's source `expression`, and it is the same defect
as string-concatenated SQL one grammar over. An f-string is the right *rendering
backend* underneath a processor; it is the wrong thing at the boundary where the
structural decisions still have to be made.

---

## 7. The read side

A run graph is a **projection** of recorded op keys, never a declared structure.

| piece | module | contract |
|---|---|---|
| the graph | [`src/effective/graph/view.py`](../src/effective/graph/view.py) | folded from op keys; acyclic *because keys are injective* |
| cycle projection | `effective.graph.view.fold_cycles` | drop occurrence + branch + scope → the program's own shape |
| parks | [`src/effective/parked.py`](../src/effective/parked.py) | a generic park reader, on both engines |
| checkpoints | [`src/effective/checkpoints.py`](../src/effective/checkpoints.py) | disposable execution state |
| layout | `src/effective/graph/layout/` | **Python decides meaning, ELK decides placement** |

**Projections are derived.** Admin and UI over a projection are *inspect-only*; an
authoritative change is a new ledger event, never an edit.

---

## 8. The invariants, with their reasons

| invariant | why |
|---|---|
| **Determinism boundary** | no I/O, clock, or random between yields: replay must re-derive the same computation |
| **No first-class continuations** | durable suspend is *replay*, not capture. `yield from` is the tame, delimited, one-shot sliver of continuations, with none of `call/cc`'s arbitrary-capture hazards |
| **Two bookkeepers** | checkpoints are disposable execution state; the **ledger** is the canonical append-only record. Never derive one from the other |
| **Keep the core DB-free** | psycopg lives only in the ledger, the readers, and the engines, never in the recording/replay core |
| **Projections are derived** | append events and rebuild; do not mutate state in a workflow |

---

## Where to go next

| you want | read |
|---|---|
| a system people operate: its verbs, deployment, pages, and hosting | [`docs/operating.md`](operating.md) |
| where something lives | [`wiki/concepts/architecture.md`](../wiki/concepts/architecture.md) |
| the arguments behind a design rule | `wiki/index.md`, which catalogs the concept pages |
| the semantics, whole | [`docs/effective-design.md`](effective-design.md) |
| the composition table as executable truth | [`tests/_composition.py`](../tests/_composition.py), [`tests/test_composition.py`](../tests/test_composition.py) |
| the read side, as an argument | [`wiki/concepts/graph.md`](../wiki/concepts/graph.md), [`wiki/concepts/tapes.md`](../wiki/concepts/tapes.md) |
