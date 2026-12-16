// Effective: `approval list | approval approve -`, two approvers and a cancel on one approval.
//
// `effective.operating.decide` takes three steps for each approval a stream names. It reads the
// store's parks, and refuses the stream with `NotWaiting` when the approval's park is gone. It
// delivers the decision under the park's name (`parked.answer`). It reads back the decision the
// name holds (`runread.delivered`), and its record's `took_effect` says whether that decision is
// its own. An event is first write wins on both engines, so of two approvers who both read the
// park before either delivers, the decision delivered second is discarded.
//
// A delivered decision takes the park off the store's list and makes the run ready; a worker then
// resumes it, and the run completes on an approval and fails on a rejection. A cancel ends a run
// that has not finished, and takes its park off the list too. An approver that read the park
// before the cancel still delivers: its decision stands under the name, and the run stays
// cancelled.
//
// The checked instance: one approval, two approvers. Approver 1 approves and approver 2 rejects,
// so the run's ending names the decision that stood.
//
// | variable   | holds                                                              |
// |------------|--------------------------------------------------------------------|
// | parked     | whether the store lists the approval's park                        |
// | delivered  | the approver whose decision the park's name holds; 0 before any    |
// | runState   | waiting, ready, completed, failed, or cancelled                    |
// | pc         | each approver's place: idle, read, delivered, done, or refused     |
// | tookEffect | each approver's record: whether the name holds its decision        |
// | last       | the step taken, and its approver; 0 for a step no approver takes   |
//
// Replayed on both engines by
// `test_each_run_of_the_operating_model_decides_as_the_model_on_both_engines`
// (`tests/test_operating_laws.py`), whose module states the laws these invariants check.

module operating_pipe {
  pure val APPROVERS: Set[int] = Set(1, 2)

  // The design: each field set false is a rule the design rejects. `readBack` false: a record
  // reports every decision it delivered as taking effect. `checkFirst` false: an approver
  // delivers, and only then finds the park gone. `firstWriteWins` false: an engine whose later
  // delivery overwrites the name.
  pure val design = { readBack: true, checkFirst: true, firstWriteWins: true }
  pure def decisionOf(r: int): str = if (r == 1) "approve" else "reject"

  var parked: bool
  var delivered: int
  var runState: str
  var pc: int -> str
  var tookEffect: int -> bool
  var last: (str, int)
  var cancelledWaiting: bool

  action init = all {
    parked' = true, delivered' = 0, runState' = "waiting",
    pc' = APPROVERS.mapBy(_ => "idle"), tookEffect' = APPROVERS.mapBy(_ => false),
    last' = ("init", 0), cancelledWaiting' = false,
  }

  // The approver reads the parks: the approval's park listed, or the stream refused.
  action read(r: int): bool = all {
    pc.get(r) == "idle",
    pc' = pc.set(r, if (parked or not(design.checkFirst)) "read" else "refused"),
    parked' = parked, delivered' = delivered, runState' = runState, tookEffect' = tookEffect,
    last' = ("read", r), cancelledWaiting' = cancelledWaiting,
  }

  // The approver delivers under the park's name; the first delivery stands.
  action deliver(r: int): bool = all {
    pc.get(r) == "read",
    pc' = pc.set(r, if (parked or design.checkFirst) "delivered" else "refused"),
    delivered' = if (delivered == 0 or not(design.firstWriteWins)) r else delivered,
    parked' = false,
    runState' = if (runState == "waiting") "ready" else runState,
    tookEffect' = tookEffect, last' = ("deliver", r), cancelledWaiting' = cancelledWaiting,
  }

  // The approver reads back the decision the name holds, for its record.
  action readBack(r: int): bool = all {
    pc.get(r) == "delivered",
    pc' = pc.set(r, "done"),
    tookEffect' = tookEffect.set(r, if (design.readBack) delivered == r else true),
    parked' = parked, delivered' = delivered, runState' = runState, last' = ("readBack", r),
    cancelledWaiting' = cancelledWaiting,
  }

  action cancel = all {
    runState == "waiting" or runState == "ready",
    runState' = "cancelled", parked' = false,
    delivered' = delivered, pc' = pc, tookEffect' = tookEffect, last' = ("cancel", 0),
    cancelledWaiting' = runState == "waiting",
  }

  // A worker resumes a ready run under the decision that stood.
  action work = all {
    runState == "ready",
    runState' = if (decisionOf(delivered) == "approve") "completed" else "failed",
    parked' = parked, delivered' = delivered, pc' = pc, tookEffect' = tookEffect,
    last' = ("work", 0), cancelledWaiting' = cancelledWaiting,
  }

  val settled: bool =
    APPROVERS.forall(r => pc.get(r) == "done" or pc.get(r) == "refused") and runState != "ready"

  action stutter = all {
    settled,
    parked' = parked, delivered' = delivered, runState' = runState, pc' = pc,
    tookEffect' = tookEffect,
    last' = ("stutter", 0), cancelledWaiting' = cancelledWaiting,
  }

  action step = any {
    nondet r = oneOf(APPROVERS)
    any { read(r), deliver(r), readBack(r) },
    cancel, work, stutter,
  }

  // --- invariants ---

  // L2: of the approvers who acted at once, one record at most says its decision took effect.
  invariant oneStands: bool = APPROVERS.filter(r => tookEffect.get(r)).size() <= 1

  // Each record says truly whether the name holds its decision.
  invariant recordsTrue: bool =
    APPROVERS.forall(r => pc.get(r) == "done" implies (tookEffect.get(r) iff delivered == r))

  // L3: an approver whose stream was refused decided nothing.
  invariant refusedDecidesNothing: bool =
    APPROVERS.forall(r => pc.get(r) == "refused" implies delivered != r)

  // A run that a worker resumed ended as the decision that stood says.
  invariant runFollowsTheDecisionThatStood: bool =
    (runState == "completed" implies delivered == 1)
      and (runState == "failed" implies delivered == 2)

  // --- observations ---
  observation reachedCompleted: bool = runState == "completed"
  observation reachedFailed: bool = runState == "failed"
  observation reachedOneDiscarded: bool =
    APPROVERS.forall(r => pc.get(r) == "done") and APPROVERS.exists(r => not(tookEffect.get(r)))
  observation reachedRefused: bool = APPROVERS.exists(r => pc.get(r) == "refused")
  observation reachedStoodOnCancelled: bool =
    runState == "cancelled" and APPROVERS.exists(r => tookEffect.get(r))

  // --- witnesses: runs replayed on both engines, each registered to be violated ---
  val neverBothDecided: bool = not(settled and reachedOneDiscarded and runState != "cancelled")
  val neverRefusedAfterADecision: bool =
    not(settled and pc.get(2) == "refused" and pc.get(1) == "done" and runState != "cancelled")
  val neverStoodOnCancelled: bool =
    not(settled and reachedStoodOnCancelled and cancelledWaiting and pc.get(2) == "refused")

  val vars = (parked, delivered, runState, pc, tookEffect, last, cancelledWaiting)
}
