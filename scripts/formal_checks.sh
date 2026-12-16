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
#
# A model declares what it claims and what it reaches. `quint verify` checks every `invariant`
# definition of the main module, those it imports unqualified included, unless the entry names its
# own with `--invariant=`. An entry that names them states a property of that instance alone.
# With `--search-observations` it then looks for each `observation` definition, and the gate
# requires each to be reached (`all_observed` below): an observation is a state the invariants
# quantify over, and one never reached would let them hold vacuously. `--observation=X` looks for
# X alone, with no search over the whole graph first, and quint fails unless it is reached.
#
# On TLC every verdict is over the complete state graph, so the entries give no `--max-steps`;
# quint passes it to Apalache only.
FORMAL_CHECKS=(
    # The agent firm's shared cap: two claims on one entitlement post at most it, at the paper's
    # figures and at another entitlement.
    "verify sla_cap.qnt --main=sla_cap_paper --search-observations --backend=tlc"
    "verify sla_cap.qnt --main=sla_cap_seven --search-observations --backend=tlc"
    # A gather round and its barrier: each effect once across parks, refusals and retries, the
    # await honored, the join whole, refusals whole, the wake race free, a park woken by its
    # event, and under fairness every run ends.
    "verify gather.qnt --temporal=liveness --search-observations --backend=tlc"
    # A measured budget under a gather: each branch does what it does alone under its share,
    # and the run's last call is gated by every dollar the round spent, refused or not.
    "verify budget_confluence.qnt --search-observations --backend=tlc"
    # A govern gate's park, absorbed by replay: each grant counted at most once, an approval settling its
    # own op, a rejection standing, no decision stranded, an op run only on decisions on its effect,
    # and under fairness the gate settles.
    "verify govern_park.qnt --temporal=liveness --search-observations --backend=tlc"
    # A bounded wait in a gather branch answers as the reference does, on both engines, and the
    # clock ends every wait. A branch decides a deadline already past itself, so the barrier never
    # parks on one: the engines' extra claim for such a wait is spared inside a gather.
    "verify branch_bounded_wait.qnt --main=branch_bounded_wait --temporal=answersEveryWait --search-observations --backend=tlc"
    # The gate's revocation check, outside a gather and in a branch; in a branch, a revocation
    # emitted after the check's answer is recorded refuses nothing.
    "verify revocation.qnt --main=revocation_seq --search-observations --backend=tlc"
    "verify revocation.qnt --main=revocation_branch --invariant=safe,noLateRefusal --search-observations --backend=tlc"
    # Race and quorum, with one global crash: the choice a race saves, and what it does to its losers
    # whatever it saves.
    "verify race_choice.qnt --temporal=liveness --search-observations --backend=tlc"
    "verify race_stop.qnt --temporal=liveness --search-observations --backend=tlc"
    # Retries: the handler's count of an attempt and the edge's decision, each tape read's outcome
    # the environment's among its transition-table rows, over a refusal, a layer's fallback and a
    # retry that waits.
    "verify retry.qnt --search-observations --backend=tlc"
    # A race's branch errors across task retries, in two orders and both readers.
    "verify race_errors.qnt --search-observations --backend=tlc"
    # A settlement's apply and its undo across two attempts and two rounds: the claim fences a
    # stale call, the count keeps a shared match, and a round waits for the earlier one's ending.
    "verify erp_claim.qnt --search-observations --backend=tlc"
    # An approval licenses what a settlement sends, across crashes, deploys, two workers and two
    # rounds.
    "verify plan_license.qnt --search-observations --backend=tlc"
    # Who runs a claim's work in settle_cash: three invocations under one executor's name and at
    # most two crashes.
    "verify cash_ownership.qnt --search-observations --backend=tlc"
    # A design, for code not yet written: clearing a generation its settlement left open. One
    # generation, and two for what names two; and who may approve a clearing.
    "verify clearing_books.qnt --main=clearing_one --backend=tlc"
    "verify clearing_books.qnt --main=clearing_seen --no-invariant --search-observations --backend=tlc"
    "verify clearing_books.qnt --main=clearing_two --backend=tlc"
    "verify clearing_books.qnt --main=clearing_two --observation=reachedReposted --no-invariant --backend=tlc"
    "verify clearing_authority.qnt --temporal=everyAskEnds --search-observations --backend=tlc"
    # A write-off across its collector's death, the dead collector's late ERP calls, a later
    # episode's collector and a settlement's credit. Lean proves its safety for any number of
    # deaths; here TLC checks `safe`, the Lean invariants' clauses, and liveness with one death, and
    # the safety of the instance with none, whose bound is its own. With two, each observation is
    # looked for on its own, since a search would first explore that large graph whole.
    # `approval list | approval approve -` with two approvers and a cancel on one approval: one
    # decision takes effect, each record says truly whether its own did, and a refused stream
    # decides nothing.
    "verify operating_pipe.qnt --search-observations --backend=tlc"
    "verify write_off.qnt --main=write_off_one --invariant=safeAndInv --temporal=liveness --backend=tlc"
    "verify write_off.qnt --main=write_off_none --invariant=safeAndInv --backend=tlc"
    "verify write_off.qnt --main=write_off_all --observation=reachedWrittenOff --backend=tlc"
    "verify write_off.qnt --main=write_off_all --observation=reachedUnpostedAfterWriteOff --backend=tlc"
    "verify write_off.qnt --main=write_off_all --observation=reachedTookBack --backend=tlc"
    "verify write_off.qnt --main=write_off_all --observation=reachedLate --backend=tlc"
    "verify write_off.qnt --main=write_off_all --observation=reachedLateLedger --backend=tlc"
    "verify write_off.qnt --main=write_off_all --observation=reachedSuperseded --backend=tlc"
    "verify write_off.qnt --main=write_off_all --observation=reachedStrandedMemo --backend=tlc"
    "verify write_off.qnt --main=write_off_all --observation=reachedDenied --backend=tlc"
    "verify write_off.qnt --main=write_off_all --observation=reachedRetired --backend=tlc"
)

# The observations of a `--search-observations` run, each reached. quint lists every one it looked
# for under `Observations:`, as `NAME was observed` or `NAME was not observed`, and exits 0 either
# way; a run with none to look for lists nothing, which fails here too.
all_observed() {
    local listed
    listed=$(sed 's/\x1b\[[0-9;]*m//g' <<< "$1" | grep -E '^[A-Za-z_][A-Za-z0-9_]* was (not )?observed$')
    [[ -n $listed ]] && ! grep -q ' was not observed$' <<< "$listed"
}

# Fair runs that must VIOLATE their `nonVacuityWitness`: a fair run terminates, so `fairness` is
# satisfiable and each `liveness` check above is not hollow. A temporal formula is no state, so
# this witness is no observation. `--no-invariant` leaves the declared invariants out, so the
# counterexample is the witness's.
FORMAL_EXPECT_VIOLATION=(
    "gather.qnt|--temporal=nonVacuityWitness --no-invariant --backend=tlc|gather fairness is satisfiable"
    "govern_park.qnt|--temporal=nonVacuityWitness --no-invariant --backend=tlc|govern fairness is satisfiable"
    "race_choice.qnt|--temporal=nonVacuityWitness --no-invariant --backend=tlc|race fairness is satisfiable"
    "race_stop.qnt|--temporal=nonVacuityWitness --no-invariant --backend=tlc|race fairness is satisfiable"
    "write_off.qnt|--main=write_off_one --temporal=nonVacuityWitness --no-invariant --backend=tlc|the settlement's fairness is satisfiable"
    "clearing_authority.qnt|--temporal=nonVacuityWitness --no-invariant --backend=tlc|clearing fairness is satisfiable"
    "branch_bounded_wait.qnt|--main=branch_bounded_wait --temporal=nonVacuityWitness --no-invariant --backend=tlc|bounded-wait fairness is satisfiable"
)

# TEETH: flip a model's design toggle to the KNOWN-BUGGY value and assert the checker finds
# the counterexample. A committed guard, so drift that breaks a counterexample fails loudly;
# each of these reproduces a bug the project actually hit or deliberately rejected.
# Format: file | sed-from | sed-to | args | what must break
FORMAL_TEETH=(
    # The run holds one wake: re-armed in branch order, a sibling's next wait parks over the
    # deadline's wake, and a late event answers a wait its timer ended. Found once a branch waits
    # twice, as the review's reproduction did (tests/test_conformance.py).
    "branch_bounded_wait.qnt|wokenFirst: bool = true|wokenFirst: bool = false|--main=branch_bounded_wait --invariant=timerWakeExpires --backend=tlc|a sibling's park must not overwrite a deadline's wake"
    "branch_bounded_wait.qnt|branchPeeks: bool = false|branchPeeks: bool = true|--main=branch_bounded_wait --invariant=timerWakeExpires --backend=tlc|a branch that decides from the store answers a timed-out wait with a late event"
    "branch_bounded_wait.qnt|wakeGuard: bool = true|wakeGuard: bool = false|--main=branch_bounded_wait --invariant=timerWakeExpires --backend=tlc|a branch that decides a wait its own deadline woke answers it with a late event"
    "branch_bounded_wait.qnt|plainRearm: bool = false|plainRearm: bool = true|--main=branch_bounded_wait --temporal=answersEveryWait --no-invariant --backend=tlc|a re-arm without its deadline leaves a wait no event answers parked for good"
    "branch_bounded_wait.qnt|eventByPosition: bool = false|eventByPosition: bool = true|--main=branch_bounded_wait --invariant=arrivedMeansEmitted --backend=tlc|a wait's event named without the gather's prefix answers Arrived from its sibling's event"
    "branch_bounded_wait.qnt|wakeUnnamed: bool = false|wakeUnnamed: bool = true|--main=branch_bounded_wait --invariant=neverExpiresEarly --backend=tlc|a barrier that reads that a timer woke the claim, not whose, expires a wait before its deadline"
    "branch_bounded_wait.qnt|deadlineFirst: bool = false|deadlineFirst: bool = true|--main=branch_bounded_wait --invariant=inTimeArrives --backend=tlc|a branch that reads the deadline before the event expires a wait whose event landed in time"
    "branch_bounded_wait.qnt|doneAtBarrier: bool = false|doneAtBarrier: bool = true|--main=branch_bounded_wait --invariant=doneAnswersAll --backend=tlc|a barrier that ends the round where it parks on nothing leaves a later wait of a branch unanswered"
    "branch_bounded_wait.qnt|branchDecides: bool = true|branchDecides: bool = false|--main=branch_bounded_wait --invariant=neverSuspendsPastDeadline --backend=tlc|a branch that leaves every open wait to the barrier parks the run on a deadline already past"
    "revocation.qnt|recorded: true|recorded: false|--main=revocation_branch --invariant=noRunThenRefuse --max-steps=30 --backend=tlc|a branch check left unrecorded must let a replay refuse an op that already ran"
    "revocation.qnt|branchAtOnce: true|branchAtOnce: false|--main=revocation_branch --invariant=branchNeverParks --max-steps=30 --backend=tlc|a branch check that waits as a sequential one must park the round mid-round"
    "revocation.qnt|settleOverwrites: false|settleOverwrites: true|--main=revocation_branch --invariant=neverRunsRevoked --max-steps=30 --backend=tlc|a check that decides again on a replay and overwrites its record refuses an op that already ran"
    "revocation.qnt|settleOverwrites: false|settleOverwrites: true|--main=revocation_branch --invariant=firstAnswerKept --max-steps=30 --backend=tlc|a check that decides again on a replay and overwrites its record answers it differently"
    "revocation.qnt|deadlineFirst: false|deadlineFirst: true|--main=revocation_seq --invariant=revokedFirstNeverRuns --max-steps=30 --backend=tlc|a first call that settles Expired from its past deadline before reading the store runs an op revoked before its check"
    "revocation.qnt|recorded: true|recorded: false|--main=revocation_branch --invariant=noLateRefusal --max-steps=30 --backend=tlc|a branch check left unrecorded lets a revocation emitted after its answer refuse the op"
    # `approval approve`'s rejected designs (formal/quint/operating_pipe.qnt's `design`): a record
    # that reports every decision delivered, a check of the park after delivery, and an engine whose
    # later delivery overwrites the name.
    "operating_pipe.qnt|readBack: true,|readBack: false,|--invariant=oneStands --backend=tlc|two approvers at once must not both report a decision that took effect"
    "operating_pipe.qnt|readBack: true,|readBack: false,|--invariant=recordsTrue --backend=tlc|a record that reports every decision delivered says a discarded decision took effect"
    "operating_pipe.qnt|checkFirst: true,|checkFirst: false,|--invariant=refusedDecidesNothing --backend=tlc|an approver that checks the park after it delivers decides an approval no run waits on"
    "operating_pipe.qnt|firstWriteWins: true|firstWriteWins: false|--invariant=runFollowsTheDecisionThatStood --backend=tlc|a later decision that overwrites the name leaves a run ended by a decision the name no longer holds"
    # Without the claim on a credit's revision, two claims post above the entitlement.
    # `just formal-traces` writes Apalache's counterexample to
    # formal/quint/traces/sla_cap_unguarded.itf.json; tests/test_agentfirm_cap_schedules.py
    # replays it on the code.
    "sla_cap.qnt|design = { atomic: true }|design = { atomic: false }|--main=sla_cap_paper --invariant=capHolds --backend=tlc|two claims post above the entitlement without the guard"
    "sla_cap.qnt|design = { atomic: true }|design = { atomic: false }|--main=sla_cap_seven --invariant=capHolds --backend=tlc|two claims post above another entitlement without the guard"
    # The budget's rejected designs (formal/quint/budget_confluence.qnt's `design`): one meter
    # every branch reads, which Lean's shared_gate_order_dependent shows depends on the order, and
    # a round that raised left out of the run's meter, as a run spawned before branch shares.
    "budget_confluence.qnt|sharedMeter: false, foldRefused: true|sharedMeter: true, foldRefused: true|--invariant=branchesDecideAlone --backend=tlc|a meter every branch reads must make a branch's ops depend on the schedule"
    "budget_confluence.qnt|sharedMeter: false, foldRefused: true|sharedMeter: false, foldRefused: false|--invariant=lastUnderCeiling --backend=tlc|a round's refused spend left unfolded must let the run's last call pass its ceiling"
    # A govern gate's rejected designs (formal/quint/govern_park.qnt's `design`).
    "govern_park.qnt|nameHasPass: true|nameHasPass: false|--invariant=grantsCountedOnce --backend=tlc|a park name without the pass must count one grant twice"
    "govern_park.qnt|nameHasOp: true|nameHasOp: false|--invariant=approvalSettlesItsOwnOp --backend=tlc|a run-wide park name must let one approval settle a later op"
    "govern_park.qnt|routedAnswers: true, refuseDominates: true|routedAnswers: false, refuseDominates: false|--invariant=rejectionStands --backend=tlc|unrouted answers under a park-first combine must run a rejected op"
    "govern_park.qnt|effectChecked: true|effectChecked: false|--invariant=decidedOnItsEffect --backend=tlc|a gate that checks no effect must run an op on a decision made for another"
    "govern_park.qnt|passFromRecord: true|passFromRecord: false|--invariant=noDecisionStranded --backend=tlc|a pass counted in process must strand a decision under its first name"
    # The gather barrier's rejected designs (formal/quint/gather.qnt's toggles).
    "gather.qnt|commitEach: true|commitEach: false|--invariant=effectsOnce --backend=tlc|branch checkpoints held until the join must rerun an effect after a park"
    "gather.qnt|parkEndsBranch: true|parkEndsBranch: false|--invariant=awaitHonored --backend=tlc|a park answered as the await's value must run the step after it early"
    "gather.qnt|onRace: \"repark\"|onRace: \"join\"|--invariant=joinedWhole --backend=tlc|a wake race that joins must pass the gather with a branch unfinished"
    "gather.qnt|refusalsWait: true|refusalsWait: false|--invariant=refusalsWhole --backend=tlc|refusals thrown beside a park must miss a branch's refusal"
    # The fallback on a ctx without `repark` (`GatherWakeRace`); tests/test_gather_replay.py
    # replays the counterexample on both engines with `repark` hidden.
    "gather.qnt|onRace: \"repark\"|onRace: \"retry\"|--invariant=raceSpendsNoAttempt --backend=tlc|a wake race that falls to the retry must spend an attempt"
    "gather.qnt|parkByName: true|parkByName: false|--invariant=noDeadlock --backend=tlc|a park under a name no emit composes must never wake"
    "gather.qnt|parkByName: true|parkByName: false|--temporal=liveness --no-invariant --backend=tlc|a park under a name no emit composes must stall even under fairness"
    # The race's rejected designs. A flag published before the choice is saved stops a branch
    # that a re-run after a crash then records as the winner.
    "race_stop.qnt|flagBeforeChoice: bool = false|flagBeforeChoice: bool = true|--invariant=everyStopHasItsChoice --max-steps=40 --backend=tlc|a flag before the choice must stop a loser for an unsaved choice"
    "race_stop.qnt|flagBeforeChoice: bool = false|flagBeforeChoice: bool = true|--invariant=noWinnerWasStopped --max-steps=40 --backend=tlc|a flag before the choice must let a crash crown a stopped branch"
    "race_stop.qnt|lateFlagCheck: bool = false|lateFlagCheck: bool = true|--invariant=noLoserAdmitsAfterChoice --max-steps=40 --backend=tlc|a loser that skips the flag must admit under it"
    "race_stop.qnt|abandonAdmitted: bool = false|abandonAdmitted: bool = true|--invariant=admittedRecordedAtBarrier --max-steps=40 --backend=tlc|a loser dropping its admitted op must leave it unrecorded"
    "race_choice.qnt|deadlineFromRestart: bool = false|deadlineFromRestart: bool = true|--invariant=deadlineNotExtended --max-steps=40 --backend=tlc|a deadline taken at restart must move later"
    "race_stop.qnt|innerIgnoresFlag: bool = false|innerIgnoresFlag: bool = true|--invariant=noInnerChoiceInALoser --max-steps=40 --backend=tlc|an inner race deaf to the flag must choose under it"
    "race_stop.qnt|recoveryDrivesBeforeChoice: bool = false|recoveryDrivesBeforeChoice: bool = true|--invariant=noLoserAdmitsAfterChoice --max-steps=40 --backend=tlc|recovery driving a loser before the flag must admit after the choice"
    "race_stop.qnt|saveUnsealed: bool = false|saveUnsealed: bool = true|--invariant=noLoserAdmitsAfterChoice --max-steps=40 --backend=tlc|a save before the seal must let a loser admit before its flag"
    "race_stop.qnt|saveUnsealed: bool = false|saveUnsealed: bool = true|--invariant=noInnerChoiceInALoser --max-steps=40 --backend=tlc|a save before the seal must let a loser's inner race choose"
    "race_stop.qnt|launchChoiceRunsBranches: bool = false|launchChoiceRunsBranches: bool = true|--invariant=launchChoiceStartsNothing --max-steps=40 --backend=tlc|branches started after a launch decision must admit an op"
    "race_stop.qnt|innerBeforeLaunch: bool = false|innerBeforeLaunch: bool = true|--invariant=noInnerBeforeLaunch --max-steps=40 --backend=tlc|an inner race before the first read must choose before it"
    "race_choice.qnt|lowestOfAll: bool = false|lowestOfAll: bool = true|--invariant=earlierKept --max-steps=40 --backend=tlc|the lowest successes of every batch read must drop a success an earlier batch read"
    "race_choice.qnt|lowestOfAll: bool = false|lowestOfAll: bool = true|--invariant=earlierThenLeast --max-steps=40 --backend=tlc|the lowest successes of every batch read must choose other than decide"
    "race_choice.qnt|highestOfBatch: bool = false|highestOfBatch: bool = true|--invariant=lowestOfBatch --max-steps=40 --backend=tlc|the highest of the deciding batch must pass over a lower success in it"
    "race_choice.qnt|if (won >= want) \"winners\"|if (won > want) \"winners\"|--invariant=decidedAtFirstChance --max-steps=40 --backend=tlc|a race that waits past the batch that brings enough must decide late"
    "race_choice.qnt|if (won >= want) \"winners\"|if (won >= want and won > 0) \"winners\"|--invariant=decidedAtFirstChance --max-steps=40 --backend=tlc|a race for zero that waits for a success must decide late"
    "race_choice.qnt|everySuccessWins: bool = false|everySuccessWins: bool = true|--invariant=exactlyWanted --max-steps=40 --backend=tlc|every success read winning must choose more than it wants"
    "race_stop.qnt|guardIgnoresFlag: bool = false|guardIgnoresFlag: bool = true|--invariant=noLoserEffectAfterFlag --max-steps=40 --backend=tlc|a guard that does not read the flag must run a loser's effect after it"
    "race_choice.qnt|timeoutFirst: bool = false|timeoutFirst: bool = true|--invariant=shortUnlessWinners --max-steps=40 --backend=tlc|a timeout ahead of the winners must answer timeout with enough in time"
    "race_choice.qnt|choiceInMemory: bool = false|choiceInMemory: bool = true|--invariant=choiceStable --max-steps=40 --backend=tlc|a choice held in memory must change across a crash"
    "race_choice.qnt|else B.exclude(seen).size() == 0|else won + B.exclude(seen).size() < want|--invariant=impossibleOnlyWhenHopeless --max-steps=40 --backend=tlc|impossible before every branch ends must answer with a branch unresolved"
    "race_choice.qnt|impossibleFromOutcomes: bool = false|impossibleFromOutcomes: bool = true|--invariant=impossibleOnlyWhenHopeless --max-steps=40 --backend=tlc|impossible from unseen outcomes must answer while hope remains"
    "race_choice.qnt|tieIsInTime: bool = false|tieIsInTime: bool = true|--invariant=winnersBeforeDeadline --max-steps=40 --backend=tlc|a completion at the deadline must not win"
    "race_stop.qnt|returnBeforeQuiescent: bool = false|returnBeforeQuiescent: bool = true|--invariant=returnsQuiescent --max-steps=40 --backend=tlc|a return before quiescence must leave a loser live"
    "race_stop.qnt|returnBeforeQuiescent: bool = false|returnBeforeQuiescent: bool = true|--invariant=loserSpendReachesMeter --max-steps=40 --backend=tlc|a return before quiescence must leave a loser's checkpoint out of the meter"
    "race_stop.qnt|zeroStartsBranches: bool = false|zeroStartsBranches: bool = true|--invariant=zeroStartsNothing --max-steps=40 --backend=tlc|a race for zero that starts a branch must admit an op"
    "race_choice.qnt|earlyTimeout: bool = false|earlyTimeout: bool = true|--invariant=timeoutOnlyAtDeadline --max-steps=40 --backend=tlc|a timeout before the deadline must be saved early"
    # The retry rule's discarded designs, and what each fails early or spends.
    "retry.qnt|noFutileRule: bool = false|noFutileRule: bool = true|--invariant=noFutileAttemptBurned --max-steps=30 --backend=tlc|a retry with no futile rule must follow a replayed error"
    "retry.qnt|staticWalkMark: bool = false|staticWalkMark: bool = true|--invariant=noRecoverableTaskFailedEarly --max-steps=30 --backend=tlc|a mark that ignores substrate reads must fail a recoverable task"
    "retry.qnt|compareSignatures: bool = false|compareSignatures: bool = true|--invariant=noRecoverableTaskFailedEarly --max-steps=30 --backend=tlc|two attempts raising alike must not fail a recoverable task"
    "retry.qnt|storeErrorsUncounted: bool = false|storeErrorsUncounted: bool = true|--invariant=noRecoverableTaskFailedEarly --max-steps=30 --backend=tlc|an uncounted store error must fail a recoverable task"
    "retry.qnt|raceClockUncounted: bool = false|raceClockUncounted: bool = true|--invariant=noRecoverableTaskFailedEarly --max-steps=30 --backend=tlc|an uncounted race clock must fail a recoverable task"
    "retry.qnt|wakeRaceUncounted: bool = false|wakeRaceUncounted: bool = true|--invariant=noRecoverableTaskFailedEarly --max-steps=30 --backend=tlc|an uncounted wake race must fail a recoverable task"
    "retry.qnt|thunkErrorCounted: bool = false|thunkErrorCounted: bool = true|--invariant=noFutileAttemptBurned --max-steps=30 --backend=tlc|a refusal counted as a store read must retry an error the record raises again"
    "retry.qnt|readMarksItsError: bool = false|readMarksItsError: bool = true|--invariant=noRecoverableTaskFailedEarly --max-steps=30 --backend=tlc|a read that marks only its own error must fail a task a layer answered"
    "retry.qnt|refusalsRetried: bool = false|refusalsRetried: bool = true|--invariant=noFutileAttemptBurned --max-steps=30 --backend=tlc|a refusal retried must be served again"
    "retry.qnt|successfulThunkUncounted: bool = false|successfulThunkUncounted: bool = true|--invariant=noRecoverableTaskFailedEarly --max-steps=30 --backend=tlc|a fresh thunk left uncounted must fail a recoverable task"
    # The race's discarded rules for a branch error.
    "race_errors.qnt|earlierRule: bool = false|earlierRule: bool = true|--invariant=orderIndependent --max-steps=40 --backend=tlc|an error failing the race at once must let the order move the choice"
    "race_errors.qnt|earlierRule: bool = false|earlierRule: bool = true|--invariant=aSucceedingBranchWins --max-steps=40 --backend=tlc|an error failing the race at once must fail a task a branch would win"
    "race_errors.qnt|impossibleAtOnce: bool = false|impossibleAtOnce: bool = true|--invariant=orderIndependent --max-steps=40 --backend=tlc|impossible before every branch ends must let the order decide whether the task answers"
    "race_errors.qnt|impossibleAtOnce: bool = false|impossibleAtOnce: bool = true|--invariant=impossibleOnlyOnceEveryBranchEnded --max-steps=40 --backend=tlc|impossible at once must save the choice while a branch runs"
    "race_errors.qnt|clearableIsEnding: bool = false|clearableIsEnding: bool = true|--invariant=noClearableErrorIsAnEnding --max-steps=40 --backend=tlc|a clearable error after the choice must become an ending"
    "race_errors.qnt|everySuccessWins: bool = false|everySuccessWins: bool = true|--invariant=winnersSucceeded --max-steps=40 --backend=tlc|every success read winning must answer more than k winners"
    "race_errors.qnt|retryableIsLoss: bool = false|retryableIsLoss: bool = true|--invariant=impossibleOnlyWhenHopeless --max-steps=40 --backend=tlc|a retryable error read as a loss must answer impossible where a retry wins"
    # The claim model's rejected designs: an ERP with no claim, an unapply that ignores the other
    # live claims, a round that opens before the earlier one ends, and an unlanded round that a
    # new round replaces. Overlapping rounds are what make the count necessary.
    "erp_claim.qnt|claimed: true, counted: true|claimed: false, counted: false|--invariant=booksAreTheDecision --max-steps=30 --backend=tlc|an ERP with no claim must let a stale apply land after its undo"
    "erp_claim.qnt|counted: true, waits: true|counted: false, waits: false|--invariant=liveClaimHasMatch --max-steps=30 --backend=tlc|an uncounted unapply must remove a match an overlapping round holds"
    "erp_claim.qnt|counted: true, waits: true, continues: true|counted: false, waits: true, continues: false|--invariant=liveClaimHasMatch --max-steps=30 --backend=tlc|an uncounted unapply must remove a match the round after an unlanded one holds"
    "erp_claim.qnt|waits: true|waits: false|--invariant=noRoundBeforeEnded --max-steps=30 --backend=tlc|a round that does not wait must open before the earlier ends"
    "erp_claim.qnt|waits: true|waits: false|--invariant=oneRoundKept --max-steps=30 --backend=tlc|a round that does not wait must credit a completed case again"
    "erp_claim.qnt|continues: true|continues: false|--invariant=oneRoundKept --max-steps=30 --backend=tlc|a new round after an unlanded one must credit the case again"
    # The rejected designs for plan-licensed dispatch, each sending a leg its approval did not name.
    "plan_license.qnt|bindDecision: true|bindDecision: false|--invariant=licensed --max-steps=40 --backend=tlc|a gate ignoring the plan a decision names must send another plan"
    "plan_license.qnt|checkContinuation: true|checkContinuation: false|--invariant=licensed --max-steps=40 --backend=tlc|a continuation that compares no plan must send a changed reminder"
    "plan_license.qnt|executorFromPlan: true|executorFromPlan: false|--invariant=licensed --max-steps=40 --backend=tlc|an executor mapping arguments outside the plan must send what was not approved"
    "plan_license.qnt|checkClaimedPlan: true|checkClaimedPlan: false|--invariant=licensed --max-steps=40 --backend=tlc|a claim that compares no plan must let a clean plan run under an approved round"
    "plan_license.qnt|anotherDecides: true|anotherDecides: false|--invariant=approvedByAnother --max-steps=40 --backend=tlc|a gate that takes the proposer's own approval must claim a round no other approver approved"
    "plan_license.qnt|val approves = v.answer == \"approve\"|val approves = v.answer != \"none\"|--invariant=approvedByAnother --max-steps=40 --backend=tlc|a gate that reads a decision's plan and not its answer must claim a rejected round"
    # A claim's holder named by the executor rather than the invocation's token.
    "cash_ownership.qnt|attemptByToken: true|attemptByToken: false|--invariant=ownedWork --max-steps=24 --backend=tlc|an executor comparison must admit a non-holder to the attempt's work"
    "cash_ownership.qnt|generationByToken: true|generationByToken: false|--invariant=ownedWork --max-steps=24 --backend=tlc|an executor comparison must admit a non-holder to the generation's posting"
    "cash_ownership.qnt|successorByToken: true|successorByToken: false|--invariant=ownedWork --max-steps=24 --backend=tlc|an executor comparison must admit a non-holder to the successor's spawn"
    # A token minted again on each attempt: the engine's retry is refused at the row it claimed.
    "cash_ownership.qnt|tokenRecorded: true|tokenRecorded: false|--invariant=holderNotRefused --max-steps=24 --backend=tlc|a token minted again on a retry must refuse an invocation the row it holds"
    # A continuation that writes its ending under the key the round's first ending holds.
    "erp_claim.qnt|keyedByContinuation: true|keyedByContinuation: false|--invariant=endingsAreTheDecision --max-steps=30 --backend=tlc|a continuation's ending keyed as the round's first must leave a kept round reading as unlanded"
    # The clearing's rejected designs. `endingStands` needs two fields off at once, since the
    # examination and the fence keep the writers from disagreeing.
    "clearing_books.qnt|reads: true|reads: false|--main=clearing_one --invariant=compensatedIsOff --backend=tlc|a clearing on the approver's word must record a standing credit as compensated"
    "clearing_books.qnt|reads: true|reads: false|--main=clearing_two --invariant=creditedOnce --backend=tlc|a clearing on the approver's word must credit twice"
    "clearing_books.qnt|voids: true|voids: false|--main=clearing_one --invariant=compensatedIsOff --backend=tlc|an examination that leaves an unused key open must let a late memo land"
    "clearing_books.qnt|fences: true|fences: false|--main=clearing_one --invariant=completedIsOn --backend=tlc|a late reversal with no fence must undo a completed posting"
    "clearing_books.qnt|nets: true|nets: false|--main=clearing_one --invariant=compensatedIsOff --backend=tlc|a reversal read as a cancellation must record a credit standing again as compensated"
    "clearing_books.qnt|compares: true|compares: false|--main=clearing_one --invariant=completedIsOn --backend=tlc|an entry not compared with the one approved must complete a changed memo"
    "clearing_books.qnt|seesDrafts: true|seesDrafts: false|--main=clearing_one --invariant=completedIsOn --backend=tlc|a reversal's claimed draft must post after a clearing recorded completed"
    "clearing_books.qnt|settlementRetires: true|settlementRetires: false|--main=clearing_one --invariant=compensatedIsOff --backend=tlc|a refused post whose key stays open must land after its generation ended compensated"
    "clearing_books.qnt|waits: true|waits: false|--main=clearing_two --invariant=startsAfterCompensated --backend=tlc|a generation that does not wait must start beside an open one"
    "clearing_books.qnt|waits: true|waits: false|--main=clearing_two --invariant=creditedOnce --backend=tlc|a generation that does not wait must credit twice"
    "clearing_books.qnt|onStarted: true|onStarted: false|--main=clearing_one --invariant=compensatedStarted --backend=tlc|a clearing of a generation no one opened must end it"
    "clearing_books.qnt|m.revs > m.undone, memo|true, memo|--main=clearing_one --invariant=atMostOne --backend=tlc|a reversal reversed more than once must leave more than one credit"
    "clearing_books.qnt|fences: true, firstStands: true|fences: false, firstStands: false|--main=clearing_one --invariant=endingStands --backend=tlc|a later write that stands, with no fence, must replace a recorded ending"
    "clearing_authority.qnt|another: true|another: false|--invariant=clearedByAuthority --backend=tlc|a proposer who may rule must approve the clearing of its own credit"
    "clearing_authority.qnt|topCovers: true|topCovers: false|--invariant=noAskReachesNobody --backend=tlc|a top whose limit does not cover the credit must leave its ask with nobody"
    "clearing_authority.qnt|recordsNobody: true|recordsNobody: false|--invariant=neverLostSilently --backend=tlc|an ask dropped with no record must be lost silently"
    "clearing_authority.qnt|recordsEach: true|recordsEach: false|--invariant=neverLostSilently --backend=tlc|a second ask dropped with no record must be lost silently"
    "clearing_authority.qnt|acyclic: true|acyclic: false|--invariant=climbs --backend=tlc|a top that escalates down must climb no rank"
    "clearing_authority.qnt|yields: true|yields: false|--invariant=covers --backend=tlc|a top that holds an ask it may not rule on must stop it there"
    "clearing_authority.qnt|yields: true|yields: false|--temporal=everyAskEnds --no-invariant --backend=tlc|a top that holds an ask it may not rule on must leave it unended"
    "clearing_authority.qnt|topCovers: true|topCovers: false|--invariant=keeps --backend=tlc|a top whose limit does not cover the credit must pass its ask out of the principals"
    "clearing_authority.qnt|acyclic: true|acyclic: false|--temporal=everyAskEnds --no-invariant --backend=tlc|a top that escalates down must let an ask circulate"
    # Each rule of the write-off's recovery, against the property it keeps.
    "write_off.qnt|claimOnHead: true|claimOnHead: false|--main=write_off_all --invariant=approvedWriteOffs --max-steps=200 --backend=tlc|a write-off claimed on a moved head must write off a revision no one approved"
    "write_off.qnt|settlementYields: true|settlementYields: false|--main=write_off_all --invariant=writeOffsRecorded --max-steps=200 --backend=tlc|a settlement recording over a write-off in flight must record a forgiven debt as discharged"
    "write_off.qnt|takeBack: true|takeBack: false|--main=write_off_all --invariant=memosAccounted --max-steps=200 --backend=tlc|a successor resuming another's write-off under its keys must leave a late memo standing"
    "write_off.qnt|retireKey: true|retireKey: false|--main=write_off_all --invariant=memosAccounted --max-steps=200 --backend=tlc|a lookup that leaves an unused key open must let a late memo land after it"
    "write_off.qnt|keepOnResidual: true|keepOnResidual: false|--main=write_off_all --invariant=memosAccounted --max-steps=200 --backend=tlc|a write-off kept with its memo left to match must leave the memo unmatched"
    "write_off.qnt|keepOnStatement: true|keepOnStatement: false|--main=write_off_all --invariant=writeOffsRecorded --max-steps=200 --backend=tlc|a write-off kept on a statement still owing must record a written-off debt as owed"
    "write_off.qnt|keepOnStatement: true|keepOnStatement: false|--main=write_off_all --invariant=nothingAfterWriteOff --max-steps=200 --backend=tlc|a write-off kept on a statement still owing must let a credit land after it"
    "write_off.qnt|watchEpisode: true|watchEpisode: false|--main=write_off_none --invariant=withinBound --max-steps=200 --backend=tlc|an older episode's collector working beside the new one's must take back the other's write-offs until the chain runs out of room"
    "write_off.qnt|spawnsAlone: true|spawnsAlone: false|--main=write_off_none --invariant=lone --max-steps=200 --backend=tlc|a collector spawned beside one of its episode must run beside it"
    "write_off.qnt|reclaimFirst: true|reclaimFirst: false|--main=write_off_all --invariant=writtenOffHeld --max-steps=200 --backend=tlc|a successor taking a write-off back on the head as it stands must let a late keep land over the memo it reversed"
)
