// Effective: who holds a clearing's ask, and where escalation ends.
//
// A design, for code not yet written. What an approved clearing may record is
// `clearing_books.qnt`.
//
// An ask is held by one principal at a time, who rules on it or escalates it. A principal whose
// limit covers the credit escalates to itself at the top, so it can only rule. A top that does not
// cover the credit escalates to nobody: the ask ends, recorded as unheld, and a later one may be
// asked. The top's limit may change while the firm runs, and an ask keeps the limit it was asked
// under.
//
// `AgentFirm/Clearing.lean` proves that escalation over finitely many principals reaches a fixed
// point when every move climbs a rank. If escalation also keeps an ask with a principal, and every
// principal it stops at may rule, the one it reaches may rule.
//
// Left out: a holder answering for the ask until the next accepts it, and revoked approvals.

module clearing_authority {
  pure val MAX_CLEARINGS: int = 2
  pure val MAX_CHANGES: int = 2

  // --- the design: each field set false is a rule the design rejects ---
  pure val design = {
    another: true, topCovers: true, acyclic: true, yields: true, recordsNobody: true,
    recordsEach: true,
  }

  // The credit's proposer is "agent". A credit of 2 is the largest the firm admits.
  pure val PRINCIPALS: Set[str] = Set("agent", "lead", "top")
  pure def limit(p: str, topLimit: int): int =
    if (p == "top") topLimit else if (p == "lead") 1 else if (p == "agent") 2 else 0
  pure def mayRule(p: str, amt: int, topLimit: int): bool =
    limit(p, topLimit) >= amt and (p != "agent" or not(design.another))

  // Whether the ledger records that ask `n` reached nobody.
  pure def records(n: int): bool = design.recordsNobody and (design.recordsEach or n == 1)

  // Who holds an ask its holder escalates. "nobody" escalates to itself.
  pure def up(p: str, amt: int, topLimit: int): str =
    if (p == "agent") "lead"
    else if (p == "lead") "top"
    else if (p == "top" and not(design.acyclic)) "lead"
    else if (p == "top" and (mayRule(p, amt, topLimit) or not(design.yields))) "top"
    else "nobody"

  // The order escalation climbs.
  pure def rank(p: str): int =
    if (p == "agent") 0 else if (p == "lead") 1 else if (p == "top") 2 else 3

  var amount: int
  var topLimit: int
  var changes: int
  var asking: bool
  var holder: str
  var askLimit: int          // the top's limit when the ask was made
  var asks: int
  var approvedBy: str        // the principal who approved the last ask that was, "none" before any
  var approvedUnder: int     // the top's limit that ask was made under
  var approvedAsk: int       // its number, 0 before any
  var dropped: Set[int]      // the asks that reached nobody
  var unheld: Set[int]       // those the ledger records

  action init = all {
    nondet a = oneOf(Set(1, 2)) amount' = a,
    topLimit' = if (design.topCovers) 2 else 0, changes' = 0,
    asking' = false, holder' = "none", askLimit' = 0, asks' = 0,
    approvedBy' = "none", approvedUnder' = 0, approvedAsk' = 0, dropped' = Set(), unheld' = Set(),
  }

  action sameFirm = all { amount' = amount, topLimit' = topLimit, changes' = changes }
  action sameApproval = all {
    approvedBy' = approvedBy, approvedUnder' = approvedUnder, approvedAsk' = approvedAsk,
  }
  action sameRecord = all { dropped' = dropped, unheld' = unheld }
  action ended = all { asking' = false, holder' = "none", askLimit' = 0, asks' = asks }

  // The top's limit changes; an ask made keeps the one it was made under.
  action change = all {
    changes < MAX_CHANGES, design.topCovers,
    topLimit' = if (topLimit == 2) 0 else 2, changes' = changes + 1, amount' = amount,
    asking' = asking, holder' = holder, askLimit' = askLimit, asks' = asks,
    sameApproval, sameRecord,
  }

  action ask = all {
    not(asking), asks < MAX_CLEARINGS,
    asking' = true, holder' = if (design.another) "lead" else "agent", askLimit' = topLimit,
    asks' = asks + 1, sameFirm, sameApproval, sameRecord,
  }

  action rule = all {
    asking, mayRule(holder, amount, askLimit),
    nondet approves = oneOf(Set(true, false))
    if (approves) all { approvedBy' = holder, approvedUnder' = askLimit, approvedAsk' = asks }
    else sameApproval,
    ended, sameFirm, sameRecord,
  }

  // An ask escalated to nobody ends, recorded as unheld.
  action escalate = all {
    asking,
    val upcoming = up(holder, amount, askLimit)
    all {
      upcoming != holder,
      if (upcoming == "nobody") ended
      else all { asking' = true, holder' = upcoming, askLimit' = askLimit, asks' = asks },
      dropped' = if (upcoming == "nobody") dropped.union(Set(asks)) else dropped,
      unheld' = if (upcoming == "nobody" and records(asks)) unheld.union(Set(asks)) else unheld,
    },
    sameFirm, sameApproval,
  }

  action stutter = all {
    asking' = asking, holder' = holder, askLimit' = askLimit, asks' = asks,
    sameFirm, sameApproval, sameRecord,
  }

  action step = any { change, ask, rule, escalate, stutter }

  // --- properties ---

  // Whoever approved an ask did not propose the credit, and their limit covered it when asked.
  invariant clearedByAuthority: bool =
    approvedBy != "none" implies (approvedBy != "agent" and limit(approvedBy, approvedUnder) >= amount)

  // While the top's limit has not changed, no ask reaches nobody.
  invariant noAskReachesNobody: bool = changes == 0 implies dropped == Set()

  // An ask is held by a principal, and each that reached nobody is on record.
  invariant neverLostSilently: bool =
    (asking implies PRINCIPALS.contains(holder)) and dropped.subseteq(unheld)

  // Lean's hypotheses on `up`, for the credit and the limits of this state. Each move climbs; an
  // ask that stops at a principal stops at one who may rule; and, while no limit has changed, an ask
  // stays with a principal.
  invariant climbs: bool = PRINCIPALS.union(Set("nobody")).forall(p => {
    val q = up(p, amount, topLimit)
    q != p implies rank(p) < rank(q)
  })
  invariant covers: bool = PRINCIPALS.forall(p =>
    up(p, amount, topLimit) == p implies mayRule(p, amount, topLimit))
  invariant keeps: bool = changes == 0 implies
    PRINCIPALS.forall(p => PRINCIPALS.contains(up(p, amount, topLimit)))

  // If whoever holds an ask eventually rules on it or escalates it, every ask ends: ruled on, or
  // recorded as unheld.
  temporal fairness: bool = weakFair(any { rule, escalate }, (asking, holder, asks, approvedBy))
  temporal everyAskEnds: bool = fairness implies always(asking implies eventually(not(asking)))
  // Fairness holds of some run that asks: this must break.
  temporal nonVacuityWitness: bool = fairness implies always(not(asking))

  // A later ask is approved after an earlier one reached nobody, and an ask is ruled on at the top.
  observation reachedApprovedAfterNobody: bool = unheld.exists(n => n < approvedAsk)
  observation reachedRuledAtTop: bool = approvedBy == "top"
}
