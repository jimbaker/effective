// Effective: a measured budget under gather, each branch held to its share
//
// A run spends against a measured ceiling: a model call before a gather, the gather's branches,
// and a model call after it. The code (`DurableHandler._run_gather`, `_enforce_measured`,
// `govern.Share`) gives each branch an equal share of what the run had left when the gather
// began, `(ceiling - base) / n`, where `base` is the run's spend then. Before each of a branch's
// model calls the gate compares the branch's own spend with its share, and once the spend has
// reached the share the call is refused with `BudgetRefused`, which the branch may catch and go on
// from. A tool call is not checked. A branch that does not catch its refusal raises, and the round
// raises the refusals at its barrier. The barrier folds each branch's spend into the run's meter,
// whether the round completed or raised; the run catches the round's refusal and makes its last
// model call, which the run's ceiling gates.
//
// The design toggles are rules the code rejects:
// - `sharedMeter`: every branch reads one meter, the run's spend with each branch's spend so far.
//   Which ops run then depends on how the branches interleave (`Budget.lean`'s
//   `shared_gate_order_dependent`). A `cost.CostBudget` shared by the branches is a seam for this
//   design in the code, but its `BudgetExceeded` does not follow the model's refusal
//   continuations, so this arm is not replayed.
// - `foldRefused: false`: a round that raised does not fold its branches' spend, as a run spawned
//   before `cost.Feature.BUDGET_SHARES` does; the run's last call is then gated by a meter short
//   of what was spent.
//
// Lean proves that each branch decides alone for every program and every share
// (`Budget.lean`'s `drained_run_eq_alone`); this model checks the rules around the gather that
// the proof leaves out, the share's base and the barrier's fold, on one instance, and its runs
// are replayed on both engines (`tests/test_budget_replay.py`).

module budget_confluence {
  type Op = { id: int, metered: bool, cost: int, catches: bool }
  type Event = { branch: int, id: int, ran: bool }
  type Branch = { pc: int, spent: int, raised: bool }
  type Alone = { events: List[Event], spent: int, raised: bool }

  pure def ask(id: int): Op = { id: id, metered: true, cost: 6, catches: true }
  pure def uncaught(id: int): Op = { id: id, metered: true, cost: 6, catches: false }
  pure def tool(id: int): Op = { id: id, metered: false, cost: 0, catches: true }

  pure val ceiling: int = 14
  pure val firstCall: Op = { id: 1, metered: true, cost: 4, catches: true }
  pure val lastCall: Op = { id: 9, metered: true, cost: 6, catches: true }
  // Branch 0 asks twice, catches the refusal of its second ask, and calls a tool; branch 1 asks
  // twice and does not catch.
  pure val progs: List[List[Op]] = [[ask(10), ask(11), tool(12)], [ask(20), uncaught(21)]]
  pure val n: int = 2

  pure val design = { sharedMeter: false, foldRefused: true }

  // --- state ---
  var pc: str               // "first", "gather", "last", "done"
  var meter: int            // the run's measured spend, the meter its own gate reads
  var base: int             // the run's spend when the gather began
  var br: List[Branch]
  var events: List[Event]   // the branches' ops in the order they ran or were refused
  var lastRan: str          // "", "ran", or "refused": the last call's outcome
  var last: (str, int)      // the step that led here

  pure def spend(o: Op): int = if (o.metered) o.cost else 0
  pure def finished(b: Branch, i: int): bool = b.raised or b.pc >= progs[i].length()

  val share: int = (ceiling - base) / n
  val branchSpend: int = br.foldl(0, (s, b) => s + b.spent)
  val active: Set[int] = br.indices().filter(i => not(finished(br[i], i)))
  val roundRaised: bool = br.indices().exists(i => br[i].raised)

  // The gate a branch's op meets.
  def admits(i: int, o: Op): bool =
    not(o.metered) or (
      if (design.sharedMeter) meter + branchSpend < ceiling else br[i].spent < share
    )

  // What branch i does run alone under `limit`: the reference the interleaved run is held to.
  pure def alone(i: int, limit: int): Alone =
    progs[i].foldl({ events: List(), spent: 0, raised: false }, (s, o) =>
      if (s.raised) s
      else if (not(o.metered) or s.spent < limit)
        { events: s.events.append({ branch: i, id: o.id, ran: true }),
          spent: s.spent + spend(o), raised: false }
      else
        { events: s.events.append({ branch: i, id: o.id, ran: false }),
          spent: s.spent, raised: not(o.catches) })

  action init = all {
    pc' = "first", meter' = 0, base' = 0,
    br' = [{ pc: 0, spent: 0, raised: false }, { pc: 0, spent: 0, raised: false }],
    events' = List(), lastRan' = "", last' = ("init", 0),
  }

  // The call before the gather runs: nothing is spent yet.
  action runFirst = all {
    pc == "first",
    pc' = "gather", meter' = meter + firstCall.cost, base' = meter + firstCall.cost,
    br' = br, events' = events, lastRan' = lastRan, last' = ("first", 0),
  }

  // One op of a branch with work left: run, or refused and caught or raised. Which branch steps
  // is the schedule.
  action branchStep = if (pc != "gather" or active == Set())
    all { false, pc' = pc, meter' = meter, base' = base, br' = br, events' = events,
          lastRan' = lastRan, last' = last }
  else {
    nondet i = oneOf(active)
    val b = br[i]
    val o = progs[i][b.pc]
    val ran = admits(i, o)
    all {
      br' = br.replaceAt(i,
        if (ran) { pc: b.pc + 1, spent: b.spent + spend(o), raised: false }
        else { pc: b.pc + 1, spent: b.spent, raised: not(o.catches) }),
      events' = events.append({ branch: i, id: o.id, ran: ran }),
      pc' = pc, meter' = meter, base' = base, lastRan' = lastRan, last' = ("branch", i),
    }
  }

  // The barrier: every branch has finished, and their spend is folded into the run's meter.
  action barrier = all {
    pc == "gather", active == Set(),
    pc' = "last",
    meter' = if (not(roundRaised) or design.foldRefused) meter + branchSpend else meter,
    base' = base, br' = br, events' = events, lastRan' = lastRan, last' = ("barrier", 0),
  }

  // The run, having caught the round's refusal if it raised one, makes its last call, which the
  // run's ceiling gates.
  action runLast = all {
    pc == "last",
    pc' = "done",
    lastRan' = if (meter < ceiling) "ran" else "refused",
    meter' = if (meter < ceiling) meter + lastCall.cost else meter,
    base' = base, br' = br, events' = events, last' = ("last", 0),
  }

  action stutter = all {
    pc == "done",
    pc' = pc, meter' = meter, base' = base, br' = br, events' = events, lastRan' = lastRan,
    last' = ("stutter", 0),
  }

  action step = any { runFirst, branchStep, barrier, runLast, stutter }

  // --- invariants ---

  // Once the round is over, each branch has done what it does run alone under its share: the same
  // ops ran and were refused, the same spend, and the same raise.
  val roundOver: bool = pc == "last" or pc == "done"
  invariant branchesDecideAlone: bool = roundOver implies br.indices().forall(i =>
    val a = alone(i, share)
    events.select(e => e.branch == i) == a.events and br[i].spent == a.spent
      and br[i].raised == a.raised)

  // The last call runs only while what the run has spent is under the ceiling.
  invariant lastUnderCeiling: bool =
    lastRan == "ran" implies firstCall.cost + branchSpend < ceiling

  // --- observations ---
  observation reachedDone: bool = pc == "done"
  observation reachedCaughtGoesOn: bool =
    roundOver and events.select(e => e.branch == 0 and e.id == 12) != List()
  observation reachedRoundRaised: bool = roundOver and roundRaised
  observation reachedLastRefused: bool = lastRan == "refused"

  // --- witnesses: schedules of the round, each replayed on both engines and registered to be
  // violated (`tests/test_budget_replay.py`) ---
  def doneWith(order: List[int]): bool =
    pc == "done" and events.foldl(List(), (l, e) => l.append(e.branch)) == order
  val neverDoneBranchZeroFirst: bool = not(doneWith([0, 0, 0, 1, 1]))
  val neverDoneBranchOneFirst: bool = not(doneWith([1, 1, 0, 0, 0]))
  val neverDoneInterleaved: bool = not(doneWith([0, 1, 0, 1, 0]))

  val vars = (pc, meter, base, br, events, lastRan, last)
}
