# Changelog

What a caller of Effective must change, release by release. Each entry names the change, then what
to do: a caller's agent reads the section it is upgrading across and adapts its code. Runs
recorded under an earlier release replay as they were written (the recorded format is additive),
unless an entry says otherwise.

## Unreleased (since effective-public `35d3091`)

### Budget

- **One budget driver: `DurableHandler(budget=)`.** `budget.BudgetPolicy`, `budget.as_policy`
  and `refuse_two_drivers` are gone, with `GateState.meter`. The handler checks a
  `MeasuredBudget` before each metered model `Step` reaches its domain, after every op layer, so
  a layer cannot step around it; ops that call no model are free. To migrate, drop the
  `BudgetPolicy` from your gate and pass the same `MeasuredBudget` as `budget=`.
- **Gather and race branches share the budget.** Each branch holds an equal part of what its
  parent has left (`govern.Share`), and a refused gather's spend counts in the parent's meter.
  New runs record this as `Feature.BUDGET_SHARES`.

### Governance

- **A ruling's answers reach only the policies that asked.** An answer keyed under a policy whose
  ask was not in the park is dropped, so an approval can no longer carry an unasked grant. New
  runs record this as `Feature.ROUTED_ANSWERS`.
- **One authority form: `permission.mandate`.** Who may rule a ledger row, up to how much, with
  the ask and ruling rows it writes (`announced`, `ruled`), and `bindings`, which reads what a
  park binds from its run's rows; for a fork's park, pass its base's rows and then its own. The
  agent firm's `resolve.approval` is gone; build a `mandate` or a `MandateConfig` instead.
- **Governance as data.** `permission.Governance(gate, policies)` holds `MandateConfig` and
  `PositiveConfig` policies, each callable as the policy it describes. Pass it as
  `DurableHandler(governance=, gate_run=)` and the handler builds the gate;
  `requires={"approve-write-off": "write-off"}` refuses, as `Ungoverned`, a task whose gate, its
  own or its root's, holds no policy of that name over that kind of row.
- **A gate absorbs at most `max_passes` rulings.** A gate still parked after `max_passes` rulings
  is refused there, as `formal/quint/govern_park.qnt` refuses at `maxPasses`, rather than
  parking once more and absorbing a ruling past its limit.
- **A run's gate runs after every op layer.** The gate the handler builds from `governance=`
  is no longer one of its `op_layers`: the handler runs it on each op the layers forward, once
  the op is placed. A layer can no longer answer the gate's ask or rewrite an op the gate
  passed, and what the gate yields reaches the handler directly. An op a layer injects is gated
  under its own name. If you relied on a layer seeing the gate's ask rows or awaits, read them
  from the ledger instead.
- **A retried op is asked once.** The gate counts an op's occurrence by its placement in the
  walk, so a layer that forwards the op again (`retry`) is asked under the name it was first
  asked under.
- **An await a layer yields waits on its own name.** Inside a substrate park such as a
  `depth-grant`, an await a layer injected used to wait on the park's occurrence-qualified name.
- **A spawned child is governed by its parent's gate.** The handler pins its governance in each
  child's spawn params (`ops.GOVERNANCE_PARAM`), and the child builds the same gate.
- **A run records its governance when it is admitted.** The `governed` checkpoint opens every new
  run's tape: the gate and the run its asks are filed under, or `null` for an ungoverned run. The
  run is governed by that record on resume and in a fork of it, whatever its registration says
  later. New runs record this as `Feature.RECORDED_GOVERNANCE`. If a test pins a whole tape,
  expect `governed` first; the Step-only projection (`checkpoints.is_step_checkpoint`) leaves it
  out.
- **A child is governed by its spawner's pin, however it is registered.** The handler reads
  the pin from the params the store holds, so a task body that builds its handler without
  `params=` still runs under it. A gather or race branch spawns under its parent's record.
- **A respawn's successor keeps only what the substrate wrote.** A substrate param a workflow
  puts in a `Respawn`'s params is dropped: the successor answers the parent its predecessor's
  stored params name and is pinned by its predecessor's record.
- **A store holds a root scope over every run it admits.** `set_root(governance, by=)` on
  `SqliteApp` and `AbsurdEngine` appends the next revision to the store's append-only
  `root_scope` table (an Alembic migration on Postgres: run `alembic upgrade head`), and
  `root()` reads the one in force. Each task the engine inserts carries that revision and a copy
  of its governance in `ops.ROOT_PARAM`, `null` for none, and its gate holds the root's policies
  beside its own (`permission.conjoined`). The root's policies ask, and are answered, in the
  root's scope: the root's `approve-write-off` is `root:approve-write-off`, so the root and a run
  may each hold a policy of one name under rulers of their own. A
  respawn's successor and a child take the root in force at their insert; a fork takes its
  base's. New runs record this as `Feature.ROOT_SCOPE`, and one whose params lack the stamp is
  refused as `Unrooted`, a fork task included. A task is stamped with the root in force when it
  is inserted: the read and the insert are one transaction on either engine, and on Postgres
  `set_root` waits for the admissions under way. `AbsurdEngine.spawn` takes `queue=` and
  `retry_strategy=`, and stamps a task with the root of the queue it lands on. Enqueue through
  it rather than the SDK's `Absurd.spawn`, whose tasks carry no stamp. The `governed` record
  holds the run its gate's asks are written under whenever a root or its own governance
  governs it: `RecordedGovernance.governance` is `null` for a run its root alone governs.
- **A `Governance` holds at least one policy.** `Governance(policies=())` is a validation error;
  write `null` for no governance. A policy's name is one key segment (`keys.Name`), so it holds
  no `:` or other key delimiter.
- **A store takes a ruling only from a ruler its root registers.** Where a store holds a root,
  `emit_event` on `SqliteApp` and `AbsurdEngine` (and so `parked.answer`) refuses a ruling by
  someone no ruler table of the root in force names, as `permission.Unregistered`, and the park
  stays waiting. The register is the root at the emit, so a ruler a later revision drops is
  refused on a run spawned before it. A root whose policies hold no ruler table registers no one.
  A ruling a task emits from inside a run, as a fork's hypothetical one, is not checked. On
  SQLite the read and the write are one transaction; on Postgres a revision appended between
  them applies from the next ruling.
- **An approval can be revoked until the gate checks it, before its op runs.**
  `parked.revoke(app, park, by=, reason=)` emits the revocation of a gate park you read: a ruling
  under the new reserved tag `revoke:`, with the park's own coordinates (`govern.revocation_of`),
  so on a store with a root only a ruler the root registers can revoke. Before an op the gate let
  through after parking runs, the gate waits on that event with the deadline `ops.ON_RECORD`, once
  for each park it was answered at, and refuses an op whose approval is revoked as
  `govern.Revoked`, with the revoker's reason. The wait is the engine's own bounded wait, so it is
  recorded. A gather branch answers it at once; outside a gather the engine answers it on the
  next claim, so a revocation must be on record by then. The first emit stands, so a revocation cannot
  be undone: to approve again, ask again. New runs record this as `Feature.REVOCATION`;
  `govern(revocable=True)` turns it on, which `Governance.layer` does.
- **A fork's tail answers a wait whose deadline is `ops.ON_RECORD`.** That wait asks only what is
  on record now, so its answer does not depend on when the fork runs. Any other deadline in a
  fork's tail is refused as `ForkedDeadline`, as before. A fork replays its base's record of a
  bounded wait in its prefix, and keeps its own in its tail, gather branches included.
- **An ask a ruling leaves unanswered waits for its own ruler.** A ruling on a combined park that
  answers some of its asks files those answers, and the gate parks again for the rest, each pass
  one of the gate's `max_passes`. Two rulers, as the root's and the run's, approve one op
  independently. New runs record this as `Feature.PENDING_ASKS`; in a run spawned before it, an
  unanswered ask that binds an effect is `Unbound`, as it was.

### Handler

- **A bounded wait runs inside a gather branch.** `await_until` there was refused; it now answers
  as it does in the workflow, on both engines. A branch answers from its own record, a stored
  event or a deadline already past at once; a wait its own deadline woke, or one still open, parks
  with the event and the deadline, and the barrier makes the engine's wait for it, re-arming first
  the wait whose deadline woke the claim. A round whose parked branches are all decided at the
  barrier reparks once, a quarter second ahead. Nothing to change; a gather that worked around the
  refusal can now wait in its branches.
- **An engine ctx may answer `deadline_woke()`:** the stored name of the event whose wait's
  deadline woke this claim, or `None`. Both engines' ctxs do. A ctx of your own that lacks it runs
  as before, without the barrier's ordering.
- **Absurd's raw SDK ctx reparks.** A task body that hands the SDK's ctx straight to the handler
  gets `repark` from the adapter, so a gather's wake race spends no attempt there either.
- **`DurableHandler(params=)` and `run_fork(params=)` are gone.** The handler reads what a run
  was spawned with from the params its store holds (`ctx.recorded_params()`): its spawn depth,
  its chain's carried spend, its features and its spawner's pin. A task body that forgot to pass
  its params ran with no depth limit and a chain that re-armed its ceiling; neither can happen
  now. Drop the argument. A fork runs at its own task's depth, under its base's features and pin,
  from the spend its base's chain carried. A chain generation or a fork spawned under an earlier
  release, whose task body did not pass its params, resumes with that carried spend and can be
  refused at a model call its record holds: finish such runs before upgrading.

### Contexts

- **A task ctx answers `recorded_params()`**: the params its task was spawned with, as the store
  holds them. The handler reads a run's features and its spawner's pin from them. A ctx you wrote
  adds the method: an engine's reads its task's stored params, a wrapper delegates, and an
  in-process one answers `cost.marked({})`.

### Engines

- **Absurd 0.5.1.** The vendored schema and `absurd-sdk` move to 0.5.1, whose claim no longer
  scans every historical task for cancellation policies. Migrate a database on the Absurd engine
  with `scripts/setup_absurd.sh`, which now applies the vendored migrations one release at a time,
  so a database on 0.4.0 reaches 0.5.1 too.
- **The SQLite engine reads a stored JSON value back as Absurd's `jsonb` keeps it**: a
  checkpoint, an event payload, a task's params, its result and a ledger row come back with an
  object's keys in jsonb's order (shorter first, then by their UTF-8 bytes), the zero's sign
  dropped, and a number with no fraction digits (`1e+16`, `1.5e+3`) an integer, so a replay hands
  a workflow the same value on either engine. Within the claim that wrote it, a step's value, a
  settled value after its first read and a ledger append come back as they were handed, as the
  SDK's cache and the Postgres ledger return them. `engines.sqlite.read_json` is the reader. A
  run a SQLite store holds from an earlier release can replay a value it was handed in another
  form, so finish such a run under the release that spawned it.
- **The Absurd park reader leaves out a wait whose deadline has passed**, as the SQLite reader
  does: its next claim answers `Expired` whatever is emitted, so `parked()` stops offering it to
  answer before that claim runs.
- **A failed SQLite task's text is the traceback that raised it**, as Absurd's is: the engine
  keeps the SDK's record of a failed run (`name`, `message`, `traceback`) as JSON in
  `tasks.failure`, and its claim sweep writes Absurd's `$ClaimTimeout` record. A row an earlier
  release wrote, holding the error's `repr`, reads as before. `engines.read_failure` reads the
  record on either engine; it replaces `absurd.sdk_failure`.
- **A sleep through a SQLite task context wakes at the time its first call named**, as the SDK's
  `sleep_until` does: the wake time is recorded under the sleep's name as ISO text, an aware time
  with its offset as the SDK writes it and a naive one resolved in local time, and a replay sleeps
  to it, so a wake time computed afresh on each replay no longer moves. A gather branch compares
  the time it is handed with the clock, and its barrier records the wake it parks on, on either
  engine. Viewing a run reads the recorded wake and writes nothing.
- **A SQLite ctx built outside a claim writes no checkpoint into a task that failed or was
  cancelled**, as Absurd's checkpoint write refuses both. It raises `sqlite.ClaimLost`, which now
  carries `task_id`, `attempt` (`None` for a write from outside a claim) and `name`.
- **A SQLite claim holds its task for 120 seconds, as an Absurd claim does** (30 before), so a
  long step with no checkpoint is not reclaimed sooner on SQLite. Both engines read
  `engines.CLAIM_TIMEOUT_SECONDS`, Absurd's name: `sqlite.CLAIM_LEASE_SECONDS` is now
  `sqlite.CLAIM_TIMEOUT_SECONDS`, and an override sets that name. A task whose claim expires on
  its last attempt fails with Absurd's text, `worker did not finish task within claim interval`.
- **A bounded wait whose deadline has passed parks on SQLite, as on Absurd.** It answers
  `Expired` on the next claim instead of the one that asked, so an event emitted in between finds
  it expired and wakes nobody; a revocation emitted after the gate's check is too late on both.
- **A deployed Absurd worker runs gather branches concurrently.** The handler adapts a raw SDK
  ctx to `ConcurrentAbsurdCtx`, as it adapted one to `SdkCtx` before, so a branch may await an
  event, a race's branches overlap and a hedge's second attempt starts, as on SQLite. A task body
  that wrapped the ctx in `ConcurrentAbsurdCtx` itself may stop; one that wants branches in index
  order wraps it in `SdkCtx`, which is now `ConcurrentAbsurdCtx` declining concurrency, so a
  branch under it may wait on an event too. Every adapter over one claim writes under that
  claim's lock, and `ConcurrentAbsurdCtx(ctx, write_lock=)` refuses any other lock.

### Examples

- **`examples.agent_firm` is `examples.agentfirm`.** Rename the import.

### Known limitations

- **A ruling a task emits from inside a run is not checked against the root's register.** It
  reaches any park on its queue by name. Checking it needs a fork's hypothetical ruling kept to
  its own lineage first.
- **A gate refused at its pass bound names no pending policy.** The refusal says how many
  rulings it absorbed.
- **The agent firm's denial adapters match a policy by its bare name**, so a denial by the root's
  policy of that name fails the run as `Refused` rather than being answered as a denial.
- **What the SQLite engine still does apart from Absurd:**
  - it stores JSON that Postgres refuses (`NaN`, `Infinity`, a NUL escape, a lone surrogate,
    numbers outside `numeric`'s range), so a step returning one replays on SQLite and fails on
    Absurd;
  - after a task is cancelled mid-claim, `peek_event` of a delivered event answers on SQLite,
    where Absurd raises `CancelledTask`;
  - a direct ctx call that reuses one name, for two sleeps or for a sleep and a step, shares one
    checkpoint on SQLite, where the SDK counts occurrences. The handler names each apart.
- **An artifact's content digest is taken of the value its step hands back**: the live value on
  the attempt that ran it and the store's jsonb form on a later claim. So a value jsonb reshapes
  gets a second artifact on replay, on either engine.
- **A fork re-sleeps in a part of its run that has already elapsed.** It records a fresh delay
  for a prefix sleep whose wake time moved, on either engine.
