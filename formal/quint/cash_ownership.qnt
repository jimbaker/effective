// Effective: who runs a claim's work in `settle_cash`, across invocations that share an executor.
//
// A settlement claims three ledger rows whose holder alone does the work behind them: its
// attempt (`settlement-attempt`), the successor of the obligation's supervisor
// (`obligation-supervisor`), and the posting generation of the credit it posts (`sla-generation`).
// The first claim of a row holds it; a later claim reads the holder back.
//
// Who counts as the holder is the design. A token minted for the invocation, as a recorded step,
// is the same on the engine's retry of that invocation and differs between invocations; the
// executor's name is the same for every invocation one executor runs. Three invocations run under
// one executor here: 1 and 2 are two branches of one settlement's gather, and 3 is a second
// settlement of the same invoice, a filing by email beside a deduction. The attempt is each
// settlement's own; the successor and the generation are shared, since both settlements supervise
// the one obligation and post the earlier credit.
//
// The model follows one attempt per settlement through the supervisor's first check and one
// posting generation. An attempt held by another invocation answers `InFlight`; a successor held
// by another spawns none, and the settlement goes on; a generation held by another leaves the credit
// `Unposted`, naming its holder. The model stops at that posting result: the obligation's next
// revision, the supervisor's second check, and the attempt's ending are outside it.
//
// An invocation can crash anywhere: its place is lost, its token and the work already sent are
// kept, and its retry claims again from its attempt. A claim's work here stands for the ledger
// writes behind it, each of which lands before the crash or is lost; an ERP call it sends is the
// saga's. A ledger write a crashed attempt had sent is the engine's fence to refuse. It would
// land under its invocation's own token, which changes nothing these invariants read. `ran` records distinct row
// and invocation pairs, so a row's work run twice by one invocation is outside `ownedWork`.
//
// Assumed: a claim and the read of its holder are one step, as `claim_ledger` makes them; the work
// behind a claim is one step, its legs' own crash recovery being the saga model's in
// `plan_license.qnt`; an invocation keeps one token, where the code mints one for its attempt and
// one for its supervisor check, each kept by the engine's retry (`handlers/durable.py`'s minted
// keys). A collector's claim whose task ended without spawning can be taken over under a row of its
// own (`obligation-supervisor-takeover`), which is not modeled. A pass's read of the generation's holder before it opens an attempt (`posting.holder`) is
// not modeled: `posted`'s claim decides.

module cash_ownership {
  // A claim is a ledger row, and the first append at its key holds it:
  // `Effective.Ledger.rows_stay` (`formal/lean/Effective/Ledger.lean`), by which a row a key holds
  // stays along every run. Nothing here re-derives it.
  assume Ledger_rowsStay = true

  pure val INVOCATIONS: Set[int] = Set(1, 2, 3)
  pure val CLAIMS: Set[str] = Set("attempt", "generation", "successor")
  pure val MAX_CRASHES: int = 2

  // --- the design: each claim's holder named by the invocation's token, or by its executor, and the
  // token minted as a recorded step, or again on each attempt ---
  pure val design = {
    attemptByToken: true, generationByToken: true, successorByToken: true, tokenRecorded: true,
  }

  pure def byToken(c: str): bool =
    if (c == "attempt") design.attemptByToken
    else if (c == "generation") design.generationByToken
    else design.successorByToken

  // The settlement an invocation works, and the row each claim names for it.
  pure def rowOf(c: str, i: int): str =
    if (c != "attempt") c else if (i == 3) "attempt:email" else "attempt:deduction"
  pure val ROWS: Set[str] = Set("attempt:deduction", "attempt:email", "generation", "successor")

  // Every invocation here runs under one executor's name; an invocation's token is its own.
  pure def executorOf(i: int): str = "run"

  // A token: the invocation it was minted in, and the attempt, 0 for every attempt of a recorded one.
  type Token = (int, int)
  pure val NONE: Token = (0, 0)

  // A row's holder: the token whose claim landed first, NONE before any.
  var holder: str -> Token
  var attempts: int -> int      // how often an invocation has crashed and been retried
  // An invocation's place: the claim it makes next, "work:" and the claim it holds, "done",
  // "inflight" at an attempt another holds, or "unposted-held" at a generation another holds.
  var pc: int -> str
  var stopped: int -> str       // the claim an invocation was refused at, "" for none
  // The work sent: a claim's row and the invocation that ran it.
  var ran: Set[(str, int)]
  var crashes: int
  var heldAtCrash: Set[(str, int)]  // the rows an invocation held when it crashed
  var resumedRows: Set[str]     // rows whose work a retry ran under the claim held at its crash

  action init = all {
    holder' = ROWS.mapBy(_ => NONE), attempts' = INVOCATIONS.mapBy(_ => 0),
    pc' = INVOCATIONS.mapBy(_ => "attempt"), stopped' = INVOCATIONS.mapBy(_ => ""),
    ran' = Set(), crashes' = 0, heldAtCrash' = Set(), resumedRows' = Set(),
  }

  def tokenOf(i: int): Token = (i, if (design.tokenRecorded) 0 else attempts.get(i))

  pure def workAt(c: str): str =
    if (c == "attempt") "work:attempt" else if (c == "generation") "work:generation"
    else "work:successor"

  pure def after(c: str): str =
    if (c == "attempt") "successor" else if (c == "successor") "generation" else "done"

  // Claim the next row: the first claim holds it, and the claimant reads the holder back. It owns
  // the row when the holder names it, by its token or by the executor the design compares.
  action claim(i: int): bool = all {
    CLAIMS.contains(pc.get(i)),
    val c = pc.get(i)
    val r = rowOf(c, i)
    val held = if (holder.get(r) == NONE) tokenOf(i) else holder.get(r)
    val owns = if (byToken(c)) held == tokenOf(i) else executorOf(held._1) == executorOf(i)
    all {
      holder' = holder.set(r, held),
      pc' = pc.set(i,
        if (owns) workAt(c)
        else if (c == "successor") after(c)
        else if (c == "generation") "unposted-held"
        else "inflight"),
      stopped' = stopped.set(i, if (owns or c == "successor") "" else c),
    },
    ran' = ran, crashes' = crashes, heldAtCrash' = heldAtCrash, resumedRows' = resumedRows,
    attempts' = attempts,
  }

  // Run the work behind the claim held, and go on to the next claim.
  action work(i: int): bool = all {
    val place = pc.get(i)
    val c = if (place == "work:attempt") "attempt"
            else if (place == "work:generation") "generation"
            else if (place == "work:successor") "successor"
            else ""
    all {
      c != "",
      ran' = ran.union(Set((rowOf(c, i), i))),
      pc' = pc.set(i, after(c)),
      resumedRows' = if (heldAtCrash.contains((rowOf(c, i), i))) resumedRows.union(Set(rowOf(c, i)))
                     else resumedRows,
    },
    holder' = holder, crashes' = crashes, heldAtCrash' = heldAtCrash, stopped' = stopped,
    attempts' = attempts,
  }

  // A crash loses the invocation's place; the engine's retry starts it again from its attempt.
  action crash(i: int): bool = all {
    crashes < MAX_CRASHES,
    pc.get(i) != "done",
    attempts' = attempts.set(i, attempts.get(i) + 1),
    pc' = pc.set(i, "attempt"), stopped' = stopped.set(i, ""),
    crashes' = crashes + 1,
    heldAtCrash' = heldAtCrash.union(ROWS.filter(r => holder.get(r)._1 == i).map(r => (r, i))),
    holder' = holder, ran' = ran, resumedRows' = resumedRows,
  }

  action stutter = all {
    INVOCATIONS.forall(i => Set("done", "inflight", "unposted-held").contains(pc.get(i))),
    holder' = holder, pc' = pc, ran' = ran, crashes' = crashes, heldAtCrash' = heldAtCrash,
    resumedRows' = resumedRows, stopped' = stopped, attempts' = attempts,
  }

  action step = any {
    nondet i = oneOf(INVOCATIONS)
    any { claim(i), work(i), crash(i) },
    stutter,
  }

  // --- what must hold ---

  // Only the holder's invocation, or the engine's retry of it, runs the work behind a row.
  invariant ownedWork: bool = ran.forall(((r, i)) => holder.get(r)._1 == i)

  // An invocation is never refused at an attempt or a generation it holds. A refused successor
  // records no refusal, since the settlement goes on.
  invariant holderNotRefused: bool = INVOCATIONS.forall(i =>
    stopped.get(i) == "" or holder.get(rowOf(stopped.get(i), i))._1 != i
  )

  // --- runs that are reached ---

  // Some invocation finds an attempt another holds, and some finds the generation another holds.
  observation reachedInFlight: bool = INVOCATIONS.exists(i => pc.get(i) == "inflight")
  observation reachedHeldPosting: bool = INVOCATIONS.exists(i => pc.get(i) == "unposted-held")
  // Every claim's work runs.
  observation reachedAllWorked: bool = ROWS.forall(r => ran.exists(((q, _)) => q == r))
  // A retry runs the work behind a row its invocation held when it crashed, for each kind of row.
  observation reachedResumedAttempt: bool =
    resumedRows.exists(r => r != "successor" and r != "generation")
  observation reachedResumedSuccessor: bool = resumedRows.contains("successor")
  observation reachedResumedGeneration: bool = resumedRows.contains("generation")
}
