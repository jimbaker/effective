// Effective: a `govern` gate's park, absorbed by replay
//
// The companion to `formal/lean/Effective/Govern.lean`, which owns the gate's verdict (`combine`:
// refuse dominates park, order-freedom, no silent proceed) and leaves out the protocol around it.
// This model is that protocol as `govern`'s `gate_layer` and the durable handler run it.
//
// The code's machine. A claim runs the task from the top. At each gated op the gate builds a
// fresh `GateState` (run-scoped answers come back from the handler's per-run scope, which the
// same claim rebuilt from the earlier ops), asks every policy, and combines:
// - `Proceed`: the op runs, or replays from its checkpoint;
// - `Refuse`: `Refused` is raised into the workflow;
// - `Park` with `max_passes` decisions absorbed: `Refused`, "did not settle";
// - `Park`: an `AwaitEvent` on `GateState.park_name`. An event under that name is read back. One
//   that names another effect than the op's is `Unbound`, a `Refused` raised into the workflow
//   before any policy reads it (`refuse_an_unbound_decision`); any other is absorbed
//   (`GateState.absorb`: each policy's answer appended, `pass_n` advanced) and the gate asks
//   again. With no event the task parks on the name and the claim ends.
// Only the checkpoints and the events outlive a claim, so the next claim reads every decision
// again by its name. So the safety of the protocol is a property of the name.
//
// Workflow: two calls of one tool (ops 0 and 1, the same op key placed twice), each gated, inside
// a `try` that returns which op was refused. Policies, as the tests' `grants_once_for_the_run`
// and `permission.as_policy` (generalized to a threshold):
// - `budget`, an accumulator: proceeds once the run's grants (`run_answers_for`) total NEED;
// - `permission`, a settlement: the op's latest answer (`answers_for`) approves or refuses; with
//   none, it parks.
// An approver answers the name the task is parked on, once per name (an event is first-write-wins
// on both engines), with a grant of 0 or 1 and an approval or a rejection, whichever policies
// asked, on the op's effect or on another.
// The gate files an answer only under a policy that asked (`_answered`, under
// `Feature.ROUTED_ANSWERS`, which a run spawned by this release holds).
//
// The checked instance: two calls, NEED = 2, at most MAX_PASSES = 2 decisions absorbed per op,
// grants of 0 or 1. A decision answers every policy, and its answers name one effect. The counter
// design's runs are cut at CAP.
//
// Assumed: an op's effect is a fixed value, which reading leaves as it was. The gate holds the code
// to that for an iterator, which it refuses (`tests/test_effect.py`). A list the workflow changes
// after the gate has read it is outside the model.
//
// Out of scope: the run and generation coordinates (`run_id`, `generation`), held by
// `test_two_runs_under_distinct_gates_are_isolated_on_both_engines` and `respawn`'s tests; the
// revocation check (`revocation.qnt`); the ledger's `approval_requested` and `approval_decided`
// rows; a decision that leaves an asking policy unanswered (`Feature.PENDING_REQUESTS`); a run
// spawned before `Feature.ROUTED_ANSWERS`; a claim that dies part way (a step's checkpoint window,
// `ledger-window`); the engine's wake race at a top-level await; a gated op inside a gather
// branch.
//
// Replayed on both engines by
// `test_each_run_of_the_govern_model_runs_as_the_model_on_both_engines`
// (`tests/test_govern_replay.py`).

module govern_park {
  pure val LAST: int = 1         // ops 0..LAST, one tool called twice
  pure val NEED: int = 2         // the grants the run holds before `budget` proceeds
  pure val MAX_PASSES: int = 2   // `DEFAULT_MAX_PASSES`, scaled down
  pure val CAP: int = 4          // the in-process counter's bound, for the counter design only

  // The design. Each tooth changes one design choice the code rejected; the rejection's tooth
  // changes routing and the refusal's rank together:
  // - nameHasOp: the name carries the op's placement (`op_key`, `occurrence`). False is the
  //   run-wide `govern:{gate}:{run_id}:{pass_n}` that `tests/test_govern_op_scope.py` records:
  //   one approval settles every later op.
  // - nameHasPass: the name carries `pass_n`. False re-reads the first decision at every pass.
  // - passFromRecord: `pass_n` counts the decisions this claim absorbed. False takes it from a
  //   counter in the gate's closure, which outlives the claim and dies with the worker (the
  //   closure `layer_run_state`'s comment in `gate_layer` warns against).
  // - routedAnswers, refuseDominates: the gate files an answer only under a policy that asked, and
  //   `combine` ranks a refusal over a park. Either alone keeps a rejection standing; both false
  //   is a run spawned before `Feature.ROUTED_ANSWERS` under a park-first `combine`, where the
  //   gate asks again past a rejection and files the next decision's approval.
  // - effectChecked: the gate refuses a decision on another effect than the op's. False absorbs
  //   it, so an approval given for one payment runs whatever the op became under it.
  pure val design = { nameHasOp: true, nameHasPass: true, passFromRecord: true,
                      routedAnswers: true, refuseDominates: true, effectChecked: true }

  type Name = (int, int)   // (the op, or -1 without it; the pass, or the counter)
  type Request = { op: int, pass: int, budget: bool, permission: bool }   // the question a park asks
  type Decision = { grant: int, approve: bool, bound: bool }   // bound: on the op's effect
  type Ran = { grants: int, counted: int, approval: Name }

  pure val NONE: Name = (-2, -2)
  pure val NO_REQUEST: Request = { op: -1, pass: -1, budget: false, permission: false }

  // --- the store: what outlives a claim ---
  var events: Name -> Decision   // the decisions, by name
  var record: Set[int]           // the ops whose checkpoint is committed
  // --- the task, as the engine shows it ---
  var phase: str                 // "ready" | "parked" | "done" | "refused"
  var waitingOn: Name            // the name a parked task waits on
  var refusedAt: int             // the op `Refused` was raised at
  var refusal: str               // "reject" | "passes" | "unbound"
  // --- the worker's process ---
  var counter: int               // the counter design's pass source; 0 under the shipped design
  // --- ghosts ---
  var waitingAs: Request             // the question the parked task asks
  var askedAs: Name -> Request       // the question each decision answered
  var ranOn: int -> Ran          // per op that ran: the grants emitted and counted, the approval
  var deepest: int               // the most decisions one op absorbed
  var last: (str, int, bool, bool)

  pure def nameOf(k: int, p: int, c: int): Name =
    (if (design.nameHasOp) k else -1,
     if (not(design.passFromRecord)) c else if (design.nameHasPass) p else 0)

  pure def combine(budget: str, permission: str): str =
    if (design.refuseDominates)
      if (permission == "refuse") "refuse"
      else if (budget == "park" or permission == "park") "park"
      else "proceed"
    else
      if (budget == "park" or permission == "park") "park"
      else if (permission == "refuse") "refuse"
      else "proceed"

  type Run = { k: int, p: int, c: int, grants: int, answers: List[bool], approval: Name,
               outcome: str, at: Name, parkAs: Request, rec: Set[int], ran: int -> Ran,
               refusedAt: int, refusal: str, deepest: int }

  // One pass through the gate (or past the last op), as `gate_layer`'s loop takes it.
  pure def gateStep(ev: Name -> Decision, emitted: int, s: Run): Run =
    if (s.outcome != "running") s
    else if (s.k > LAST) s.with("outcome", "done")
    else
      val budget = if (s.grants >= NEED) "proceed" else "park"
      val n = s.answers.length()
      val permission = if (n == 0) "park" else if (s.answers[n - 1]) "proceed" else "refuse"
      val verdict = combine(budget, permission)
      if (verdict == "proceed")
        s.with("ran", if (s.rec.contains(s.k)) s.ran
                      else s.ran.put(s.k, { grants: emitted, counted: s.grants,
                                              approval: s.approval }))
         .with("rec", s.rec.union(Set(s.k)))
         .with("k", s.k + 1).with("p", 0).with("answers", List()).with("approval", NONE)
      else if (verdict == "refuse")
        s.with("outcome", "refused").with("refusedAt", s.k).with("refusal", "reject")
      else if (s.p == MAX_PASSES)
        s.with("outcome", "refused").with("refusedAt", s.k).with("refusal", "passes")
      else
        val name = nameOf(s.k, s.p, s.c)
        val s1 = s.with("c", if (design.passFromRecord) s.c else s.c + 1)
        val asking = { op: s.k, pass: s.p, budget: budget == "park",
                       permission: permission == "park" }
        val toBudget = asking.budget or not(design.routedAnswers)
        val toPermission = asking.permission or not(design.routedAnswers)
        if (ev.keys().contains(name) and design.effectChecked and not(ev.get(name).bound))
          s1.with("outcome", "refused").with("refusedAt", s.k).with("refusal", "unbound")
        else if (ev.keys().contains(name))
          s1.with("grants", if (toBudget) s.grants + ev.get(name).grant else s.grants)
            .with("answers", if (toPermission) s.answers.append(ev.get(name).approve)
                             else s.answers)
            .with("approval", if (toPermission) name else s.approval)
            .with("p", s.p + 1)
            .with("deepest", if (s.p + 1 > s.deepest) s.p + 1 else s.deepest)
        else s1.with("outcome", "park").with("at", name).with("parkAs", asking)

  val emittedGrants: int = events.keys().fold(0, (acc, n) => acc + events.get(n).grant)

  action init = all {
    events' = Map(), record' = Set(), phase' = "ready", waitingOn' = NONE, refusedAt' = -1,
    refusal' = "", counter' = 0, waitingAs' = NO_REQUEST, askedAs' = Map(), ranOn' = Map(),
    deepest' = 0, last' = ("init", -1, false, false),
  }

  // One claim: the task from the top until it parks, is refused or completes.
  action claim = all {
    phase == "ready",
    counter < CAP,
    val start: Run = { k: 0, p: 0, c: counter, grants: 0, answers: List(), approval: NONE,
                       outcome: "running", at: NONE, parkAs: NO_REQUEST, rec: record, ran: ranOn,
                       refusedAt: -1, refusal: "", deepest: deepest }
    val r = range(0, 2 * (LAST + 1) * (MAX_PASSES + 1) + 1)
              .foldl(start, (s, _) => gateStep(events, emittedGrants, s))
    all {
      phase' = if (r.outcome == "park") "parked" else r.outcome,
      waitingOn' = r.at, waitingAs' = r.parkAs,
      refusedAt' = r.refusedAt, refusal' = r.refusal,
      record' = r.rec, ranOn' = r.ran, counter' = r.c, deepest' = r.deepest,
      events' = events, askedAs' = askedAs,
      last' = ("claim", -1, false, false),
    },
  }

  // The approver answers the name the task is parked on, and the task wakes.
  action answer(grant: int, approve: bool, bound: bool): bool = all {
    phase == "parked",
    not(events.keys().contains(waitingOn)),
    events' = events.put(waitingOn, { grant: grant, approve: approve, bound: bound }),
    askedAs' = askedAs.put(waitingOn, waitingAs),
    phase' = "ready",
    waitingOn' = waitingOn, waitingAs' = waitingAs, refusedAt' = refusedAt, refusal' = refusal,
    record' = record, ranOn' = ranOn, counter' = counter, deepest' = deepest,
    last' = ("answer", grant, approve, bound),
  }

  action answerAny = all {
    nondet grant = oneOf(Set(0, 1))
    nondet approve = oneOf(Set(true, false))
    nondet bound = oneOf(Set(true, false))
    answer(grant, approve, bound),
  }

  // The worker dies between claims and a fresh one takes the task. The process held only the
  // counter, which the shipped design leaves at 0, so the model takes a death only when there is
  // a counter to lose.
  action die = all {
    counter != 0,
    counter' = 0,
    events' = events, record' = record, phase' = phase, waitingOn' = waitingOn,
    waitingAs' = waitingAs, refusedAt' = refusedAt, refusal' = refusal, askedAs' = askedAs,
    ranOn' = ranOn, deepest' = deepest, last' = ("die", -1, false, false),
  }

  val ended: bool = phase == "done" or phase == "refused"

  // At a settled task, so a run that ends is not read as a deadlock.
  action stutter = all {
    ended,
    events' = events, record' = record, phase' = phase, waitingOn' = waitingOn,
    waitingAs' = waitingAs, refusedAt' = refusedAt, refusal' = refusal, counter' = counter,
    askedAs' = askedAs, ranOn' = ranOn, deepest' = deepest, last' = ("stutter", -1, false, false),
  }

  action step = any { claim, answerAny, die, stutter }

  // --- safety ---

  // Each grant counts at most once: when an op runs, the grants the gate counted for the run are
  // no more than the approvers gave. Broken by a name without the pass, where the gate reads
  // its first decision again as its second.
  val grantsCountedOnce: bool =
    ranOn.keys().forall(k => ranOn.get(k).counted <= ranOn.get(k).grants)

  // An approval settles the op it was asked for. Broken by a run-wide name, where op 1 reads
  // op 0's approval and runs with no question asked.
  val approvalSettlesItsOwnOp: bool =
    ranOn.keys().forall(k => askedAs.get(ranOn.get(k).approval).op == k)

  // A rejected op never runs: no op runs after a decision rejected it while `permission` asked.
  // Broken only with both the routing and the refusal's rank gone (`design`'s comment).
  val rejectionStands: bool =
    ranOn.keys().forall(k => events.keys().forall(n =>
      events.get(n).approve or not(askedAs.get(n).permission) or askedAs.get(n).op != k))

  // A decision once given is read back: the task never waits on a question already answered under
  // another name. Broken by the counter design: a counter kept across claims makes the replay
  // ask an answered question again under a fresh name, and the decision is stranded under the
  // first.
  val noDecisionStranded: bool =
    phase == "parked" implies events.keys().forall(n =>
      (askedAs.get(n).op, askedAs.get(n).pass) != (waitingAs.op, waitingAs.pass))

  // An op runs only on decisions made for its effect. Broken by a gate that reads a decision on
  // another effect as one on its own.
  val decidedOnItsEffect: bool =
    ranOn.keys().forall(k => events.keys().forall(n =>
      events.get(n).bound or askedAs.get(n).op != k))

  invariant safe = all { grantsCountedOnce, approvalSettlesItsOwnOp, rejectionStands,
                         noDecisionStranded, decidedOnItsEffect }

  // --- liveness ---

  // A fair claimer and approver. `die` is not fair: a death is possible, never owed.
  temporal fairness = weakFair(claim, vars) and weakFair(answerAny, vars)

  // The gate settles: an approver who keeps granting too little gets a refusal at MAX_PASSES.
  temporal liveness = fairness implies eventually(ended)

  // `liveness` would hold vacuously if no fair run existed. This claims no fair run settles, and
  // the check expects its violation: the counterexample is a fair run that settles.
  temporal nonVacuityWitness = fairness implies always(not(ended))

  // --- observations and witnesses ---

  observation reachedDone: bool = phase == "done"
  observation reachedRejection: bool = phase == "refused" and refusal == "reject"
  observation reachedMaxPasses: bool = phase == "refused" and refusal == "passes"
  observation reachedUnbound: bool = phase == "refused" and refusal == "unbound"
  observation reachedTwoDecisions: bool = deepest == MAX_PASSES
  observation reachedSecondPark: bool = phase == "parked" and waitingAs.op == 1
  observation reachedUnaskedRejection: bool =
    events.keys().exists(n => not(events.get(n).approve) and not(askedAs.get(n).permission))

  // The runs `just formal-traces` writes for the replay, each as the counterexample to a claim
  // that it never happens.
  val neverEndsDoneOnApprovals: bool = not(reachedDone and not(reachedUnaskedRejection))
  val neverEndsDonePastAnUnaskedRejection: bool = not(reachedDone and reachedUnaskedRejection)
  val neverEndsRejected: bool = not(reachedRejection)
  val neverEndsRejectedAtTheSecondOp: bool = not(reachedRejection and refusedAt == 1)
  val neverEndsAtMaxPasses: bool = not(reachedMaxPasses)
  val neverEndsUnbound: bool = not(reachedUnbound)
  val neverEndsUnboundAtTheSecondOp: bool = not(reachedUnbound and refusedAt == 1)

  val vars = (events, record, phase, waitingOn, refusedAt, refusal, counter, waitingAs, askedAs,
              ranOn, deepest, last)
}
