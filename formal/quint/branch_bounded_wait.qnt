// A bounded wait inside a gather branch (`DurableHandler._branch_await_until` and `_join`).
//
// Two branches share one gather round. Branch 0 waits twice in a row (waits 0 then 1); branch 1
// waits once (wait 2). Each wait has its own event and deadline. A branch decides what the
// reference would: from its record; from a stored event (Arrived); from a passed deadline
// (Expired). It leaves one case alone, a wait its OWN deadline woke, since the reference answers
// that one Expired whatever has landed since and only the engine's call spends the wake. That
// case, and a wait still open, park: it answers from its record, or parks as a value with its event, its
// deadline and its record's name. The barrier then runs the engine's own bounded wait for the
// lowest parked branch still open, in the reference's decision order
// (`wiki/concepts/bounded-wait.md`):
//
//   1. its record is settled          -> that answer
//   2. its own timer woke this claim  -> Expired   (the SDK raises from `wake_event` first)
//   3. its event is stored            -> Arrived
//   4. SQLite only: the deadline has passed -> Expired; Absurd has no deadline arm, so it parks
//   5. otherwise                      -> the run parks on the event and the deadline
//
// A barrier that finds every parked branch decided reparks (the wake race), and the replay reads
// the records. An emit wakes a run parked on that event only while its deadline is ahead
// (`absurd.emit_event` deletes an expired wait and wakes nobody; SQLite's `_deliver` skips it).
//
// The run holds ONE wake. The barrier re-arms first the wait whose deadline woke the claim
// (`deadline_woke`, both engines): parking on a sibling's next wait first would overwrite the
// wake, and a late event would then answer a wait its timer had ended. `wokenFirst = false` is
// that bug, and the checker finds it once a branch waits twice.
//
// Out of scope: worker death (a crash drops the wake, which is the reference's own window, not
// the branch's), naming and framing (held by the conformance tests:
// `test_every_history_in_the_bounded_wait_table_answers_alike_on_both_engines` in a branch, and
// `test_a_deadline_wake_survives_a_siblings_next_park_on_both_engines`), and the payload.

module branch_bounded_wait {
  const ENGINE: str          // "absurd" (the reference) or "sqlite"

  // TOGGLES (the gather.qnt `handlerFixed` idiom). The shipped design is the first value of each.
  pure val wokenFirst: bool = true    // false: the barrier re-arms in branch order only
  pure val branchPeeks: bool = false  // true: a branch decides Arrived from the store, unguarded
  pure val branchDecides: bool = true // false: a branch reads only its record, the barrier decides
  pure val wakeGuard: bool = true     // false: a branch decides even a wait its own deadline woke
  pure val plainRearm: bool = false   // true: the barrier re-arms with no deadline

  pure val WAITS: Set[int] = Set(0, 1, 2)
  pure val MAX_T: int = 4
  pure def deadline(w: int): int = if (w == 0) 1 else if (w == 1) 4 else 2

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
  var claims: int

  action init = all {
    clock' = 0,
    emittedAt' = WAITS.mapBy(_ => -1),
    record' = WAITS.mapBy(_ => ""),
    phase' = "ready", waitingOn' = -1, timed' = true, wake' = "none",
    timerWoke' = WAITS.mapBy(_ => false),
    expiredEarly' = false, suspendedPastDeadline' = false, claims' = 0,
  }

  // The clock moves.
  action tick = all {
    clock < MAX_T,
    clock' = clock + 1,
    phase' = phase, wake' = wake, timerWoke' = timerWoke,
    emittedAt' = emittedAt, record' = record, waitingOn' = waitingOn, timed' = timed,
    expiredEarly' = expiredEarly, suspendedPastDeadline' = suspendedPastDeadline, claims' = claims,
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
  }

  // A branch's wait `w` with no record, decided as the reference would decide it
  // (`DurableHandler._branch_await_until`).
  def peek(rec: int -> str, w: int): int -> str =
    if (rec.get(w) != "") rec
    else if (branchPeeks and emittedAt.get(w) >= 0) rec.set(w, "arrived")
    else if (not(branchDecides)) rec
    else if (wakeGuard and wake == "timer" and waitingOn == w) rec  // its own deadline: the barrier's
    else if (emittedAt.get(w) >= 0) rec.set(w, "arrived")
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
      if (wokenFirst and wake == "timer"
          and inBranchOrder.indices().exists(k => inBranchOrder[k] == waitingOn))
        [waitingOn].concat(inBranchOrder.select(w => w != waitingOn))
      else inBranchOrder
    // The barrier: the engine's own bounded wait for each parked branch, lowest first.
    val start = { rec: decided, stop: -1, early: false }
    val done = parkedAtRound.foldl(start, (acc, i) =>
      if (acc.stop >= 0 or acc.rec.get(i) != "") acc
      else if (timed and wake == "timer" and waitingOn == i)
        { ...acc, rec: acc.rec.set(i, "expired"), early: acc.early or clock < deadline(i) }
      else if (emittedAt.get(i) >= 0)
        { ...acc, rec: acc.rec.set(i, "arrived") }
      else if (ENGINE == "sqlite" and not(plainRearm) and clock >= deadline(i))
        { ...acc, rec: acc.rec.set(i, "expired"), early: acc.early or clock < deadline(i) }
      else
        { ...acc, stop: i })
    all {
      record' = done.rec,
      phase' = if (done.stop >= 0) "parked" else if (parkedAtRound.length() == 0) "done" else "ready",
      waitingOn' = done.stop,
      timed' = not(plainRearm),
      wake' = "none",
      expiredEarly' = if (done.early) true else expiredEarly,
      suspendedPastDeadline' =
        if (done.stop >= 0 and clock >= deadline(done.stop)) true else suspendedPastDeadline,
      claims' = claims + 1,
    },
    clock' = clock, emittedAt' = emittedAt, timerWoke' = timerWoke,
  }

  action stutter = all {
    clock' = clock, emittedAt' = emittedAt, record' = record, phase' = phase,
    waitingOn' = waitingOn, timed' = timed, wake' = wake, timerWoke' = timerWoke,
    expiredEarly' = expiredEarly, suspendedPastDeadline' = suspendedPastDeadline,
    claims' = claims,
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

  val safe: bool = all {
    arrivedMeansEmitted, neverExpiresEarly, inTimeArrives, timerWakeExpires, doneAnswersAll,
  }

  // --- liveness: the clock ends every wait ---
  temporal answersEveryWait: bool =
    (weakFair(claim, (clock, emittedAt, record, phase, waitingOn, timed, wake)) and
     weakFair(fire, (phase, wake, timerWoke)) and
     weakFair(tick, clock)) implies eventually(phase == "done")

  // --- witnesses, registered to be violated where they are reachable ---
  // The barrier never parks on a deadline already past: a branch decides it, sparing the
  // reference's extra claim for such a wait (checked, not a witness).
  val neverSuspendsPastDeadline: bool = not(suspendedPastDeadline)
  val neverDone: bool = phase != "done"
  val neverArrived: bool = WAITS.forall(i => record.get(i) != "arrived")
  val neverExpired: bool = WAITS.forall(i => record.get(i) != "expired")
  val neverTimerWoke: bool = WAITS.forall(i => not(timerWoke.get(i)))
  val neverLateEvent: bool = WAITS.forall(i => emittedAt.get(i) < deadline(i))
}

module absurd { import branch_bounded_wait(ENGINE = "absurd").* }
module sqlite { import branch_bounded_wait(ENGINE = "sqlite").* }
