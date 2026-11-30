// Effective: what a clearing may record of a posting generation its settlement left open.
//
// A design, for code not yet written. Who may approve a clearing is `clearing_authority.qnt`; here
// any clearing may be approved or denied at any time, which allows every run that model's
// escalation allows.
//
// A settlement posts a credit's memo and applies it to the invoice. A rejected apply turns it to
// the memo's reversal, and a rejected reversal fails its task for good, with the generation open
// (`saga.UndoRejected`). Its worker may also die. A clearing is another run. It names the ending
// it would record, and once approved it records that ending only when the ERP's state is evidence
// of it. It examines the reversal's key and then the memo's: examining a key that landed nothing
// holds it void, and examining any other changes nothing. "compensated" needs the memo gone or
// canceled, net of every correction. "completed" needs it posted, unreversed, and as approved, and
// the clearing then applies it under a key of its own. The generation's ending is one ledger key
// that both write, and the first write stands. A generation opens once the one before it has ended
// compensated. A settlement whose post is refused retires the memo's key before it records, so a
// post still in flight cannot land after.
//
// Every call lands at the ERP whenever the network delivers it, and may be delivered again. A post
// claims its key with a draft and posts it in a second step, and so does a reversal, after a check
// that a retry of its draft does not repeat. A draft under either key is evidence of no ending. A clearing may be asked at any time, and need not know whether the settlement runs.
//
// `AgentFirm/Clearing.lean` proves `creditedOnce` for any number of generations from five facts of
// each: `startsAfterCompensated`, `compensatedIsOff`, `unstartedIsOff`, `compensatedStarted`, and
// `atMostOne`. `clearing_one` checks all but the first, which names two generations. That what it
// checks holds of each generation among many is argued in `formal/case-studies/clearing.md`.
//
// Assumed: a clerk may match a posted memo at any time before its generation has ended. A clerk
// makes any other change only once the worker is gone, and not while a clearing of the generation
// is past its approval. A clearing's call and its answer are one step, and clearings run one at a
// time. An ERP answers with an entry's state or not at all. A reversal is itself reversed at most
// once, which the ERP does not enforce, and a credit is counted as one unit whatever its amount.
// Left out: the round's settlement (`ar.settle`), partial matches, and revoked approvals.

module clearing_books {
  // The generations, numbered from 0.
  const GENS: Set[int]
  // Whether the run keeps what it has reached, for the observations only.
  const TRACKS: bool
  pure val MAX_CLEARINGS: int = 2
  pure val MAX_CORRECTIONS: int = 2

  // --- the design: each field set false is a rule the design rejects ---
  pure val design = {
    reads: true, voids: true, fences: true, firstStands: true, nets: true, compares: true,
    postsNothing: true, seesDrafts: true, settlementRetires: true, waits: true, onStarted: true,
  }

  type Call = (int, str)   // a generation, and "post", "apply" or "reverse"
  // key: the memo's, "free", "void" or "claimed". entry: "none", "draft" or "posted". changed:
  // not as approved. revs and undone: the memo's posted reversals, and reversals of those.
  // rev and app: the keys of the settlement's reversal and apply, rev "free", "void", "draft" or
  // "landed".
  type Memo = {
    key: str, entry: str, changed: bool, matched: bool, revs: int, undone: int, rev: str, app: str,
    checked: bool,
  }
  pure val UNSENT: Memo = {
    key: "free", entry: "none", changed: false, matched: false, revs: 0, undone: 0, rev: "free",
    app: "free", checked: false,
  }
  // The credits the memo leaves on the account.
  pure def net(m: Memo): int = if (m.entry == "posted") 1 - m.revs + m.undone else 0

  var memo: int -> Memo
  var inflight: Set[Call]
  var heard: Call -> str     // the answer that reached the settlement, "none" before any
  var pc: int -> str         // the settlement's place; "failed" and "dead" leave it open
  var ending: int -> str     // the ledger's row: "none", "completed" or "compensated"
  var endedBy: int -> str    // "none", "settlement" or "clearing"
  var overwritten: bool
  var cpc: str               // the clearing's place
  var cgen: int
  var wanted: str
  var clearings: int
  var corrections: int
  var seen: Set[str]         // what the run has reached

  action init = all {
    memo' = GENS.mapBy(_ => UNSENT), inflight' = Set(),
    heard' = tuples(GENS, Set("post", "apply", "reverse")).mapBy(_ => "none"),
    pc' = GENS.mapBy(_ => "idle"), ending' = GENS.mapBy(_ => "none"),
    endedBy' = GENS.mapBy(_ => "none"), overwritten' = false,
    cpc' = "idle", cgen' = 0, wanted' = "none", clearings' = 0, corrections' = 0,
    seen' = Set(),
  }

  action sameNet = all { inflight' = inflight, heard' = heard }
  action sameLedger = all {
    ending' = ending, endedBy' = endedBy, overwritten' = overwritten,
  }
  action sameClearing = all {
    cpc' = cpc, cgen' = cgen, wanted' = wanted, clearings' = clearings,
  }
  // The clearing at place `p`; one that has ended keeps nothing of its ask.
  action clearingAt(p: str): bool = all {
    cpc' = p, clearings' = clearings,
    if (p == "idle") all { cgen' = 0, wanted' = "none" } else all { cgen' = cgen, wanted' = wanted },
  }
  action sameBooks = corrections' = corrections

  pure def reach(held: Set[str], what: str): Set[str] = if (TRACKS) held.union(Set(what)) else held
  def gone(g: int): bool = Set("failed", "dead").contains(pc.get(g))
  // A generation opens once the one before it has ended compensated.
  def opens(g: int): bool = if (GENS.contains(g - 1)) ending.get(g - 1) == "compensated" else true
  def running(g: int): bool = not(gone(g)) and pc.get(g) != "idle" and pc.get(g) != "done"

  // --- the settlement ---

  action start(g: int): bool = all {
    pc.get(g) == "idle", if (design.waits) opens(g) else true,
    pc' = pc.set(g, "post"), inflight' = inflight.union(Set((g, "post"))), heard' = heard,
    memo' = memo, seen' = seen, sameLedger, sameClearing, sameBooks,
  }

  def after(op: str, answer: str): str =
    if (op == "post") (if (answer == "landed") "apply" else if (design.settlementRetires) "retire" else "compensated")
    else if (op == "apply") (if (answer == "landed") "completed" else "reverse")
    else if (answer == "landed") "compensated" else "failed"

  action hear(g: int): bool = all {
    Set("post", "apply", "reverse").contains(pc.get(g)), heard.get((g, pc.get(g))) != "none",
    val upcoming = after(pc.get(g), heard.get((g, pc.get(g))))
    all {
      pc' = pc.set(g, upcoming),
      inflight' = if (Set("apply", "reverse").contains(upcoming)) inflight.union(Set((g, upcoming))) else inflight,
    },
    heard' = heard, memo' = memo, seen' = seen, sameLedger, sameClearing, sameBooks,
  }

  // After a refused post, `Retire` on the memo's key: void, or the entry it names, posted.
  action retireRefused(g: int): bool = all {
    pc.get(g) == "retire",
    val m = memo.get(g)
    if (m.key == "claimed") all {
      memo' = memo.set(g, m.with("entry", "posted")),
      pc' = pc.set(g, "apply"), inflight' = inflight.union(Set((g, "apply"))),
      seen' = reach(seen, "recoveredPost"),
    } else all {
      memo' = memo.set(g, m.with("key", "void")), pc' = pc.set(g, "compensated"),
      inflight' = inflight, seen' = seen,
    },
    heard' = heard, sameLedger, sameClearing, sameBooks,
  }

  action record(g: int): bool = all {
    Set("completed", "compensated").contains(pc.get(g)),
    if (ending.get(g) == "none" or not(design.firstStands)) all {
      ending' = ending.set(g, pc.get(g)), endedBy' = endedBy.set(g, "settlement"),
      overwritten' = (overwritten or not(Set("none", pc.get(g)).contains(ending.get(g)))),
      seen' = if (cgen == g and cpc != "idle") reach(seen, "mooted") else seen,
    } else all { ending' = ending, endedBy' = endedBy, overwritten' = overwritten, seen' = seen },
    pc' = pc.set(g, "done"),
    memo' = memo, sameNet, sameClearing, sameBooks,
  }

  action die(g: int): bool = all {
    running(g), pc' = pc.set(g, "dead"),
    memo' = memo, seen' = seen, sameNet, sameLedger, sameClearing, sameBooks,
  }

  // --- the ERP: a call is answered, and may stay in flight to be delivered again ---

  action answered(c: Call, answer: str): bool = all {
    nondet again = oneOf(Set(true, false))
    inflight' = if (again) inflight else inflight.exclude(Set(c)),
    heard' = if (heard.get(c) == "none") heard.set(c, answer) else heard,
    pc' = pc, sameLedger, sameClearing, sameBooks,
  }

  // A post claims its key with a draft, unless the ERP refuses it, which claims nothing.
  action claimPost(g: int): bool = all {
    inflight.contains((g, "post")), memo.get(g).key != "claimed",
    nondet accepts = oneOf(Set(true, false))
    if (memo.get(g).key == "free" and accepts) all {
      memo' = memo.set(g, memo.get(g).with("key", "claimed").with("entry", "draft")),
      pc' = pc, sameNet, sameLedger, sameClearing, sameBooks,
    } else all { memo' = memo, answered((g, "post"), "refused") },
    seen' = seen,
  }

  // A post whose key is claimed posts the draft, and refuses a move changed or reversed.
  action landPost(g: int): bool = all {
    inflight.contains((g, "post")), memo.get(g).key == "claimed",
    val m = memo.get(g)
    if (m.changed or m.revs > 0) all { memo' = memo, answered((g, "post"), "refused") }
    else all { memo' = memo.set(g, m.with("entry", "posted")), answered((g, "post"), "landed") },
    seen' = seen,
  }

  action landApply(g: int): bool = all {
    inflight.contains((g, "apply")),
    nondet accepts = oneOf(Set(true, false))
    val m = memo.get(g)
    if (m.app == "applied") all { memo' = memo, answered((g, "apply"), "landed") }
    else if (m.app == "refused" or m.entry != "posted") all { memo' = memo, answered((g, "apply"), "refused") }
    else if (m.matched or (accepts and net(m) > 0)) all {
      memo' = memo.set(g, m.with("matched", true).with("app", "applied")), answered((g, "apply"), "landed"),
    } else all { memo' = memo.set(g, m.with("app", "refused")), answered((g, "apply"), "refused") },
    seen' = seen,
  }

  // A reversal under a free key is checked: refused on a memo matched, reversed, or a draft. Under a
  // key held void it is refused, and under one that landed it is answered.
  action checkReverse(g: int): bool = all {
    inflight.contains((g, "reverse")), not(memo.get(g).checked), memo.get(g).rev != "draft",
    val m = memo.get(g)
    if (m.rev == "landed") all { memo' = memo, seen' = seen, answered((g, "reverse"), "landed") }
    else if (m.rev == "free" and m.entry == "posted" and not(m.matched) and m.revs == 0) all {
      memo' = memo.set(g, m.with("checked", true)), seen' = seen,
      pc' = pc, sameNet, sameLedger, sameClearing, sameBooks,
    } else all {
      memo' = memo, answered((g, "reverse"), "refused"),
      seen' = if (m.rev == "void") reach(seen, "lateRefused") else seen,
    },
  }

  // A checked reversal claims its key with a draft, unless the key is void or claimed by then.
  action claimReverse(g: int): bool = all {
    memo.get(g).checked,
    val m = memo.get(g).with("checked", false)
    if (m.rev == "void") all {
      memo' = memo.set(g, m), answered((g, "reverse"), "refused"), seen' = reach(seen, "lateRefused"),
    } else all {
      memo' = memo.set(g, if (m.rev == "free" and m.entry == "posted") m.with("rev", "draft") else m),
      seen' = seen, pc' = pc, sameNet, sameLedger, sameClearing, sameBooks,
    },
  }

  // A reversal whose key is claimed by a draft posts it, whatever has happened to the memo since.
  action landReverse(g: int): bool = all {
    inflight.contains((g, "reverse")), memo.get(g).rev == "draft",
    val m = memo.get(g)
    memo' = memo.set(g, m.with("rev", "landed").with("revs", m.revs + 1)),
    answered((g, "reverse"), "landed"), seen' = seen,
  }

  // --- a clerk, in the ERP ---

  action clerk(g: int): bool = all {
    corrections < MAX_CORRECTIONS, ending.get(g) == "none",
    val free = gone(g) and (cpc == "idle" or cpc == "asked" or cgen != g)
    val m = memo.get(g)
    val posted = m.entry == "posted"
    any {
      all { posted, not(m.matched), net(m) > 0, memo' = memo.set(g, m.with("matched", true)) },
      all { free, posted, m.matched, memo' = memo.set(g, m.with("matched", false)) },
      all { free, posted, not(m.matched), m.revs == 0, memo' = memo.set(g, m.with("revs", 1)) },
      // The reversal reversed: the credit stands again.
      all { free, posted, m.revs > m.undone, memo' = memo.set(g, m.with("undone", m.undone + 1)) },
      // Reset to draft and changed.
      all { free, posted, not(m.matched), m.revs == 0, memo' = memo.set(g, m.with("entry", "draft").with("changed", true)) },
      // The reversal's draft posted, or deleted, its claim with it.
      all { free, m.rev == "draft", memo' = memo.set(g, m.with("rev", "landed").with("revs", m.revs + 1)) },
      all { free, m.rev == "draft", memo' = memo.set(g, m.with("rev", "free")) },
      // The memo's draft posted, or deleted, its claim with it.
      all { free, m.entry == "draft", memo' = memo.set(g, m.with("entry", "posted")) },
      all { free, m.entry == "draft", memo' = memo.set(g, m.with("entry", "none").with("key", "free").with("changed", false)) },
    },
    corrections' = corrections + 1, pc' = pc, seen' = seen,
    sameNet, sameLedger, sameClearing,
  }

  // --- the clearing ---

  action ask(g: int): bool = all {
    cpc == "idle", clearings < MAX_CLEARINGS, not(design.onStarted) or pc.get(g) != "idle", ending.get(g) == "none",
    nondet e = oneOf(Set("completed", "compensated")) wanted' = e,
    cpc' = "asked", cgen' = g, clearings' = clearings + 1,
    pc' = pc, memo' = memo, seen' = seen, sameNet, sameLedger, sameBooks,
  }

  // Approved or denied, by whoever `clearing_authority.qnt` lets rule.
  action rule = all {
    cpc == "asked",
    nondet approves = oneOf(Set(true, false))
    clearingAt(
      if (not(approves)) "idle"
      else if (not(design.reads)) "recording"
      else if (design.fences) "fencing" else "examining"
    ),
    pc' = pc, memo' = memo, seen' = seen, sameNet, sameLedger, sameBooks,
  }

  // The reversal's key examined: held void when free, and a draft under it ends the clearing, since
  // a late delivery would post it.
  action fence = all {
    cpc == "fencing",
    val m = memo.get(cgen)
    if (m.rev == "draft" and design.seesDrafts) all {
      memo' = memo, clearingAt("idle"), seen' = reach(reach(seen, "uncleared"), "reversalDraft"),
    } else all {
      memo' = if (m.rev == "free") memo.set(cgen, m.with("rev", "void")) else memo,
      clearingAt("examining"), seen' = seen,
    },
    pc' = pc, sameNet, sameLedger, sameBooks,
  }

  // The memo's key examined, and the state it answers held to the ending asked for.
  action examine = all {
    cpc == "examining",
    val read = memo.get(cgen)
    val m = if (read.key == "free") (if (design.voids) read.with("key", "void") else read)
            else if (read.entry == "draft" and not(design.postsNothing)) read.with("entry", "posted")
            else read
    val off = m.entry == "none" or
      (if (design.nets) m.entry == "posted" and net(m) == 0 and not(m.matched) else m.revs > 0)
    val on = m.entry == "posted" and m.revs == 0 and (not(m.changed) or not(design.compares))
    all {
      memo' = memo.set(cgen, m),
      if (wanted == "compensated" and off) all { clearingAt("recording"), seen' = seen }
      else if (wanted == "completed" and on) all { clearingAt("applying"), seen' = seen }
      else all { clearingAt("idle"), seen' = reach(seen, "uncleared") },
    },
    pc' = pc, sameNet, sameLedger, sameBooks,
  }

  action apply = all {
    cpc == "applying",
    nondet accepts = oneOf(Set(true, false))
    val m = memo.get(cgen)
    if (m.matched or (accepts and net(m) > 0)) all {
      memo' = memo.set(cgen, m.with("matched", true)), clearingAt("recording"), seen' = seen,
    } else all { memo' = memo, clearingAt("idle"), seen' = reach(seen, "uncleared") },
    pc' = pc, sameNet, sameLedger, sameBooks,
  }

  action recordClearing = all {
    cpc == "recording", clearingAt("idle"),
    if (ending.get(cgen) == "none" or not(design.firstStands)) all {
      ending' = ending.set(cgen, wanted), endedBy' = endedBy.set(cgen, "clearing"),
      overwritten' = (overwritten or not(Set("none", wanted).contains(ending.get(cgen)))),
      seen' = if (running(cgen)) reach(seen, "raced") else seen,
    } else all {
      ending' = ending, endedBy' = endedBy, overwritten' = overwritten,
      seen' = seen,
    },
    pc' = pc, memo' = memo, sameNet, sameBooks,
  }

  action abandon = all {
    cpc != "idle", cpc != "asked", clearingAt("idle"),
    pc' = pc, memo' = memo, seen' = seen, sameNet, sameLedger, sameBooks,
  }

  action stutter = all {
    pc' = pc, memo' = memo, seen' = seen, sameNet, sameLedger, sameClearing, sameBooks,
  }

  action step = any {
    nondet g = oneOf(GENS)
    any {
      start(g), hear(g), retireRefused(g), record(g), die(g), claimPost(g), landPost(g),
      landApply(g), checkReverse(g), claimReverse(g), landReverse(g), clerk(g), ask(g),
    },
    rule, fence, examine, apply, recordClearing, abandon, stutter,
  }

  // --- properties ---

  // A generation that ended compensated leaves no credit on the account, then or later.
  invariant compensatedIsOff: bool =
    GENS.forall(g => ending.get(g) == "compensated" implies net(memo.get(g)) == 0)

  // One that ended completed has its memo posted as approved, unreversed, and matched.
  invariant completedIsOn: bool = GENS.forall(g => ending.get(g) == "completed" implies {
    val m = memo.get(g)
    m.entry == "posted" and not(m.changed) and m.revs == 0 and m.matched
  })

  // The generations leave at most one credit on the account.
  invariant creditedOnce: bool = GENS.fold(0, (n, g) => n + net(memo.get(g))) <= 1

  // A recorded ending is never replaced by the other one.
  invariant endingStands: bool = not(overwritten)

  // With `compensatedIsOff`, what Lean takes of each generation: one that has not started leaves
  // no credit, one that starts follows one that ended compensated, one that ended compensated
  // has started, and one leaves at most one credit.
  invariant unstartedIsOff: bool =
    GENS.forall(g => pc.get(g) == "idle" implies net(memo.get(g)) == 0)
  invariant startsAfterCompensated: bool = GENS.forall(g => pc.get(g) != "idle" implies opens(g))
  invariant compensatedStarted: bool =
    GENS.forall(g => ending.get(g) == "compensated" implies pc.get(g) != "idle")
  invariant atMostOne: bool = GENS.forall(g => net(memo.get(g)) <= 1)

  // Reached, so the invariants are checked over runs that reach them.
  def cleared(g: int): bool = endedBy.get(g) == "clearing"
  observation reachedClearedGone: bool = GENS.exists(g =>
    cleared(g) and ending.get(g) == "compensated" and memo.get(g).entry == "none")
  observation reachedClearedReversed: bool = GENS.exists(g =>
    cleared(g) and ending.get(g) == "compensated" and memo.get(g).revs > 0)
  observation reachedClearedMatched: bool = GENS.exists(g => cleared(g) and ending.get(g) == "completed")
  observation reachedMooted: bool = seen.contains("mooted")
  observation reachedRaced: bool = seen.contains("raced")
  observation reachedLateRefused: bool = seen.contains("lateRefused")
  observation reachedUncleared: bool = seen.contains("uncleared")
  observation reachedReversalDraft: bool = seen.contains("reversalDraft")
  observation reachedRecoveredPost: bool = seen.contains("recoveredPost")
}

// One generation.
module clearing_one {
  import clearing_books(GENS = Set(0), TRACKS = false).*
}

// One generation, keeping what it reaches.
module clearing_seen {
  import clearing_books(GENS = Set(0), TRACKS = true).*
}

// Two generations: the fact that names two, and the induction's conclusion by enumeration.
module clearing_two {
  import clearing_books(GENS = Set(0, 1), TRACKS = false).*

  // A settlement whose undo was rejected is cleared, and the credit posts in the next generation.
  observation reachedReposted: bool =
    pc.get(0) == "failed" and cleared(0) and ending.get(1) == "completed"
}
