# Calls that land late leave the books as decided

**Needs.** [`replay`](replay.md), [`ledger-window`](ledger-window.md),
[`plan-license`](plan-license.md).

**What can go wrong.** A worker sends the ERP an apply, which matches a payment to its invoice, and dies
before it hears back. Its retry sends the apply again, finds that the customer's notice is refused,
and undoes the match. Then the first apply arrives and matches the payment again, though the
settlement ended by undoing it.

**Claim.** Let the ERP record, with each match, a claim on the key the apply was sent under. An apply
whose key is claimed changes nothing. An undo marks its apply's key as undone, and removes the match
only when no other live claim holds it. Take two rounds of one case, two attempts at each, and calls
that land whenever the network delivers them. Once every round has ended and nothing is in flight:
- the match stands exactly when some round kept it;
- each round's recorded ending is the one it decided.

At every moment, each live claim's match stands, a round opens only after the one before it ended, and
at most one round keeps its credit.

**Why it holds.** The claim and the match are written in one ERP transaction, so an apply that arrives
after its undo meets the key marked undone. A match that two rounds share, or that a person made first,
is counted by the claims on it and outlives the undo of one. A round after the first waits for the
earlier one's ending to be on the ledger as compensated, and a round that ended with its reminder unsent
is continued rather than replaced, so two rounds never both keep the credit. An attempt derives its
round's ending from answers it recorded, so a retry derives the same one, and a continuation records its
ending under a key of its own ([`ledger-window`](ledger-window.md)).

**Where it stops.** An undo is always accepted here; one the ERP rejects fails the task
([`plan-license`](plan-license.md)). The model holds one match at a time. The ERP never refuses an apply in it, where the
code's does when the invoice owes nothing. It checks safety only, over two rounds and two attempts.

**Basis.** `booksAreTheDecision`, `endingsAreTheDecision`, `liveClaimHasMatch`, `noRoundBeforeEnded`,
and `oneRoundKept` in `formal/quint/erp_claim.qnt`, each with a tooth. No run of the model is replayed
on the code. The code is the ERP adapter's server action, `FENCE`
(`src/examples/agentfirm/erp/odoo.py`), and `settle` and `resume` (`src/examples/agentfirm/ar.py`).
`tests/test_agentfirm_stale_apply.py` holds an expired attempt's call and lands it at each place its
successor can have reached. The rest is on the [correspondence page](../correspondence/erp-claim.md).
