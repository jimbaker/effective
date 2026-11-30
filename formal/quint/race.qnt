// Effective: race and quorum, with the choice, its flag, and a crash of the whole run.
//
// Three branches race for `k` winners. An op is admitted by the walk, passes the engine's guard and
// commits its ledger row, then commits its checkpoint, so the window between the row and the
// checkpoint exists. The guard reads the published choice again, so a loser the walk admitted
// before the flag stops there, before its effect runs (`DurableHandler._admit`, then the guard on
// the engine's miss). The parent reads the branches in batches, as `Racing` does: once before any
// branch runs, then at each wake, a branch's end or the deadline, the branches that ended since.
// It proposes what `choice.decide` does with a batch: the successes of earlier batches and then
// the batch's lowest, up to `k`. It saves the choice, then publishes a flag naming the losers,
// with every cursor sealed from the save to the flag; a flagged loser stops at its next admission,
// an op still awaiting the guard stops there, and an op past the guard proceeds to its checkpoint
// unless a crash interrupts it. A race its first read decides admits no op: in the code each
// branch's thread then runs its body up to its first op and stops there. A crash loses
// every ephemeral bit, the batches read included; recovery serves the checkpoints and republishes
// the flag from the saved choice before driving a branch.
//
// Assumed: op calls and checkpoint writes succeed unless a crash interrupts them; a branch error
// is `race_errors.qnt`'s. The model collapses the replay of a saved walk prefix into recovery, so
// `admit` stands for a new op: a retry can still call `_admit` within its saved horizon before
// stopping at the guard, which the model does not step.
//
// Each invariant is one ruling of race and quorum, read at the moment it can fail. Each toggle
// below is a rejected design, and flipping it must violate the invariant named beside it.

module race {
  import common.* from "./common"

  const KS: Set[int]           // the `k`s a run may race for, chosen at init
  pure val B: Set[int] = Set(0, 1, 2)
  pure val L: int = 2          // ops per branch
  pure val D: int = 2          // the deadline; the race starts at time 0
  pure val T: int = 3          // the clock's bound
  pure val MaxCrash: int = 1
  pure val INNER: int = 2      // the branch that holds a nested race

  // --- toggles: each false is the ruled design ---
  pure val flagBeforeChoice: bool = false            // everyStopHasItsChoice, noWinnerWasStopped
  pure val choiceInMemory: bool = false              // choiceStable
  pure val impossibleFromOutcomes: bool = false      // impossibleOnlyWhenHopeless
  pure val lateFlagCheck: bool = false               // noLoserAdmitsAfterChoice
  pure val recoveryDrivesBeforeChoice: bool = false  // noLoserAdmitsAfterChoice
  pure val saveUnsealed: bool = false                // noLoserAdmitsAfterChoice,
                                                     // noInnerChoiceInALoser
  pure val launchChoiceRunsBranches: bool = false    // launchChoiceStartsNothing
  pure val innerBeforeLaunch: bool = false           // noInnerBeforeLaunch
  pure val abandonAdmitted: bool = false             // admittedRecordedAtBarrier
  pure val returnBeforeQuiescent: bool = false       // returnsQuiescent
  pure val innerIgnoresFlag: bool = false            // noInnerChoiceInALoser
  pure val deadlineFromRestart: bool = false         // deadlineNotExtended
  pure val tieIsInTime: bool = false                 // winnersBeforeDeadline
  pure val earlyTimeout: bool = false                // timeoutOnlyAtDeadline
  pure val zeroStartsBranches: bool = false          // zeroStartsNothing
  pure val lowestOfAll: bool = false                 // earlierKept
  pure val highestOfBatch: bool = false              // lowestOfBatch
  pure val timeoutFirst: bool = false                // timeoutOnlyShortOfK
  pure val everySuccessWins: bool = false            // exactlyK
  pure val guardIgnoresFlag: bool = false            // noLoserEffectAfterFlag

  // A choice's kind is "none" until saved, then "winners", "impossible" or "timeout".
  type Durable = {
    k: int,
    succeeds: int -> bool,     // each branch's ending, which replay reproduces
    chk: int -> int,           // checkpointed ops per branch
    led: Set[(int, int)],      // ledger rows, placed by (branch, op)
    doneAt: int -> int,        // the time a branch's last checkpoint landed; -1 while running
    kind: str,
    winners: Set[int],
    deadline: int,
    innerSaved: bool,
    returned: bool,
    meter: int,
    now: int,
  }

  type Ephemeral = {
    launched: bool,            // the parent has read once, before any branch runs
    read: Set[int],            // the branches the parent has read in a batch
    earlier: Set[int],         // the successes in time among them, kept as winners
    inflight: int -> int,      // 0 idle, 1 admitted by the walk, 2 past the guard, its row committed
    published: bool,
    flag: Set[int],            // the losers the published flag names
    flagWinners: Set[int],     // the winners the flag was derived from
    stopped: Set[int],
    tentKind: str,             // the choice the parent proposed at its last wake, not yet saved
    tentWinners: Set[int],
    tentS: int,
    tentU: int,
    tentBatch: Set[int],       // the batch the proposal was made from
    launchDecided: bool,       // the proposal came at the read before any branch runs
    admitted: Set[(int, int)], // ops past the guard in this incarnation
    innerChose: bool,          // the inner race saved its choice in this incarnation
  }

  type History = {
    crashes: int,
    stops: Set[(int, Set[int])],   // each stop, with the winners of the flag that caused it
    lateAdmit: bool,               // a loser of the saved choice admitted an op
    lateInner: bool,               // the inner race saved a choice in a loser of the saved one
    lateEffect: bool,              // an op of a branch the flag names passed the guard
    stoppedAtGuard: bool,          // a loser stopped at the guard of an op the walk admitted
    everAdmitted: Set[(int, int)],
    firstKind: str,
    firstWinners: Set[int],
    decS: int,                     // successes the parent saw when it decided
    decU: int,                     // branches unresolved when it decided
    decRead: Set[int],             // the branches the deciding incarnation had read
    decBatch: Set[int],            // the batch it decided at
  }

  var d: Durable
  var e: Ephemeral
  var h: History

  pure val freshE: Ephemeral = {
    launched: false, read: Set(), earlier: Set(), inflight: B.mapBy(_ => 0), published: false,
    flag: Set(), flagWinners: Set(),
    stopped: Set(), tentKind: "none", tentWinners: Set(), tentS: 0, tentU: 0,
    tentBatch: Set(), launchDecided: false,
    admitted: Set(), innerChose: false,
  }

  pure def losersOf(kind: str, w: Set[int]): Set[int] =
    if (kind == "winners") B.exclude(w) else B

  def running(i: int): bool = d.chk.get(i) < L

  // The parent holds every cursor sealed and the race tree's lock from its save to its flag
  // (`RaceState.publish`), so no branch admits an op and no nested race chooses there. A restart
  // finds the choice saved with no proposal in memory, and publishes before it drives a branch.
  val saving: bool = d.kind != "none" and e.tentKind != "none" and not(e.published)

  val savedLosers: Set[int] = if (d.kind == "none") Set() else losersOf(d.kind, d.winners)

  val completed: Set[int] = B.filter(i => d.chk.get(i) == L)
  def inTime(i: int): bool =
    if (tieIsInTime) d.doneAt.get(i) <= d.deadline else d.doneAt.get(i) < d.deadline
  val pastDeadline: bool =
    if (tieIsInTime) d.now > d.deadline
    else if (earlyTimeout) d.now >= d.deadline - 1
    else d.now >= d.deadline

  // The batch the parent reads at its next wake: the branches that ended since its last. Its
  // read before any branch runs reads none, only the deadline (`Racing.before_any_branch`).
  val batch: Set[int] = if (e.launched) completed.exclude(e.read) else Set()

  def saved(kind: str, w: Set[int], s: int, u: int): History =
    if (h.firstKind == "none")
      { ...h, firstKind: kind, firstWinners: w, decS: s, decU: u, decRead: e.read,
        decBatch: e.tentBatch }
    else h

  action init = {
    nondet kk = oneOf(KS)
    nondet ss = oneOf(B.setOfMaps(Set(true, false)))
    all {
      d' = {
        k: kk, succeeds: ss, chk: B.mapBy(_ => 0), led: Set(), doneAt: B.mapBy(_ => -1),
        kind: "none", winners: Set(), deadline: D, innerSaved: false, returned: false,
        meter: 0, now: 0,
      },
      e' = freshE,
      h' = {
        crashes: 0, stops: Set(), lateAdmit: false,
        lateInner: false, lateEffect: false, stoppedAtGuard: false,
        everAdmitted: Set(), firstKind: "none", firstWinners: Set(), decS: 0, decU: 0,
        decRead: Set(), decBatch: Set(),
      },
    }
  }

  // --- a branch ---

  // `k = 0` is answered without starting a branch.
  action admit(i: int): bool = all {
    zeroStartsBranches or d.k > 0, not(d.returned), running(i), e.inflight.get(i) == 0,
    e.launched or d.kind != "none",
    saveUnsealed or not(saving),
    launchChoiceRunsBranches or (zeroStartsBranches and d.k == 0) or not(e.launchDecided),
    not(e.stopped.contains(i)),
    lateFlagCheck or not(e.flag.contains(i)),
    e' = { ...e, inflight: e.inflight.set(i, 1) },
    h' = { ...h, lateAdmit: h.lateAdmit or savedLosers.contains(i) },
    d' = d,
  }

  // The engine's guard passes a walk-admitted op whose branch the flag does not name, and its
  // effect runs and commits its ledger row.
  action commitRow(i: int): bool = all {
    e.inflight.get(i) == 1,
    guardIgnoresFlag or not(e.flag.contains(i)),
    d' = { ...d, led: d.led.union(Set((i, d.chk.get(i)))) },
    e' = { ...e, inflight: e.inflight.set(i, 2),
           admitted: e.admitted.union(Set((i, d.chk.get(i)))) },
    h' = { ...h, everAdmitted: h.everAdmitted.union(Set((i, d.chk.get(i)))),
           lateEffect: h.lateEffect or e.flag.contains(i) },
  }

  action commitCheckpoint(i: int): bool = all {
    e.inflight.get(i) == 2,
    val n = d.chk.get(i) + 1
    d' = { ...d, chk: d.chk.set(i, n),
           doneAt: if (n == L) d.doneAt.set(i, d.now) else d.doneAt },
    e' = { ...e, inflight: e.inflight.set(i, 0) },
    h' = h,
  }

  // A flagged loser stops at its next admission, or at the guard of an op the walk admitted
  // before the flag. Under abandonAdmitted it also drops an op past the guard.
  action stop(i: int): bool = all {
    e.flag.contains(i), running(i), not(e.stopped.contains(i)),
    abandonAdmitted or e.inflight.get(i) <= 1,
    e' = { ...e, stopped: e.stopped.union(Set(i)), inflight: e.inflight.set(i, 0) },
    h' = { ...h, stops: h.stops.union(Set((i, e.flagWinners))),
           stoppedAtGuard: h.stoppedAtGuard or e.inflight.get(i) == 1 },
    d' = d,
  }

  // --- the parent ---

  // The parent's wake: before any branch runs, at a branch's end, and at the deadline. It reads
  // the batch and proposes what `choice.decide` does: the successes of earlier batches and then
  // the batch's lowest in time, up to `k`; else a timeout, once the deadline has arrived or a
  // success in the batch ended at or past it; else impossible, once no branch is left unread.
  action wake = all {
    not(d.returned), d.kind == "none", e.tentKind == "none",
    not(e.launched) or batch != Set() or pastDeadline,
    val read = e.read.union(batch)
    val wins = batch.filter(i => d.succeeds.get(i) and inTime(i))
    val late = batch.filter(i => d.succeeds.get(i) and not(inTime(i)))
    val won = e.earlier.size() + wins.size()
    val hopeless =
      if (impossibleFromOutcomes) B.filter(i => d.succeeds.get(i)).size() < d.k
      else B.exclude(read).size() == 0
    val kind =
      if (timeoutFirst and (pastDeadline or late != Set()) and d.k > 0) "timeout"
      else if (won >= d.k) "winners"
      else if (pastDeadline or late != Set()) "timeout"
      else if (hopeless) "impossible"
      else "none"
    e' = { ...e, launched: true, read: read, earlier: e.earlier.union(wins), tentKind: kind,
           tentWinners:
             if (kind != "winners") Set()
             else if (everySuccessWins) e.earlier.union(wins)
             else if (lowestOfAll) lowest(e.earlier.union(wins), d.k)
             else if (highestOfBatch)
               e.earlier.union(
                 wins.filter(i => wins.filter(j => j > i).size() < d.k - e.earlier.size()))
             else e.earlier.union(lowest(wins, d.k - e.earlier.size())),
           tentS: won, tentU: B.exclude(read).size(), tentBatch: batch,
           launchDecided: not(e.launched) and kind != "none" },
    d' = d, h' = h,
  }

  // The parent saves the choice it proposed.
  action decide = all {
    not(flagBeforeChoice), not(d.returned), d.kind == "none", e.tentKind != "none",
    d' = { ...d, kind: e.tentKind, winners: e.tentWinners },
    h' = saved(e.tentKind, e.tentWinners, e.tentS, e.tentU),
    e' = e,
  }

  action publish = all {
    not(d.returned), d.kind != "none", not(e.published),
    e' = { ...e, published: true, flag: losersOf(d.kind, d.winners), flagWinners: d.winners },
    h' = h,
    d' = d,
  }

  // flagBeforeChoice: publish the flag from the proposal, save afterward.
  action publishTentative = all {
    flagBeforeChoice, e.tentKind != "none", not(e.published),
    e' = { ...e, published: true, flag: losersOf(e.tentKind, e.tentWinners),
           flagWinners: e.tentWinners },
    h' = h,
    d' = d,
  }

  action saveTentative = all {
    flagBeforeChoice, d.kind == "none", e.tentKind != "none", e.published,
    d' = { ...d, kind: e.tentKind, winners: e.tentWinners },
    h' = saved(e.tentKind, e.tentWinners, e.tentS, e.tentU),
    e' = e,
  }

  // The nested race inside INNER saves its choice while INNER runs, unless INNER is flagged. INNER
  // runs once the parent has read, and not in a race its first read decided.
  action innerDecide = all {
    d.k > 0, not(d.innerSaved), running(INNER), not(e.stopped.contains(INNER)),
    innerBeforeLaunch or e.launched or d.kind != "none",
    saveUnsealed or not(saving),
    launchChoiceRunsBranches or not(e.launchDecided),
    innerIgnoresFlag or not(e.flag.contains(INNER)),
    d' = { ...d, innerSaved: true },
    h' = { ...h, lateInner: h.lateInner or savedLosers.contains(INNER) },
    e' = { ...e, innerChose: true },
  }

  action barrier = all {
    not(d.returned), d.kind != "none", e.published,
    returnBeforeQuiescent or
      B.forall(i => e.inflight.get(i) == 0 and (not(running(i)) or e.stopped.contains(i))),
    d' = { ...d, returned: true, meter: B.fold(0, (acc, i) => acc + d.chk.get(i)) },
    e' = e, h' = h,
  }

  // --- the world ---

  action tick = all {
    not(d.returned), d.now < T,
    d' = { ...d, now: d.now + 1 },
    e' = e, h' = h,
  }

  // Every ephemeral bit is lost. Recovery serves the checkpoints and, when a choice is saved,
  // publishes the flag from it before any branch is driven.
  action crash = all {
    not(d.returned), h.crashes < MaxCrash,
    val republish = d.kind != "none" and not(recoveryDrivesBeforeChoice)
    all {
      e' = if (republish)
             { ...freshE, published: true, flag: losersOf(d.kind, d.winners),
               flagWinners: d.winners }
           else freshE,
      d' = { ...d,
             kind: if (choiceInMemory) "none" else d.kind,
             winners: if (choiceInMemory) Set() else d.winners,
             deadline: if (deadlineFromRestart) d.now + D else d.deadline },
      h' = { ...h, crashes: h.crashes + 1 },
    }
  }

  action stutter = all { d.returned, d' = d, e' = e, h' = h }

  action branchStep = {
    nondet i = oneOf(B)
    any { admit(i), commitRow(i), commitCheckpoint(i), stop(i) }
  }

  action progress = any {
    branchStep, wake, decide, publish, publishTentative, saveTentative, innerDecide, barrier,
    tick,
  }

  action step = any { progress, crash, stutter }

  // --- invariants ---

  // once saved, the choice never changes.
  val choiceStable: bool =
    h.firstKind == "none" or (d.kind == h.firstKind and d.winners == h.firstWinners)

  // a loser stops only for the choice on record. The stop is what the world observed.
  val everyStopHasItsChoice: bool =
    h.stops.forall(s => d.kind != "none" and s._2 == d.winners)

  val noWinnerWasStopped: bool =
    d.kind != "winners" or h.stops.forall(s => not(d.winners.contains(s._1)))

  // exactly k winners, each a completed success; k = 0 admits nothing. In the code `quorum(0, ...)`
  // yields no op at all (`src/effective/api.py`), so `k = 0` never reaches a handler.
  val exactlyK: bool =
    d.kind != "winners" or
    (d.winners.size() == d.k and d.winners.forall(i => not(running(i)) and d.succeeds.get(i)))

  val zeroStartsNothing: bool = d.k != 0 or h.everAdmitted == Set()

  // impossible only when, at the decision, every branch had ended short of k successes.
  val impossibleOnlyWhenHopeless: bool = d.kind != "impossible" or (h.decU == 0 and h.decS < d.k)

  // no loser of the saved choice admits an op once it is saved, in any incarnation.
  val noLoserAdmitsAfterChoice: bool = not(h.lateAdmit)

  // no op of a branch the flag names passes the guard: one the walk admitted before the flag
  // stops there, before its effect runs.
  val noLoserEffectAfterFlag: bool = not(h.lateEffect)

  // a race its first read decides, before any branch runs, admits no op and runs no inner race.
  // Code a branch runs before its first op is outside the model.
  val launchChoiceStartsNothing: bool =
    not(e.launchDecided) or (e.admitted == Set() and not(e.innerChose))

  // every op admitted by the incarnation that returns has its checkpoint.
  val admittedRecordedAtBarrier: bool =
    not(d.returned) or e.admitted.forall(a => a._2 < d.chk.get(a._1))

  // `admittedRecordedAtBarrier` read over every incarnation, which a crash in flight after the
  // choice breaks.
  val everyAdmittedRecordedAtBarrier: bool =
    not(d.returned) or h.everAdmitted.forall(a => a._2 < d.chk.get(a._1))

  // the race returns only when no loser has an op in flight or can still admit one.
  val returnsQuiescent: bool =
    not(d.returned) or
    B.forall(i => e.inflight.get(i) == 0 and (not(running(i)) or e.stopped.contains(i)))

  // every checkpointed op, a loser's included, is folded at the barrier.
  val loserSpendReachesMeter: bool =
    not(d.returned) or d.meter == B.fold(0, (acc, i) => acc + d.chk.get(i))

  // The orphan row: a loser's row whose op a crash interrupted after the choice has no
  // checkpoint, which breaks this.
  val everyRowHasItsCheckpoint: bool =
    not(d.returned) or d.led.forall(r => r._2 < d.chk.get(r._1))

  // an inner race never saves a choice once the saved outer choice names its branch a loser, and
  // never before the parent's first read.
  val noInnerChoiceInALoser: bool = not(h.lateInner)
  val noInnerBeforeLaunch: bool = e.launched or d.kind != "none" or not(e.innerChose)

  // a restart never moves the deadline, a winner completed before it, and a timeout
  // comes at or after it.
  val deadlineNotExtended: bool = d.deadline <= D
  val winnersBeforeDeadline: bool =
    d.kind != "winners" or d.winners.forall(i => d.doneAt.get(i) < D)
  val timeoutOnlyAtDeadline: bool = d.kind != "timeout" or d.now >= D

  // The choice is `choice.decide`'s, read against the batches the deciding incarnation read: the
  // successes in time of its earlier batches all win, then the lowest of the deciding batch's, and
  // the race decides at the first batch that brings `k`. A success is in time when it ended before
  // the deadline.
  def good(i: int): bool = d.succeeds.get(i) and d.doneAt.get(i) < D
  val decEarlier: Set[int] = h.decRead.exclude(h.decBatch).filter(i => good(i))
  val decWins: Set[int] = h.decBatch.filter(i => good(i))
  val earlierKept: bool = d.kind != "winners" or decEarlier.subseteq(d.winners)
  val lowestOfBatch: bool =
    d.kind != "winners" or
    decWins.forall(j =>
      d.winners.contains(j) or d.winners.intersect(h.decBatch).forall(w => w < j))
  // A race decides at the first read that brings `k`, the first one for `k = 0`: an incarnation
  // that has read `k` successes in time proposes winners, and a saved winning choice was not
  // already owed at an earlier batch.
  val decidedAtFirstChance: bool =
    (d.kind != "winners" or d.k == 0 or decEarlier.size() < d.k) and
    (d.kind != "none" or not(e.launched) or e.earlier.size() < d.k or e.tentKind == "winners")
  val choiceIsDecide: bool =
    d.kind != "winners" or d.winners == decEarlier.union(lowest(decWins, d.k - decEarlier.size()))

  // A timeout is answered only short of `k`: the deciding read had fewer than `k` successes in
  // time.
  val timeoutOnlyShortOfK: bool = d.kind != "timeout" or h.decS < d.k

  invariant safe: bool =
    choiceStable and everyStopHasItsChoice and noWinnerWasStopped and exactlyK and
    zeroStartsNothing and impossibleOnlyWhenHopeless and noLoserAdmitsAfterChoice and
    noLoserEffectAfterFlag and
    launchChoiceStartsNothing and admittedRecordedAtBarrier and returnsQuiescent and
    loserSpendReachesMeter and noInnerChoiceInALoser and noInnerBeforeLaunch and
    deadlineNotExtended and winnersBeforeDeadline and timeoutOnlyAtDeadline and earlierKept and
    lowestOfBatch and decidedAtFirstChance and choiceIsDecide and timeoutOnlyShortOfK

  // Runs that are reached: a race chooses winners, answers impossible and times out; a race
  // for zero returns; a quorum of every branch returns.
  observation reachedWinners: bool = d.kind == "winners"
  observation reachedImpossible: bool = d.kind == "impossible"
  observation reachedTimeout: bool = d.kind == "timeout"
  observation reachedZeroReturns: bool = d.returned and d.k == 0
  observation reachedFullQuorumReturns: bool = d.returned and d.k == 3 and d.kind == "winners"
  // The batch rule shows: a higher branch wins over a lower one that succeeded in time and was
  // read, as with `k = 2` and batches `[2]` then `[0, 1]`.
  observation reachedHigherBeatsLower: bool =
    d.kind == "winners" and
    e.read.exists(j => good(j) and not(d.winners.contains(j)) and d.winners.exists(w => j < w))
  // The strongest readings broken: a crash loses a loser's admitted op, and a loser's row keeps
  // no checkpoint.
  observation reachedAdmittedLost: bool = not(everyAdmittedRecordedAtBarrier)
  observation reachedRowWithoutCheckpoint: bool = not(everyRowHasItsCheckpoint)
  // A loser the walk admitted before the flag stops at the guard, its effect never run.
  observation reachedStoppedAtGuard: bool = h.stoppedAtGuard

  // --- liveness ---

  val vars = (d, e, h)

  // A crash is possible, never obligatory, and bounded by MaxCrash.
  temporal fairness = weakFair(progress, vars)

  temporal liveness = fairness implies eventually(d.returned)

  // Expected VIOLATED: the counterexample is a fair run that returns.
  temporal nonVacuityWitness = fairness implies always(not(d.returned))
}

// `race_all` draws `k` from 0 to 3; each `race_k` instance fixes it. Every transition keeps `d.k`,
// so the four instances partition `race_all`'s behaviors, under the same transitions and the same
// fairness.
module race_all {
  import race(KS = Set(0, 1, 2, 3)).*
}

module race_k0 {
  import race(KS = Set(0)).*
}

module race_k1 {
  import race(KS = Set(1)).*
}

module race_k2 {
  import race(KS = Set(2)).*
}

module race_k3 {
  import race(KS = Set(3)).*
}

// The runs the tests replay on the code: `race_all`'s transitions, each recording its action in
// `last`, held to what the code fixes and to what the replay can drive. The gate checks
// `race_all`; this module is for the traces alone, so its variables do not grow the gate's state
// space.
//
// | pin                                    | why                                               |
// |----------------------------------------|---------------------------------------------------|
// | no admission and no inner choice from  | the replay holds the parent's `decide` at its     |
// | the parent's proposal to its save      | save, which `RaceState.publish` makes after it    |
// |                                        | seals every cursor, so a branch the replay steps  |
// |                                        | meanwhile finds the seal; `race` holds the seal   |
// |                                        | from the save to the flag                         |
// | `innerDecide` between INNER's two ops, | the code: the nested race sits at one place in    |
// | and INNER's second op only after it    | INNER's body                                      |
// | while the parent is idle after its     | the replay: it cannot hold the event loop's wake, |
// | first read and a branch has ended      | so it waits for the parent's read before its next |
// | unread or the deadline has passed, the | step, and each batch it drives holds one branch;  |
// | wake is next (`owed`)                  | `race_all` checks batches of several              |
// | `crash` only between the wake and the  | the replay: a death raised in a branch is that    |
// | publish, with at most one branch ended | branch's error, so it lands where the parent is   |
// |                                        | held; and a crash loses the batches read, so the  |
// |                                        | first batch read after the restart's empty first  |
// |                                        | wake holds every branch ended before it           |
module race_traced {
  import race(KS = Set(0, 1, 2, 3)).*

  var last: (str, int)

  action tracedInit = all { init, last' = ("init", -1) }

  // The parent is idle: no proposal waits to be saved, and no choice is saved.
  val idle: bool = e.tentKind == "none" and d.kind == "none"
  // The parent holds the cursors sealed: from its proposal to its flag.
  val sealing: bool = e.tentKind != "none" and not(e.published)
  // The parent owes a read: it is idle after its first read, and a branch has ended unread or the
  // deadline has passed.
  val owed: bool = idle and e.launched and (batch != Set() or pastDeadline)

  action tracedStep = any {
    nondet i = oneOf(B)
    any {
      all { not(owed), not(sealing), i != INNER or d.chk.get(INNER) != 1 or d.innerSaved,
            admit(i), last' = ("admit", i) },
      all { not(owed), commitRow(i), last' = ("commitRow", i) },
      all { not(owed), commitCheckpoint(i), last' = ("commitCheckpoint", i) },
      all { not(owed), stop(i), last' = ("stop", i) },
    },
    all { wake, last' = ("wake", -1) },
    all { not(owed), decide, last' = ("decide", -1) },
    all { not(owed), publish, last' = ("publish", -1) },
    all { not(owed), not(sealing), d.chk.get(INNER) == 1, e.inflight.get(INNER) == 0,
          innerDecide, last' = ("innerDecide", -1) },
    all { not(owed), barrier, last' = ("barrier", -1) },
    all { not(owed), tick, last' = ("tick", -1) },
    all { not(owed), sealing, completed.size() <= 1, crash, last' = ("crash", -1) },
    all { stutter, last' = ("stutter", -1) },
  }

  // The runs: each ends with the race returned.
  val neverReturnsWinners: bool = not(d.returned and d.kind == "winners" and d.k == 1)
}
