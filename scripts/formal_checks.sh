# The REGISTERED formal checks: the single source of truth for both gates.
#
# Sourced by `scripts/formal_verify_container.sh` (the sandboxed default) and
# `scripts/formal_verify.sh` (the no-Podman host fallback), so the two run the same list.
#
# Each script supplies its own `run_check` / `run_expect_violation` / `run_tooth`; the LIST
# lives here, so a check added to one gate is in the other by construction.

# A check that must break counts only when quint reports the counterexample: a name it cannot
# resolve, or a model that does not parse, also exits non-zero. Matched without its `[violation]`
# tag, which a forced-color terminal wraps in escape codes. On TLC the line also follows a
# violated `assume`, so a tooth's edit must leave the model's assumptions alone.
FORMAL_COUNTEREXAMPLE='Found an issue'

# Checks that must PASS. One quint invocation each, argv-style.
FORMAL_CHECKS=(
    # The agent firm's shared cap: two claims on one entitlement post at most it, over the
    # complete state graph, at the paper's figures and at another entitlement.
    "verify sla_cap.qnt --main=sla_cap_paper --invariant=capHolds --backend=tlc"
    "verify sla_cap.qnt --main=sla_cap_seven --invariant=capHolds --backend=tlc"
    "verify effective.qnt --invariant=ledgerNodup --backend=tlc --max-steps=14"
    "verify gather.qnt --invariant=total --backend=tlc --max-steps=16"
    "verify gather.qnt --invariant=awaitHonored --max-steps=16 --backend=tlc"
    # noDeadlock on the explicit-state backend: the model is finite and tiny (54 states,
    # diameter 12), so TLC enumerates it COMPLETELY in ~4 s. The verdict is unbounded, and
    # strictly stronger than Apalache's bounded-14, which took ~170 s in the SMT encoding of
    # the invariant.
    "verify gather.qnt --invariant=noDeadlock --max-steps=14 --backend=tlc"
    "verify gather.qnt --temporal=liveness --max-steps=14 --backend=tlc"
    # Budget accrual: Model B (per-branch fold) is confluent operationally, the cross-check
    # of Lean's Effective.Budget.operational_run_eq_executedB (which proves it for ALL
    # schedules).
    "verify budget_confluence.qnt --invariant=confluent --backend=tlc --max-steps=8"
    # The govern park protocol: park -> request ->
    # deliver -> resume -> worker-death, covering BOTH gates through the shared transition.
    "verify govern_park.qnt --invariant=safe --backend=tlc --max-steps=12"
    "verify govern_park.qnt --temporal=liveness --max-steps=10 --backend=tlc"
    # A bounded wait in a gather branch answers as the reference does, on both engines, and the
    # clock ends every wait. TLC enumerates the whole graph, so each verdict is unbounded.
    "verify branch_bounded_wait.qnt --main=absurd --invariant=safe --backend=tlc"
    "verify branch_bounded_wait.qnt --main=sqlite --invariant=safe --backend=tlc"
    "verify branch_bounded_wait.qnt --main=absurd --temporal=answersEveryWait --backend=tlc"
    "verify branch_bounded_wait.qnt --main=sqlite --temporal=answersEveryWait --backend=tlc"
    # A branch decides a deadline already past itself, so the barrier never parks on one: the
    # reference's extra claim for such a wait is spared inside a gather.
    "verify branch_bounded_wait.qnt --main=absurd --invariant=neverSuspendsPastDeadline --backend=tlc"
    # Race and quorum: the choice, the flag and one global crash. TLC enumerates the
    # whole graph, so each verdict is unbounded.
    "verify race.qnt --main=race_all --invariant=safe --max-steps=40 --backend=tlc"
    "verify race.qnt --main=race_k0 --temporal=liveness --max-steps=40 --backend=tlc"
    "verify race.qnt --main=race_k1 --temporal=liveness --max-steps=40 --backend=tlc"
    "verify race.qnt --main=race_k2 --temporal=liveness --max-steps=40 --backend=tlc"
    "verify race.qnt --main=race_k3 --temporal=liveness --max-steps=40 --backend=tlc"
    # Retries: each tape read's outcome is the environment's, among its transition-table rows.
    "verify retry.qnt --invariant=safe --max-steps=30 --backend=tlc"
    # A race's branch errors across task retries, in two orders and both readers.
    "verify race_errors.qnt --invariant=safe --max-steps=40 --backend=tlc"
    # A settlement's apply and its undo across two attempts and two rounds: the claim fences a
    # stale call, the count keeps a shared match, and a round waits for the earlier one's ending.
    "verify erp_claim.qnt --invariant=booksAreTheDecision --max-steps=30 --backend=tlc"
    "verify erp_claim.qnt --invariant=liveClaimHasMatch --max-steps=30 --backend=tlc"
    "verify erp_claim.qnt --invariant=noRoundBeforeEnded --max-steps=30 --backend=tlc"
    "verify erp_claim.qnt --invariant=creditedOnce --max-steps=30 --backend=tlc"
    "verify erp_claim.qnt --invariant=endingsAreTheDecision --max-steps=30 --backend=tlc"
    # An approval licenses what a settlement sends, across crashes, deploys, two workers and two
    # rounds. TLC enumerates the whole graph (diameter 32), so each verdict is unbounded.
    "verify plan_license.qnt --invariant=licensed --max-steps=40 --backend=tlc"
    "verify plan_license.qnt --invariant=approvedByAnother --max-steps=40 --backend=tlc"
    # Who runs a claim's work in settle_cash. TLC exhausts this finite model, three invocations
    # under one executor's name and at most two crashes, within the steps given.
    "verify cash_ownership.qnt --invariant=ownedWork --max-steps=24 --backend=tlc"
    "verify cash_ownership.qnt --invariant=holderNotRefused --max-steps=24 --backend=tlc"
    "verify cash_ownership.qnt --invariant=neverLateLanded --max-steps=24 --backend=tlc"
    # A write-off across its collector's death, the dead collector's late ERP calls, a later
    # episode's collector and a settlement's credit. TLC exhausts the model within the steps.
    # Lean proves its safety for any number of deaths; here TLC checks `safe` and the Lean
    # invariant's clauses with one death. `scripts/formal_checks_slow.sh` checks two.
    "verify write_off.qnt --main=write_off_one --invariant=safeAndInv --max-steps=200 --backend=tlc"
    "verify write_off.qnt --main=write_off_one --temporal=liveness --max-steps=200 --backend=tlc"
)

# Checks on the UNMODIFIED models that must VIOLATE.
#
# | kind                  | what the counterexample proves                                   |
# |-----------------------|------------------------------------------------------------------|
# | `nonVacuityWitness`   | a fair run terminates, so `fairness` is satisfiable and each     |
# |                       | `liveness` check above is not hollow                             |
# | `never<Kind>`         | the state the invariants quantify over is reachable              |
# | a strongest reading   | a property a document could be read to claim, and the run that   |
# |                       | breaks it                                                        |
FORMAL_EXPECT_VIOLATION=(
    "branch_bounded_wait.qnt|--main=absurd --invariant=neverTimerWoke --backend=tlc|a deadline wakes a parked run"
    "branch_bounded_wait.qnt|--main=absurd --invariant=neverLateEvent --backend=tlc|an event lands after its deadline"
    "branch_bounded_wait.qnt|--main=absurd --invariant=neverArrived --backend=tlc|a branch's wait arrives"
    "branch_bounded_wait.qnt|--main=absurd --invariant=neverExpired --backend=tlc|a branch's wait expires"
    "branch_bounded_wait.qnt|--main=absurd --invariant=neverDone --backend=tlc|a round answers every wait"
    "sla_cap.qnt|--main=sla_cap_paper --invariant=neverStale --backend=tlc|a claim finds its revision held and retries"
    "sla_cap.qnt|--main=sla_cap_paper --invariant=neverBothDone --backend=tlc|both claims run to an end"
    "sla_cap.qnt|--main=sla_cap_seven --invariant=neverStale --backend=tlc|a claim on another entitlement retries"
    "sla_cap.qnt|--main=sla_cap_seven --invariant=neverBothDone --backend=tlc|both claims on another entitlement end"
    "effective.qnt|--invariant=neverFinished --max-steps=14 --backend=tlc|a workflow runs to its end"
    "budget_confluence.qnt|--invariant=neverAtTerminal --max-steps=8 --backend=tlc|a schedule drains every branch"
    "gather.qnt|--temporal=nonVacuityWitness --max-steps=14 --backend=tlc|gather fairness is satisfiable"
    "gather.qnt|--invariant=neverParked --max-steps=16 --backend=tlc|a head parks on an undelivered event"
    "govern_park.qnt|--temporal=nonVacuityWitness --max-steps=10 --backend=tlc|govern fairness is satisfiable"
    "race.qnt|--main=race_all --temporal=nonVacuityWitness --max-steps=40 --backend=tlc|race fairness is satisfiable"
    # Each choice kind is reachable, so no invariant above holds by never seeing one.
    "race.qnt|--main=race_all --invariant=neverWinners --max-steps=40 --backend=tlc|a race can choose winners"
    "race.qnt|--main=race_all --invariant=neverImpossible --max-steps=40 --backend=tlc|a race can answer impossible"
    "race.qnt|--main=race_all --invariant=neverTimeout --max-steps=40 --backend=tlc|a race can time out"
    "race.qnt|--main=race_all --invariant=neverZeroReturns --max-steps=40 --backend=tlc|a race for zero returns"
    "race.qnt|--main=race_all --invariant=neverFullQuorumReturns --max-steps=40 --backend=tlc|a quorum of every branch returns"
    # The race's strongest reading, and what breaks it: a loser never reruns an op that a crash
    # interrupted after the choice, so the op has no result and its ledger row no checkpoint.
    "race.qnt|--main=race_all --invariant=everyAdmittedRecordedAtBarrier --max-steps=40 --backend=tlc|a crash loses a loser's admitted op"
    "race.qnt|--main=race_all --invariant=everyRowHasItsCheckpoint --max-steps=40 --backend=tlc|a loser's row keeps no checkpoint"
    "retry.qnt|--invariant=neverFailedEarly --max-steps=30 --backend=tlc|a task can fail early"
    "retry.qnt|--invariant=neverDone --max-steps=30 --backend=tlc|a task can complete"
    "retry.qnt|--invariant=neverExhausted --max-steps=30 --backend=tlc|a task can spend every attempt"
    "retry.qnt|--invariant=neverRetriedAfterWorld --max-steps=30 --backend=tlc|a store error can be retried"
    "race_errors.qnt|--invariant=neverBothEnded --max-steps=40 --backend=tlc|both orders run to an end"
    "race_errors.qnt|--invariant=neverImpossible --max-steps=40 --backend=tlc|a race can answer impossible"
    "race_errors.qnt|--invariant=neverTaskFailed --max-steps=40 --backend=tlc|a task can spend every attempt"
    "race_errors.qnt|--invariant=neverAnsweredOnRetry --max-steps=40 --backend=tlc|a retry can answer"
    "race_errors.qnt|--invariant=neverRaisedEnding --max-steps=40 --backend=tlc|a loser can end raised"
    "race_errors.qnt|--invariant=neverStoppedEnding --max-steps=40 --backend=tlc|a loser can end stopped"
    # The race's strongest readings: the order can move the answering attempt and a loser's ending.
    "race_errors.qnt|--invariant=sameAnsweringAttempt --max-steps=40 --backend=tlc|the order moves the attempt that answers"
    "race_errors.qnt|--invariant=sameEndings --max-steps=40 --backend=tlc|the order moves a loser's ending"
    "erp_claim.qnt|--invariant=neverStaleLanded --max-steps=30 --backend=tlc|a stale attempt's call reaches the ERP"
    "erp_claim.qnt|--invariant=neverCompensated --max-steps=30 --backend=tlc|a compensation removes the match"
    "erp_claim.qnt|--invariant=neverForeignUndone --max-steps=30 --backend=tlc|a compensation removes the match a person made"
    "erp_claim.qnt|--invariant=neverSecondRound --max-steps=30 --backend=tlc|a second round opens and settles"
    "erp_claim.qnt|--invariant=neverContinued --max-steps=30 --backend=tlc|a round that ended unlanded is continued"
    "erp_claim.qnt|--invariant=neverLateRefused --max-steps=30 --backend=tlc|a superseded attempt's ending row is delivered and refused"
    "plan_license.qnt|--invariant=neverSent --max-steps=40 --backend=tlc|a settlement sends a leg"
    "plan_license.qnt|--invariant=neverCompensated --max-steps=40 --backend=tlc|a rejected leg is compensated"
    "plan_license.qnt|--invariant=neverRefusedOnReplay --max-steps=40 --backend=tlc|a restart under a changed plan is refused at the gate"
    "plan_license.qnt|--invariant=neverReplanned --max-steps=40 --backend=tlc|a continuation under a changed plan is refused"
    "plan_license.qnt|--invariant=neverContinuedLanded --max-steps=40 --backend=tlc|a continuation lands"
    "plan_license.qnt|--invariant=neverSecondRoundSent --max-steps=40 --backend=tlc|a second round sends a leg"
    "plan_license.qnt|--invariant=neverSuperseded --max-steps=40 --backend=tlc|a worker finds its round claimed"
    "plan_license.qnt|--invariant=neverRefusedAtClaim --max-steps=40 --backend=tlc|a restart that finds the case clean is refused at its own claim"
    "plan_license.qnt|--invariant=neverCleanSent --max-steps=40 --backend=tlc|a clean plan claimed first is sent"
    "cash_ownership.qnt|--invariant=neverInFlight --max-steps=24 --backend=tlc|a claimant finds an attempt another holds"
    "cash_ownership.qnt|--invariant=neverHeldPosting --max-steps=24 --backend=tlc|a claimant finds the generation another holds"
    "cash_ownership.qnt|--invariant=neverAllWorked --max-steps=24 --backend=tlc|every claim's work runs"
    "cash_ownership.qnt|--invariant=neverResumedAttempt --max-steps=24 --backend=tlc|a retry runs the attempt it held at its crash"
    "cash_ownership.qnt|--invariant=neverResumedSuccessor --max-steps=24 --backend=tlc|a retry spawns the successor it held at its crash"
    "cash_ownership.qnt|--invariant=neverResumedGeneration --max-steps=24 --backend=tlc|a retry posts the generation it held at its crash"
    "cash_ownership.qnt|--invariant=neverLateRefused --max-steps=24 --backend=tlc|a crashed invocation's work is delivered and refused"
    "write_off.qnt|--main=write_off_all --invariant=neverWrittenOff --max-steps=200 --backend=tlc|a write-off is kept"
    "write_off.qnt|--main=write_off_all --invariant=neverUnpostedAfterWriteOff --max-steps=200 --backend=tlc|a credit's attempt finds its obligation written off"
    "write_off.qnt|--main=write_off_all --invariant=neverTookBack --max-steps=200 --backend=tlc|a successor finds a posted memo another collector left to take back"
    "write_off.qnt|--main=write_off_all --invariant=neverLate --max-steps=200 --backend=tlc|a dead collector's ERP call lands late"
    "write_off.qnt|--main=write_off_all --invariant=neverLateLedger --max-steps=200 --backend=tlc|a dead collector's ledger write lands late"
    "write_off.qnt|--main=write_off_all --invariant=neverSuperseded --max-steps=200 --backend=tlc|a collector of an older episode stops at a reopened obligation"
    "write_off.qnt|--main=write_off_all --invariant=neverStrandedMemo --max-steps=200 --backend=tlc|a posted memo the ERP will not take back stands under a breached head"
)

# TEETH: flip a model's design toggle to the KNOWN-BUGGY value and assert the checker finds
# the counterexample. A committed guard, so drift that breaks a counterexample fails loudly;
# each of these reproduces a bug the project actually hit or deliberately rejected.
# Format: file | sed-from | sed-to | args | what must break
FORMAL_TEETH=(
    # The run holds one wake: re-armed in branch order, a sibling's next wait parks over the
    # deadline's wake, and a late event answers a wait its timer ended. Found once a branch waits
    # twice, as the review's reproduction did (tests/test_conformance.py).
    "branch_bounded_wait.qnt|wokenFirst: bool = true|wokenFirst: bool = false|--main=absurd --invariant=timerWakeExpires --backend=tlc|a sibling's park must not overwrite a deadline's wake"
    "branch_bounded_wait.qnt|wokenFirst: bool = true|wokenFirst: bool = false|--main=sqlite --invariant=timerWakeExpires --backend=tlc|a sibling's park must not overwrite a deadline's wake on SQLite"
    "branch_bounded_wait.qnt|branchPeeks: bool = false|branchPeeks: bool = true|--main=absurd --invariant=timerWakeExpires --backend=tlc|a branch that decides from the store answers a timed-out wait with a late event"
    "branch_bounded_wait.qnt|wakeGuard: bool = true|wakeGuard: bool = false|--main=absurd --invariant=timerWakeExpires --backend=tlc|a branch that decides a wait its own deadline woke answers it with a late event"
    "branch_bounded_wait.qnt|wakeGuard: bool = true|wakeGuard: bool = false|--main=sqlite --invariant=timerWakeExpires --backend=tlc|a branch that decides a wait its own deadline woke answers it with a late event on SQLite"
    "branch_bounded_wait.qnt|plainRearm: bool = false|plainRearm: bool = true|--main=absurd --temporal=answersEveryWait --backend=tlc|a re-arm without its deadline leaves a wait no event answers parked for good"
    # Without the claim on a credit's revision, two claims post above the entitlement: the
    # counterexample `formal/quint/sla_cap_unguarded.trace.txt` holds, replayed on the code by
    # tests/test_agentfirm_cap_schedules.py.
    "sla_cap.qnt|design = { atomic: true }|design = { atomic: false }|--main=sla_cap_paper --invariant=capHolds --backend=tlc|two claims post above the entitlement without the guard"
    "sla_cap.qnt|design = { atomic: true }|design = { atomic: false }|--main=sla_cap_seven --invariant=capHolds --backend=tlc|two claims post above another entitlement without the guard"
    # The shared-meter design MUST violate confluence: the machine-checked "the lock is not
    # enough". Lean's shared_gate_order_dependent is the kernel-checked sibling.
    "budget_confluence.qnt|sharedMeter: bool = false|sharedMeter: bool = true|--invariant=confluent --max-steps=8 --backend=tlc|Model S must violate confluence"
    # An in-process park name breaks the re-bind-by-name mechanism across worker death: a
    # revived worker awaits a name whose answer was already consumed (the stale-approval
    # failure).
    "govern_park.qnt|durableName: bool = true|durableName: bool = false|--invariant=awaitingMatchesPass --max-steps=12 --backend=tlc|an ephemeral park name must strand a resolution"
    # A handler with no rule for await-in-branch: the suspend-in-gather hole.
    "gather.qnt|handlerFixed: bool = true|handlerFixed: bool = false|--invariant=total --max-steps=16 --backend=tlc|the suspend-in-gather hole must break totality"
    "gather.qnt|handlerFixed: bool = true|handlerFixed: bool = false|--invariant=noDeadlock --max-steps=14 --backend=tlc|the suspend-in-gather hole must deadlock"
    "gather.qnt|handlerFixed: bool = true|handlerFixed: bool = false|--temporal=liveness --max-steps=14 --backend=tlc|the suspend-in-gather hole must stall even under fairness"
    # Dropping the ledger append guard must produce a duplicate event id.
    "effective.qnt|buggyLedger: bool = false|buggyLedger: bool = true|--invariant=ledgerNodup --max-steps=14 --backend=tlc|an unguarded append must duplicate an event id"
    # The race's rejected designs. A flag published before the choice is saved stops a branch
    # that a re-run after a crash then records as the winner.
    "race.qnt|flagBeforeChoice: bool = false|flagBeforeChoice: bool = true|--main=race_all --invariant=everyStopHasItsChoice --max-steps=40 --backend=tlc|a flag before the choice must stop a loser for an unsaved choice"
    "race.qnt|flagBeforeChoice: bool = false|flagBeforeChoice: bool = true|--main=race_all --invariant=noWinnerWasStopped --max-steps=40 --backend=tlc|a flag before the choice must let a crash crown a stopped branch"
    "race.qnt|lateFlagCheck: bool = false|lateFlagCheck: bool = true|--main=race_all --invariant=noAdmitAfterFlag --max-steps=40 --backend=tlc|a loser that skips the flag must admit under it"
    "race.qnt|abandonAdmitted: bool = false|abandonAdmitted: bool = true|--main=race_all --invariant=admittedRecordedAtBarrier --max-steps=40 --backend=tlc|a loser dropping its admitted op must leave it unrecorded"
    "race.qnt|deadlineFromRestart: bool = false|deadlineFromRestart: bool = true|--main=race_all --invariant=deadlineNotExtended --max-steps=40 --backend=tlc|a deadline taken at restart must move later"
    "race.qnt|innerIgnoresFlag: bool = false|innerIgnoresFlag: bool = true|--main=race_all --invariant=noInnerChoiceAfterOuterFlag --max-steps=40 --backend=tlc|an inner race deaf to the flag must choose under it"
    "race.qnt|recoveryDrivesBeforeChoice: bool = false|recoveryDrivesBeforeChoice: bool = true|--main=race_all --invariant=noAdmitAfterFlag --max-steps=40 --backend=tlc|recovery driving a loser before the flag must admit under a published flag"
    "race.qnt|choiceInMemory: bool = false|choiceInMemory: bool = true|--main=race_all --invariant=choiceStable --max-steps=40 --backend=tlc|a choice held in memory must change across a crash"
    "race.qnt|else unresolved == Set() and eligible.size() < d.k|else eligible.size() + unresolved.size() < d.k|--main=race_all --invariant=impossibleOnlyWhenHopeless --max-steps=40 --backend=tlc|impossible before every branch ends must answer with a branch unresolved"
    "race.qnt|impossibleFromOutcomes: bool = false|impossibleFromOutcomes: bool = true|--main=race_all --invariant=impossibleOnlyWhenHopeless --max-steps=40 --backend=tlc|impossible from unseen outcomes must answer while hope remains"
    "race.qnt|tieIsInTime: bool = false|tieIsInTime: bool = true|--main=race_all --invariant=winnersBeforeDeadline --max-steps=40 --backend=tlc|a completion at the deadline must not win"
    "race.qnt|returnBeforeQuiescent: bool = false|returnBeforeQuiescent: bool = true|--main=race_all --invariant=returnsQuiescent --max-steps=40 --backend=tlc|a return before quiescence must leave a loser live"
    "race.qnt|zeroStartsBranches: bool = false|zeroStartsBranches: bool = true|--main=race_all --invariant=zeroStartsNothing --max-steps=40 --backend=tlc|a race for zero that starts a branch must admit an op"
    "race.qnt|earlyTimeout: bool = false|earlyTimeout: bool = true|--main=race_all --invariant=timeoutOnlyAtDeadline --max-steps=40 --backend=tlc|a timeout before the deadline must be saved early"
    # The retry rule's discarded designs, and what each fails early or spends.
    "retry.qnt|noFutileRule: bool = false|noFutileRule: bool = true|--invariant=noFutileAttemptBurned --max-steps=30 --backend=tlc|a retry with no futile rule must follow a replayed error"
    "retry.qnt|staticWalkMark: bool = false|staticWalkMark: bool = true|--invariant=noRecoverableTaskFailedEarly --max-steps=30 --backend=tlc|a mark that ignores substrate reads must fail a recoverable task"
    "retry.qnt|compareSignatures: bool = false|compareSignatures: bool = true|--invariant=noRecoverableTaskFailedEarly --max-steps=30 --backend=tlc|two attempts raising alike must not fail a recoverable task"
    "retry.qnt|storeErrorsUncounted: bool = false|storeErrorsUncounted: bool = true|--invariant=noRecoverableTaskFailedEarly --max-steps=30 --backend=tlc|an uncounted store error must fail a recoverable task"
    "retry.qnt|raceClockUncounted: bool = false|raceClockUncounted: bool = true|--invariant=noRecoverableTaskFailedEarly --max-steps=30 --backend=tlc|an uncounted race clock must fail a recoverable task"
    "retry.qnt|wakeRaceUncounted: bool = false|wakeRaceUncounted: bool = true|--invariant=noRecoverableTaskFailedEarly --max-steps=30 --backend=tlc|an uncounted wake race must fail a recoverable task"
    "retry.qnt|thunkErrorCounted: bool = false|thunkErrorCounted: bool = true|--invariant=countIsTheSubstrates --max-steps=30 --backend=tlc|a thunk's error counted as a store read must break the count"
    "retry.qnt|successfulThunkUncounted: bool = false|successfulThunkUncounted: bool = true|--invariant=noRecoverableTaskFailedEarly --max-steps=30 --backend=tlc|a fresh thunk left uncounted must fail a recoverable task"
    # The race's discarded rules for a branch error.
    "race_errors.qnt|earlierRule: bool = false|earlierRule: bool = true|--invariant=orderIndependent --max-steps=40 --backend=tlc|an error failing the race at once must let the order move the choice"
    "race_errors.qnt|earlierRule: bool = false|earlierRule: bool = true|--invariant=aSucceedingBranchWins --max-steps=40 --backend=tlc|an error failing the race at once must fail a task a branch would win"
    "race_errors.qnt|impossibleAtOnce: bool = false|impossibleAtOnce: bool = true|--invariant=orderIndependent --max-steps=40 --backend=tlc|impossible before every branch ends must let the order decide whether the task answers"
    "race_errors.qnt|impossibleAtOnce: bool = false|impossibleAtOnce: bool = true|--invariant=impossibleOnlyOnceEveryBranchEnded --max-steps=40 --backend=tlc|impossible at once must save the choice while a branch runs"
    "race_errors.qnt|clearableIsEnding: bool = false|clearableIsEnding: bool = true|--invariant=noClearableErrorIsAnEnding --max-steps=40 --backend=tlc|a clearable error after the choice must become an ending"
    # The claim model's rejected designs: an ERP with no claim, an unapply that ignores the other
    # live claims, a round that opens before the earlier one ends, and an unlanded round that a
    # new round replaces. Overlapping rounds are what make the count necessary.
    "erp_claim.qnt|claimed: true, counted: true|claimed: false, counted: false|--invariant=booksAreTheDecision --max-steps=30 --backend=tlc|an ERP with no claim must let a stale apply land after its undo"
    "erp_claim.qnt|counted: true, waits: true|counted: false, waits: false|--invariant=liveClaimHasMatch --max-steps=30 --backend=tlc|an uncounted unapply must remove a match an overlapping round holds"
    "erp_claim.qnt|counted: true, waits: true, continues: true|counted: false, waits: true, continues: false|--invariant=liveClaimHasMatch --max-steps=30 --backend=tlc|an uncounted unapply must remove a match the round after an unlanded one holds"
    "erp_claim.qnt|waits: true|waits: false|--invariant=noRoundBeforeEnded --max-steps=30 --backend=tlc|a round that does not wait must open before the earlier ends"
    "erp_claim.qnt|waits: true|waits: false|--invariant=creditedOnce --max-steps=30 --backend=tlc|a round that does not wait must credit a completed case again"
    "erp_claim.qnt|continues: true|continues: false|--invariant=creditedOnce --max-steps=30 --backend=tlc|a new round after an unlanded one must credit the case again"
    # The rejected designs for plan-licensed dispatch, each sending a leg its approval did not name.
    "plan_license.qnt|bindRuling: true|bindRuling: false|--invariant=licensed --max-steps=40 --backend=tlc|a gate ignoring the plan a ruling names must send another plan"
    "plan_license.qnt|checkContinuation: true|checkContinuation: false|--invariant=licensed --max-steps=40 --backend=tlc|a continuation that compares no plan must send a changed reminder"
    "plan_license.qnt|executorFromPlan: true|executorFromPlan: false|--invariant=licensed --max-steps=40 --backend=tlc|an executor mapping arguments outside the plan must send what was not approved"
    "plan_license.qnt|checkClaimedPlan: true|checkClaimedPlan: false|--invariant=licensed --max-steps=40 --backend=tlc|a claim that compares no plan must let a clean plan run under an approved round"
    # A claim's holder named by the executor rather than the invocation's token.
    "cash_ownership.qnt|attemptByToken: true|attemptByToken: false|--invariant=ownedWork --max-steps=24 --backend=tlc|an executor comparison must admit a non-holder to the attempt's work"
    "cash_ownership.qnt|generationByToken: true|generationByToken: false|--invariant=ownedWork --max-steps=24 --backend=tlc|an executor comparison must admit a non-holder to the generation's posting"
    "cash_ownership.qnt|successorByToken: true|successorByToken: false|--invariant=ownedWork --max-steps=24 --backend=tlc|an executor comparison must admit a non-holder to the successor's spawn"
    # Without the engine's ledger fence, late work lands; the ownership properties hold anyway, and
    # a superseded attempt's ending can claim the shared key before its successor's.
    "cash_ownership.qnt|fenced: true|fenced: false|--invariant=neverLateLanded --max-steps=24 --backend=tlc|an unfenced ledger must let a crashed invocation's work land late"
    "erp_claim.qnt|fenced: true|fenced: false|--invariant=endingsAreTheDecision --max-steps=30 --backend=tlc|an unfenced ledger must let a superseded attempt's ending claim the key before its successor's"
    # Each rule of the write-off's recovery, against the property it keeps.
    "write_off.qnt|claimOnHead: true|claimOnHead: false|--main=write_off_all --invariant=approvedWriteOffs --max-steps=200 --backend=tlc|a write-off claimed on a moved head must write off a revision no one approved"
    "write_off.qnt|settlementYields: true|settlementYields: false|--main=write_off_all --invariant=writeOffsRecorded --max-steps=200 --backend=tlc|a settlement recording over a write-off in flight must record a forgiven debt as discharged"
    "write_off.qnt|takeBack: true|takeBack: false|--main=write_off_all --invariant=memosAccounted --max-steps=200 --backend=tlc|a successor resuming another's write-off under its keys must leave a late memo standing"
    "write_off.qnt|retireKey: true|retireKey: false|--main=write_off_all --invariant=memosAccounted --max-steps=200 --backend=tlc|a lookup that leaves an unused key open must let a late memo land after it"
    "write_off.qnt|keepOnResidual: true|keepOnResidual: false|--main=write_off_all --invariant=memosAccounted --max-steps=200 --backend=tlc|a write-off kept with its memo left to match must leave the memo unmatched"
    "write_off.qnt|keepOnStatement: true|keepOnStatement: false|--main=write_off_all --invariant=writeOffsRecorded --max-steps=200 --backend=tlc|a write-off kept on a statement still owing must record a written-off debt as owed"
    "write_off.qnt|watchEpisode: true|watchEpisode: false|--main=write_off_none --invariant=withinBound --max-steps=200 --backend=tlc|an older episode's collector working beside the new one's must take back the other's write-offs until the chain runs out of room"
    "write_off.qnt|reclaimFirst: true|reclaimFirst: false|--main=write_off_all --invariant=writtenOffHeld --max-steps=200 --backend=tlc|a successor taking a write-off back on the head as it stands must let a late keep land over the memo it reversed"
)
