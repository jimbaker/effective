// Effective: retries. A task fails at once on a rederived error when its retry would run
// immediately. A delayed retry retains further attempts for that error, leaving time to deploy a
// fix.
//
// The machine is the durable handler's count of an attempt (`_Unreplayed` in
// `src/effective/handlers/durable.py`) and the retry decision on what the attempt raised
// (`failing_leaf` in `src/effective/handlers/base.py`). An attempt counts `ran`, each thunk that
// ended other than refused, and `read`, each value the substrate read that the record does not
// hold: a store error, a race's clock before its deadline, a gather's wake race. The handler marks
// what the attempt raised as rederived when both are zero, and the retry decision fails a task at once on a
// rederived error unless its retry waits, on a refusal the workflow did not catch, and otherwise
// on the last attempt.
//
// The workflow is two ops chosen at init, each a step, a race with a deadline whose branch thunks
// stand as one, or a wake race, with four more choices held fixed across attempts, which is how
// the model states determinism: whether user code raises on the value it was handed for op 0
// after the last op (`bug`); whether it catches a refusal (`catches`); whether an op layer over
// each step answers a fallback value for an error other than a refusal (`layered`, the seam by
// which a counted read is followed by more of the workflow); and whether the engine's retry
// waits before it runs (`delayed`, Absurd's retry strategies). Each read of the tape is an effect
// whose outcome the environment chooses among the rows that read has in
// `src/effective/handlers/transitions.py`: a hit, a miss whose thunk writes, raises, is refused,
// or loses its write, a store error, a park, a race failing before its deadline or answering
// late, and a wake race lost. A crash can end any run, and a store error can end any read, of a
// recorded op too. A refusal leaves no checkpoint: a retry calls the domain again.
//
// Assumed: the domain refuses an op again on every later call, with the same type, reason, and
// fields, the contract `govern.REFUSALS` states, by which the transition table labels a refusal
// `record` and the retry decision fails a task at once on one. A condition meant to clear within a
// task's retries parks or raises a retryable error instead; a domain that breaks the contract is
// outside the model, and its safety claim with it.
//
// Checked instance: two ops, three attempts. Out of scope: a race's and a gather's branches as
// frames of their own (`race_errors.qnt`), a typed `Unretryable` error and an undecided race's
// hold on one (`failing_leaf`'s rows, `Retry.lean`'s vectors), a refusal beside another error, an
// engine signal, a respawn.
//
// Each toggle below is a discarded rule, and flipping it must violate the invariant beside it.

module retry {
  pure val N: int = 2              // ops per program
  pure val MaxAttempts: int = 3
  pure val OPS: Set[int] = 0.to(N - 1)
  pure val KINDS: Set[str] = Set("step", "race", "wake")
  // The values user code raises on: its own bad value, a refusal it caught, a layer's fallback.
  pure val BADS: Set[str] = Set("bad", "refused", "fallback")

  // --- toggles: each false is the ruled design ---
  pure val noFutileRule: bool = false            // noFutileAttemptBurned
  pure val staticWalkMark: bool = false          // noRecoverableTaskFailedEarly
  pure val compareSignatures: bool = false       // noRecoverableTaskFailedEarly
  pure val readMarksItsError: bool = false       // noRecoverableTaskFailedEarly
  pure val storeErrorsUncounted: bool = false    // noRecoverableTaskFailedEarly
  pure val raceClockUncounted: bool = false      // noRecoverableTaskFailedEarly
  pure val wakeRaceUncounted: bool = false       // noRecoverableTaskFailedEarly
  pure val successfulThunkUncounted: bool = false // noRecoverableTaskFailedEarly
  pure val thunkErrorCounted: bool = false       // noFutileAttemptBurned
  pure val refusalsRetried: bool = false         // noFutileAttemptBurned

  type Program = { ops: List[str], bug: bool, catches: bool, layered: bool, delayed: bool }

  type Run = {
    pc: int,
    ran: int,          // thunks this run ran that ended other than refused, as counted
    read: int,         // substrate reads this run counted
    thunked: bool,     // a thunk ran this run and ended other than refused, whatever the count
  }

  // The step taken, as the replay takes it: the action; for a read, its outcome, the value a
  // thunk or an emitter gave, and what the tape stores of it.
  type Taken = (str, str, str, str)

  var prog: Program
  var tape: int -> str      // "" until written, then the value a retry is handed
  var refusing: Set[int]    // ops the domain refused, as it refuses every later call
  var handed: int -> str    // what user code was last handed per op, live or from the tape
  var cur: Run
  var attempt: int
  var status: str           // "running", "done", "failedEarly", "refused", "exhausted"
  var lastRaise: str        // what the last run to end raised: "", "crash", a refusal, or an error
  var ended: Run            // the counts of the last run to end
  var burned: bool          // a retry followed an error every retry raises again
  var last: Taken           // the step that led here
  var met: Set[str]         // the outcomes met so far, which the witnesses read

  pure val freshRun: Run = { pc: 0, ran: 0, read: 0, thunked: false }

  action init = {
    nondet k0 = oneOf(KINDS)
    nondet k1 = oneOf(KINDS)
    nondet b = oneOf(Set(true, false))
    nondet c = oneOf(Set(true, false))
    nondet l = oneOf(Set(true, false))
    nondet d = oneOf(Set(true, false))
    all {
      prog' = { ops: [k0, k1], bug: b, catches: c, layered: l, delayed: d },
      tape' = OPS.mapBy(_ => ""),
      refusing' = Set(),
      handed' = OPS.mapBy(_ => ""),
      cur' = freshRun,
      attempt' = 1,
      status' = "running",
      lastRaise' = "",
      ended' = freshRun,
      burned' = false,
      last' = ("init", "", "", ""),
      met' = Set(),
    }
  }

  // What a retry is handed for op i: the tape's value, or the refusal the domain gives again.
  def recordOf(i: int): str = if (refusing.contains(i)) "refused" else tape.get(i)

  // Every value user code was handed is one a retry is handed again.
  def handedTheRecord: bool = OPS.forall(i => handed.get(i) == recordOf(i))

  // The handler's mark on a raise other than a refusal: a retry raises it again.
  def rederived(raised: str, r: Run): bool =
    if (compareSignatures) raised == lastRaise
    else if (staticWalkMark) r.ran == 0
    else if (readMarksItsError) r.ran == 0 and (raised == "bug" or r.read == 0)
    else r.ran == 0 and r.read == 0

  // The retry decision. A crash is no error of the task's, so it retries while attempts remain.
  pure def refusalEnds(raised: str): bool = raised == "refusal" and not(refusalsRetried)
  def failsEarly(raised: str, r: Run): bool =
    raised != "crash" and not(refusalEnds(raised)) and not(noFutileRule) and not(prog.delayed)
      and rederived(raised, r)

  // An error every retry raises again: a refusal, which the domain gives again, or user code's
  // own on the record's values from a run that ran no thunk, while the retry runs at once.
  def futile(raised: str, r: Run): bool =
    raised == "refusal"
      or (raised == "bug" and not(prog.delayed) and not(r.thunked) and handedTheRecord)

  // A run ends raising `raised`, leaving the tape `written`.
  action endRun(raised: str, r: Run, written: int -> str, t: Taken): bool = {
    val early = failsEarly(raised, r)
    val again = not(early) and not(refusalEnds(raised)) and attempt < MaxAttempts
    all {
      status' = if (refusalEnds(raised)) "refused" else if (early) "failedEarly"
                else if (again) "running" else "exhausted",
      attempt' = if (again) attempt + 1 else attempt,
      cur' = freshRun,
      lastRaise' = raised,
      ended' = r,
      burned' = (burned or (again and futile(raised, r))),
      last' = t,
      tape' = written, handed' = handed, prog' = prog,
    }
  }

  // A park ends the run, and the same attempt resumes as a fresh cur.
  action park(t: Taken): bool = all {
    cur' = freshRun,
    last' = t,
    attempt' = attempt, status' = status, lastRaise' = lastRaise, ended' = ended,
    burned' = burned, tape' = tape, handed' = handed, prog' = prog,
  }

  // The op at `cur.pc` answers: the tape becomes `written`, and user code is handed `live`.
  action advance(r: Run, written: int -> str, live: str, t: Taken): bool = all {
    cur' = { ...r, pc: r.pc + 1 },
    tape' = written,
    handed' = handed.set(r.pc, live),
    last' = t,
    attempt' = attempt, status' = status, lastRaise' = lastRaise, ended' = ended,
    burned' = burned, prog' = prog,
  }

  pure def counted(r: Run, yes: bool): Run = { ...r, read: r.read + (if (yes) 1 else 0) }
  pure def thunkRan(r: Run): Run = { ...r, ran: r.ran + 1, thunked: true }

  // One read of op `cur.pc`'s record. Each `outcome` is a row of the transition table; a row
  // the op's kind lacks is disabled. A refusal reaches user code, which catches it or raises it
  // to the retry decision; an error other than a refusal at a step is answered by the layer's fallback, or
  // ends the run.
  action readTape = {
    val i = cur.pc
    val kind = prog.ops[i]
    nondet v = oneOf(Set("good", "bad"))
    // A thunk's value reaches the tape as itself or as its twin, an equal value the tape
    // gives back otherwise (a dict, its keys in another order), and user code is handed the value the thunk returned.
    nondet stored = oneOf(Set(v, "canon"))
    nondet outcome = oneOf(Set(
      "hit", "written", "thunkRaised", "refused", "writeLost", "storeRaised", "parked",
      "raceEarly", "raceLate", "wakeLost"))
    val t = ("readTape", outcome, v, stored)
    val refusedRun = counted(cur, thunkErrorCounted)
    val raised =
      if (outcome == "thunkRaised") "fresh"
      else if (outcome == "raceEarly") "raceFailed"
      else if (outcome == "wakeLost") "wakeLost"
      else "store"
    val raisedRun =
      if (outcome == "thunkRaised" and kind == "race")
        // a branch's fresh error, and the clock the race read before its deadline
        counted(counted(thunkRan(cur), thunkErrorCounted), not(raceClockUncounted))
      else if (outcome == "thunkRaised") counted(thunkRan(cur), thunkErrorCounted)
      else if (outcome == "writeLost") counted(thunkRan(cur), not(storeErrorsUncounted))
      else if (outcome == "storeRaised") counted(cur, not(storeErrorsUncounted))
      else if (outcome == "raceEarly") counted(cur, not(raceClockUncounted))
      else counted(cur, not(wakeRaceUncounted))
    val caughtByLayer = kind == "step" and prog.layered
    all {
      status == "running", i < N,
      // The store looks the checkpoint up first, and the lookup can fail.
      if (tape.get(i) != "") Set("hit", "storeRaised").contains(outcome) else outcome != "hit",
      outcome == "thunkRaised" implies kind != "wake",
      outcome == "refused" or outcome == "writeLost" implies kind == "step",
      outcome == "parked" or outcome == "wakeLost" implies kind == "wake",
      outcome == "raceEarly" or outcome == "raceLate" implies kind == "race",
      // A domain that refused an op refuses it again; the store can still fail before the call.
      refusing.contains(i) implies Set("refused", "storeRaised").contains(outcome),
      refusing' = if (outcome == "refused") refusing.union(Set(i)) else refusing,
      met' = met.union(Set(
        if (outcome == "storeRaised" and tape.get(i) != "") "storeRaisedOnARecord" else outcome)),
      if (outcome == "hit") advance(cur, tape, tape.get(i), t)
      else if (outcome == "written" and kind == "wake") advance(cur, tape.set(i, v), v, t)
      else if (outcome == "written")
        advance({ ...cur, ran: cur.ran + (if (successfulThunkUncounted) 0 else 1), thunked: true },
                tape.set(i, stored), v, t)
      else if (outcome == "refused" and prog.catches) advance(refusedRun, tape, "refused", t)
      else if (outcome == "refused") endRun("refusal", refusedRun, tape, t)
      else if (outcome == "parked") park(t)
      else if (outcome == "raceLate") advance(cur, tape.set(i, "timedOut"), "timedOut", t)
      else if (caughtByLayer and (outcome == "thunkRaised" or outcome == "writeLost"
                                  or outcome == "storeRaised"))
        advance(raisedRun, tape, "fallback", t)
      else endRun(raised, raisedRun, tape, t)
    }
  }

  // Past the last op, user code returns, or raises on the value it was handed for op 0.
  action finish = all {
    status == "running", cur.pc == N,
    refusing' = refusing, met' = met,
    if (prog.bug and BADS.contains(handed.get(0))) endRun("bug", cur, tape, ("finish", "", "", ""))
    else all {
      status' = "done",
      last' = ("finish", "", "", ""),
      cur' = cur, attempt' = attempt, lastRaise' = lastRaise, ended' = ended, burned' = burned,
      tape' = tape, handed' = handed, prog' = prog,
    },
  }

  action crash = all {
    status == "running",
    refusing' = refusing, met' = met.union(Set("crash")),
    endRun("crash", cur, tape, ("crash", "", "", "")),
  }

  action stutter = all {
    status != "running",
    cur' = cur, attempt' = attempt, status' = status, lastRaise' = lastRaise, ended' = ended,
    burned' = burned, tape' = tape, handed' = handed, prog' = prog, met' = met, refusing' = refusing,
    last' = ("stutter", "", "", ""),
  }

  action step = any { readTape, finish, crash, stutter }

  // --- invariants ---

  // The retry decision fails a task early only on an error every continuation raises again: user code's
  // own, on values that were each the tape's, which a retry is handed unchanged.
  val noRecoverableTaskFailedEarly: bool =
    status != "failedEarly" or (lastRaise == "bug" and handedTheRecord)

  // No retry follows an error every retry raises again: a refusal user code did not catch, or
  // user code's own on the tape's values from a run that ran no thunk, unless the retry waits.
  val noFutileAttemptBurned: bool = not(burned)

  invariant safe: bool = noRecoverableTaskFailedEarly and noFutileAttemptBurned

  // --- observations: runs that are reached ---
  observation reachedFailedEarly: bool = status == "failedEarly"
  observation reachedDone: bool = status == "done"
  observation reachedExhausted: bool = status == "exhausted"
  observation reachedRefused: bool = status == "refused"
  observation reachedRetriedAfterAStoreError: bool = attempt > 1 and lastRaise == "store"
  // User code raised after a counted read a layer answered, and the task retried.
  observation reachedRetriedAfterACountedRead: bool =
    status == "running" and lastRaise == "bug" and ended.ran == 0 and ended.read > 0
  // User code raised after it caught a refusal, and the task failed on that attempt.
  observation reachedFailedEarlyOnACaughtRefusal: bool =
    status == "failedEarly" and handed.get(0) == "refused"
  // A retry that waits followed user code's error on the record's values.
  observation reachedDelayedRetryOfARederivedError: bool =
    status == "running" and prog.delayed and lastRaise == "bug" and ended.ran == 0
      and ended.read == 0

  // --- witnesses: runs of two steps on an immediate retry, each replayed on both engines ---
  // (`tests/test_retry_replay.py`); each is registered to be violated.
  val stepsAtOnce: bool =
    prog.ops == ["step", "step"] and not(prog.delayed) and not(met.contains("crash"))
  // A layer answered a store error, user code raised on its fallback, and the retry completed.
  val neverDoneAfterACountedRead: bool =
    not(stepsAtOnce and status == "done" and attempt == 2 and lastRaise == "bug"
        and ended.ran == 0 and ended.read > 0)
  // A fresh bad value raised, and the retry, handed the same value from the tape, failed.
  val neverFailsEarlyOnTheRecord: bool =
    not(stepsAtOnce and status == "failedEarly" and attempt == 2 and tape.get(0) == "bad"
        and met.intersect(Set("storeRaised", "storeRaisedOnARecord", "writeLost", "thunkRaised"))
          == Set())
  // A fresh bad value stored as its twin raised, and the retry, handed the twin, completed.
  val neverDoneOnTheTwin: bool =
    not(stepsAtOnce and status == "done" and attempt == 2 and tape.get(0) == "canon"
        and lastRaise == "bug" and not(prog.layered) and not(prog.catches))
  // User code raised on a refusal it caught, and the task failed on that attempt.
  val neverFailsEarlyOnACaughtRefusal: bool =
    not(stepsAtOnce and status == "failedEarly" and attempt == 1 and handed.get(0) == "refused")
  // A refusal user code did not catch failed the task after a fresh op.
  val neverRefusedAfterAFreshOp: bool =
    not(stepsAtOnce and status == "refused" and attempt == 1
        and tape.get(0) != "")
  // A completed run that met a lost write and a store error reading an existing checkpoint.
  val neverDoneAfterALostWrite: bool =
    not(stepsAtOnce and status == "done" and met.contains("writeLost")
        and met.contains("storeRaisedOnARecord"))
}
