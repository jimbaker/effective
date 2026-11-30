# Concurrent claims are serialized by revision

**Needs.** [`cap-maximum`](cap-maximum.md).

**What can go wrong.** An entitlement is $12,000. Two claims, for $5,000 and $12,000, are admitted at
once. Both read a chain that has granted nothing, so one proposes $5,000 and the other $12,000. If
each posts what it proposed, the customer is credited $17,000.

**Claim.** Let a claim's proposal name the revision it extends, and let the ledger give each revision
to the first commit that claims it. Two claims admitted at once, each reading and committing in two
steps that interleave in any order, post at most the entitlement between them.

**Why it holds.** Two proposals read from one chain name the same revision, so at most one is
committed. The other finds the revision held, reads the chain again, and proposes against what it
finds. So each committed proposal was computed from the chain it extends, and the commits are the
one-at-a-time filings of [`cap-maximum`](cap-maximum.md).

**Where it stops.** The model checks two claimants and four attempts each, at two entitlements.
With two claimants a commit finds its revision held at most once, so the code's answer when its
attempts run out, `Contended`, is never reached there. The model reads the chain in one step, where
the code reads it revision by revision. Nothing proves that the code refines the one-at-a-time fold.

**Basis.** `capHolds` in `formal/quint/sla_cap.qnt`, broken when a commit does not claim its revision
(`atomic: false`). The code is `committed` (`src/examples/agentfirm/sla/claim.py`).
`tests/test_agentfirm_cap_schedules.py` replays the checker's counterexample on the code with the
guard removed, where it posts what the model posts, and with the guard kept, where the credits stay
within the entitlement. The rest is on the [correspondence
page](../correspondence/concurrent-claims.md).
