// Revoking an approval: the gate's check, before an approved op runs, of whether the approval's
// revocation has been emitted.
//
// The gate waits on the revocation's event with the deadline `ops.ON_RECORD`, an instant already
// past (`_unrevoked`, src/effective/govern.py). An event already there answers Arrived, and the
// gate refuses the op as `Revoked`. Otherwise:
//
//   outside a gather   the wait parks the run, on either engine. On the next claim, the deadline's
//                      wake answers Expired, even when the revocation has landed since: the claim
//                      raises its timeout from the wake before it reads the events table. A
//                      worker that dies inside that claim leaves the next run no wake (`fail_run`
//                      on Absurd; a reclaim clears `waiting_event` on SQLite), so that run asks
//                      the store and answers Arrived if the revocation is there by then.
//   in a gather branch the branch reads the store and then records its answer, two calls, since a
//                      round cannot park mid-round (`_branch_await_until`,
//                      src/effective/handlers/durable.py). An emit between a read that found no
//                      revocation and its record does not change that answer; a worker that dies
//                      between them leaves the answer unrecorded, so the replay reads again and
//                      can find a revocation emitted since.
//
// Once the answer, or outside a gather the park, is on record, a revocation emitted later changes
// nothing but through that death in the resuming claim. `tests/test_revocation.py` pins both
// placements, and `test_a_revocation_emitted_after_the_gate_checked_is_too_late` the window
// outside a gather.
//
// Two approved ops, each with one approval, each need the check before they run, in a run with
// revocation on (`Feature.REVOCATION`). IN_BRANCH puts both in one gather round, where their
// checks interleave; otherwise op 1 is walked only once op 0 has ended. A revocation may be
// emitted at any moment, and the worker may die once: during the walk, or inside the claim that
// resumes a parked run.
//
// | variable         | holds                                                                   |
// |------------------|-------------------------------------------------------------------------|
// | revoked          | the ops whose revocation is emitted; the first write under a name wins  |
// | slot             | each check's durable state: unsettled, parked, arrived, or expired; it  |
// |                  | stands for the engine's wait state and the settled outcome together     |
// | opDone, ran      | the op's checkpoint; how many times its effect happened (a ghost)       |
// | alive, pc, seen  | the walk, lost on a death: each op's place, and a branch's read not yet |
// |                  | recorded                                                                |
// | firstAnswer, ... | ghosts ordering an emit against a check, for the properties             |
// | last             | the action taken, as `("emit", 1)` or `("crash", -1)`, for replay as a  |
// |                  | schedule                                                                |
//
// Each field of `design` set false is a rejected design: an answer in a branch left unrecorded,
// as a bare peek of the store would be, and a branch that parks as a sequential wait does. Each
// field of `flaws` set true is one too: a check that decides again from the store on a replay and
// writes its answer over the one on record, where the code's `settle` keeps the first write and
// returns it; and a first call that settles `Expired` from its past deadline before it reads
// the store, where the reference reads the store first, having no wake to answer from. Outside a
// gather, `claim` stores `Expired` in the slot and the next `check` reads it, so a check that
// ignored its record would also change that first check after a claim; `settleOverwrites` is
// therefore checked in a branch only.
//
// Left out: an op guarded by two approvals, which the code checks in turn; a run without the
// revocation feature, which checks nothing; a fork's tail (`tests/test_governed_fork.py`); who
// may revoke (the root's register); how the event is named; and the op's own exactly-once: an op
// and its checkpoint are one step here. One death; safety only.

module revocation {
  const IN_BRANCH: bool

  // --- the design: each field set false is a rejected rule ---
  pure val design = { recorded: true, branchAtOnce: true }
  pure val flaws = { settleOverwrites: false, deadlineFirst: false }

  pure val OPS: Set[int] = Set(0, 1)
  pure val MAX_CRASHES: int = 1

  // --- durable (survives worker death) ---
  var revoked: Set[int]
  var slot: int -> str
  var opDone: int -> bool
  var ran: int -> int
  var crashes: int

  // --- ephemeral (lost on worker death: the walk) ---
  var alive: bool
  var pc: int -> str             // "check" | "record" | "run" | "done" | "refused"
  var seen: int -> str           // a branch's read before its record: "" | "present" | "absent"

  // --- ghosts for the properties ---
  var firstAnswer: int -> str    // the first answer a check gave: "" | "arrived" | "expired"
  var conflict: bool             // a later check of one op answered differently
  var onRecord: Set[int]         // ops whose check's answer or park has been recorded
  var revokedAtCheck: Set[int]   // ops revoked when the read behind that first record was made
  var lostRead: Set[int]         // ops whose branch read found no revocation and died unrecorded
  var parkedInBranch: bool       // a check parked the run mid-round
  var reread: Set[int]           // ops that ran, whose replayed check then read `Expired` back
                                 // with the revocation present
  var last: (str, int)

  action init = all {
    revoked' = Set(),
    slot' = OPS.mapBy(_ => "unsettled"),
    opDone' = OPS.mapBy(_ => false),
    ran' = OPS.mapBy(_ => 0),
    crashes' = 0,
    alive' = true,
    pc' = OPS.mapBy(_ => "check"),
    seen' = OPS.mapBy(_ => ""),
    firstAnswer' = OPS.mapBy(_ => ""),
    conflict' = false,
    onRecord' = Set(),
    revokedAtCheck' = Set(),
    lostRead' = Set(),
    parkedInBranch' = false,
    reread' = Set(),
    last' = ("init", -1),
  }

  // Outside a gather, op 1 is walked only once op 0 has ended; in a branch both are live.
  def walked(i: int): bool =
    IN_BRANCH or i == 0 or pc.get(0) == "done" or pc.get(0) == "refused"

  // A branch decides its own check, in two calls; with `branchAtOnce` false it waits as a
  // sequential check does.
  pure val branchDecides: bool = IN_BRANCH and design.branchAtOnce

  action answered(i: int, answer: str): bool = all {
    pc' = pc.set(i, if (answer == "arrived") "refused" else "run"),
    firstAnswer' = if (firstAnswer.get(i) == "") firstAnswer.set(i, answer) else firstAnswer,
    // An `if`, not `conflict or (...)`: quint reads an `or` on the right of a primed assignment
    // as a disjunction of actions, leaving the variable unassigned on one side.
    conflict' = if (conflict or (firstAnswer.get(i) != "" and firstAnswer.get(i) != answer)) true
                else false,
  }

  // The first record of op i's check, made from a read that found the revocation or not.
  action firstRecord(i: int, present: bool): bool = all {
    onRecord' = onRecord.union(Set(i)),
    revokedAtCheck' =
      if (not(onRecord.contains(i)) and present) revokedAtCheck.union(Set(i)) else revokedAtCheck,
  }

  // The revocation, emitted from outside at any time.
  action emit(i: int): bool = all {
    not(revoked.contains(i)),
    revoked' = revoked.union(Set(i)),
    slot' = slot, opDone' = opDone, ran' = ran, crashes' = crashes, alive' = alive, pc' = pc,
    seen' = seen, firstAnswer' = firstAnswer, conflict' = conflict, onRecord' = onRecord,
    revokedAtCheck' = revokedAtCheck, lostRead' = lostRead, parkedInBranch' = parkedInBranch, reread' = reread,
    last' = ("emit", i),
  }

  // The gate's check for op i, on the walk (a first run or a replay): a recorded answer is read
  // back; a branch reads the store; outside a gather, the engine's wait answers Arrived or parks,
  // one step here: Absurd's wait is one transaction that returns the payload or parks the run,
  // and a death before it commits leaves the check unbegun.
  action check(i: int): bool = all {
    alive, walked(i), pc.get(i) == "check",
    val s = slot.get(i)
    val present = revoked.contains(i)
    if (not(flaws.settleOverwrites) and (s == "arrived" or s == "expired"))
      all { answered(i, s), slot' = slot, alive' = alive, seen' = seen,
            onRecord' = onRecord, revokedAtCheck' = revokedAtCheck }
    else if (not(branchDecides) and flaws.deadlineFirst)
      all { answered(i, "expired"), slot' = slot.set(i, "expired"), alive' = alive,
            seen' = seen, firstRecord(i, present) }
    else if (branchDecides)
      all { pc' = pc.set(i, "record"), seen' = seen.set(i, if (present) "present" else "absent"),
            slot' = slot, alive' = alive, firstAnswer' = firstAnswer, conflict' = conflict,
            onRecord' = onRecord, revokedAtCheck' = revokedAtCheck }
    else if (present)
      all { answered(i, "arrived"), slot' = slot.set(i, "arrived"), alive' = alive,
            seen' = seen, firstRecord(i, true) }
    else
      all { slot' = slot.set(i, "parked"), alive' = false, pc' = pc, seen' = seen,
            firstAnswer' = firstAnswer, conflict' = conflict, firstRecord(i, false) },
    parkedInBranch' = if (IN_BRANCH and not(branchDecides) and slot.get(i) == "unsettled"
                          and not(revoked.contains(i))) true else parkedInBranch,
    reread' = if (slot.get(i) == "expired" and revoked.contains(i) and opDone.get(i))
                reread.union(Set(i)) else reread,
    revoked' = revoked, opDone' = opDone, ran' = ran, crashes' = crashes, lostRead' = lostRead,
    last' = ("check", i),
  }

  // A branch records the answer its read found, unless the design drops the record.
  action record(i: int): bool = all {
    alive, pc.get(i) == "record",
    val answer = if (seen.get(i) == "present") "arrived" else "expired"
    all {
      answered(i, answer),
      slot' = if (design.recorded) slot.set(i, answer) else slot,
      firstRecord(i, seen.get(i) == "present"),
    },
    seen' = seen.set(i, ""),
    revoked' = revoked, opDone' = opDone, ran' = ran, crashes' = crashes, alive' = alive,
    lostRead' = lostRead, parkedInBranch' = parkedInBranch, reread' = reread,
    last' = ("record", i),
  }

  // The claim the deadline wakes: Expired, whatever has landed since; the walk then replays.
  action claim(i: int): bool = all {
    not(alive), slot.get(i) == "parked",
    slot' = slot.set(i, "expired"),
    alive' = true,
    pc' = OPS.mapBy(_ => "check"),
    seen' = OPS.mapBy(_ => ""),
    revoked' = revoked, opDone' = opDone, ran' = ran, crashes' = crashes,
    firstAnswer' = firstAnswer, conflict' = conflict, onRecord' = onRecord,
    revokedAtCheck' = revokedAtCheck, lostRead' = lostRead, parkedInBranch' = parkedInBranch, reread' = reread,
    last' = ("claim", i),
  }

  // The resuming worker dies before it records the answer. The next run has no wake, so it asks
  // the store: Arrived if the revocation is there; otherwise it parks again.
  action dieInResume(i: int): bool = all {
    not(alive), slot.get(i) == "parked", crashes < MAX_CRASHES,
    crashes' = crashes + 1,
    slot' = if (revoked.contains(i)) slot.set(i, "arrived") else slot,
    alive' = revoked.contains(i),
    pc' = OPS.mapBy(_ => "check"),
    seen' = OPS.mapBy(_ => ""),
    revoked' = revoked, opDone' = opDone, ran' = ran,
    firstAnswer' = firstAnswer, conflict' = conflict, onRecord' = onRecord,
    revokedAtCheck' = revokedAtCheck, lostRead' = lostRead, parkedInBranch' = parkedInBranch, reread' = reread,
    last' = ("dieInResume", i),
  }

  // The approved op: its effect and its checkpoint together; a replay is served the checkpoint.
  action runOp(i: int): bool = all {
    alive, pc.get(i) == "run",
    pc' = pc.set(i, "done"),
    opDone' = opDone.set(i, true),
    ran' = if (opDone.get(i)) ran else ran.set(i, ran.get(i) + 1),
    revoked' = revoked, slot' = slot, crashes' = crashes, alive' = alive, seen' = seen,
    firstAnswer' = firstAnswer, conflict' = conflict, onRecord' = onRecord,
    revokedAtCheck' = revokedAtCheck, lostRead' = lostRead, parkedInBranch' = parkedInBranch, reread' = reread,
    last' = ("runOp", i),
  }

  // A worker's death and the replay that follows: the walk, and any branch read not yet
  // recorded, are lost; the durable record stays.
  action crashAndReplay: bool = all {
    alive, crashes < MAX_CRASHES,
    crashes' = crashes + 1,
    pc' = OPS.mapBy(_ => "check"),
    seen' = OPS.mapBy(_ => ""),
    lostRead' = lostRead.union(OPS.filter(i => seen.get(i) == "absent")),
    revoked' = revoked, slot' = slot, opDone' = opDone, ran' = ran, alive' = alive,
    firstAnswer' = firstAnswer, conflict' = conflict, onRecord' = onRecord,
    revokedAtCheck' = revokedAtCheck, parkedInBranch' = parkedInBranch, reread' = reread,
    last' = ("crash", -1),
  }

  action stutter: bool = all {
    revoked' = revoked, slot' = slot, opDone' = opDone, ran' = ran, crashes' = crashes,
    alive' = alive, pc' = pc, seen' = seen, firstAnswer' = firstAnswer, conflict' = conflict,
    onRecord' = onRecord, revokedAtCheck' = revokedAtCheck, lostRead' = lostRead,
    parkedInBranch' = parkedInBranch, reread' = reread,
    last' = ("stutter", -1),
  }

  action step = any {
    nondet i = OPS.oneOf()
    any { emit(i), check(i), record(i), claim(i), dieInResume(i), runOp(i) },
    crashAndReplay,
    stutter,
  }

  // --- safety ---

  // An op whose check is on record as revoked never runs.
  val neverRunsRevoked: bool = OPS.forall(i => slot.get(i) == "arrived" implies ran.get(i) == 0)

  // Every check of an op, first run or replay, gives the first answer.
  val firstAnswerKept: bool = not(conflict)

  // A replay never refuses an op that already ran.
  val noRunThenRefuse: bool = OPS.forall(i => not(opDone.get(i) and pc.get(i) == "refused"))

  // An op whose revocation the read behind its first record found never runs.
  val revokedFirstNeverRuns: bool =
    OPS.forall(i => revokedAtCheck.contains(i) implies ran.get(i) == 0)

  // A gather round never parks mid-round.
  val branchNeverParks: bool = not(parkedInBranch)

  invariant safe: bool = all {
    neverRunsRevoked, firstAnswerKept, noRunThenRefuse, revokedFirstNeverRuns,
    branchNeverParks,
  }

  // A revocation emitted after the check's first record never refuses the op. It holds in a
  // branch; outside a gather it fails, through a worker dying inside the resuming claim only.
  val noLateRefusal: bool =
    OPS.forall(i => pc.get(i) == "refused" implies revokedAtCheck.contains(i))

  // --- the states the properties quantify over, each reached, or a property assuming its case
  // would hold vacuously ---
  // A check records a revocation.
  observation reachedArrivedOnRecord: bool = OPS.exists(i => slot.get(i) == "arrived")
  // A revocation is emitted before its check.
  observation reachedRevokedFirst: bool = revokedAtCheck != Set()
  // An approved op runs.
  observation reachedDone: bool = OPS.exists(i => opDone.get(i))

  // --- the runs the tests replay on the code, each ending with the walk over: the negation of a
  // run's end, so the checker's counterexample is that run ---
  val walkEnded: bool = alive and OPS.forall(i => Set("done", "refused").contains(pc.get(i)))
  // One op's revocation is emitted before its check, which refuses it; the other runs.
  val neverEndsRevokedFirst: bool = not(walkEnded and reachedRevokedFirst and reachedDone)
  // Both ops run, a worker having died once.
  val neverEndsDoneAfterDeath: bool =
    not(walkEnded and crashes == 1 and OPS.forall(i => opDone.get(i)))
  // After an op has run and its revocation has landed, a replayed check reads the recorded
  // answer back.
  val neverEndsRunThenReread: bool = not(walkEnded and reread != Set())
}

// Outside a gather, on either engine.
module revocation_seq {
  import revocation(IN_BRANCH = false).*
  // A revocation emitted after the check's first record refuses the op: a worker dies inside the
  // resuming claim, and the next run, with no wake, asks the store.
  observation reachedLateRefusal: bool = not(noLateRefusal)
  val neverEndsLateRefusal: bool = not(walkEnded and reachedLateRefusal)
}

// Both checks in one gather round.
module revocation_branch {
  import revocation(IN_BRANCH = true).*
  // A read that found no revocation dies unrecorded, and the replay's read finds one emitted
  // since and refuses: the check had not happened.
  observation reachedRefusedAfterLostRead: bool =
    OPS.exists(i => pc.get(i) == "refused" and lostRead.contains(i))
  val neverEndsRefusedAfterLostRead: bool = not(walkEnded and reachedRefusedAfterLostRead)
}
