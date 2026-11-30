// Effective: a collector's write-off of an invoice's obligation across its death, its successors,
// collectors of a later episode, and a filing's settlement beside them (`qtc/collect.py`'s write-off;
// `settle.py`'s credit and `_owed`).
//
// The obligation is a chain of revisions on the ledger; a revision lands only on the head it
// follows, so of two writers moving one head, one lands and the other reads the head again. Each
// revision belongs to an episode, which a reopening starts; a collector watches one episode. An open
// revision here is the code's `open` or `offered`: no write-off is asked of an offered one, and a
// settlement records nothing over it.
//
// The write-off, as designed:
//
// | step                    | what it does                                                              |
// |-------------------------|---------------------------------------------------------------------------|
// | ask                     | the head's revision `r` asked of a person, who approves it, or refuses,   |
// |                         | which breaches `r`                                                        |
// | check                   | the head, the dispute, and the statement read again                       |
// | claim                   | a `writing-off` revision `w` landed on `r`; on a moved head, read again   |
// | memo, apply             | a memo of what `r` owes, keyed by `w`, posted and applied                 |
// | statement               | kept when the memo has nothing left to match and the invoice owes nothing |
// | keep                    | a `written-off` revision landed on `w`                                    |
// | unapply, reverse, close | otherwise taken back, and what is owed landed on `w`                      |
// | strand, breach          | a step the ERP will not take back: `w` recorded stranded, then breached   |
//
// The `writing-off` head is the lock: the settlement records no revision over it (`_revised`), and
// only a collector of its episode moves it on. A collector reading a `writing-off` head another
// collector left takes that write-off back: it first lands a `writing-off` revision of its own on
// that head, keyed as the head is, so a revision the other was writing when it died lands nothing
// after (a stranded record it was writing still lands); it retires the memo's key (`Retire`), which answers the entry the key names or, naming
// none, claims the key so no memo lands under it later; it unapplies and reverses what stands,
// records what is owed, and asks again; it never keeps another's write-off. A `writing-off` head
// recorded stranded is breached.
//
// The ERP, as modeled (`erp/port.py`):
//
// | op      | lands                                      | a replay of its key    | refused                                           |
// |---------|--------------------------------------------|------------------------|---------------------------------------------------|
// | memo    | an entry of the amount                     | answers the entry      | the entry reversed, the key retired, or by choice |
// | retire  | claims a key naming no entry               | answers the entry      | never                                             |
// | apply   | matches min(memo, owed)                    | answers from its claim | its undo claimed, the memo reversed, nothing owed |
// | unapply | claims the apply's key, restores its match | moves nothing          | by the ERP's choice                               |
// | reverse | the entry reversed                         | moves nothing          | by the ERP's choice                               |
// | credit  | a payment of 1, where the invoice owes 1   | the settlement's saga  | by the ERP's choice, or nothing owed              |
//
// A collector dies between any two steps, for good. The one step it had sent, an ERP call or a
// ledger write, may land later, at any time before the run is quiet. Both engines refuse a superseded
// attempt's ledger write, holding its check through the write (`ledger.py`), and neither can refuse an
// ERP call already sent. The model lets either land, so its checks hold without that fence too. The settlement
// spawns the next collector of an episode once the one before has ended, and a reopening starts a
// new episode with its own collector while the old episode's may still run.
//
// The settlement holds a dispute on the invoice open until it ends. It posts one credit of 1 unless
// the head is written off; a person may resolve the dispute of a credit the ERP refused before the
// settlement's next attempt. Once its credit lands it reads the head and the statement, and writes
// what the statement shows (`_owed`): discharged, observed, or reopened; a later pass reopens a
// discharged obligation the statement shows owing again.
//
// The customer may pay the rest of what is owed, once. The customer's bank may take back an earlier
// payment of 1 once, while the obligation is not
// written off or breached and no collector has kept its write-off on a statement owing nothing;
// one taken back after that, or after a breach, is outside the model, so the properties speak of
// the statement a write-off was kept on, not the ERP's balance after it.
//
// Assumed: an approval is one step (the park, the person, the answer); each ledger read or write
// and each ERP call is one step; `_owed` reads the head and the statement in one step and writes in
// another.

module write_off {
  pure val INVOICE: int = 2
  pure val CREDIT: int = 1
  pure val TASKS: Set[int] = Set(1, 2, 3, 4)
  const MAX_CRASHES: int        // how many collectors die, set by the instance checked
  pure val MAX_REFUSALS: int = 1
  pure val MAX_ATTEMPTS: int = 1
  // The revisions a run lands after the first, at most, and the chain's room, for one more. Lean
  // proves `17 + 7 * MAX_CRASHES + 2 * MAX_REFUSALS` (`head_le`, in `AgentFirm/WriteOffBound.lean`),
  // which the instances with a death take; the one without takes a tighter number, which TLC checks.
  const BOUND: int
  pure val MAX_REVISION: int = BOUND + 1
  pure val REVISIONS: Set[int] = 0.to(MAX_REVISION)

  // --- the design ---
  pure val design = {
    claimOnHead: true,      // the writing-off revision lands only on the revision approved
    settlementYields: true, // the settlement records nothing over a writing-off head
    takeBack: true,         // a successor takes another's write-off back, never keeps it
    retireKey: true,        // the lookup retires a key that names no entry, so nothing lands under it
    keepOnResidual: true,   // kept only when the memo has nothing left to match
    keepOnStatement: true,  // ... and the statement owes nothing
    watchEpisode: true,     // a collector stops once the head is another episode's
    spawnsAlone: true,      // no collector is spawned while one of its episode runs
    reclaimFirst: true,     // a successor holds the head before it takes another's write-off back
  }

  // `keys`: the revision whose keys a `writing-off` revision's ERP steps are sent under
  type Revision = { state: str, owed: int, episode: int, keys: int }

  // --- the ledger ---
  var revs: List[Revision]
  var approved: Set[int]
  var stranded: Set[int]        // writing-off revisions whose memo the ERP will not take back
  var dispute: str              // "open" | "resolved"

  // --- the ERP, by the writing-off revision keying each step ---
  var owed: int
  var memo: int -> str          // "none" | "posted" | "reversed" | "retired"
  var memoAmount: int -> int
  var applied: int -> str       // "none" | "applied" | "refused" | "undone"
  var matched: int -> int
  var chargedBack: bool
  var remitted: bool

  // --- the collectors ---
  var pc: int -> str
  var ep: int -> int            // the episode a collector watches
  var asked: int -> int         // the revision it asked a write-off of, or reclaims
  var key: int -> int           // the revision whose keys its ERP steps are sent under
  var held: int -> int          // the writing-off revision it holds, where its write-off ends
  var left: int -> int          // what the memo had left to match; -1 when the apply was refused
  var seen: int -> int          // what the statement owed when the collector read it to keep or close
  var inflight: int -> str      // a dead collector's step not yet landed: "" | "memo" | "keep" | ...
  var crashes: int
  var refusals: int
  var history: {
    tookBack: bool, late: bool, lateLedger: bool, superseded: bool, unpostedWrittenOff: bool
  }

  // --- the settlement ---
  // "pending" | "checked" | "refused" | "recording" | "statement" | "posted" | "unposted"
  var credit: str
  var seenRev: int              // the head `_owed` read
  var seenOwed: int             // what the statement it read owed
  var attempts: int
  var creditAfterWriteOff: bool

  pure def headOf(rs: List[Revision]): Revision = rs[rs.length() - 1]
  val top: Revision = headOf(revs)
  val headRev: int = revs.length() - 1
  pure def settledState(s: str): bool = s == "discharged" or s == "written-off" or s == "breached"
  pure val DONE: Set[str] = Set("done:settled", "done:stranded", "done:disputed", "done:superseded")
  def live(i: int): bool = not(Set("idle", "dead").contains(pc.get(i))) and not(DONE.contains(pc.get(i)))

  action init = all {
    revs' = [{ state: "open", owed: INVOICE, episode: 0, keys: 0 }],
    approved' = Set(), stranded' = Set(), dispute' = "open",
    owed' = INVOICE,
    memo' = REVISIONS.mapBy(_ => "none"), memoAmount' = REVISIONS.mapBy(_ => 0),
    applied' = REVISIONS.mapBy(_ => "none"), matched' = REVISIONS.mapBy(_ => 0),
    chargedBack' = false, remitted' = false,
    pc' = TASKS.mapBy(i => if (i == 1) "read" else "idle"),
    ep' = TASKS.mapBy(_ => 0), asked' = TASKS.mapBy(_ => 0), key' = TASKS.mapBy(_ => 0),
    held' = TASKS.mapBy(_ => 0),
    left' = TASKS.mapBy(_ => 0), seen' = TASKS.mapBy(_ => 0), inflight' = TASKS.mapBy(_ => ""),
    crashes' = 0, refusals' = 0,
    history' = {
      tookBack: false, late: false, lateLedger: false, superseded: false, unpostedWrittenOff: false
    },
    credit' = "pending", seenRev' = 0, seenOwed' = 0, attempts' = 0, creditAfterWriteOff' = false,
  }

  // --- what a step leaves as it was ---
  action keepERP = all {
    owed' = owed, memo' = memo, memoAmount' = memoAmount, applied' = applied, matched' = matched,
    chargedBack' = chargedBack, remitted' = remitted,
  }
  action keepLedger = all {
    revs' = revs, approved' = approved, stranded' = stranded, dispute' = dispute,
  }
  action keepCollectors = all {
    pc' = pc, ep' = ep, asked' = asked, key' = key, held' = held, left' = left, inflight' = inflight, seen' = seen,
    crashes' = crashes, refusals' = refusals, history' = history,
  }
  action keepSettlement = all {
    credit' = credit, seenRev' = seenRev, seenOwed' = seenOwed, attempts' = attempts, creditAfterWriteOff' = creditAfterWriteOff,
  }
  // A collector step's locals other than `pc`, `key`, `left`, and `history`.
  action keepWho = all {
    ep' = ep, asked' = asked, held' = held, inflight' = inflight, seen' = seen, crashes' = crashes,
    refusals' = refusals,
  }

  // --- the ERP's ops, by the writing-off revision `k` keying them ---

  // A memo under a retired key is refused, and lands nothing.
  action erpMemo(k: int, amount: int): bool = all {
    memo' = if (memo.get(k) == "none") memo.set(k, "posted") else memo,
    memoAmount' = if (memo.get(k) == "none") memoAmount.set(k, amount) else memoAmount,
    owed' = owed, applied' = applied, matched' = matched, chargedBack' = chargedBack, remitted' = remitted,
  }

  // What the apply answers: what the memo has left to match, or -1 when refused.
  def applyLeft(k: int): int =
    if (applied.get(k) == "applied") memoAmount.get(k) - matched.get(k)
    else if (applied.get(k) == "none" and memo.get(k) == "posted" and owed > 0)
      memoAmount.get(k) - (if (memoAmount.get(k) < owed) memoAmount.get(k) else owed)
    else -1

  action erpApply(k: int): bool = all {
    if (applied.get(k) == "none" and memo.get(k) == "posted" and owed > 0) {
      val m = if (memoAmount.get(k) < owed) memoAmount.get(k) else owed
      all { owed' = owed - m, applied' = applied.set(k, "applied"), matched' = matched.set(k, m) }
    } else if (applied.get(k) == "none")
      all { owed' = owed, applied' = applied.set(k, "refused"), matched' = matched }
    else all { owed' = owed, applied' = applied, matched' = matched },
    memo' = memo, memoAmount' = memoAmount, chargedBack' = chargedBack, remitted' = remitted,
  }

  action erpUnapply(k: int): bool = all {
    owed' = if (applied.get(k) == "applied") owed + matched.get(k) else owed,
    applied' = applied.set(k, "undone"),
    memo' = memo, memoAmount' = memoAmount, matched' = matched, chargedBack' = chargedBack, remitted' = remitted,
  }

  action erpReverse(k: int): bool = all {
    memo' = if (memo.get(k) == "posted") memo.set(k, "reversed") else memo,
    owed' = owed, memoAmount' = memoAmount, applied' = applied, matched' = matched,
    chargedBack' = chargedBack, remitted' = remitted,
  }

  // --- the ledger's writes ---

  // A revision landed on `r`: the head it follows, or nothing when another writer moved it.
  action landOn(r: int, rev: Revision): bool =
    if (headRev == r and revs.length() <= MAX_REVISION) revs' = revs.append(rev) else revs' = revs

  pure def observed(o: int, e: int): Revision =
    if (o == 0) { state: "discharged", owed: 0, episode: e, keys: 0 }
    else { state: "open", owed: o, episode: e, keys: 0 }
  def observedNow(e: int): Revision = observed(owed, e)

  // --- a collector ---

  action read(i: int): bool = all {
    pc.get(i) == "read",
    val h = top
    if (design.watchEpisode and h.episode != ep.get(i)) all {
      pc' = pc.set(i, "done:superseded"), revs' = revs, key' = key, held' = held,
      history' = { ...history, superseded: true }, asked' = asked,
    }
    else if (h.state == "writing-off" and stranded.contains(headRev)) all {
      // a strand whose breach the collector before did not land
      landOn(headRev, { state: "breached", owed: h.owed, episode: h.episode, keys: h.keys }),
      pc' = pc.set(i, "done:stranded"), key' = key, held' = held, history' = history, asked' = asked,
    }
    else if (h.state == "writing-off" and design.takeBack and design.reclaimFirst) all {
      pc' = pc.set(i, "reclaim"), key' = key, held' = held, revs' = revs, history' = history,
      asked' = asked.set(i, headRev),
    }
    else if (h.state == "writing-off" and design.takeBack) all {
      // the rejected design: take it back on the head as it stands
      pc' = pc.set(i, "lookup"), key' = key.set(i, h.keys), held' = held.set(i, headRev), revs' = revs,
      history' = history, asked' = asked,
    }
    else if (h.state == "writing-off") all {
      // the rejected design: resume another's write-off under its keys
      pc' = pc.set(i, "apply"), key' = key.set(i, h.keys), held' = held.set(i, headRev), revs' = revs,
      history' = history, asked' = asked,
    }
    else if (settledState(h.state)) all {
      pc' = pc.set(i, "done:settled"), revs' = revs, key' = key, held' = held, history' = history, asked' = asked,
    }
    else if (dispute == "open") all {
      pc' = pc.set(i, "done:disputed"), revs' = revs, key' = key, held' = held, history' = history, asked' = asked,
    }
    else if (owed != h.owed) all {
      landOn(headRev, observedNow(h.episode)), pc' = pc.set(i, "read"), key' = key, held' = held,
      history' = history, asked' = asked,
    }
    else all {
      pc' = pc.set(i, "ask"), revs' = revs, key' = key, held' = held, history' = history, asked' = asked.set(i, headRev)
    },
    approved' = approved, stranded' = stranded, dispute' = dispute,
    ep' = ep, left' = left, inflight' = inflight, seen' = seen, crashes' = crashes, refusals' = refusals,
    keepERP, keepSettlement,
  }

  // The approver rules: approved, or refused, which breaches the obligation.
  action ask(i: int): bool = all {
    pc.get(i) == "ask",
    nondet approves = oneOf(Set(true, false))
    all {
      approved' = if (approves) approved.union(Set(asked.get(i))) else approved,
      pc' = pc.set(i, if (approves) "check" else "deny"),
    },
    revs' = revs, stranded' = stranded, dispute' = dispute,
    key' = key, left' = left, history' = history, keepWho, keepERP, keepSettlement,
  }

  // A refused write-off breaches the revision it was asked of, under no write-off's keys.
  def deniedOf(r: int): Revision =
    { state: "breached", owed: revs[r].owed, episode: revs[r].episode, keys: 0 }

  action deny(i: int): bool = all {
    pc.get(i) == "deny",
    landOn(asked.get(i), deniedOf(asked.get(i))),
    pc' = pc.set(i, "read"),
    approved' = approved, stranded' = stranded, dispute' = dispute, keepERP,
    key' = key, left' = left, history' = history, keepWho, keepSettlement,
  }

  action check(i: int): bool = all {
    pc.get(i) == "check",
    val h = top
    if (headRev != asked.get(i)) all { pc' = pc.set(i, "read"), revs' = revs }
    else if (dispute == "open") all { pc' = pc.set(i, "done:disputed"), revs' = revs }
    else if (owed != h.owed) all { landOn(headRev, observedNow(h.episode)), pc' = pc.set(i, "read") }
    else all { pc' = pc.set(i, "claim"), revs' = revs },
    approved' = approved, stranded' = stranded, dispute' = dispute,
    key' = key, left' = left, history' = history, keepWho, keepERP, keepSettlement,
  }

  // The writing-off revision, landed on the revision approved.
  action claim(i: int): bool = all {
    pc.get(i) == "claim",
    val r = asked.get(i)
    val onIt = headRev == r
      or (not(design.claimOnHead) and not(settledState(top.state)) and top.state != "writing-off")
    if (onIt and revs.length() <= MAX_REVISION) all {
      revs' = revs.append({ state: "writing-off", owed: revs[r].owed, episode: top.episode, keys: headRev + 1 }),
      key' = key.set(i, headRev + 1), held' = held.set(i, headRev + 1), pc' = pc.set(i, "memo"),
    } else all { revs' = revs, key' = key, held' = held, pc' = pc.set(i, "read") },
    approved' = approved, stranded' = stranded, dispute' = dispute,
    left' = left, history' = history,
    ep' = ep, asked' = asked, inflight' = inflight, seen' = seen, crashes' = crashes, refusals' = refusals,
    keepERP, keepSettlement,
  }

  // A successor's hold on a `writing-off` head another collector left: a `writing-off` revision of
  // its own, keyed as that head is, landed on it; on a moved head, read again.
  def reclaimed(r: int): Revision =
    { state: "writing-off", owed: revs[r].owed, episode: revs[r].episode, keys: revs[r].keys }
  action reclaim(i: int): bool = all {
    pc.get(i) == "reclaim",
    val r = asked.get(i)
    if (headRev == r and revs.length() <= MAX_REVISION) all {
      revs' = revs.append(reclaimed(r)),
      key' = key.set(i, revs[r].keys), held' = held.set(i, headRev + 1), pc' = pc.set(i, "lookup"),
    } else all { revs' = revs, key' = key, held' = held, pc' = pc.set(i, "read") },
    approved' = approved, stranded' = stranded, dispute' = dispute,
    left' = left, history' = history,
    ep' = ep, asked' = asked, inflight' = inflight, seen' = seen, crashes' = crashes, refusals' = refusals,
    keepERP, keepSettlement,
  }

  action postMemo(i: int): bool = all {
    pc.get(i) == "memo",
    val k = key.get(i)
    // A memo refused, its entry reversed, its key retired, or by the ERP's choice, is taken back as
    // one another collector left: its key is retired first (`_cleared`).
    any {
      all {
        memo.get(k) == "none" or memo.get(k) == "posted",
        erpMemo(k, revs[k].owed), pc' = pc.set(i, "apply"), refusals' = refusals,
      },
      all {
        memo.get(k) == "reversed" or memo.get(k) == "retired",
        keepERP, pc' = pc.set(i, "lookup"), refusals' = refusals,
      },
      all { refusals < MAX_REFUSALS, keepERP, pc' = pc.set(i, "lookup"), refusals' = refusals + 1 },
    },
    keepLedger, key' = key, left' = left, history' = history,
    ep' = ep, asked' = asked, held' = held, inflight' = inflight, seen' = seen, crashes' = crashes,
    keepSettlement,
  }

  action apply(i: int): bool = all {
    pc.get(i) == "apply",
    val k = key.get(i)
    all { erpApply(k), left' = left.set(i, applyLeft(k)) },
    pc' = pc.set(i, "statement"),
    keepLedger, key' = key, history' = history, keepWho, keepSettlement,
  }

  action statement(i: int): bool = all {
    pc.get(i) == "statement",
    val l = left.get(i)
    val kept = l >= 0 and (l == 0 or not(design.keepOnResidual))
      and (owed == 0 or not(design.keepOnStatement))
    pc' = pc.set(i, if (kept) "keep" else "unapply"),
    seen' = seen.set(i, owed),
    keepLedger, keepERP, key' = key, held' = held, left' = left, history' = history,
    ep' = ep, asked' = asked, inflight' = inflight, crashes' = crashes, refusals' = refusals,
    keepSettlement,
  }

  // what a collector's keep lands, on the revision it holds
  def kept(j: int): Revision =
    { state: "written-off", owed: seen.get(j), episode: revs[held.get(j)].episode, keys: key.get(j) }

  action keep(i: int): bool = all {
    pc.get(i) == "keep",
    // the revision records what the statement owed when the write-off was kept, 0 by design
    landOn(held.get(i), kept(i)),
    pc' = pc.set(i, "read"),
    approved' = approved, stranded' = stranded, dispute' = dispute, keepERP,
    key' = key, left' = left, history' = history, keepWho, keepSettlement,
  }

  // `Retire`, one ERP step: the entry the memo's key names, standing or reversed; or, naming none,
  // the key claimed void, so no memo lands under it later.
  action lookup(i: int): bool = all {
    pc.get(i) == "lookup",
    val k = key.get(i)
    all {
      memo' = if (memo.get(k) == "none" and design.retireKey) memo.set(k, "retired") else memo,
      pc' = pc.set(i, if (memo.get(k) == "posted") "unapply" else "closing"),
      history' = { ...history, tookBack: history.tookBack or memo.get(k) == "posted" },
    },
    owed' = owed, memoAmount' = memoAmount, applied' = applied, matched' = matched,
    chargedBack' = chargedBack, remitted' = remitted,
    keepLedger, key' = key, left' = left, keepWho, keepSettlement,
  }

  action unapply(i: int): bool = all {
    pc.get(i) == "unapply",
    val k = key.get(i)
    any {
      all { erpUnapply(k), pc' = pc.set(i, "reverse"), refusals' = refusals },
      all { refusals < MAX_REFUSALS, keepERP, pc' = pc.set(i, "strand"), refusals' = refusals + 1 },
    },
    keepLedger, key' = key, held' = held, left' = left, history' = history,
    ep' = ep, asked' = asked, inflight' = inflight, seen' = seen, crashes' = crashes, keepSettlement,
  }

  action reverse(i: int): bool = all {
    pc.get(i) == "reverse",
    val k = key.get(i)
    any {
      all { erpReverse(k), pc' = pc.set(i, "closing"), refusals' = refusals },
      all { refusals < MAX_REFUSALS, keepERP, pc' = pc.set(i, "strand"), refusals' = refusals + 1 },
    },
    keepLedger, key' = key, held' = held, left' = left, history' = history,
    ep' = ep, asked' = asked, inflight' = inflight, seen' = seen, crashes' = crashes, keepSettlement,
  }

  // Taken back: the statement read, then what it owes landed on the revision held.
  action closing(i: int): bool = all {
    pc.get(i) == "closing",
    seen' = seen.set(i, owed), pc' = pc.set(i, "close"),
    keepLedger, keepERP, key' = key, held' = held, left' = left, history' = history,
    ep' = ep, asked' = asked, inflight' = inflight, crashes' = crashes, refusals' = refusals,
    keepSettlement,
  }

  def closed(j: int): Revision = observed(seen.get(j), revs[held.get(j)].episode)

  action close(i: int): bool = all {
    pc.get(i) == "close",
    landOn(held.get(i), closed(i)),
    pc' = pc.set(i, "read"),
    approved' = approved, stranded' = stranded, dispute' = dispute, keepERP,
    key' = key, left' = left, history' = history, keepWho, keepSettlement,
  }

  action strand(i: int): bool = all {
    pc.get(i) == "strand",
    stranded' = stranded.union(Set(held.get(i))),
    pc' = pc.set(i, "breach"),
    revs' = revs, approved' = approved, dispute' = dispute, keepERP,
    key' = key, left' = left, history' = history, keepWho, keepSettlement,
  }

  def breachedOf(k: int): Revision =
    { state: "breached", owed: revs[k].owed, episode: revs[k].episode, keys: revs[k].keys }

  action breach(i: int): bool = all {
    pc.get(i) == "breach",
    landOn(held.get(i), breachedOf(held.get(i))),
    pc' = pc.set(i, "done:stranded"),
    approved' = approved, stranded' = stranded, dispute' = dispute, keepERP,
    key' = key, left' = left, history' = history, keepWho, keepSettlement,
  }

  pure val ERP_STEPS: Set[str] = Set("memo", "apply", "unapply", "reverse", "lookup")
  pure val LEDGER_STEPS: Set[str] =
    Set("claim", "reclaim", "keep", "close", "breach", "strand", "deny")

  // Death, for good; the ERP call or ledger write it was making may still land.
  action crash(i: int): bool = all {
    live(i), crashes < MAX_CRASHES,
    nondet sent = oneOf(Set(true, false))
    val step = pc.get(i)
    inflight' = inflight.set(i, if (sent and ERP_STEPS.union(LEDGER_STEPS).contains(step)) step else ""),
    seen' = seen,
    pc' = pc.set(i, "dead"), crashes' = crashes + 1,
    keepLedger, keepERP,
    ep' = ep, asked' = asked, key' = key, held' = held, left' = left, refusals' = refusals, history' = history,
    keepSettlement,
  }

  // The ERP call a dead collector was making, landed.
  action lateCall(j: int, op: str): bool = all {
    val k = key.get(j)
    if (op == "memo") erpMemo(k, revs[k].owed)
    else if (op == "apply") erpApply(k)
    else if (op == "unapply") erpUnapply(k)
    else if (op == "reverse") erpReverse(k)
    else all {
      // `Retire`
      memo' = if (memo.get(k) == "none" and design.retireKey) memo.set(k, "retired") else memo,
      owed' = owed, memoAmount' = memoAmount, applied' = applied, matched' = matched,
      chargedBack' = chargedBack, remitted' = remitted,
    },
    keepLedger,
  }

  // The ledger write a dead collector was making, landed on the revision it read.
  action lateWrite(j: int, op: str): bool = {
    val r = asked.get(j)
    val k = held.get(j)
    all {
      if (op == "claim")
        landOn(r, { state: "writing-off", owed: revs[r].owed, episode: revs[r].episode, keys: r + 1 })
      else if (op == "reclaim") landOn(r, reclaimed(r))
      else if (op == "keep") landOn(k, kept(j))
      else if (op == "close") landOn(k, closed(j))
      else if (op == "breach") landOn(k, breachedOf(k))
      else if (op == "deny") landOn(r, deniedOf(r))
      else revs' = revs,
      stranded' = if (op == "strand") stranded.union(Set(k)) else stranded,
      approved' = approved, dispute' = dispute, keepERP,
    }
  }

  // A dead collector's call or write lands late, or is lost.
  action late(j: int): bool = all {
    inflight.get(j) != "",
    val op = inflight.get(j)
    any {
      all { ERP_STEPS.contains(op), lateCall(j, op), history' = { ...history, late: true } },
      all { LEDGER_STEPS.contains(op), lateWrite(j, op), history' = { ...history, lateLedger: true } },
      all { keepERP, keepLedger, history' = history },
    },
    inflight' = inflight.set(j, ""), seen' = seen,
    pc' = pc, ep' = ep, asked' = asked, key' = key, held' = held, left' = left, crashes' = crashes,
    refusals' = refusals, keepSettlement,
  }

  // The head episode's next collector: none of it runs, and the last one died or stopped at a
  // dispute since resolved, or the episode has none yet.
  def canSpawn(i: int): bool = {
    val e = top.episode
    val mine = TASKS.filter(j => j < i and ep.get(j) == e and pc.get(j) != "idle")
    val last = mine.fold(0, (a, b) => if (b > a) b else a)
    all {
      i > 1, pc.get(i) == "idle",
      TASKS.forall(j => j >= i or pc.get(j) != "idle"),
      not(settledState(top.state)),
      not(design.spawnsAlone) or TASKS.forall(j => not(live(j)) or ep.get(j) != e),
      not(design.spawnsAlone) or mine == Set()
        or mine.exists(j => j == last
                            and (pc.get(j) == "dead" or (pc.get(j) == "done:disputed" and dispute == "resolved"))),
    }
  }

  action spawn(i: int): bool = all {
    canSpawn(i),
    pc' = pc.set(i, "read"), ep' = ep.set(i, top.episode),
    keepLedger, keepERP,
    asked' = asked, key' = key, held' = held, left' = left, inflight' = inflight, seen' = seen, crashes' = crashes,
    refusals' = refusals, history' = history, keepSettlement,
  }

  // --- the settlement ---

  action creditCheck = all {
    credit == "pending",
    if (top.state == "written-off") all {
      credit' = "unposted", dispute' = "resolved",
      history' = { ...history, unpostedWrittenOff: true },
    } else all { credit' = "checked", dispute' = dispute, history' = history },
    seenRev' = seenRev, seenOwed' = seenOwed, attempts' = attempts, creditAfterWriteOff' = creditAfterWriteOff,
    revs' = revs, approved' = approved, stranded' = stranded, keepERP,
    pc' = pc, ep' = ep, asked' = asked, key' = key, held' = held, left' = left, inflight' = inflight, seen' = seen,
    crashes' = crashes, refusals' = refusals,
  }

  // The ERP applies the credit where the invoice owes it; otherwise, or when it refuses, the
  // posting's saga takes the credit back and the attempt ends unposted.
  action creditPost = {
    nondet lands = oneOf(Set(true, false))
    all {
      credit == "checked",
      if (lands) owed >= CREDIT else (owed < CREDIT or refusals < MAX_REFUSALS),
      owed' = if (lands) owed - CREDIT else owed,
      credit' = if (lands) "recording" else "refused",
      refusals' = if (lands or owed < CREDIT) refusals else refusals + 1,
      creditAfterWriteOff' = if (lands and top.state == "written-off") true else creditAfterWriteOff,
      seenRev' = seenRev, seenOwed' = seenOwed, attempts' = attempts,
      memo' = memo, memoAmount' = memoAmount, applied' = applied, matched' = matched,
      chargedBack' = chargedBack, remitted' = remitted, keepLedger,
      pc' = pc, ep' = ep, asked' = asked, key' = key, held' = held, left' = left, inflight' = inflight, seen' = seen,
      crashes' = crashes, history' = history,
    }
  }

  // `_owed`: the head and the statement read.
  action settleRead = all {
    credit == "recording",
    seenRev' = headRev, seenOwed' = owed, credit' = "statement",
    attempts' = attempts, creditAfterWriteOff' = creditAfterWriteOff,
    keepLedger, keepERP, keepCollectors,
  }

  // `_revised`: discharged, observed or reopened on the head read, or nothing.
  action settleWrite = all {
    credit == "statement",
    val h = revs[seenRev]
    val o = seenOwed
    val yields = h.state == "writing-off" and design.settlementYields
    val writes = not(yields) and (
      ((h.state == "open" or h.state == "writing-off") and o != h.owed)
      or ((h.state == "open" or h.state == "writing-off") and o == 0)
      or (h.state == "discharged" and o > 0))
    val e = if (h.state == "discharged") h.episode + 1 else h.episode
    val rev = observed(o, e)
    // An obligation on offer to another office is left to its collector (`State.OFFERED`). An offer
    // is an open revision here, so the settlement may leave an open one as it is.
    nondet offered = oneOf(Set(true, false))
    if (not(writes) or (offered and h.state == "open")) all { revs' = revs, credit' = "posted", dispute' = "resolved" }
    else if (headRev == seenRev and revs.length() <= MAX_REVISION)
      all { revs' = revs.append(rev), credit' = "posted", dispute' = "resolved" }
    else all { revs' = revs, credit' = "recording", dispute' = dispute },
    seenRev' = seenRev, seenOwed' = seenOwed, attempts' = attempts, creditAfterWriteOff' = creditAfterWriteOff,
    approved' = approved, stranded' = stranded, keepERP, keepCollectors,
  }

  action resolveByPerson = all {
    credit == "refused", dispute == "open",
    dispute' = "resolved",
    revs' = revs, approved' = approved, stranded' = stranded, keepERP, keepCollectors,
    keepSettlement,
  }

  action retryCredit = all {
    credit == "refused",
    if (attempts < MAX_ATTEMPTS) all { credit' = "pending", attempts' = attempts + 1, dispute' = dispute }
    else all { credit' = "unposted", attempts' = attempts, dispute' = "resolved" },
    seenRev' = seenRev, seenOwed' = seenOwed, creditAfterWriteOff' = creditAfterWriteOff,
    revs' = revs, approved' = approved, stranded' = stranded, keepERP, keepCollectors,
  }

  // The customer pays the rest of what the invoice owes, once.
  action remit = all {
    not(remitted), owed > 0,
    owed' = 0, remitted' = true, chargedBack' = chargedBack,
    memo' = memo, memoAmount' = memoAmount, applied' = applied, matched' = matched,
    keepLedger, keepCollectors, keepSettlement,
  }

  // The customer's bank takes back an earlier payment of 1, before any write-off is kept.
  action chargeback = all {
    not(chargedBack), top.state != "written-off", top.state != "breached",
    TASKS.forall(j => pc.get(j) != "keep" and inflight.get(j) != "keep"),
    owed' = owed + 1, chargedBack' = true, remitted' = remitted,
    memo' = memo, memoAmount' = memoAmount, applied' = applied, matched' = matched,
    keepLedger, keepCollectors, keepSettlement,
  }

  // A later pass of a settlement that has posted: `_owed` again, which reopens a discharged
  // obligation the statement shows owing.
  action repass = all {
    credit == "posted", top.state == "discharged", owed > 0,
    credit' = "recording",
    seenRev' = seenRev, seenOwed' = seenOwed, attempts' = attempts, creditAfterWriteOff' = creditAfterWriteOff,
    keepLedger, keepERP, keepCollectors,
  }

  // Nothing runs or waits to run, and nothing is left for a collector to take up. A run that has
  // spent the model's collectors with a write-off still in flight is not judged: the settlement
  // would spawn another.
  val quiet: bool = all {
    TASKS.forall(i => not(live(i)) and not(canSpawn(i)) and inflight.get(i) == ""),
    credit == "posted" or credit == "unposted",
    not(top.state == "discharged" and owed > 0),
    top.state != "writing-off",
  }

  action stutter = all { quiet, keepLedger, keepERP, keepCollectors, keepSettlement }

  action step = any {
    nondet i = oneOf(TASKS)
    any { read(i), ask(i), deny(i), check(i), claim(i), reclaim(i), postMemo(i), apply(i), statement(i),
          keep(i), lookup(i), unapply(i), reverse(i), closing(i), close(i), strand(i), breach(i),
          crash(i), late(i), spawn(i) },
    creditCheck, creditPost, settleRead, settleWrite, resolveByPerson, retryCredit, chargeback,
    remit, repass, stutter,
  }

  // --- what must hold ---

  // Once nothing runs, every write-off memo posted is reversed, matched in full under a
  // written-off head, or recorded stranded under a breached head; a retired key posted none.
  val memosAccounted: bool = quiet implies REVISIONS.forall(k =>
    memo.get(k) == "none" or memo.get(k) == "reversed" or memo.get(k) == "retired"
    or (applied.get(k) == "applied" and matched.get(k) == memoAmount.get(k)
        and top.state == "written-off")
    or (strandedKeys.contains(k) and top.state == "breached")
  )

  // The memo keys of the `writing-off` revisions recorded stranded.
  val strandedKeys: Set[int] = stranded.filter(j => j <= headRev).map(j => revs[j].keys)

  // Once nothing runs, a written-off head's memo stands, applied under its keys.
  val writtenOffHeld: bool = quiet implies
    (top.state != "written-off" or (memo.get(top.keys) == "posted" and applied.get(top.keys) == "applied"))

  // A write-off is kept only on a statement that owed nothing, and, once nothing runs, a debt a
  // memo forgave is not recorded as discharged. What the bank takes back after the keep is
  // outside the model, so the ERP's later balance is not asserted.
  val writeOffsRecorded: bool = all {
    1.to(headRev).forall(k => revs[k].state != "written-off" or revs[k].owed == 0),
    quiet implies
    (top.state != "discharged"
      or REVISIONS.forall(k => applied.get(k) != "applied" or memo.get(k) == "reversed")),
  }

  // A write-off is claimed only on the revision a person approved, and only from an open one, or
  // held again by a successor, keyed as the write-off it takes back.
  val approvedWriteOffs: bool = 1.to(headRev).forall(k =>
    revs[k].state != "writing-off"
    or (approved.contains(k - 1) and revs[k - 1].state == "open" and revs[k].keys == k)
    or (revs[k - 1].state == "writing-off" and revs[k].keys == revs[k - 1].keys)
  )

  // No credit lands on a written-off obligation.
  val nothingAfterWriteOff: bool = not(creditAfterWriteOff)

  // The chain stays within its bound, so no write is dropped for room.
  val withinBound: bool = headRev <= BOUND

  val accounted: bool = memosAccounted and writeOffsRecorded and writtenOffHeld and nothingAfterWriteOff
  val safe: bool = accounted and approvedWriteOffs and withinBound


  // --- clauses of the Lean invariant `Inv` (formal/lean/AgentFirm/WriteOff.lean) ---
  // Lean proves `Inv` of every reachable state of its model, for any number of collectors, deaths
  // and revisions. TLC checks that these of its clauses hold of every state this model reaches,
  // too: they speak of one memo key and the head, and of the revision a collector holds.
  def stage(i: int): str = if (pc.get(i) == "dead") inflight.get(i) else pc.get(i)
  pure val HOLDING: Set[str] = Set("memo", "apply", "statement", "keep", "lookup", "unapply", "reverse",
                                   "closing", "close", "strand", "breach")
  val appliedPosted: bool = REVISIONS.forall(k => applied.get(k) != "applied" or memo.get(k) == "posted")
  val postedHead: bool = REVISIONS.forall(k => memo.get(k) != "posted"
    or (top.keys == k and Set("writing-off", "written-off", "breached").contains(top.state)))
  val writtenOffHead: bool = top.state != "written-off" or all {
    memo.get(top.keys) == "posted", applied.get(top.keys) == "applied",
    matched.get(top.keys) == memoAmount.get(top.keys), owed == 0,
    TASKS.forall(i => not(HOLDING.contains(stage(i))) or key.get(i) != top.keys),
  }
  val terminal: bool = 0.to(headRev - 1).forall(m =>
    revs[m].state != "written-off" and revs[m].state != "breached")
  val holds: bool = TASKS.forall(i => not(HOLDING.contains(stage(i))) or all {
    held.get(i) <= headRev, revs[held.get(i)].state == "writing-off", revs[held.get(i)].keys == key.get(i),
  })
  val holdsApart: bool = TASKS.forall(i => TASKS.forall(j =>
    not(HOLDING.contains(stage(i))) or not(HOLDING.contains(stage(j))) or held.get(i) != held.get(j) or i == j))
  val memoGone: bool = TASKS.forall(i => not(Set("closing", "close").contains(stage(i)))
    or memo.get(key.get(i)) == "reversed" or memo.get(key.get(i)) == "retired")
  val unsentHeld: bool = 0.to(headRev).forall(m =>
    revs[m].state != "writing-off" or memo.get(revs[m].keys) != "none"
    or (top.state == "writing-off" and top.keys == revs[m].keys))
  val keepReady: bool = TASKS.forall(i => stage(i) != "keep" or held.get(i) != headRev or all {
    applied.get(key.get(i)) == "applied", matched.get(key.get(i)) == memoAmount.get(key.get(i)), owed == 0,
  })
  val reverseAfterUnapply: bool = TASKS.forall(i => stage(i) != "reverse" or applied.get(key.get(i)) == "undone")
  val freshKeys: bool = REVISIONS.forall(k => k <= headRev or memo.get(k) == "none")
  val memoOpen: bool = TASKS.forall(i => stage(i) != "memo" or held.get(i) != headRev
    or memo.get(key.get(i)) == "none" or memo.get(key.get(i)) == "posted")
  // A clause of `WriteOffBound.lean`'s, which the bound rests on.
  val lone: bool = TASKS.forall(i => TASKS.forall(j =>
    not(live(i)) or not(live(j)) or ep.get(i) != ep.get(j) or i == j))
  val leanInv: bool = all {
    appliedPosted, postedHead, writtenOffHead, terminal, holds, holdsApart, memoGone,
    unsentHeld, keepReady, reverseAfterUnapply, freshKeys, memoOpen, lone,
  }
  // `safe` and the Lean clauses, the gate's check of the write-off on `write_off_one`.
  val safeAndInv: bool = safe and leanInv

  // An admitted credit's settlement ends, once its steps are fairly scheduled.
  action settlementStep = any {
    creditCheck, creditPost, settleRead, settleWrite, resolveByPerson, retryCredit,
  }
  temporal fairness =
    weakFair(settlementStep, (revs, approved, stranded, dispute, owed, memo, memoAmount, applied,
                              matched, chargedBack, remitted, pc, ep, asked, key, held, left, seen, inflight,
                              crashes, refusals, history, credit, seenRev, seenOwed, attempts, creditAfterWriteOff))

  temporal liveness = fairness implies eventually(credit == "posted" or credit == "unposted")

  // NON-VACUITY GUARD: expected to be VIOLATED, by a fair run whose settlement ends, so `fairness` is
  // satisfiable and `liveness` is not hollow (`FORMAL_EXPECT_VIOLATION`).
  temporal nonVacuityWitness =
    fairness implies always(credit != "posted" and credit != "unposted")

  // --- runs that are reached ---

  // A write-off is kept, and a credit then finds its obligation written off.
  observation reachedWrittenOff: bool = top.state == "written-off"
  observation reachedUnpostedAfterWriteOff: bool = history.unpostedWrittenOff
  // A successor finds a posted memo another collector left to take back; a dead collector's call
  // lands late.
  observation reachedTookBack: bool = history.tookBack
  observation reachedLate: bool = history.late
  // A dead collector's ledger write lands late.
  observation reachedLateLedger: bool = history.lateLedger
  // A collector of an older episode stops once the obligation reopens.
  observation reachedSuperseded: bool = history.superseded
  // A refused write-off breaches the obligation, and a memo's key is retired with nothing posted.
  observation reachedDenied: bool = top.state == "breached" and top.keys == 0
  observation reachedRetired: bool = REVISIONS.exists(k => memo.get(k) == "retired")
  // A posted memo the ERP will not take back stands under a breached head.
  observation reachedStrandedMemo: bool =
    top.state == "breached" and strandedKeys.exists(k => memo.get(k) == "posted")
}

// Lean proves every safety property for any number of deaths, so the gate checks `safeAndInv` on
// `write_off_one`, where one dead collector's late step lands beside its successor, with `liveness`
// beside it. `write_off_all`, where a successor's own take-back can be cut short and finished by the
// next, runs the witnesses and most teeth, which stop at their first counterexample. Both take Lean's
// bound.
//
// `write_off_none`, with no death, runs the teeth of `withinBound` and `lone`. Lean's bound there is 19;
// the chain's longest run lands 8 revisions, which TLC checks and the instance takes, so a design whose
// collectors take back each other's write-offs without end is found at the ninth.
module write_off_all {
  import write_off(MAX_CRASHES = 2, BOUND = 33).*
}

module write_off_one {
  import write_off(MAX_CRASHES = 1, BOUND = 26).*
}

module write_off_none {
  import write_off(MAX_CRASHES = 0, BOUND = 8).*
}
