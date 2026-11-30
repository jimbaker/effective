# One invocation runs the work behind a claim

**Needs.** [`replay`](replay.md), [`ledger-window`](ledger-window.md).

**What can go wrong.** Three rows on the ledger each entitle their holder to some work: a settlement's
attempt, the supervisor of the invoice's obligation, and the posting of a credit. One run settles an
invoice in two gather branches, so both invocations act under one executor's name. If a claim's
holder is told apart by that name, both branches find themselves the holder, and both post the
credit. If it is told apart by a token minted afresh on each attempt, a worker that dies after its
claim is refused by it on the retry.

**Claim.** Name a row's holder by a token minted as a recorded step, so that it is the same on every
attempt of one invocation and differs between invocations. Take three invocations under one executor,
two of them branches of one settlement and one a second settlement of the same invoice, with at most
two crashes anywhere. Then only the holder's invocation runs the work behind a row, and no invocation
is refused at an attempt or a posting its own claim holds.

**Why it holds.** The first claim of a row keeps it, and every later claim reads the holder back
([`ledger-window`](ledger-window.md)). Each compares the holder with its own token. A retry replays
its token from the record ([`replay`](replay.md)), so it meets its own claim as itself, and another
invocation never holds that token.

**Where it stops.** The model gives an invocation one token, where the code mints one for the attempt
and its posting and another for the supervisor. A supervisor's claim whose task ended without spawning
can be taken over, under a row of its own that the model leaves out. Work run twice by one invocation
is outside the claim, as are the ERP calls a claim's work sends
([`erp-claim`](erp-claim.md)).

**Basis.** `ownedWork` and `holderNotRefused` in `formal/quint/cash_ownership.qnt`, each broken by a
tooth: a row's holder named by its executor, and a token minted again on a retry. No run of the model
is replayed on the code. The code is `settle_cash` and `_supervisor`
(`src/examples/agentfirm/settle.py`), and `posted` (`src/examples/agentfirm/sla/posting.py`). The
rest is on the [correspondence page](../correspondence/claim-ownership.md).
