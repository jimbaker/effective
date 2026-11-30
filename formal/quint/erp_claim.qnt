// Effective: a settlement's apply and its undo at the ERP, across two attempts and two rounds.
//
// A round's settlement sends an Apply under the round's key and records the answer as its
// checkpoint. It then decides to keep the match or compensate. Keeping sends a reminder and ends
// the round completed; compensating sends an Unapply that names the round's Apply, and ends the
// round compensated. The reminder, the settlement's one retriable leg, can run out, which ends the
// round unlanded with its match kept. An apply or an unapply is asked once, and its answer awaited
// (`saga.LegKind`). Each ending is a ledger row. Round 1 opens once round 0 has ended compensated;
// a round that ended unlanded is continued by its next attempt, under its own key.
//
// An attempt's lease can expire at any point; the next attempt replays the round's checkpoints
// and runs the rest. A call already sent cannot be recalled, so it lands at the ERP whenever the
// network delivers it, whichever attempt sent it.
//
// The ERP keeps a claim on each round's key, written in the transaction of the match it records.
// An Apply finding its key claimed lands nothing; otherwise it claims the key as applied and
// records the match it made, or the match it found standing. An Unapply finding its key claimed
// as undone lands nothing; otherwise it claims the key so, and removes the match when its key's
// claim was the last live one recording it. The run may start with a match a person made.
//
// Only the attempt holding the lease writes checkpoints. An attempt derives its round's ending from
// answers it recorded, the reminder's among them, so a retry that replays them derives the same
// ending, and a superseded attempt's ending row is its successor's own. Which of the two lands is
// therefore outside the model.
//
// A round's ending rows are keyed by round and continuation, as `ar._ended_of` keys them, and the
// first append at a key holds it. A lease's expiry is the engine's retry of the same continuation, and
// continuing an unlanded round is its next.
//
// Assumed, as the ERP's: each landing is one atomic transaction, which the ERP makes true by
// serializing its landings per invoice.

module erp_claim {
  // A round's ending is a ledger row, and the first append at its key holds it:
  // `Effective.Ledger.rows_stay` (`formal/lean/Effective/Ledger.lean`), by which a row a key holds
  // stays along every run. Nothing here re-derives it.
  assume Ledger_rowsStay = true

  pure val ROUNDS: Set[int] = Set(0, 1)
  pure val ATTEMPTS: Set[int] = Set(1, 2)
  pure val CONTINUATIONS: Set[int] = Set(0, 1)

  // --- the design: each field set false is a rule the design rejects ---
  pure val design = { claimed: true, counted: true, waits: true, continues: true, keyedByContinuation: true }

  // A call in flight: its round, the attempt that sent it, and "apply" or "unapply".
  type Call = (int, int, str)

  // partial: the match standing, "none", "human", or the round whose Apply made it.
  // claim: each round's key, "none", "applied" or "undone".
  // pc: the current attempt's place, "start", "applying", "deciding", "unapplying", "reminding",
  // "stalled" or "done".
  // rows: each round's ending row per continuation, "none", "completed", "compensated" or
  // "unlanded", keyed (round, continuation) as `ar._ended_of` keys it; the first append at a key
  // holds it. A round's latest ending is its last continuation's row.
  var partial: str
  var claim: int -> str
  var holds: int -> str          // the match a round's applied claim recorded
  var inflight: Set[Call]
  var answered: Set[Call]
  var opened: int -> bool
  var current: int -> int        // the attempt holding the round's lease
  var pc: int -> str
  var applied: int -> bool       // checkpoint: the Apply's answer
  var decision: int -> str       // checkpoint: "none", "keep" or "compensate"
  var unapplied: int -> bool     // checkpoint: the Unapply's answer
  var told: int -> str           // checkpoint: the reminder's answer, "none", "landed" or "spent"
  var rows: (int, int) -> str
  var cont: int -> int           // the continuation the round's current attempt works
  var staleLanded: bool          // a call from an attempt without the lease reached the ERP
  var compensated: bool          // an Unapply removed a match
  var foreignUndone: bool        // an Unapply removed the match a person made
  var continued: bool            // a round that ended unlanded was continued

  pure def made(r: int): str = if (r == 0) "r0" else "r1"

  // Append ending `e` at `key`: it holds only when no row holds the key yet.
  pure def claimed(held: (int, int) -> str, key: (int, int), e: str): (int, int) -> str =
    if (held.get(key) == "none") held.set(key, e) else held

  // The round's latest ending: its last continuation's row.
  def latest(r: int): str = if (rows.get((r, 1)) != "none") rows.get((r, 1)) else rows.get((r, 0))

  // The current attempt appends ending `e` at its continuation's key.
  def wrote(r: int, e: str): (int, int) -> str = claimed(rows, (r, cont.get(r)), e)

  action init = all {
    nondet standing = oneOf(Set("none", "human"))
    partial' = standing,
    claim' = ROUNDS.mapBy(_ => "none"), holds' = ROUNDS.mapBy(_ => "none"),
    inflight' = Set(), answered' = Set(),
    opened' = ROUNDS.mapBy(r => r == 0), current' = ROUNDS.mapBy(_ => 1),
    pc' = ROUNDS.mapBy(_ => "start"), applied' = ROUNDS.mapBy(_ => false),
    decision' = ROUNDS.mapBy(_ => "none"), unapplied' = ROUNDS.mapBy(_ => false), told' = ROUNDS.mapBy(_ => "none"),
    rows' = tuples(ROUNDS, CONTINUATIONS).mapBy(_ => "none"), cont' = ROUNDS.mapBy(_ => 0),
    staleLanded' = false, compensated' = false, foreignUndone' = false, continued' = false,
  }

  action unchangedErp = all {
    partial' = partial, claim' = claim, holds' = holds, staleLanded' = staleLanded,
    compensated' = compensated, foreignUndone' = foreignUndone,
  }

  action unchangedCheckpoints = all {
    applied' = applied, decision' = decision, unapplied' = unapplied, told' = told,
  }

  // --- a round's current attempt ---

  action start(r: int): bool = all {
    opened.get(r), pc.get(r) == "start",
    if (applied.get(r)) all { pc' = pc.set(r, "deciding"), inflight' = inflight }
    else all {
      pc' = pc.set(r, "applying"),
      inflight' = inflight.union(Set((r, current.get(r), "apply"))),
    },
    answered' = answered, opened' = opened, current' = current, rows' = rows, cont' = cont,
    continued' = continued, unchangedCheckpoints, unchangedErp,
  }

  action heardApply(r: int): bool = all {
    pc.get(r) == "applying", answered.contains((r, current.get(r), "apply")),
    pc' = pc.set(r, "deciding"), applied' = applied.set(r, true), told' = told,
    inflight' = inflight, answered' = answered, opened' = opened, current' = current,
    decision' = decision, unapplied' = unapplied, rows' = rows, cont' = cont, continued' = continued,
    unchangedErp,
  }

  action decide(r: int): bool = all {
    pc.get(r) == "deciding",
    nondet chosen = oneOf(Set("keep", "compensate"))
    val d = if (decision.get(r) == "none") chosen else decision.get(r)
    all {
      decision' = decision.set(r, d),
      if (d == "keep") all { pc' = pc.set(r, "reminding"), inflight' = inflight, rows' = rows, cont' = cont }
      else if (unapplied.get(r)) all {
        pc' = pc.set(r, "done"), inflight' = inflight, rows' = wrote(r, "compensated"), cont' = cont,
      }
      else all {
        pc' = pc.set(r, "unapplying"), rows' = rows, cont' = cont,
        inflight' = inflight.union(Set((r, current.get(r), "unapply"))),
      },
    },
    answered' = answered, opened' = opened, current' = current, applied' = applied, told' = told,
    unapplied' = unapplied, continued' = continued, unchangedErp,
  }

  action heardUnapply(r: int): bool = all {
    pc.get(r) == "unapplying", answered.contains((r, current.get(r), "unapply")),
    pc' = pc.set(r, "done"), unapplied' = unapplied.set(r, true), told' = told,
    rows' = wrote(r, "compensated"), cont' = cont,
    inflight' = inflight, answered' = answered, opened' = opened, current' = current,
    applied' = applied, decision' = decision, continued' = continued, unchangedErp,
  }

  // The reminder lands, or spends its tries; either answer is its checkpoint.
  action hear(r: int): bool = all {
    pc.get(r) == "reminding", told.get(r) == "none",
    nondet a = oneOf(Set("landed", "spent"))
    told' = told.set(r, a),
    pc' = pc, inflight' = inflight, answered' = answered, opened' = opened, current' = current,
    rows' = rows, cont' = cont, continued' = continued, applied' = applied, decision' = decision,
    unapplied' = unapplied, unchangedErp,
  }

  action remind(r: int): bool = all {
    pc.get(r) == "reminding", told.get(r) == "landed",
    pc' = pc.set(r, "done"), rows' = wrote(r, "completed"), cont' = cont,
    inflight' = inflight, answered' = answered, opened' = opened, current' = current,
    continued' = continued, unchangedCheckpoints, unchangedErp,
  }

  // The reminder, the one retriable leg, runs out: the round ends unlanded.
  action stall(r: int): bool = all {
    pc.get(r) == "reminding", told.get(r) == "spent",
    pc' = pc.set(r, "stalled"), rows' = wrote(r, "unlanded"), cont' = cont,
    inflight' = inflight, answered' = answered, opened' = opened, current' = current,
    continued' = continued, unchangedCheckpoints, unchangedErp,
  }

  // The lease expires, or a round that ended unlanded is continued: the next attempt replays the
  // round's checkpoints under the round's key. The earlier attempt's calls stay in flight, and it
  // sends nothing further.
  action expire(r: int): bool = all {
    current.get(r) < 2, pc.get(r) != "done",
    pc.get(r) != "stalled" or design.continues,
    current' = current.set(r, current.get(r) + 1), pc' = pc.set(r, "start"),
    continued' = (continued or pc.get(r) == "stalled"),
    // Continuing a round that ended unlanded is its next continuation; a lease's expiry is the
    // engine's retry of the same one, which writes under the same key.
    cont' = if (pc.get(r) == "stalled" and design.keyedByContinuation) cont.set(r, cont.get(r) + 1) else cont,
    inflight' = inflight, answered' = answered, opened' = opened, rows' = rows,
    applied' = applied, decision' = decision, unapplied' = unapplied,
    told' = if (pc.get(r) == "stalled") told.set(r, "none") else told, unchangedErp,
  }

  // --- the firm: round 1 opens ---

  val mayOpen: bool =
    if (not(design.waits)) true
    else if (design.continues) latest(0) == "compensated"
    else Set("compensated", "unlanded").contains(latest(0))

  action open = all {
    not(opened.get(1)), mayOpen,
    opened' = opened.set(1, true),
    pc' = pc, inflight' = inflight, answered' = answered, current' = current, rows' = rows, cont' = cont,
    continued' = continued, unchangedCheckpoints, unchangedErp,
  }

  // --- the ERP ---

  action land(c: Call): bool = all {
    inflight.contains(c),
    val r = c._1
    val mine = claim.get(r)
    val fenced = design.claimed and (if (c._3 == "apply") mine != "none" else mine == "undone")
    val shared = ROUNDS.exists(o => o != r and claim.get(o) == "applied" and holds.get(o) == partial)
    val releases = not(design.counted) or (mine == "applied" and holds.get(r) == partial and not(shared))
    val removes = c._3 == "unapply" and not(fenced) and releases and partial != "none"
    val after = if (fenced) partial
                else if (c._3 == "apply") (if (partial == "none") made(r) else partial)
                else if (releases) "none" else partial
    all {
      partial' = after,
      claim' = if (fenced or not(design.claimed)) claim
               else claim.set(r, if (c._3 == "apply") "applied" else "undone"),
      holds' = if (fenced or c._3 != "apply") holds else holds.set(r, after),
      compensated' = (compensated or removes),
      foreignUndone' = (foreignUndone or (removes and partial == "human")),
      staleLanded' = (staleLanded or c._2 != current.get(r)),
    },
    inflight' = inflight.exclude(Set(c)), answered' = answered.union(Set(c)),
    opened' = opened, current' = current, pc' = pc, rows' = rows, cont' = cont, continued' = continued,
    unchangedCheckpoints,
  }

  action stutter = all {
    inflight' = inflight, answered' = answered, opened' = opened, current' = current, pc' = pc,
    rows' = rows, cont' = cont, continued' = continued, unchangedCheckpoints, unchangedErp,
  }

  action step = any {
    nondet r = oneOf(ROUNDS)
    any { start(r), heardApply(r), decide(r), heardUnapply(r), hear(r), remind(r), stall(r), expire(r) },
    open,
    nondet c = oneOf(tuples(ROUNDS, ATTEMPTS, Set("apply", "unapply")))
    land(c),
    stutter,
  }

  // --- properties ---

  // Once every open round is done and nothing is in flight, the match stands exactly when a
  // round kept it.
  val quiet: bool =
    inflight == Set() and ROUNDS.forall(r => opened.get(r) implies pc.get(r) == "done")
  invariant booksAreTheDecision: bool =
    quiet implies ((partial != "none") == ROUNDS.exists(r => decision.get(r) == "keep"))

  // Every live applied claim's match stands.
  invariant liveClaimHasMatch: bool =
    ROUNDS.forall(r => claim.get(r) == "applied" implies holds.get(r) == partial)

  // A round opens only after the earlier round has ended.
  invariant noRoundBeforeEnded: bool = opened.get(1) implies latest(0) != "none"

  // Once quiet, each open round's ending is its decision's: completed when it kept the match,
  // compensated when it undid it.
  invariant endingsAreTheDecision: bool = quiet implies ROUNDS.forall(r =>
    opened.get(r) implies latest(r) == (if (decision.get(r) == "keep") "completed" else "compensated")
  )

  // At most one round keeps its credit.
  invariant oneRoundKept: bool = ROUNDS.filter(r => decision.get(r) == "keep").size() <= 1

  // Reached, each in a quiet run, so the invariants are checked over runs that reach it.
  // A stale attempt's call reaches the ERP.
  observation reachedStaleLanded: bool = staleLanded and quiet
  // A compensation removes the match, and the match it removes is one a person made.
  observation reachedCompensated: bool = compensated and quiet
  observation reachedForeignUndone: bool = foreignUndone and quiet
  // A second round opens.
  observation reachedSecondRound: bool = opened.get(1) and quiet
  // A round that ended unlanded is continued.
  observation reachedContinued: bool = continued and quiet
}
