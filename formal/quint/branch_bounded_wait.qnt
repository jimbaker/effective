// A bounded wait inside a gather branch (`DurableHandler._branch_await_until` and `_join`).
//
// Two branches share one gather round. Branch 0 waits twice in a row (waits 0 then 1); branch 1
// waits once (wait 2). Each wait has its own event and deadline. A branch decides what the
// reference would: from its record; from a stored event (Arrived); from a passed deadline
// (Expired). It leaves one case alone, a wait its own deadline woke, since the reference answers
// that one Expired whatever has landed since and only the engine's call spends the wake. That
// case, and a wait still open, park: it answers from its record, or parks as a value with its event, its
// deadline, and its record's name. The barrier then runs the engine's own bounded wait for the
// lowest parked branch still open, in the reference's decision order
// (`wiki/concepts/bounded-wait.md`), which both engines follow:
//
//   1. its record is settled          -> that answer
//   2. its own timer woke this claim  -> Expired   (the SDK raises from `wake_event` first)
//   3. its event is stored            -> Arrived
//   4. otherwise                      -> the run parks on the event and the deadline, even one
//                                        already past, which its timer then wakes at once
//
// A barrier that finds every parked branch decided reparks (the wake race), and the replay reads
// the records. An emit wakes a run parked on that event only while its deadline is ahead
// (`absurd.emit_event` deletes an expired wait and wakes nobody; SQLite's `_deliver` skips it).
//
// The run holds one wake. The barrier re-arms first the wait whose deadline woke the claim
// (`deadline_woke`, both engines): parking on a sibling's next wait first would overwrite the
// wake, and a late event would then answer a wait its timer had ended. `wokenFirst = false` is
// that bug, and the checker finds it once a branch waits twice.
//
// Out of scope: worker death (a crash drops the wake, which is the reference's own window, not
// the branch's), naming and framing (held by the conformance tests:
// `test_every_history_in_the_bounded_wait_table_answers_alike_on_both_engines` in a branch, and
// `test_a_deadline_wake_survives_a_siblings_next_park_on_both_engines`), and the payload.
//
// The `neverDone*` witnesses below end with every wait answered. `just formal-traces` writes a run
// reaching each, and `test_each_run_of_the_bounded_wait_model_answers_as_the_model_on_both_engines`
// drives both engines through it: the tick moves the clock, the emit emits, the claim drains.

module branch_bounded_wait {

  // TOGGLES. The shipped design is the first value of each; the other is a design the code
  // rejects, and the tooth in `scripts/formal_checks.sh` that sets it breaks an invariant.
  //
  // | toggle            | the other value                                                     |
  // |-------------------|---------------------------------------------------------------------|
  // | `wokenFirst`      | the barrier re-arms in branch order only                            |
  // | `branchPeeks`     | a branch decides `Arrived` from the store, unguarded                |
  // | `branchDecides`   | a branch reads only its record, and the barrier decides             |
  // | `wakeGuard`       | a branch decides even a wait its own deadline woke                  |
  // | `plainRearm`      | the barrier re-arms with no deadline                                |
  // | `eventByPosition` | a wait's event is named by its place in its branch, without the     |
  // |                   | gather's prefix, so the first waits of the two branches (0 and 2)   |
  // |                   | share one                                                           |
  // | `wakeUnnamed`     | the barrier reads that a timer woke the claim, not whose, and takes |
  // |                   | it as the first parked wait's                                       |
  // | `deadlineFirst`   | a branch reads the deadline before the event                        |
  // | `doneAtBarrier`   | a barrier that parks on no wait ends the round, where the code      |
  // |                   | replays it (the wake race)                                          |
  pure val wokenFirst: bool = true
  pure val branchPeeks: bool = false
  pure val branchDecides: bool = true
  pure val wakeGuard: bool = true
  pure val plainRearm: bool = false
  pure val eventByPosition: bool = false
  pure val wakeUnnamed: bool = false
  pure val deadlineFirst: bool = false
  pure val doneAtBarrier: bool = false

  pure val WAITS: Set[int] = Set(0, 1, 2)
  pure val MAX_T: int = 4
  pure def deadline(w: int): int = if (w == 0) 1 else if (w == 1) 4 else 2
  // The wait whose event a wait's name also names under `eventByPosition`.
  pure def namesake(w: int): int = if (w == 0) 2 else if (w == 2) 0 else w

  var clock: int
  var emittedAt: int -> int     // per wait: -1 until its event is emitted; first write wins
  var record: int -> str        // per wait: "" | "arrived" | "expired", durable
  var phase: str                  // "ready" (claimable) | "parked" | "done"
  var waitingOn: int            // the wait the run is parked on, or -1
  var timed: bool               // the park carries the deadline (false only under plainRearm)
  var wake: str                 // what made the run claimable: "none" | "timer" | "event"

  // ghosts
  var timerWoke: int -> bool        // the timer woke the run for this wait
  var expiredEarly: bool            // an Expired settled before its deadline
  var suspendedPastDeadline: bool   // the barrier parked on a wait whose deadline had passed
  var wokeWithEvent: bool           // a claim a timer woke found that wait's event stored
  var behind: { wait: int, claim: int, eventNext: bool }
                                    // the wait whose timer woke a claim that found a wait before
                                    // it in branch order open with no event (-1: none), that
                                    // claim's number, and whether the woken wait's event landed
                                    // before the next claim
  var claims: int
  var last: (str, int)              // the action taken, as `("emit", 2)`, `("claim", -1)` or
                                    // `("stutter", -1)`, for replay as a schedule

  action init = all {
    clock' = 0,
    emittedAt' = WAITS.mapBy(_ => -1),
    record' = WAITS.mapBy(_ => ""),
    phase' = "ready", waitingOn' = -1, timed' = true, wake' = "none",
    timerWoke' = WAITS.mapBy(_ => false),
    expiredEarly' = false, suspendedPastDeadline' = false, wokeWithEvent' = false,
    behind' = { wait: -1, claim: -1, eventNext: false },
    claims' = 0,
    last' = ("init", -1),
  }

  // The clock moves.
  action tick = all {
    clock < MAX_T,
    clock' = clock + 1,
    phase' = phase, wake' = wake, timerWoke' = timerWoke,
    emittedAt' = emittedAt, record' = record, waitingOn' = waitingOn, timed' = timed,
    expiredEarly' = expiredEarly, suspendedPastDeadline' = suspendedPastDeadline, claims' = claims,
    wokeWithEvent' = wokeWithEvent, behind' = behind,
    last' = ("tick", -1),
  }

  // A timed park whose deadline the clock has reached makes the run claimable, woken by its
  // timer: at the instant it is reached, or at once for a park registered past it (Absurd's
  // timeout of 0).
  action fire = all {
    phase == "parked", timed, clock >= deadline(waitingOn),
    phase' = "ready", wake' = "timer", timerWoke' = timerWoke.set(waitingOn, true),
    clock' = clock, emittedAt' = emittedAt, record' = record, waitingOn' = waitingOn,
    timed' = timed, expiredEarly' = expiredEarly,
    suspendedPastDeadline' = suspendedPastDeadline, claims' = claims,
    wokeWithEvent' = wokeWithEvent, behind' = behind,
    last' = ("fire", -1),
  }

  // A branch's event is emitted. It wakes a run parked on it only while the deadline is ahead.
  action emit(i: int): bool = all {
    emittedAt.get(i) == -1,
    emittedAt' = emittedAt.set(i, clock),
    val wakes = phase == "parked" and waitingOn == i and (not(timed) or clock < deadline(i))
    all {
      phase' = if (wakes) "ready" else phase,
      wake' = if (wakes) "event" else wake,
    },
    clock' = clock, record' = record, waitingOn' = waitingOn, timed' = timed,
    timerWoke' = timerWoke, expiredEarly' = expiredEarly,
    suspendedPastDeadline' = suspendedPastDeadline, claims' = claims,
    wokeWithEvent' = wokeWithEvent,
    behind' = if (i == behind.wait and claims == behind.claim) { ...behind, eventNext: true }
      else behind,
    last' = ("emit", i),
  }

  // Whether the store holds an event under wait `w`'s name.
  def stored(w: int): bool =
    emittedAt.get(w) >= 0 or (eventByPosition and emittedAt.get(namesake(w)) >= 0)

  // A branch's wait `w` with no record, decided as the reference would decide it
  // (`DurableHandler._branch_await_until`).
  def peek(rec: int -> str, w: int): int -> str =
    if (rec.get(w) != "") rec
    else if (branchPeeks and stored(w)) rec.set(w, "arrived")
    else if (not(branchDecides)) rec
    else if (wakeGuard and wake == "timer" and waitingOn == w) rec  // its own deadline: the barrier's
    else if (deadlineFirst and clock >= deadline(w)) rec.set(w, "expired")
    else if (stored(w)) rec.set(w, "arrived")
    else if (clock >= deadline(w)) rec.set(w, "expired")
    else rec

  // One claim: the round, then the barrier, as one step (a branch's decision reads only the store
  // and its own record, so the branches' interleaving inside the round changes no answer).
  action claim = all {
    phase == "ready",
    // The round: each branch replays its waits in order and stops at the first with no record;
    // a mutant branch may decide that one from the store and go on.
    val r0 = peek(record, 0)
    val r1 = if (r0.get(0) != "") peek(r0, 1) else r0
    val decided = peek(r1, 2)
    val first = if (decided.get(0) == "") [0] else if (decided.get(1) == "") [1] else []
    val inBranchOrder = first.concat(if (decided.get(2) == "") [2] else [])
    // The barrier's order: the wait whose deadline woke this claim first, then branch order.
    val parkedAtRound =
      if (wokenFirst and not(wakeUnnamed) and wake == "timer"
          and inBranchOrder.indices().exists(k => inBranchOrder[k] == waitingOn))
        [waitingOn].concat(inBranchOrder.select(w => w != waitingOn))
      else inBranchOrder
    // The barrier: the engine's own bounded wait for each parked branch, lowest first.
    val start = { rec: decided, stop: -1, early: false, woken: false }
    val done = parkedAtRound.foldl(start, (acc, i) =>
      if (acc.stop >= 0 or acc.rec.get(i) != "") acc
      else if (timed and wake == "timer" and not(acc.woken)
               and (waitingOn == i or wakeUnnamed))
        { ...acc, rec: acc.rec.set(i, "expired"), early: acc.early or clock < deadline(i),
          woken: true }
      else if (stored(i))
        { ...acc, rec: acc.rec.set(i, "arrived") }
      else
        { ...acc, stop: i })
    all {
      record' = done.rec,
      phase' =
        if (done.stop >= 0) "parked"
        else if (doneAtBarrier or parkedAtRound.length() == 0) "done"
        else "ready",
      waitingOn' = done.stop,
      timed' = not(plainRearm),
      wake' = "none",
      expiredEarly' = if (done.early) true else expiredEarly,
      suspendedPastDeadline' =
        if (done.stop >= 0 and clock >= deadline(done.stop)) true else suspendedPastDeadline,
      claims' = claims + 1,
      wokeWithEvent' = (wokeWithEvent or (wake == "timer" and emittedAt.get(waitingOn) >= 0)),
      behind' =
        if (wake == "timer" and inBranchOrder.indices().exists(j => inBranchOrder[j] == waitingOn
            and inBranchOrder.indices().exists(k => k < j and emittedAt.get(inBranchOrder[k]) == -1)))
          { wait: waitingOn, claim: claims + 1, eventNext: false }
        else behind,
    },
    clock' = clock, emittedAt' = emittedAt, timerWoke' = timerWoke,
    last' = ("claim", -1),
  }

  action stutter = all {
    clock' = clock, emittedAt' = emittedAt, record' = record, phase' = phase,
    waitingOn' = waitingOn, timed' = timed, wake' = wake, timerWoke' = timerWoke,
    expiredEarly' = expiredEarly, suspendedPastDeadline' = suspendedPastDeadline,
    claims' = claims, wokeWithEvent' = wokeWithEvent, behind' = behind, last' = ("stutter", -1),
  }

  action step = any {
    tick,
    fire,
    claim,
    nondet w = WAITS.oneOf()
    emit(w),
    stutter,
  }

  // --- safety: what the reference answers ---

  // Arrived only for an event that was emitted.
  val arrivedMeansEmitted: bool =
    WAITS.forall(i => record.get(i) == "arrived" implies emittedAt.get(i) >= 0)

  // Expired never before the deadline.
  val neverExpiresEarly: bool = not(expiredEarly)

  // An event emitted before its deadline is never answered Expired.
  val inTimeArrives: bool = WAITS.forall(i =>
    (emittedAt.get(i) >= 0 and emittedAt.get(i) < deadline(i)) implies record.get(i) != "expired")

  // A wait its own timer woke answers Expired, whatever was emitted after the deadline: the
  // reference raises its timeout before it reads the events table.
  val timerWakeExpires: bool = WAITS.forall(i =>
    (timerWoke.get(i) and not(emittedAt.get(i) >= 0 and emittedAt.get(i) < deadline(i)))
      implies record.get(i) != "arrived")

  // A finished run answered every branch.
  val doneAnswersAll: bool = phase == "done" implies WAITS.forall(i => record.get(i) != "")

  invariant safe: bool = all {
    arrivedMeansEmitted, neverExpiresEarly, inTimeArrives, timerWakeExpires, doneAnswersAll,
  }

  // --- liveness: the clock ends every wait ---
  temporal fairness: bool =
    weakFair(claim, (clock, emittedAt, record, phase, waitingOn, timed, wake)) and
    weakFair(fire, (phase, wake, timerWoke)) and
    weakFair(tick, clock)

  temporal answersEveryWait: bool = fairness implies eventually(phase == "done")

  // NON-VACUITY GUARD: expected to be VIOLATED, by a fair run that ends, so `fairness` is
  // satisfiable and `answersEveryWait` is not hollow (`FORMAL_EXPECT_VIOLATION`).
  temporal nonVacuityWitness: bool = fairness implies always(phase != "done")

  // The barrier never parks on a deadline already past: a branch decides it, sparing the
  // engines' extra claim for such a wait.
  invariant neverSuspendsPastDeadline: bool = not(suspendedPastDeadline)

  // --- the states the properties quantify over, each reached ---
  // A round answers every wait.
  observation reachedDone: bool = phase == "done"
  // A branch's wait arrives, and one expires.
  observation reachedArrived: bool = WAITS.exists(i => record.get(i) == "arrived")
  observation reachedExpired: bool = WAITS.exists(i => record.get(i) == "expired")
  // A deadline wakes a parked run.
  observation reachedTimerWoke: bool = WAITS.exists(i => timerWoke.get(i))
  // An event lands after its deadline.
  observation reachedLateEvent: bool = WAITS.exists(i => emittedAt.get(i) >= deadline(i))

  // Runs that end with every wait answered, each written as a trace the conformance test replays
  // on both engines (`scripts/quint_traces.py`): violated where reachable.
  val done: bool = phase == "done"
  val neverDoneAllArrived: bool = not(done and WAITS.forall(i => record.get(i) == "arrived"))
  val neverDoneAllExpired: bool = not(done and WAITS.forall(i => record.get(i) == "expired"))
  // An event its timer never woke the run for arrives, though it landed past its deadline.
  val neverDoneLateArrival: bool = not(done and WAITS.exists(i =>
    record.get(i) == "arrived" and emittedAt.get(i) >= deadline(i)))
  // A claim a timer woke found the woken wait's event already stored: `wakeGuard` leaves that
  // wait to the barrier, which answers it Expired.
  val neverDoneTimerThenEvent: bool = not(done and wokeWithEvent)
  // A claim a timer woke found a wait before the woken one in branch order open with no event,
  // and the woken wait's event landed before the next claim: `wokenFirst` keeps the wake from
  // the earlier wait's park, so the woken wait answers Expired.
  val neverDoneSiblingWake: bool = not(done and behind.eventNext)
}

