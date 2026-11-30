// The shared cap: two claims on one entitlement, each admitted by
// examples.agentfirm.sla.claim.admitted.
//
// A claim states the customer's total for the period. Each claimant reads the credit chain's head
// and what it has granted, proposes by how much its total, capped at the entitlement, exceeds what was granted, and commits the proposal at the next revision; a total already granted proposes
// nothing. With the atomicity
// guard, a commit claims its revision: of two commits to one revision, one holds it and the other
// reads the holder, finds its proposal stale, and reads again, up to ATTEMPTS times. Without the
// guard, a commit appends its row, which the ledger keeps only once per revision, and the
// claimant takes its credit as landed and posts it.
//
// A read of the chain is a snapshot: `latest` reads upward from the first revision
// until one is absent, and the chain only grows at its head, so what it finds is the chain as it
// stood at its last read. The entitlement is one number for the run: the first claim records it
// and every later claim reads the record.
//
// The constants are a parameter of the module, checked at two instances below: the paper's
// entitlement of 12 (a unit is $1,000) with claims below, at, and above it, and an entitlement of 7
// with claims of 3, 7, and 9. ATTEMPTS is the code's retry budget. With two claimants a commit finds its revision held at most once, since
// only the other claimant's one commit can take it, so `contended` is never reached.
//
// | variable | holds                                                                                                   |
// |----------|---------------------------------------------------------------------------------------------------------|
// | claimed  | each claimant's claim: one of AMOUNTS against ENTITLED                                                  |
// | chain    | each committed revision's amount                                                                        |
// | posted   | each claimant's credits taken as landed: what reaches the ERP                                           |
// | pc       | each claimant's place: read, proposed, credited, already, exhausted, contended                          |
// | last     | the action taken, as `("read", "a")`, `("commit", "b")`, or `("stutter", "")`, for replay as a schedule |

module sla_cap {
  const ENTITLED: int
  const AMOUNTS: Set[int]   // below, at and above the entitlement
  pure val CLAIMANTS: Set[str] = Set("a", "b")
  const ATTEMPTS: int

  // --- the design: the field set false is the guard removed ---
  pure val design = { atomic: true }

  var claimed: str -> int      // each claim, chosen at the start
  var chain: int -> int
  var posted: str -> int
  var pc: str -> str
  var revision: str -> int      // the revision a proposal commits to
  var amount: str -> int        // the proposal's amount
  var attempts: str -> int
  var last: (str, str)

  pure def top(c: int -> int): int = c.keys().fold(0, (m, r) => if (r > m) r else m)
  pure def granted(c: int -> int): int = c.keys().fold(0, (s, r) => s + c.get(r))
  pure def smaller(x: int, y: int): int = if (x < y) x else y

  action init = all {
    nondet ca = oneOf(AMOUNTS)
    nondet cb = oneOf(AMOUNTS)
    claimed' = Map("a" -> ca, "b" -> cb),
    chain' = Map(),
    posted' = CLAIMANTS.mapBy(_ => 0),
    pc' = CLAIMANTS.mapBy(_ => "read"),
    revision' = CLAIMANTS.mapBy(_ => 0),
    amount' = CLAIMANTS.mapBy(_ => 0),
    attempts' = CLAIMANTS.mapBy(_ => 0),
    last' = ("init", ""),
  }

  // The claimant reads the chain and proposes, or finds nothing left.
  action read(c: str): bool = all {
    pc.get(c) == "read",
    val left = ENTITLED - granted(chain)
    val more = smaller(claimed.get(c), ENTITLED) - granted(chain)
    all {
      pc' = pc.set(c, if (left <= 0) "exhausted" else if (more <= 0) "already" else "proposed"),
      revision' = revision.set(c, top(chain) + 1),
      amount' = amount.set(c, more),
    },
    chain' = chain, posted' = posted, attempts' = attempts, claimed' = claimed,
    last' = ("read", c),
  }

  // The claimant commits its proposal at its revision.
  action commit(c: str): bool = all {
    pc.get(c) == "proposed",
    val r = revision.get(c)
    val held = chain.keys().contains(r)
    if (design.atomic and held) all {
      attempts' = attempts.set(c, attempts.get(c) + 1),
      pc' = pc.set(c, if (attempts.get(c) + 1 < ATTEMPTS) "read" else "contended"),
      chain' = chain, posted' = posted,
    } else all {
      chain' = if (held) chain else chain.put(r, amount.get(c)),
      posted' = posted.set(c, posted.get(c) + amount.get(c)),
      pc' = pc.set(c, "credited"),
      attempts' = attempts,
    },
    revision' = revision, amount' = amount, claimed' = claimed,
    last' = ("commit", c),
  }

  action stutter = all {
    chain' = chain, posted' = posted, pc' = pc, revision' = revision, amount' = amount,
    attempts' = attempts, last' = ("stutter", ""), claimed' = claimed,
  }

  action step = any {
    nondet c = oneOf(CLAIMANTS)
    any { read(c), commit(c) },
    stutter,
  }

  // --- properties ---

  // What reaches the ERP is at most one entitlement.
  invariant capHolds: bool = CLAIMANTS.fold(0, (s, c) => s + posted.get(c)) <= ENTITLED

  // Reached, so the invariant is checked over runs where a claim finds its revision held and
  // retries, and where both claims end.
  observation reachedStale: bool = CLAIMANTS.exists(c => attempts.get(c) != 0)
  observation reachedBothDone: bool =
    CLAIMANTS.forall(c => Set("credited", "already", "exhausted", "contended").contains(pc.get(c)))
}

// The paper's figures: an entitlement of 12, claims of 5, 12 and 30.
module sla_cap_paper {
  import sla_cap(ENTITLED = 12, AMOUNTS = Set(5, 12, 30), ATTEMPTS = 4).*
}

// Another entitlement, so the cap is checked on figures the paper never states.
module sla_cap_seven {
  import sla_cap(ENTITLED = 7, AMOUNTS = Set(3, 7, 9), ATTEMPTS = 4).*
}
