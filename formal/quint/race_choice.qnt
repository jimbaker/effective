// Effective: the choice a race saves, read against the batches its branches ended in.
//
// Three branches race for `want` winners. The parent reads the branches in batches, as `Racing`
// does: once before any branch runs, then at each wake, a branch's end or the deadline, the branches
// that ended since. It proposes what `choice.decide` does with a batch: the successes of earlier
// batches and then the batch's lowest, up to `want`; else a timeout, once the deadline has arrived or
// a success in the batch ended at or past it; else impossible, once no branch is left unread. It saves
// the choice it proposed. A crash loses the batches read; the choice, when each branch ended, and the
// deadline are kept.
//
// What a race does to its losers is `race_stop.qnt`'s, where any choice of branches that ended may be
// saved at any read. A branch here ends in one step, at any time after the parent's first read.
//
// `earlierKept`, `lowestOfBatch`, `exactlyWanted`, `earlierThenLeast`, and `shortUnlessWinners` are
// theorems of `Effective/Choice.lean` under those names, of `decide` and any batch. Here they are
// read of the choice a race saves, against what it read.
//
// Assumed: a branch's end is the checkpoint of its last op, so the time it ended is kept across a
// crash. The code stamps a branch again when its replay returns.

module race_choice {
  import common.* from "./common"

  pure val WANTS: Set[int] = Set(0, 1, 2, 3)   // the winners a run may race for
  pure val B: Set[int] = Set(0, 1, 2)
  pure val D: int = 2          // the deadline; the race starts at time 0
  pure val T: int = 3          // the clock's bound
  pure val MaxCrash: int = 1

  // --- toggles: each false is the ruled design; true must violate the invariant named beside it ---
  pure val choiceInMemory: bool = false              // choiceStable
  pure val impossibleFromOutcomes: bool = false      // impossibleOnlyWhenHopeless
  pure val deadlineFromRestart: bool = false         // deadlineNotExtended
  pure val tieIsInTime: bool = false                 // winnersBeforeDeadline
  pure val earlyTimeout: bool = false                // timeoutOnlyAtDeadline
  pure val lowestOfAll: bool = false                 // earlierKept, earlierThenLeast
  pure val highestOfBatch: bool = false              // lowestOfBatch
  pure val timeoutFirst: bool = false                // shortUnlessWinners
  pure val everySuccessWins: bool = false            // exactlyWanted

  type Choice = { kind: str, winners: Set[int] }

  // What a read found: the successes in time so far, the branches in no batch yet, every branch read,
  // and the batch.
  type Read = { succeeded: int, running: int, read: Set[int], batch: Set[int] }

  // --- kept across a crash ---
  var want: int
  var succeeds: int -> bool       // each branch's ending, which replay reproduces
  var doneAt: int -> int          // when a branch ended; -1 while it runs
  var choice: Choice              // the choice saved; its kind is "none" until then
  var deadline: int
  var now: int
  // --- the parent's memory, lost in a crash ---
  var launched: bool              // the parent has read once, before any branch runs
  var read: Set[int]              // the branches read in a batch
  var earlier: Set[int]           // the successes in time among them, kept as winners
  var proposed: Choice            // the choice `decide` answered, not yet saved
  var proposedAt: Read            // the read it answered
  // --- history ---
  var crashes: int
  var first: Choice               // the first choice saved
  var decidedAt: Read             // the read it answered

  pure val NONE: Choice = { kind: "none", winners: Set() }
  pure val NOREAD: Read = { succeeded: 0, running: 0, read: Set(), batch: Set() }

  // The batch the parent reads at its next wake: the branches that ended since its last. Its read
  // before any branch runs reads none, only the deadline (`Racing.before_any_branch`).
  val ended: Set[int] = B.filter(i => doneAt.get(i) >= 0)
  def inTime(i: int): bool =
    if (tieIsInTime) doneAt.get(i) <= deadline else doneAt.get(i) < deadline
  val expired: bool =
    if (tieIsInTime) now > deadline else if (earlyTimeout) now >= deadline - 1 else now >= deadline
  val batch: Set[int] = if (launched) ended.exclude(read) else Set()

  action init = {
    nondet ww = oneOf(WANTS)
    nondet ss = oneOf(B.setOfMaps(Set(true, false)))
    all {
      want' = ww, succeeds' = ss, doneAt' = B.mapBy(_ => -1), choice' = NONE, deadline' = D, now' = 0,
      launched' = false, read' = Set(), earlier' = Set(), proposed' = NONE,
      crashes' = 0, first' = NONE, decidedAt' = NOREAD, proposedAt' = NOREAD,
    }
  }

  action keepWorld = all { want' = want, succeeds' = succeeds }
  action keepMemory = all {
    launched' = launched, read' = read, earlier' = earlier, proposed' = proposed, proposedAt' = proposedAt,
  }
  action keepHistory = all { crashes' = crashes, first' = first, decidedAt' = decidedAt }

  // A branch ends. None starts in a race for none, nor before the parent's first read.
  action end(i: int): bool = all {
    want > 0, doneAt.get(i) < 0, launched or choice.kind != "none",
    doneAt' = doneAt.set(i, now),
    choice' = choice, deadline' = deadline, now' = now, keepWorld, keepMemory, keepHistory,
  }

  // The parent's wake: before any branch runs, at a branch's end, and at the deadline.
  action wake = all {
    choice.kind == "none", proposed.kind == "none",
    not(launched) or batch != Set() or expired,
    val seen = read.union(batch)
    val succeeded = batch.filter(i => succeeds.get(i) and inTime(i))
    val late = batch.filter(i => succeeds.get(i) and not(inTime(i)))
    val won = earlier.size() + succeeded.size()
    val hopeless =
      if (impossibleFromOutcomes) B.filter(i => succeeds.get(i)).size() < want
      else B.exclude(seen).size() == 0
    val kind =
      if (timeoutFirst and (expired or late != Set()) and want > 0) "timeout"
      else if (won >= want) "winners"
      else if (expired or late != Set()) "timeout"
      else if (hopeless) "impossible"
      else "none"
    val winners =
      if (kind != "winners") Set()
      else if (everySuccessWins) earlier.union(succeeded)
      else if (lowestOfAll) lowest(earlier.union(succeeded), want)
      else if (highestOfBatch)
        earlier.union(succeeded.filter(i => succeeded.filter(j => j > i).size() < want - earlier.size()))
      else earlier.union(lowest(succeeded, want - earlier.size()))
    all {
      launched' = true, read' = seen, earlier' = earlier.union(succeeded),
      proposed' = { kind: kind, winners: winners },
      proposedAt' = { succeeded: won, running: B.exclude(seen).size(), read: seen, batch: batch },
    },
    doneAt' = doneAt, choice' = choice, deadline' = deadline, now' = now, keepWorld, keepHistory,
  }

  // The parent saves the choice it proposed.
  action save = all {
    choice.kind == "none", proposed.kind != "none",
    choice' = proposed,
    first' = if (first.kind == "none") proposed else first,
    decidedAt' = if (first.kind == "none") proposedAt else decidedAt,
    crashes' = crashes, doneAt' = doneAt, deadline' = deadline, now' = now, keepWorld, keepMemory,
  }

  action tick = all {
    now < T, now' = now + 1,
    doneAt' = doneAt, choice' = choice, deadline' = deadline, keepWorld, keepMemory, keepHistory,
  }

  action crash = all {
    crashes < MaxCrash, crashes' = crashes + 1,
    launched' = false, read' = Set(), earlier' = Set(), proposed' = NONE, proposedAt' = NOREAD,
    choice' = if (choiceInMemory) NONE else choice,
    deadline' = if (deadlineFromRestart) now + D else deadline,
    doneAt' = doneAt, now' = now, keepWorld, first' = first, decidedAt' = decidedAt,
  }

  // The choice is made.
  action stutter = all {
    choice.kind != "none", choice' = choice, doneAt' = doneAt, deadline' = deadline, now' = now,
    keepWorld, keepMemory, keepHistory,
  }

  action progress = any {
    nondet i = oneOf(B)
    end(i),
    wake, save, tick,
  }
  action step = any { progress, crash, stutter }

  // --- invariants ---

  // Once saved, the choice never changes.
  val choiceStable: bool = first.kind == "none" or choice == first
  // Exactly `want` winners, each a branch that ended in success.
  val exactlyWanted: bool = choice.kind != "winners" or
    (choice.winners.size() == want and choice.winners.forall(i => doneAt.get(i) >= 0 and succeeds.get(i)))
  // Impossible only when, at the decision, every branch had ended short of `want` successes.
  val impossibleOnlyWhenHopeless: bool =
    choice.kind != "impossible" or (decidedAt.running == 0 and decidedAt.succeeded < want)
  // A restart never moves the deadline, a winner ended before it, and a timeout comes at or after it.
  val deadlineNotExtended: bool = deadline <= D
  val winnersBeforeDeadline: bool =
    choice.kind != "winners" or choice.winners.forall(i => doneAt.get(i) < D)
  val timeoutOnlyAtDeadline: bool = choice.kind != "timeout" or now >= D
  // The choice is `choice.decide`'s, read against the batches the deciding incarnation read: the
  // successes in time of its earlier batches all win, then the lowest of the deciding batch's, and
  // the race decides at the first batch that brings `want`. A success is in time when it ended before
  // the deadline.
  def good(i: int): bool = succeeds.get(i) and doneAt.get(i) < D and doneAt.get(i) >= 0
  val decEarlier: Set[int] = decidedAt.read.exclude(decidedAt.batch).filter(i => good(i))
  val decWins: Set[int] = decidedAt.batch.filter(i => good(i))
  val earlierKept: bool = choice.kind != "winners" or decEarlier.subseteq(choice.winners)
  val lowestOfBatch: bool =
    choice.kind != "winners" or
    decWins.forall(j =>
      choice.winners.contains(j) or choice.winners.intersect(decidedAt.batch).forall(w => w < j))
  // A race decides at the first read that brings `want`, the first one for `want = 0`: an incarnation
  // that has read `want` successes in time proposes winners, and a saved winning choice was not
  // already owed at an earlier batch.
  val decidedAtFirstChance: bool =
    (choice.kind != "winners" or want == 0 or decEarlier.size() < want) and
    (choice.kind != "none" or not(launched) or earlier.size() < want or proposed.kind == "winners")
  val earlierThenLeast: bool =
    choice.kind != "winners" or
      choice.winners == decEarlier.union(lowest(decWins, want - decEarlier.size()))
  // A choice other than winners is short of `want`: the deciding read had fewer successes in time.
  val shortUnlessWinners: bool =
    Set("none", "winners").contains(choice.kind) or decidedAt.succeeded < want

  invariant safe: bool = choiceStable and exactlyWanted and impossibleOnlyWhenHopeless and
    deadlineNotExtended and winnersBeforeDeadline and timeoutOnlyAtDeadline and earlierKept and
    lowestOfBatch and decidedAtFirstChance and earlierThenLeast and shortUnlessWinners

  // Runs that are reached.
  observation reachedWinners: bool = choice.kind == "winners"
  observation reachedImpossible: bool = choice.kind == "impossible"
  observation reachedTimeout: bool = choice.kind == "timeout"
  observation reachedRechosen: bool = crashes > 0 and choice.kind == "winners" and launched
  // The batch rule shows: a higher branch wins over a lower one that succeeded in time and was
  // read, as with `want = 2` and batches `[2]` then `[0, 1]`.
  observation reachedHigherBeatsLower: bool =
    choice.kind == "winners" and
    read.exists(j => good(j) and not(choice.winners.contains(j)) and choice.winners.exists(w => j < w))

  // --- liveness ---

  val vars = (want, succeeds, doneAt, choice, deadline, now, launched, read, earlier, proposed,
              proposedAt, crashes, first, decidedAt)

  // A crash is possible, never obligatory, and bounded by MaxCrash.
  temporal fairness = weakFair(progress, vars)
  temporal liveness = fairness implies eventually(choice.kind != "none")

  // Expected VIOLATED: the counterexample is a fair run that chooses.
  temporal nonVacuityWitness = fairness implies always(choice.kind == "none")
}
