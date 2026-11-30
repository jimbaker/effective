// A gather round and its barrier, as the durable handler runs them (`DurableHandler._run_gather`,
// `_join`, and `_rearm`, `handlers/base.py`'s `branch_slot` and `barrier_errors`).
//
// The workflow is `Step(1); gather([b0, b1]); Step(9)`, and branch b is
// `Step(before(b)); x = await_event(e_b); refuse if x denies; Step(after(b))`. Each event is
// emitted once, approving or denying. One claim walks the task from the top:
//
// * a step with a checkpoint replays it; one without runs its effect and records it;
// * each branch runs to its end in the round, its slot a value, a park, a refusal, or an error. A
//   branch's await peeks: an event stored binds there, and a missing one ends the branch as a
//   park (`_GatherPark`, a value at the barrier through `BranchParked`). Its later ops wait for a
//   replay, and its siblings run on. A branch reads only the store and its own record, and the
//   branches write disjoint checkpoints, so their interleaving inside the round changes no slot,
//   and the round is one step here, as in `branch_bounded_wait.qnt`;
// * the barrier: an error other than a refusal fails the attempt now, a park beside it or not
//   (the engine's retry replays the record); refusals with no branch parked are thrown into the
//   workflow, which catches them and returns them; refusals beside a park wait for the replay
//   that completes the round; a park re-arms, the branches' events in branch order, the first
//   one still missing parking the task on it; every one stored is the wake race, and the task is
//   re-queued with no attempt spent (`repark`); with no park, the branches' values join and the
//   walk goes on.
//
// An event a branch's peek missed can land before the barrier re-arms (`claim(late, _)`), which
// is how the wake race is reached. An emit wakes a task parked on that event. One step's effect
// may fail once (`claim(_, fault)`), an error other than a refusal.
//
// The environment is restricted: a claim brings at most one late event, which approves, and a claim
// with a failing step brings none; two late events in one claim, a late denial, and an event
// landing in a claim whose step fails are outside this instance.
//
// Out of scope: the window between an effect and its checkpoint (`ledger-window`, `Ledger.lean`);
// bounded waits and sleeps in a branch (`branch_bounded_wait.qnt`); a nested gather, whose
// barrier hands its lowest park to its parent; the names (`distinct-names`, `Keys.lean`); the meter's fold
// (`budget_confluence.qnt`); a barrier that abandons branches still running (`IncompleteJoin`),
// which ends the attempt with nothing said to the store; and the engines' attempt limit.
//
// The `neverEnds*` witnesses below end with the task done or refused. `just formal-traces` writes
// a run reaching each, and `test_each_run_of_the_gather_model_runs_as_the_model_on_both_engines`
// (`tests/test_gather_replay.py`) drives both engines through it.

module gather {
  // TOGGLES (the shipped design is the value given; each other value is a design the code does not
  // take, and its tooth in `scripts/formal_checks.sh` names what it breaks):
  // - `commitEach`: false keeps a branch's checkpoints in memory until its gather completes;
  // - `parkEndsBranch`: false answers a missing event's await with a value, and the branch goes on;
  // - `refusalsWait`: false throws a round's refusals into the workflow beside a parked branch;
  // - `onRace`: "retry" is `GatherWakeRace`, the fallback on a ctx without `repark`, which spends
  //   an attempt; "join" joins with the parked branches' later ops unrun;
  // - `parkByName`: false parks under a name no emit composes, as a re-arm that drops a scope's
  //   frames would.
  pure val design = {
    commitEach: true, parkEndsBranch: true, refusalsWait: true, onRace: "repark", parkByName: true,
  }

  // Imported from Lean, facts the model takes rather than re-derives:
  // - `Effective.Step.replay_stable` (`replay`): an op whose name the record holds replays it,
  //   whatever else holds, so a claim runs no effect for a step `record` holds (`branch`);
  // - `Effective.Keys.walk_nodup` (`distinct-names`): the walk gives every op a key of its own, so the
  //   model's step numbers stand for distinct checkpoint names, each branch's apart from its
  //   sibling's and the parent's, which is why a round's interleaving changes no slot.
  assume Step_replayStable = true
  assume Keys_walkNodup = true

  pure val BRANCHES: Set[int] = Set(0, 1)
  pure def before(b: int): int = 2 + b
  pure def after(b: int): int = 4 + b
  pure val FIRST: int = 1
  pure val LAST: int = 9
  pure val STEPS: Set[int] = Set(1, 2, 3, 4, 5, 9)
  pure val MAX_FAULTS: int = 1
  // The name a park waits on under `parkByName = false`, which no emit wakes.
  pure def unheard(b: int): int = 10 + b

  var emitted: int -> str     // per branch: "" until its event is emitted, then "approve" | "deny"
  var record: Set[int]        // the steps checkpointed, durable
  var runs: int -> int        // per step: how many times its effect ran
  var phase: str              // "ready" (claimable) | "parked" | "done" | "refused"
  var waitingOn: int          // the event the task is parked on, or -1
  var refusedBy: Set[int]     // the branches whose refusals the workflow caught
  var attempts: int           // the engine's attempt count
  var faults: int             // the step failures injected so far
  // ghosts
  var raced: bool             // a barrier found every parked branch's event stored
  var refusalWaited: bool     // a refusal waited beside a parked branch
  var faultBesidePark: bool   // an error failed an attempt in which a branch parked
  var replayed: bool          // a claim replayed a branch step an earlier claim recorded
  var bothOpen: bool          // a barrier re-armed with both branches' events missing
  var last: (str, int, int)   // the action, as `("claim", late, fault)`, `("approve", b, -1)`,
                              // `("deny", b, -1)` or `("stutter", -1, -1)`, for replay

  action init = all {
    emitted' = BRANCHES.mapBy(_ => ""),
    record' = Set(),
    runs' = STEPS.mapBy(_ => 0),
    phase' = "ready", waitingOn' = -1, refusedBy' = Set(),
    attempts' = 1, faults' = 0,
    raced' = false, refusalWaited' = false, faultBesidePark' = false, replayed' = false,
    bothOpen' = false,
    last' = ("init", -1, -1),
  }

  // Branch b's round over the checkpoints `rec` and the events `ev`, its first step with no
  // checkpoint failing when `faulty`: its slot, and the steps whose effects it ran.
  pure def branch(b: int, rec: Set[int], ev: int -> str, faulty: bool): { slot: str, ran: Set[int] } =
    val ran1 = if (rec.contains(before(b))) Set() else Set(before(b))
    if (faulty and not(rec.contains(before(b)))) { slot: "raised", ran: Set() }
    else if (ev.get(b) == "" and design.parkEndsBranch) { slot: "parked", ran: ran1 }
    else if (ev.get(b) == "deny") { slot: "refused", ran: ran1 }
    else if (faulty and not(rec.contains(after(b)))) { slot: "raised", ran: ran1 }
    else { slot: "value", ran: ran1.union(if (rec.contains(after(b))) Set() else Set(after(b))) }

  // One claim: the round, then the barrier. `late` is a branch whose event lands after its peek
  // missed it and before the re-arm, or -1; `fault` a branch one of whose steps fails, or -1.
  action claim(late: int, fault: int): bool =
    val main = if (record.contains(FIRST)) Set() else Set(FIRST)
    val r = BRANCHES.mapBy(b => branch(b, record, emitted, b == fault))
    val parked = BRANCHES.filter(b => r.get(b).slot == "parked")
    val refused = BRANCHES.filter(b => r.get(b).slot == "refused")
    val raised = BRANCHES.filter(b => r.get(b).slot == "raised")
    val ran = BRANCHES.fold(main, (acc, b) => acc.union(r.get(b).ran))
    val ev = if (late >= 0) emitted.set(late, "approve") else emitted
    val open = parked.filter(b => ev.get(b) == "")
    val delivers = refused != Set() and (parked == Set() or not(design.refusalsWait))
    val race = raised == Set() and not(delivers) and parked != Set() and open == Set()
    val outcome =
      if (raised != Set()) "retry"
      else if (delivers) "refused"
      else if (parked == Set()) "join"
      else if (open != Set()) "park"
      else if (design.onRace == "join") "join"
      else if (design.onRace == "retry") "retry"
      else "repark"
    val joined = outcome == "join"
    val effects = ran.union(if (joined and not(record.contains(LAST))) Set(LAST) else Set())
    val kept = if (design.commitEach or joined or outcome == "refused") ran else main
    val lowestOpen = open.fold(BRANCHES.size(), (m, b) => if (b < m) b else m)
    all {
      phase == "ready",
      fault == -1 or (faults < MAX_FAULTS and late == -1 and raised.contains(fault)),
      late == -1 or (parked.contains(late) and emitted.get(late) == ""),
      emitted' = ev,
      record' = record.union(kept).union(if (joined) Set(LAST) else Set()),
      runs' = STEPS.mapBy(s => runs.get(s) + (if (effects.contains(s)) 1 else 0)),
      phase' =
        if (outcome == "refused") "refused"
        else if (outcome == "park") "parked"
        else if (outcome == "join") "done"
        else "ready",
      waitingOn' =
        if (outcome != "park") -1
        else if (design.parkByName) lowestOpen
        else unheard(lowestOpen),
      refusedBy' = if (outcome == "refused") refused else refusedBy,
      attempts' = if (outcome == "retry") attempts + 1 else attempts,
      faults' = if (fault >= 0) faults + 1 else faults,
      raced' = (raced or race),
      refusalWaited' = (refusalWaited or (refused != Set() and parked != Set()
        and not(delivers) and raised == Set())),
      faultBesidePark' = (faultBesidePark or (raised != Set() and parked != Set())),
      replayed' = (replayed or BRANCHES.exists(b => record.contains(before(b)))),
      bothOpen' = (bothOpen or (outcome == "park" and open == BRANCHES)),
      last' = ("claim", late, fault),
    }

  // Branch b's event is emitted, waking a task parked on it.
  action emit(b: int, verdict: str): bool = all {
    emitted.get(b) == "",
    emitted' = emitted.set(b, verdict),
    phase' = if (phase == "parked" and waitingOn == b) "ready" else phase,
    waitingOn' = if (phase == "parked" and waitingOn == b) -1 else waitingOn,
    record' = record, runs' = runs, refusedBy' = refusedBy, attempts' = attempts,
    faults' = faults, raced' = raced, refusalWaited' = refusalWaited,
    faultBesidePark' = faultBesidePark, replayed' = replayed, bothOpen' = bothOpen,
    last' = (verdict, b, -1),
  }

  action emitAny(b: int): bool = any { emit(b, "approve"), emit(b, "deny") }

  action stutter = all {
    emitted' = emitted, record' = record, runs' = runs, phase' = phase, waitingOn' = waitingOn,
    refusedBy' = refusedBy, attempts' = attempts, faults' = faults, raced' = raced,
    refusalWaited' = refusalWaited, faultBesidePark' = faultBesidePark, replayed' = replayed,
    bothOpen' = bothOpen, last' = ("stutter", -1, -1),
  }

  action step = any {
    nondet late = Set(-1, 0, 1).oneOf()
    nondet fault = Set(-1, 0, 1).oneOf()
    claim(late, fault),
    nondet b = BRANCHES.oneOf()
    emitAny(b),
    stutter,
  }

  // --- safety ---

  // Each step's effect runs once: a branch's checkpoint is committed at its op, so a park, a
  // refusal or a failed attempt elsewhere in the round keeps it for the replay.
  val effectsOnce: bool = STEPS.forall(s => runs.get(s) <= 1)

  // A branch's step after its await is recorded only once its event approved it.
  val awaitHonored: bool =
    BRANCHES.forall(b => record.contains(after(b)) implies emitted.get(b) == "approve")

  // The walk goes on past the gather only once every branch has run to its end.
  val joinedWhole: bool = phase == "done" implies BRANCHES.forall(b => record.contains(after(b)))

  // The refusals the workflow catches are every branch's that refuses: thrown only once each
  // branch's event is in.
  val refusalsWhole: bool = phase == "refused" implies (
    BRANCHES.forall(b => emitted.get(b) != "")
    and refusedBy == BRANCHES.filter(b => emitted.get(b) == "deny"))

  // Only a failed step spends an attempt; the wake race does not.
  invariant raceSpendsNoAttempt: bool = attempts == 1 + faults

  invariant safe: bool = all { effectsOnce, awaitHonored, joinedWhole, refusalsWhole }

  // A parked task waits on a branch's event still to be emitted, which wakes it.
  invariant noDeadlock: bool =
    phase == "parked" implies (BRANCHES.contains(waitingOn) and emitted.get(waitingOn) == "")

  // --- liveness ---

  val terminated: bool = phase == "done" or phase == "refused"

  val vars = (emitted, record, runs, phase, waitingOn, refusedBy, attempts, faults)

  // A claimable task is claimed, and each branch's event is emitted, in time.
  temporal fairness =
    weakFair(claim(-1, -1), vars) and weakFair(emitAny(0), vars) and weakFair(emitAny(1), vars)

  temporal liveness = fairness implies eventually(terminated)

  // NON-VACUITY GUARD: expected to be VIOLATED, by a fair run that ends, so `fairness` is
  // satisfiable and `liveness` is not hollow (`FORMAL_EXPECT_VIOLATION`).
  temporal nonVacuityWitness = fairness implies always(not(terminated))

  // --- the states the properties quantify over, each reached ---
  observation reachedDone: bool = phase == "done"
  observation reachedRefused: bool = phase == "refused"
  observation reachedParked: bool = phase == "parked"
  observation reachedWakeRace: bool = raced
  observation reachedRefusalWaited: bool = refusalWaited
  observation reachedFaultBesidePark: bool = faultBesidePark
  observation reachedReplay: bool = replayed
  observation reachedBothOpen: bool = bothOpen

  // Runs that end, each written as a trace the replay test runs on both engines
  // (`scripts/quint_traces.py`): violated where reachable.
  val neverEndsDone: bool = not(phase == "done" and replayed)
  val neverEndsDoneFromBothOpen: bool = not(phase == "done" and bothOpen)
  val neverEndsDoneAfterRace: bool = not(phase == "done" and raced)
  val neverEndsRefusedAfterWait: bool = not(phase == "refused" and refusalWaited)
  val neverEndsDoneAfterFault: bool = not(phase == "done" and faultBesidePark)
}
