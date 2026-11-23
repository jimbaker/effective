# Effective — Quint model (the reachability / interleaving half)

The model-checking side of the formal-verification investigation. **Lean** (`../lean/`)
proves the *pure* facts — name injectivity (T1), the transition relation is a partial
function (T2), the ledger is append-only (T3). **Quint** explores what Lean punts on:
the workflow continuation `W` and the reachable state space across interleavings, and
*imports* the Lean facts as modeling choices (a deterministic step; abstract names)
rather than re-deriving them at every state.
Lean and Quint together cover *the model* (the algebra + the reachable dynamics); the
model↔code correspondence is held by tests and adversarial agent/HITL review, which
"Out of scope" below explains.

## Status

**v0 — `effective.qnt`** (the harness): one straight-line workflow, the three
guard-bearing ops, one invariant *with teeth*.

| Invariant | What | Checked |
|---|---|---|
| `ledgerNodup` | the ledger never holds a duplicate event-id (reachability cross-check of T3 / Ledger-Idem) | ✅ TLC, complete state space |
| `notStuck` | totality, v0 form | ⚠️ **superseded and vacuous — not run.** Every match arm returns `true` (the `Await` arm is literally `or true`), so it has no failure mode, and `scripts/formal_checks.sh` does not invoke it. `total` in `gather.qnt` is the check that replaced it and can go red. |

Teeth: flip `buggyLedger = true` (drop the append guard) → the checker finds a
reachable `Ledger(10) → deliver(5) → resume → Ledger(10) ⇒ [10,10]` trace.
`neverFinished` is registered to be violated, so `ledgerNodup` is checked over a run that
reaches the end.

**v1 — `gather.qnt`** (where the model checker earns its keep): models `gather` —
branches running concurrently under their own continuations, the thing Lean's `Step`
relation punted on — and checks **I2 totality** faithfully, reproducing the
*suspend-in-gather* bug.

`total` encodes I2 directly: every reachable configuration's active
heads, main and each branch, have a *defined transition or park*: a `rule` other than
`NoRule`, the same function the actions fire on, so a rule taken out of the handler is a
violation of `total` and of `noDeadlock` rather than a change they cannot see. It
is **not** a deadlock/liveness check — an await on an absent event is legitimately
Parked (I2-OK); whether it ever resumes is I3, a later rung.

| Property | What | Checked |
|---|---|---|
| `total` (I2 totality) | every reachable op-head has a transition-or-park (no suspend-in-gather hole) | ✅ TLC, complete state space (fixed) |
| `noDeadlock` | whole-state deadlock-freedom: every non-terminal config can progress or be unblocked by a resumable delivery | ✅ TLC, complete state space (fixed) |
| `ledgerNodup` | the ledger never holds a duplicate (T3 cross-check) | ✅ Apalache `NoError` @20 |
| `awaitHonored` | branch 0's row after `Await(7)` lands only once event 7 is delivered, so an await that fires early is a violation the stuckness checks cannot see | ✅ TLC, complete state space |
| `liveness` (I3) | `fairness ⟹ eventually terminated` — a parked await resumes and the workflow completes | ✅ TLC, complete state space (fixed) |

`noDeadlock` is the per-*state* sibling of the per-*head* `total` — it catches a stuck
configuration even when it isn't a missing-rule one. Teeth: `handlerFixed=false` → it
fires at the in-branch `Await(7)` (`~3s`).

**I3 (liveness) is temporal**, so it's checked with TLC (`--backend=tlc`; Apalache's
temporal support is experimental + interactive). The result is three-sided and honest:
*without* fairness `eventuallyTerminates` **fails** (a stuttering counterexample — liveness
is conditional on fairness); *with* fairness the **fixed** handler holds (TLC checks the
whole state space — finite by construction: 54 distinct states, depth 12, identical at
`--max-steps` 11/16, so not bound-luck; the join *shrank* the space from the pre-join 106
by stopping main from interleaving past `Gather`); the **buggy** handler **fails** even with
fairness (the in-branch await is never enabled, so fairness can't force it — a permanent
stall). Liveness pins a failure mode distinct from the I2 hole, via a different tool.

Two honest scoping notes: (1) **non-vacuity is guarded** — `nonVacuityWitness`
(`fairness ⟹ always ¬terminated`) is checked to *expect a violation*; the counterexample
is a fair, terminating run, proving `fairness` is satisfiable (so `liveness` isn't
hollow). (2) This checks I3 on the **suspend-in-gather** instance; a lease-reclaim bug
is a *separate* I3 instance not modeled here. And the
unmodeled gather *join* (below) is harmless for *whether* the workflow terminates, though
it does permit `Ledger(30)` to commit before the branch ledgers (a §2.4 ordering
infidelity, Lean's via T2, not the liveness question).

Teeth — the real bug, machine-found: flip `handlerFixed = false` (a
handler with no rule for await-in-branch) → the checker finds the reachable config
`Step(1) → Gather` (spawn) `→ branch0:Step(2) → branch0 head = Await(7)` that the
handler can't handle (`total` fails) in ~6s. The non-vacuous content is this *buggy*
direction (the hole is **reachable**). A nested gather in `branchSpecs` breaks `total` the
same way, since `rule` gives an in-branch `Gather` none; a guard added beside `rule` in an
action is invisible to `total`, and `liveness` and `nonVacuityWitness` catch it. The teeth
belong to the reachability argument here: `nonVacuityWitness` only shows a run terminates, which
a model whose workflow skips the gather also satisfies, and each `handlerFixed = false` tooth
needs the in-branch await reached. The model's one gather spawns fixed, finite branches once;
each continuation then only shrinks, and checkpoints, events and ledger entries are drawn from a
small set. TLC exhausts the reachable graph for the passing checks, and the buggy handler's
counterexample sits at depth ~4.

**v2 — `budget_confluence.qnt`** (accrual under gather; the operational half of a
Lean-led result): budget spend accrued across concurrent branches must be **confluent** —
schedule-independent — or replay is invalid. Confluence *is* permutation-invariance, and
here Lean is the state-space reducer: `formal/lean/Effective/Budget.lean` models the
branches as a **`Multiset`** and proves Model-B (per-branch fold) accrual permutation-invariant
for **all** inputs (`executedB_perm_invariant`) — no interleaving enumeration. This model is
the *operational* cross-check: `confluent` holds on every interleaving for Model B; flip
`sharedMeter = true` and the checker returns the `[a₁,a₂,b₁]` schedule reaching `executed
= {10,11} ≠ {10,20}` — the operational witness of Lean's `shared_gate_order_dependent`. The
model is *atomic* (a step reads-then-writes `spent` in one action = a **locked** meter) and
still non-confluent: the machine-checked "the lock is not enough." `neverAtTerminal` is registered to be
violated, since `confluent` holds vacuously on a model that never drains.

**v3 — `govern_park.qnt`** (the park protocol; the half `Govern.lean` disclaims): a
`govern` gate's suspend/resume cycle — park → request → deliver → resume → **worker death** →
fresh-worker replay — model-checked over every interleaving. Both gates' concurrency stories are model-checked here,
including a permission's survival across worker death. **One model covers both gates**, which is the
payoff of unifying them behind `govern`: a grant and an approval differ only in what the answer
*means*, and meaning is the policy's business, not the protocol's.

| Invariant | What | Checked |
|---|---|---|
| `failClosed` | a crash between park and answer never yields `proceeded` | ✅ TLC, complete state space |
| `exactlyOnce` | each pass's resolution is folded in exactly once, in order (`absorbed = [0..n-1]`) — a re-delivery or a re-run cannot double-count a grant | ✅ TLC, complete state space |
| `awaitingMatchesPass` | a parked worker awaits exactly the name its durable position implies — the no-call/cc claim itself | ✅ TLC, complete state space |
| `bounded` | the gate settles within `maxPasses` rather than parking forever | ✅ TLC, complete state space |
| `liveness` (I3) | under fairness (crashes eventually stop; enabled actions fire) the gate settles | ✅ TLC, non-vacuity guarded |

`safe` bundles the four safety invariants for one registered run. Fairness deliberately
excludes `die`: a crash is possible, never obligatory — and `eventually(always(alive))` is the
crash-stop assumption, since an adversary who kills the worker forever starves any protocol.

Teeth — and this one reproduces a bug the project actually hit: flip `durableName = false` so
the park name comes from an **in-process counter** instead of `|absorbed|`. It survives a clean
run and breaks only across worker death; the checker returns `absorbed: [0], awaiting: 0` — a
revived worker awaiting a name whose answer was already consumed. That is the stale-approval
failure `permission.human`'s run-scoping docstring records (a suite's second run never parked,
resuming instantly on a persisted approval), caught by a model. The registered gate asserts the violation, so drift that breaks the counterexample
fails loudly.

**v4: `race.qnt`** (race and quorum): three branches race for `k` winners, with
`k` chosen at init from 0 to 3. An op is admitted, commits its ledger row, then its checkpoint.
The parent saves the choice and then publishes a flag naming the losers, and a flagged loser
stops at its next admission. One global crash loses every ephemeral bit, and recovery republishes
the flag from the saved choice before driving a branch. Each invariant checks one rule of the race,
read at the moment it can fail, and TLC exhausts the reachable graph for `safe`; `just
formal-verify` prints its size. Every transition keeps `k`, so the four initial values partition
the graph: the registry checks `liveness` on each of `race_k0` to `race_k3`, which fix `k`, and
runs every other race entry on `race_all`, where `k` is any of 0 to 3.

| Invariant | the rule it checks |
|---|---|
| `choiceStable`, `everyStopHasItsChoice`, `noWinnerWasStopped` | once saved, the choice never changes; a loser stops only for the choice on record, and no winner is stopped |
| `exactlyK`, `zeroStartsNothing` | exactly `k` winners, each a completed success; `k = 0` starts nothing |
| `impossibleOnlyWhenHopeless` | the race is impossible only when, at the decision, every branch had ended with fewer than `k` successes |
| `noAdmitAfterFlag`, over every incarnation and after a crash that found the choice saved; `admittedRecordedAtBarrier` | no loser admits an op once its flag is published; every op the returning incarnation admitted has its checkpoint |
| `returnsQuiescent` | the race returns only when no loser has an op in flight or can still admit one |
| `loserSpendReachesMeter` | every checkpointed op, a loser's included, is folded into the meter at the barrier |
| `noInnerChoiceAfterOuterFlag` | an inner race never saves a choice once its enclosing loser's flag is published |
| `deadlineNotExtended`, `winnersBeforeDeadline`, `timeoutOnlyAtDeadline` | a restart never moves the deadline, a winner completes before it, and a timeout comes at or after it |
| `liveness` | the race returns under weak fairness |

Two stronger readings are registered as violations: every op admitted in any incarnation has its
checkpoint at the barrier (`everyAdmittedRecordedAtBarrier`), and every ledger row has its
checkpoint (`everyRowHasItsCheckpoint`, the orphan row). A crash after the choice, with a loser's
op in flight, breaks both, and neither breaks without a crash. Each teeth toggle is a rejected
design.

**v5: `retry.qnt`** (retries): a task's program is two ops chosen at init, each a step, a race
with a deadline whose branch thunks stand as one, or a wake race, plus whether user code raises on
the value it was handed for op 0 after the last op. A fresh thunk hands user code its value and
stores it or a canonical twin, the seam a key order or a tuple read back as a list opens. The program is held fixed across attempts, which is how the model states determinism.
Each read of the tape is an effect: the environment chooses its outcome among the rows that read
has in `src/effective/handlers/transitions.py`, a hit, a miss whose thunk writes, raises or loses
its write, a store error, a park, a race failing before its deadline or answering late, and a wake
race lost, and a crash can end any run. A run counts the thunks it ran and the substrate reads it
counted; the edge fails a code error at once when both are zero, and retries while attempts
remain. TLC enumerates the whole graph, and `just formal-verify` prints its size.

| Invariant | the rule it checks |
|---|---|
| `noRecoverableTaskFailedEarly` | the edge fails a task early only on user code's own error, raised by a run that read only the record |
| `noFutileAttemptBurned` | no retry follows user code's error from a run that ran no thunk, whatever it counted |
| `countIsTheSubstrates` | a run counts the substrate reads that answered other than the record, and nothing else; only a toggle parts the two, so it names what a tooth breaks |

Each teeth toggle is a discarded rule: no futile rule, a mark from the static walk alone, two
attempts' errors compared, and the count without store errors, without the race clock or without
the wake race, or a successful thunk left uncounted, each failing a recoverable task early; and a
thunk's own error counted as a store read, breaking the count. The model leaves out race and gather branches as frames of their own, a
typed `Unretryable` error, a retry strategy that waits, refusals, and a branch's error before the
choice, which v6 models.

**v6: `race_errors.qnt`** (a race's branch errors across retries): three branches race for `k`
winners, each one of six programs (`ok`; `flaky`, raising a retryable error before its op on the
first attempt it runs; `code`, raising before its op on every attempt, having run nothing fresh;
`typed`, raising an `Unretryable` error; `refuse`; `late`, raising after its recorded op). The
in-order reader runs one branch at a time and reads each as it ends; the concurrent reader reads
whatever has ended at each wake. A loser reaching its admission after the choice stops there, and
a choice of no winners waits until every branch has ended. A failed attempt retries, up to three,
keeping the saved choice. The model races the programs in a canonical order with the in-order
reader, then a permutation of them with either reader, so an invariant compares the two runs. TLC
enumerates the whole graph.

| Invariant | the rule it checks |
|---|---|
| `orderIndependent` | the order and the reader change neither whether the task answers, nor the kind of choice it answers with, nor the attempt that saves a choice of winners; which of several branches succeeding on that attempt wins is the reader's |
| `answeringAttemptWithinOne` | the attempt that answers moves by at most one between the two runs |
| `aSucceedingBranchWins` | with `k` branches that always succeed, the task answers with winners |
| `impossibleOnlyWhenHopeless` | impossible only when fewer than `k` branches succeed on any attempt |
| `impossibleOnlyOnceEveryBranchEnded` | a choice of no winners is saved only when no branch runs |
| `noClearableErrorIsAnEnding`, `winnersSucceeded` | no race answers holding a retryable loser error; winners are `k` branches that succeeded |

`sameAnsweringAttempt` and `sameEndings`, the strongest readings, are registered as violations:
the in-order reader can answer one attempt later, and a loser read before the choice ends
`Raised` where one read after it ends `Stopped`. Each teeth toggle is a discarded rule: an error
failing the race at once, which moves the choice and fails a task a branch would win; impossible
decided before every branch has ended, which stops a `late` branch short of its raise in one
order and not the other; and a retryable error after the choice kept as an ending. The race's deadline, its flag
and crashes are v4's.

**v7: `erp_claim.qnt`** (a settlement's apply and its undo at the ERP): two rounds of one case,
each settled by up to two attempts. A round sends an Apply under its key, decides to keep the
match or compensate, and compensating sends an Unapply naming the Apply it undoes; keeping sends a
reminder. A retriable leg can run out, ending the round unlanded with its call in flight. Each
ending is a ledger row: round 1 opens once round 0 has ended compensated, and an unlanded round is
continued by its next attempt under its own key. An attempt's lease can expire anywhere, and a
call already sent lands whenever the network delivers it. The ERP keeps a claim on each round's
key, in the transaction of the match it records: an Apply finding its key claimed lands nothing,
and otherwise claims it as applied and records the match it made or found standing; an Unapply
finding its key undone lands nothing, and otherwise claims it so and removes the match when its
claim was the last live one recording it. The run may start with a match a person made. Assumed,
as the engine's question: an attempt whose lease expired writes no checkpoint, and, as the ERP's,
a landing is one whole fence run, which the fence serializes per invoice. TLC enumerates the whole
graph.

| Invariant | the rule it checks |
|---|---|
| `booksAreTheDecision` | once every open round is done and nothing is in flight, the match stands exactly when a round kept it |
| `liveClaimHasMatch` | every live applied claim's match stands |
| `noRoundBeforeEnded` | round 1 opens only after round 0's ending is a row |
| `creditedOnce` | at most one round keeps its credit |

`neverStaleLanded`, `neverCompensated`, `neverForeignUndone`, `neverSecondRound` and
`neverContinued` are registered as violations, so the invariants are checked over runs where a
stale call lands, a compensation removes a match, the match removed is a person's, a second round
settles, and an unlanded round is continued. Each field of `design` set false is a rejected rule,
and a tooth:

| rejected | breaks |
|---|---|
| no claim, so no count | `booksAreTheDecision`: a stale Apply lands after the Unapply |
| an uncounted Unapply, with rounds that overlap | `liveClaimHasMatch`: one round's Unapply removes the match the other holds |
| an uncounted Unapply, with a new round after an unlanded one | `liveClaimHasMatch`, the same way |
| a round that opens whenever | `noRoundBeforeEnded`; `creditedOnce`, a completed case credited again |
| a new round after an unlanded one | `creditedOnce` |

The model holds one match at a time, one claim per round, and one ending per round: installments,
a match a person replaces, the continuation's numbered keys, and how often the customer is told are
the tests' to check, on the scripted and live Odoo.

The count and the ending are two layers. With rounds waiting for the earlier ending and unlanded
rounds continued, an uncounted Unapply still keeps every live claim's match, since no two rounds'
claims are ever live at once; the count is what keeps the match when they are.

**v8: `plan_license.qnt`** (an approval licenses what a settlement sends): one case in up to two
rounds, resolved by two workers. A worker derives its terms under the code its process runs, which
carry the plan's digest, and parks on the round's approval; the approver rules once per round, on
the plan shown, another plan, no plan, a denial, or the proposer's own approval. The gate passes an
approval naming the plan the worker derived; the first worker past it claims the round and records
its plan, and the other finds the round claimed. The holder sends the memo and its apply, each with
an undo, the notice, past which nothing compensates, and the reminder, which can run out and leave
the round unlanded for one later continuation. A crash drops a worker's place, keeps the round's
checkpoints, and restarts the worker on whatever code is deployed, which derives and passes the gate
again; the other worker keeps the code it started with. A deploy can find the case clean: its terms
ask nobody and pass the gate unasked, so the claim, which records the plan it was taken for, is the
check that stands between the clean plan and the exception's approved round. Assumed: a leg and its
answer are one step, and a leg sent twice across a crash is `erp_claim.qnt`'s question. TLC
enumerates the whole graph, 608,429 distinct states of diameter 32; `quint verify plan_license.qnt
--invariant=licensed --max-steps=40 --backend=tlc` recounts them.

| Invariant | the rule it checks |
|---|---|
| `licensed` | every act, undo and continuation sends the plan the round's claim recorded and, for an exception, the plan the ruling named; every act and undo is sent by the claim's holder |
| `approvedByAnother` | an exception's round is claimed only on an approval, never on a denial or the proposer's own |

`neverSent`, `neverCompensated`, `neverRefusedOnReplay`, `neverReplanned`, `neverContinuedLanded`,
`neverSecondRoundSent`, `neverSuperseded`, `neverRefusedAtClaim` and `neverCleanSent` are registered
as violations, so
the invariants are checked over runs where a leg is sent, a rejection is compensated, a restart
under a changed plan is refused at the gate, a continuation under one is refused, a continuation
lands, a second round sends, a worker finds its round claimed, a restart that finds the case clean
is refused at its own claim, and a clean plan claimed first is sent. Each field of `design` set false is a rejected rule:

| rejected | breaks `licensed` by |
|---|---|
| a gate that ignores the plan a ruling names | sending the derived plan under a ruling naming another |
| a continuation that compares no plan | a restarted worker continuing a round claimed under the earlier plan |
| an executor mapping arguments outside the plan | code deriving the approved plan and sending another |
| a claim that compares no plan | a restart finding the case clean, passing the gate unasked, and sending the clean plan under the exception's claim |

The model checks the property the tests sample: the restart refused at the gate is the trace of
`test_a_settlement_resumed_under_another_plan_is_refused_before_any_leg`, the refused continuation
is `test_a_continuation_under_another_plan_is_refused_before_its_leg`'s, and a ruling on one plan
reaching a worker deriving another is
`test_a_resume_deriving_other_terms_is_refused_naming_its_approver`'s. The executor is trusted, as
the ERP adapter is: the third tooth shows what the approval cannot see.

**v9: `cash_ownership.qnt`** (who runs a claim's work in `settle_cash`): three invocations under one
executor's name, two branches of one settlement's gather and a second settlement of the same
invoice. Each claims its settlement's attempt, then the obligation's supervisor successor, then the
credit's posting generation, the last two shared between the settlements. The first claim of a row
holds it and a later one reads the holder back. Holding it runs the work behind it; finding the
attempt held answers `InFlight`, finding the successor held spawns none and goes on, and finding the
generation held leaves the credit `Unposted`, naming its holder. The model stops there: the
obligation's next revision, the supervisor's second check and the attempt's ending are outside it.
A crash loses an invocation's place and keeps its token, a recorded step, so its retry claims again
as itself. Assumed: a claim and the read of its holder are one step; the work behind a claim is one
step, its legs' recovery being the saga's; an invocation keeps one token where the code mints one
per claim, each kept by the engine's retry. TLC exhausts the model, three invocations and at most
two crashes, within 24 steps.

| Invariant | the rule it checks |
|---|---|
| `ownedWork` | only the holder's invocation, or the engine's retry of it, runs the work behind a row |
| `holderNotRefused` | an invocation is never refused at an attempt or a generation it holds |

`neverInFlight`, `neverHeldPosting`, `neverAllWorked` and the three `neverResumed` checks are
registered as violations, so the invariants are checked over runs where a claimant finds an attempt
or the generation another holds, every claim's work runs, and a retry runs the attempt, spawns the
successor and posts the generation its invocation held when it crashed. Each field of `design` set
false names a row's holder by the executor rather than the token, and breaks `ownedWork` by
admitting a non-holder to that row's work. The tests sample each row:
`test_another_task_under_the_same_executor_is_not_the_attempts_owner`,
`test_two_branches_finding_one_collector_ended_spawn_one_successor` and
`test_a_filing_under_the_same_executor_finds_anothers_generation_held`.

**v10: `write_off.qnt`** (a write-off across its collector's death): a collector writes off an
invoice's obligation while a filing's settlement posts a credit beside it. The obligation is a chain
of revisions, each landing only on the head it follows, and each belonging to an episode that a
reopening starts. After a person approves a write-off of the head's revision, the collector lands a
`writing-off` revision on it, the lock: the settlement records nothing over it, and only a collector
of its episode moves it on. Keyed by that revision, the collector posts and applies a memo of what
was approved, keeps the write-off (`written-off`) only when the memo has nothing left to match and
the statement owes nothing, and otherwise unapplies, reverses and records what is owed. A step the
ERP will not take back records the revision stranded, then breaches it.

A collector dies between any two steps, for good, and the ERP call or ledger write it had sent may
land later: the engine's lease fences its next checkpoint, not the call or the write it was making.
A successor finding a `writing-off` head never keeps that write-off: it first lands a `writing-off`
revision of its own on the head, keyed as the head is, so a late write lands nothing; it retires the
memo's key, an ERP step that answers the entry the key names or, naming none, claims the key so that
no memo lands under it later; it takes back what stands, records what is owed and asks again. A
collector stops when
the head belongs to another episode, so the collector of an episode a reopening ended does not work
beside the new one's. The settlement holds a dispute open until it ends, posts its credit unless the
obligation is written off, and records what the statement shows; a person may resolve the dispute
of a refused credit. The customer may pay the rest, and the customer's bank may take back an earlier
payment.

| the model's ERP | lands | a replay of its key | refused |
|---|---|---|---|
| memo | an entry of the amount | answers the entry | the entry reversed, or the key retired |
| retire | claims a key naming no entry | answers the entry | never |
| apply | matches the lesser of the memo and what is owed | answers from its claim | its undo claimed, the memo reversed, nothing owed |
| unapply | claims the apply's key, restores its match | moves nothing | by the ERP's choice |
| reverse | the entry reversed | moves nothing | by the ERP's choice |
| credit | a payment of 1 where the invoice owes it | the settlement's saga | by the ERP's choice, or nothing owed |

Assumed or left out, each a limit on what the properties say:

| the model | the code |
|---|---|
| an approval, the settlement's read of the head and statement, and each ERP call are one step | each is several; the reads are ordered as `_owed` orders them |
| `Retire` is one ERP step | posting and retiring compete for the key's one `ir.model.data` row, unique by module and name: a retirement's row, naming no record, keeps the post from landing, and a post's row lets the retirement finish posting that move and answer it |
| amounts are whole units, the credit 1 and the invoice 2 | amounts are cents, and a credit may match in part |
| a chargeback lands before any write-off is kept, and not after a breach | one after a kept write-off leaves a written-off debt owed again, which nothing reopens; the properties speak of the statement a write-off was kept on |
| four collectors, one death (two in the slow gate, none for the watch's tooth), one ERP refusal, one retry of the credit | unbounded; a run that spends the collectors with a write-off in flight is not judged, since the settlement would spawn another |

| Property | the rule it checks |
|---|---|
| `memosAccounted` | once nothing runs, every memo posted is reversed, matched in full under a written-off head, or stranded under a breached head |
| `writeOffsRecorded` | a written-off revision records a statement owing nothing, and, once nothing runs, a debt a memo forgave is not recorded as discharged |
| `writtenOffHeld` | once nothing runs, a written-off head's memo stands, applied under its keys |
| `approvedWriteOffs` | a `writing-off` revision follows an open revision a person approved, or a successor's hold on a `writing-off` revision, keyed as it |
| `nothingAfterWriteOff` | no credit lands on a written-off obligation |
| `liveness` | under weak fairness of the settlement's steps, an admitted credit's settlement ends |

The properties hold of the runs that end quiet; nothing here shows that every write-off in flight
is eventually taken up, which rests on the settlement spawning the next collector.

Lean's `AgentFirm/WriteOff.lean` proves every property above but `withinBound` and `liveness` for
any number of collectors, deaths and revisions, by an invariant `Inv` that every step keeps; its
`Step` takes every step this model takes. A death adds no case to that proof, so the gate checks
`safeAndInv` (`safe` and `leanInv`, twelve of `Inv`'s clauses written in Quint) on `write_off_one`,
one death. `safe` on `write_off_all`, two deaths and about 101M states, runs in
`just formal-verify-slow`: what it adds is `withinBound` with two deaths. The witnesses and the
teeth run on `write_off_all`, but for the episode watch's tooth; `liveness` runs on `write_off_one`.

`neverWrittenOff`, `neverUnpostedAfterWriteOff`, `neverTookBack`, `neverLate`, `neverLateLedger`,
`neverSuperseded` and `neverStrandedMemo` are registered as violations, so the properties are
checked over runs where a write-off is kept, a credit's attempt finds its obligation written off, a
successor finds a posted memo another left to take back, a dead collector's call lands late, a dead
collector's ledger write lands late, an older episode's collector stops, and a posted memo stands
stranded under a breached head. Each field of `design` set false is a rejected
design, registered against the property it breaks: a claim on a moved head writes off a revision no
one approved; a settlement recording over a write-off in flight records a forgiven debt as
discharged; a successor resuming another's write-off, or a lookup that leaves an unused key open,
leaves a late memo standing; a successor taking a write-off back on the head as it stands lets the
dead collector's late keep land over the memo it reversed; a write-off kept without its residual or
its statement leaves a memo unmatched or a written-off debt owed; and an older episode's collector
working beside the new one's takes back the other's write-offs, each taking back the last, until the
chain runs out of room (`withinBound`, on `write_off_none`, with no death). Without the watch the
memos are still accounted for: the watch is what makes the collectors stop.

**v11: `branch_bounded_wait.qnt`** (a bounded wait in a gather branch): two branches share a
round, one waiting twice in a row and one once, each wait with its own event and deadline; a clock
ticks, events land at any moment, and a deadline wakes a parked run. A branch decides what the
reference would (its record, a stored event, a passed deadline), except a wait its own deadline
woke; that one and any still open park, and the barrier runs the reference's decision order for
each, the one whose deadline woke the claim first. `ENGINE` is the reference (`absurd`, which parks even past a
deadline) or `sqlite`.

| Property | What | Checked |
|---|---|---|
| `safe` | an arrival was emitted; no expiry before its deadline; an event in time never expires; a wait its own timer woke expires, whatever lands late; a finished round answered every wait | ✅ TLC, complete state space, both engines |
| `answersEveryWait` | under fairness every wait is answered | ✅ TLC, both engines |
| `neverSuspendsPastDeadline` | the barrier never parks on a deadline already past, so a branch spares the reference's extra claim | ✅ TLC, Absurd |

Teeth: `wokenFirst=false` (re-arm in branch order) lets a sibling's next park overwrite the
deadline's wake, and a late event then answers `Arrived`; `wakeGuard=false` (a branch decides a
wait its own deadline woke) and `branchPeeks=true` (a branch takes any stored event) do the same
without a sibling; `plainRearm=true` leaves a wait no event answers
parked for good. The first was found by review and then by the checker, once a branch waited
twice: a model with one wait per branch passed it.

## Run

Toolchain: **pinned per-machine via `just formal-setup`** (idempotent; nothing global) —
see `infra/formal/PIN.txt` for the co-versioning record and the supply-chain procedure.
Quint 0.32.0 installs into `infra/formal/node_modules` by `npm ci --ignore-scripts`
(lockfile sha512 integrity); `verify` auto-fetches **Apalache 0.56.1** (symbolic
checker → SMT/Z3; needs a JDK ≥ 17) into `~/.quint/`, and both `formal-setup` and
`formal-verify` refuse to run it unless `apalache.jar` matches the PIN's sha256
(recorded from two independent fetches on two machines, 2026-06-20 and 2026-07-04).

```sh
just formal-setup    # install + hash-verify the pinned toolchain on this machine
just formal          # fast gate: lake build + quint typecheck (seconds)
just formal-image    # build the sandbox image once per device (hash-gated build)
just formal-verify   # every registered entry, sandboxed by default: --network=none,
                     #   read-only /spec, tmpfs workdir; entries run side by side, as many
                     #   as available memory and cores allow or FORMAL_JOBS, each container
                     #   held to FORMAL_MEMORY (default 3g)
just formal-verify-host   # bare-metal fallback (no Podman; run-time hash guard)
just formal-verify-slow   # the checks too slow for every run, sandboxed
```

**The registered checks live in ONE place — `scripts/formal_checks.sh`** — which both the
sandboxed gate and the host fallback source; the few too slow for every run live in
`scripts/formal_checks_slow.sh`, which either gate runs with `FORMAL_REGISTRY` naming it. Read that file for the current list; do not
re-list them here, because a second list is a list that drifts: two hand-lists let the host
fallback run a subset and still print a green line a reader takes as equivalent to the
sandboxed run.

Three kinds of entry, all enforced:

| kind | must |
|---|---|
| `FORMAL_CHECKS` | pass |
| `FORMAL_EXPECT_VIOLATION` | **fail with a counterexample**: a `nonVacuityWitness` proving `fairness` satisfiable, a `never<Kind>` proving a state reachable, or a strongest reading of a document and the run that breaks it |
| `FORMAL_TEETH` | **fail with a counterexample**: a design toggle flipped to its known-buggy value must still produce it |

A run that exits non-zero without quint's counterexample line fails the gate, since an unknown
name or a model that does not parse exits non-zero too. Every model registers at least one
`FORMAL_CHECKS` entry and one run that reaches its states, which `tests/test_formal_registry.py`
holds.

Every guard and tooth is registered there, so each one runs; together they cost ~27 s.

(`quint run effective.qnt --invariant=ledgerNodup --max-steps=12` — the random
simulator — needs the rust-evaluator, fetched on first `run`; deliberately unpinned
until a gate uses it, per PIN.txt.)

`/_apalache-out` (run output) is gitignored.

## Imported Lean assumptions

`gather.qnt` names the pure facts it takes as given from Lean rather than re-deriving
them (`assume T2_determinism`, `assume T3_appendOnly`, `assume L15_gatherNamingInjective`),
each citing its Lean theorem + axiom footprint and stating how the model relies on it.
This makes the division of labor auditable: Quint explores reachability; Lean owns the
algebra. (`ledgerNodup` is the model-side reflection of T3.)

## Next (the ladder, climbing)

- **Nested gather:** `branchSpecs` containing `Gather` (the `Gather => all { false }`
  branch arm becomes reachable) — exercises the cross-gather keying L1.4/L1.5 owns.
- **Nested gather**, continued: with the join modeled, a branch that itself contains
  `Gather` becomes the real test of cross-gather keying (and needs per-branch/strong
  fairness for liveness — aggregate weakFair only sufficed because branches were finite
  and non-nested).
- *(done)* ~~the gather **join**~~ — `stepMain` is gated while a gather is active and
  `joinGather` fires once branches drain, so main's continuation waits (§2.4). The only
  remaining §2.4 simplification is the **completion-order** (not index-order) ledger,
  kept deliberately — ordering/replay-stability is Lean's via T2.

## Out of scope: a mechanical model↔code conformance harness

A harness replaying spec-generated traces against the real handler (Quint Connect, or
a Python analogue) is **out of scope**. Closing the model→code gap *formally* is a
regress — you'd formalize the implementation, then justify *that* against the code, and
so on (not turtles all the way down, but we have turtles). For a formalization serving
a real product, that correspondence is held — appropriately — by the existing
recording/replay + crash-at-every-op tests *and* adversarial agent/HITL review
by **agency** rather than a formal harness.
