// Effective: what a race does to its losers, whatever choice it saves.
//
// Three branches race. An op is admitted by the walk, passes the engine's guard and commits its ledger
// row, then commits its checkpoint, so the window between the row and the checkpoint exists. The guard
// reads the published choice again, so a loser the walk admitted before the flag stops there, before
// its effect runs (`DurableHandler._admit`, then the guard on the engine's miss). The parent proposes a
// choice, saves it, then publishes a flag naming the losers, with every cursor sealed from the save to
// the flag; a flagged loser stops at its next admission, an op still awaiting the guard stops there,
// and an op past the guard proceeds to its checkpoint unless a crash interrupts it. A race its first
// read decides admits no op: in the code each branch's thread then runs its body up to its first op and
// stops there. A crash loses every ephemeral bit; recovery serves the checkpoints and republishes the
// flag from the saved choice before driving a branch.
//
// Which choice, and when, is `race_choice.qnt`'s: here the parent may propose at any read, and its
// winners may be any branches that ended. `race_choice.qnt`'s `exactlyWanted` says a saved choice's
// winners have ended, so every run of a race is a run here, with its batches, its clock, and its
// branches' outcomes left out.
//
// Assumed: op calls and checkpoint writes succeed unless a crash interrupts them; a branch error
// is `race_errors.qnt`'s. The model collapses the replay of a saved walk prefix into recovery, so
// `admit` stands for a new op: a retry can still call `_admit` within its saved horizon before
// stopping at the guard, which the model does not step.
//
// Each invariant is one ruling of race and quorum, read at the moment it can fail. Each toggle
// below is a rejected design, and flipping it must violate the invariant named beside it.

module race_stop {
  pure val B: Set[int] = Set(0, 1, 2)
  pure val L: int = 2          // ops per branch
  pure val MaxCrash: int = 1
  pure val INNER: int = 2      // the branch that holds a nested race

  // --- toggles: each false is the ruled design ---
  pure val flagBeforeChoice: bool = false            // everyStopHasItsChoice, noWinnerWasStopped
  pure val lateFlagCheck: bool = false               // noLoserAdmitsAfterChoice
  pure val recoveryDrivesBeforeChoice: bool = false  // noLoserAdmitsAfterChoice
  pure val saveUnsealed: bool = false                // noLoserAdmitsAfterChoice,
                                                     // noInnerChoiceInALoser
  pure val launchChoiceRunsBranches: bool = false    // launchChoiceStartsNothing
  pure val innerBeforeLaunch: bool = false           // noInnerBeforeLaunch
  pure val abandonAdmitted: bool = false             // admittedRecordedAtBarrier
  pure val returnBeforeQuiescent: bool = false       // returnsQuiescent, loserSpendReachesMeter
  pure val innerIgnoresFlag: bool = false            // noInnerChoiceInALoser
  pure val zeroStartsBranches: bool = false          // zeroStartsNothing
  pure val guardIgnoresFlag: bool = false            // noLoserEffectAfterFlag

  // A choice, as its winners: a timeout, an impossible race, and a race for none have none.
  type Choice = No | Chosen(Set[int])
  pure def made(c: Choice): bool = match c { | No => false | Chosen(_) => true }
  pure def winnersOf(c: Choice): Set[int] = match c { | No => Set() | Chosen(w) => w }
  pure def losersOf(c: Choice): Set[int] = match c { | No => Set() | Chosen(w) => B.exclude(w) }

  type Durable = {
    zero: bool,                // the race wants no winner
    chk: int -> int,           // checkpointed ops per branch
    led: Set[(int, int)],      // ledger rows, placed by (branch, op)
    choice: Choice,            // the choice saved
    innerSaved: bool,
    returned: bool,
    meter: int,
  }
  type Ephemeral = {
    launched: bool,            // the parent has read once, before any branch runs
    inflight: int -> int,      // 0 idle, 1 admitted by the walk, 2 past the guard, its row committed
    published: bool,
    flag: Set[int],            // the losers the published flag names
    flagWinners: Set[int],     // the winners the flag was derived from
    stopped: Set[int],
    proposed: Choice,          // the choice proposed, not yet saved
    launchDecided: bool,       // it was proposed at the read before any branch runs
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
  }
  var d: Durable
  var e: Ephemeral
  var h: History

  pure val freshE: Ephemeral = {
    launched: false, inflight: B.mapBy(_ => 0), published: false, flag: Set(), flagWinners: Set(),
    stopped: Set(), proposed: No, launchDecided: false, admitted: Set(), innerChose: false,
  }
  def running(i: int): bool = d.chk.get(i) < L
  val ended: Set[int] = B.filter(i => not(running(i)))

  // The parent holds every cursor sealed and the race tree's lock from its save to its flag
  // (`RaceState.publish`), so no branch admits an op and no nested race chooses there. A restart
  // finds the choice saved with no proposal in memory, and publishes before it drives a branch.
  val saving: bool = made(d.choice) and made(e.proposed) and not(e.published)
  val savedLosers: Set[int] = losersOf(d.choice)

  action init = {
    nondet zz = oneOf(Set(true, false))
    all {
      d' = { zero: zz, chk: B.mapBy(_ => 0), led: Set(), choice: No, innerSaved: false,
             returned: false, meter: 0 },
      e' = freshE,
      h' = { crashes: 0, stops: Set(), lateAdmit: false, lateInner: false, lateEffect: false,
             stoppedAtGuard: false, everAdmitted: Set() },
    }
  }
  // --- a branch ---

  // A race for none is answered without starting a branch.
  action admit(i: int): bool = all {
    zeroStartsBranches or not(d.zero), not(d.returned), running(i), e.inflight.get(i) == 0,
    e.launched or made(d.choice),
    saveUnsealed or not(saving),
    launchChoiceRunsBranches or (zeroStartsBranches and d.zero) or not(e.launchDecided),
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
    e' = { ...e, inflight: e.inflight.set(i, 2), admitted: e.admitted.union(Set((i, d.chk.get(i)))) },
    h' = { ...h, everAdmitted: h.everAdmitted.union(Set((i, d.chk.get(i)))),
           lateEffect: h.lateEffect or e.flag.contains(i) },
  }

  action commitCheckpoint(i: int): bool = all {
    e.inflight.get(i) == 2,
    d' = { ...d, chk: d.chk.set(i, d.chk.get(i) + 1) },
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

  // The parent reads, before any branch runs or after, and proposes a choice or none.
  action propose = all {
    not(d.returned), not(made(d.choice)), not(made(e.proposed)),
    nondet c = oneOf(ended.powerset().map(w => Chosen(w)).union(Set(No)))
    all {
      made(c) or not(e.launched),
      e' = { ...e, launched: true, proposed: c, launchDecided: not(e.launched) and made(c) },
    },
    d' = d, h' = h,
  }

  // The parent saves the choice it proposed.
  action save = all {
    not(flagBeforeChoice), not(d.returned), not(made(d.choice)), made(e.proposed),
    d' = { ...d, choice: e.proposed }, e' = e, h' = h,
  }

  action publish = all {
    not(d.returned), made(d.choice), not(e.published),
    e' = { ...e, published: true, flag: losersOf(d.choice), flagWinners: winnersOf(d.choice) },
    d' = d, h' = h,
  }

  // flagBeforeChoice: publish the flag from the proposal, save afterward.
  action publishTentative = all {
    flagBeforeChoice, made(e.proposed), not(e.published),
    e' = { ...e, published: true, flag: losersOf(e.proposed), flagWinners: winnersOf(e.proposed) },
    d' = d, h' = h,
  }

  action saveTentative = all {
    flagBeforeChoice, not(made(d.choice)), made(e.proposed), e.published,
    d' = { ...d, choice: e.proposed }, e' = e, h' = h,
  }

  // The nested race inside INNER saves its choice while INNER runs, unless INNER is flagged. INNER
  // runs once the parent has read, and not in a race its first read decided.
  action innerDecide = all {
    not(d.zero), not(d.innerSaved), running(INNER), not(e.stopped.contains(INNER)),
    innerBeforeLaunch or e.launched or made(d.choice),
    saveUnsealed or not(saving),
    launchChoiceRunsBranches or not(e.launchDecided),
    innerIgnoresFlag or not(e.flag.contains(INNER)),
    d' = { ...d, innerSaved: true },
    h' = { ...h, lateInner: h.lateInner or savedLosers.contains(INNER) },
    e' = { ...e, innerChose: true },
  }

  action barrier = all {
    not(d.returned), made(d.choice), e.published,
    returnBeforeQuiescent or
      B.forall(i => e.inflight.get(i) == 0 and (not(running(i)) or e.stopped.contains(i))),
    d' = { ...d, returned: true, meter: B.fold(0, (acc, i) => acc + d.chk.get(i)) },
    e' = e, h' = h,
  }

  // --- the world ---

  // Every ephemeral bit is lost. Recovery serves the checkpoints and, when a choice is saved,
  // publishes the flag from it before any branch is driven.
  action crash = all {
    not(d.returned), h.crashes < MaxCrash,
    e' = if (made(d.choice) and not(recoveryDrivesBeforeChoice))
           { ...freshE, published: true, flag: losersOf(d.choice), flagWinners: winnersOf(d.choice) }
         else freshE,
    d' = d, h' = { ...h, crashes: h.crashes + 1 },
  }

  action stutter = all { d.returned, d' = d, e' = e, h' = h }

  action progress = any {
    nondet i = oneOf(B)
    any { admit(i), commitRow(i), commitCheckpoint(i), stop(i) },
    propose, save, publish, publishTentative, saveTentative, innerDecide, barrier,
  }

  action step = any { progress, crash, stutter }

  // --- invariants ---

  // A loser stops only for the choice on record. The stop is what the world observed.
  val everyStopHasItsChoice: bool = h.stops.forall(s => made(d.choice) and s._2 == winnersOf(d.choice))
  val noWinnerWasStopped: bool = h.stops.forall(s => not(winnersOf(d.choice).contains(s._1)))

  // A race for none admits nothing. In the code `quorum(0, ...)` yields no op at all
  // (`src/effective/api.py`), so it never reaches a handler.
  val zeroStartsNothing: bool = not(d.zero) or h.everAdmitted == Set()

  // No loser of the saved choice admits an op once it is saved, in any incarnation.
  val noLoserAdmitsAfterChoice: bool = not(h.lateAdmit)

  // No op of a branch the flag names passes the guard: one the walk admitted before the flag
  // stops there, before its effect runs.
  val noLoserEffectAfterFlag: bool = not(h.lateEffect)

  // A race its first read decides, before any branch runs, admits no op and runs no inner race.
  // Code a branch runs before its first op is outside the model.
  val launchChoiceStartsNothing: bool = not(e.launchDecided) or (e.admitted == Set() and not(e.innerChose))

  // Every op admitted by the incarnation that returns has its checkpoint.
  val admittedRecordedAtBarrier: bool = not(d.returned) or e.admitted.forall(a => a._2 < d.chk.get(a._1))

  // `admittedRecordedAtBarrier` read over every incarnation, which a crash in flight after the
  // choice breaks.
  val everyAdmittedRecordedAtBarrier: bool =
    not(d.returned) or h.everAdmitted.forall(a => a._2 < d.chk.get(a._1))

  // The race returns only when no loser has an op in flight or can still admit one.
  val returnsQuiescent: bool = not(d.returned) or
    B.forall(i => e.inflight.get(i) == 0 and (not(running(i)) or e.stopped.contains(i)))

  // Every checkpointed op, a loser's included, is folded at the barrier.
  val loserSpendReachesMeter: bool = not(d.returned) or d.meter == B.fold(0, (acc, i) => acc + d.chk.get(i))

  // The orphan row: a loser's row whose op a crash interrupted after the choice has no
  // checkpoint, which breaks this.
  val everyRowHasItsCheckpoint: bool =
    not(d.returned) or d.led.forall(r => r._2 < d.chk.get(r._1))

  // An inner race never saves a choice once the saved outer choice names its branch a loser, and
  // never before the parent's first read.
  val noInnerChoiceInALoser: bool = not(h.lateInner)
  val noInnerBeforeLaunch: bool = e.launched or made(d.choice) or not(e.innerChose)

  invariant safe: bool = everyStopHasItsChoice and noWinnerWasStopped and zeroStartsNothing and
    noLoserAdmitsAfterChoice and noLoserEffectAfterFlag and launchChoiceStartsNothing and
    admittedRecordedAtBarrier and returnsQuiescent and loserSpendReachesMeter and
    noInnerChoiceInALoser and noInnerBeforeLaunch

  // Runs that are reached: a race for zero returns; a quorum of every branch returns.
  observation reachedZeroReturns: bool = d.returned and d.zero
  observation reachedFullQuorumReturns: bool = d.returned and winnersOf(d.choice) == B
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
