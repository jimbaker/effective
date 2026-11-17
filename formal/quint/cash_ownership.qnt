// Effective: who runs a claim's work in `settle_cash`, across invocations that share an executor.
//
// A settlement claims three ledger rows whose holder alone does the work behind them: its
// attempt (`settlement-attempt`), the successor of the obligation's supervisor
// (`obligation-supervisor`) and the posting generation of the credit it posts (`sla-generation`).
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
// revision, the supervisor's second check and the attempt's ending are outside it.
//
// An invocation can crash anywhere: its place is lost, its token and the work already sent are
// kept, and its retry claims again from its attempt. A claim's work here stands for the ledger
// writes behind it; an ERP call it sends is the saga's, and no ledger fence refuses one already
// sent. Work an invocation had sent when it crashed can land after the retry's own steps. A ledger
// write requires the current attempt: the engine refuses one from an attempt that a retry has
// superseded (`design.fenced`). The model delivers such work at any later point, and the engine
// refuses it. Without the fence it lands under the invocation's own token, which its retry keeps,
// so `ownedWork` and `holderNotRefused` still hold. `ran` records distinct row and invocation
// pairs, so a row's work run twice by one invocation is outside `ownedWork`.
//
// Assumed: a claim and the read of its holder are one step, as `claim_ledger` makes them; the work
// behind a claim is one step, its legs' own crash recovery being the saga model's in
// `plan_license.qnt`; an invocation keeps one token, where the code mints one for its attempt and
// one for its supervisor check, each kept by the engine's retry (`handlers/durable.py`'s minted
// keys). A pass's read of the generation's holder before it opens an attempt (`posting.holder`) is
// not modeled: `posted`'s claim decides.

module cash_ownership {
  pure val INVOCATIONS: Set[int] = Set(1, 2, 3)
  pure val CLAIMS: Set[str] = Set("attempt", "generation", "successor")
  pure val MAX_CRASHES: int = 2

  // --- the design: each claim's holder named by the invocation's token, or by its executor ---
  pure val design = {
    attemptByToken: true, generationByToken: true, successorByToken: true, fenced: true,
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
  pure def tokenOf(i: int): int = i

  // A row's holder: the token of the invocation whose claim landed first, 0 before any.
  var holder: str -> int
  // An invocation's place: the claim it makes next, "work:" and the claim it holds, "done",
  // "inflight" at an attempt another holds, or "unposted-held" at a generation another holds.
  var pc: int -> str
  var stopped: int -> str       // the claim an invocation was refused at, "" for none
  // The work sent: a claim's row and the invocation that ran it.
  var ran: Set[(str, int)]
  var crashes: int
  var heldAtCrash: Set[(str, int)]  // the rows an invocation held when it crashed
  var resumedRows: Set[str]     // rows whose work a retry ran under the claim held at its crash
  var late: Set[(str, int)]     // work a crashed invocation had sent: its row and the invocation
  var lateRefused: bool         // the engine refused a superseded attempt's late work
  var lateLanded: bool          // a superseded attempt's late work ran, with no fence

  action init = all {
    holder' = ROWS.mapBy(_ => 0),
    pc' = INVOCATIONS.mapBy(_ => "attempt"), stopped' = INVOCATIONS.mapBy(_ => ""),
    ran' = Set(), crashes' = 0, heldAtCrash' = Set(), resumedRows' = Set(),
    late' = Set(), lateRefused' = false, lateLanded' = false,
  }

  action unchangedLate = all { late' = late, lateRefused' = lateRefused, lateLanded' = lateLanded }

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
    val held = if (holder.get(r) == 0) tokenOf(i) else holder.get(r)
    val owns = if (byToken(c)) held == tokenOf(i) else executorOf(held) == executorOf(i)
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
    unchangedLate,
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
    unchangedLate,
  }

  // A crash loses the invocation's place; the engine's retry starts it again from its attempt.
  action crash(i: int): bool = all {
    crashes < MAX_CRASHES,
    pc.get(i) != "done",
    val sending = workOf(pc.get(i))
    nondet sent = oneOf(Set(true, false))
    late' = if (sending != "" and sent) late.union(Set((rowOf(sending, i), i))) else late,
    lateRefused' = lateRefused, lateLanded' = lateLanded,
    pc' = pc.set(i, "attempt"), stopped' = stopped.set(i, ""),
    crashes' = crashes + 1,
    heldAtCrash' = heldAtCrash.union(ROWS.filter(r => holder.get(r) == tokenOf(i)).map(r => (r, i))),
    holder' = holder, ran' = ran, resumedRows' = resumedRows,
  }

  // The claim whose work an invocation's place is sending, "" at none.
  pure def workOf(place: str): str =
    if (place == "work:attempt") "attempt"
    else if (place == "work:generation") "generation"
    else if (place == "work:successor") "successor"
    else ""

  // Work a crashed invocation had sent reaches its store: refused under the fence, otherwise run.
  action lateWork(w: (str, int)): bool = all {
    late.contains(w),
    late' = late.exclude(Set(w)),
    lateRefused' = (lateRefused or design.fenced),
    lateLanded' = (lateLanded or not(design.fenced)),
    ran' = if (design.fenced) ran else ran.union(Set(w)),
    holder' = holder, pc' = pc, crashes' = crashes, heldAtCrash' = heldAtCrash,
    resumedRows' = resumedRows, stopped' = stopped,
  }

  action stutter = all {
    INVOCATIONS.forall(i => Set("done", "inflight", "unposted-held").contains(pc.get(i))),
    holder' = holder, pc' = pc, ran' = ran, crashes' = crashes, heldAtCrash' = heldAtCrash,
    resumedRows' = resumedRows, stopped' = stopped, unchangedLate,
  }

  action step = any {
    nondet i = oneOf(INVOCATIONS)
    any { claim(i), work(i), crash(i) },
    nondet w = oneOf(tuples(ROWS, INVOCATIONS))
    lateWork(w),
    stutter,
  }

  // --- what must hold ---

  // Only the holder's invocation, or the engine's retry of it, runs the work behind a row.
  val ownedWork: bool = ran.forall(((r, i)) => holder.get(r) == tokenOf(i))

  // An invocation is never refused at an attempt or a generation it holds. A refused successor
  // records no refusal, since the settlement goes on.
  val holderNotRefused: bool = INVOCATIONS.forall(i =>
    stopped.get(i) == "" or holder.get(rowOf(stopped.get(i), i)) != tokenOf(i)
  )

  // --- runs that must be reachable, each registered as a check that must break ---

  // Some invocation finds an attempt another holds, and some finds the generation another holds.
  val neverInFlight: bool = INVOCATIONS.forall(i => pc.get(i) != "inflight")
  val neverHeldPosting: bool = INVOCATIONS.forall(i => pc.get(i) != "unposted-held")
  // Every claim's work runs.
  val neverAllWorked: bool = not(ROWS.forall(r => ran.exists(((q, _)) => q == r)))
  // A retry runs the work behind a row its invocation held when it crashed, for each kind of row.
  val neverResumedAttempt: bool = not(resumedRows.exists(r => r != "successor" and r != "generation"))
  val neverResumedSuccessor: bool = not(resumedRows.contains("successor"))
  val neverResumedGeneration: bool = not(resumedRows.contains("generation"))
  // A crashed invocation's work reaches its store after the crash: refused under the fence, and
  // run without it.
  val neverLateRefused: bool = not(lateRefused)
  val neverLateLanded: bool = not(lateLanded)
}
