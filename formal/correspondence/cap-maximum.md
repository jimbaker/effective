# Claims sharing an entitlement stay within it

**Rests on.** *Uses* [`council`](../sketches/council.md)'s largest of a list:
`reordered_filings_credit_alike` rewrites with `formal/lean/Effective/Core/Fold.lean`'s
`foldl_max_perm`. *Reuses* [`budget-branches`](../sketches/budget-branches.md)'s question, whether
an interleaving changes what is spent, of two claims drawing on one entitlement, and
[`write-off`](../sketches/write-off.md)'s revision chain, a row claimed at the head it follows.

**Claim.** A service-level contract entitles a customer to a credit for a period's outage, at
most the contract's cap of the fee it covers. Each claim states the customer's total for the
period, and the firm's credits for that customer, service, and period form one chain. Filed
once, twice, by any channel, in any order, or split into parts, the claims credit at most the
entitlement; behind the gate's `positive-amount` policy, they credit exactly the maximum of zero
and every total filed, capped at the entitlement. What is compared is the sum of the chain's
credits, and the model's sum of its credits above zero, `paid`, which stands for the memos posted;
how a credit posts at the ERP belongs to the settlement, outside this claim.

**Example.** Take an entitlement of \$12,000 for the period. A claim of
\$5,000 and then a restatement of \$7,000 credit \$5,000 and then \$2,000; the restatement
credits only what it adds. Filed the other way, \$7,000 then \$5,000, they credit \$7,000 and
nothing. Without the gate, a claim of \$5,000, one of −\$5,000, and one of \$30,000 post
\$17,000 of memos: the negative claim hands entitlement back to the chain, and the third claim
takes it. With the gate the same filings post \$12,000.

**Statement.** Let $E$ be the entitlement, $U$ what the chain has granted, and $c$ a filing's
stated total. A filing proposes

$$
\mathit{proposed}(E, U, c) =
\begin{cases}
0 & \text{if } E - U \le 0 \\
c & \text{if } E - U > 0 \text{ and } c \le 0 \\
\max(0, \min(c, E) - U) & \text{otherwise,}
\end{cases}
$$

and lands it, except that a gated chain lands nothing for a proposal of zero or less. Filings
$`c_1, \ldots, c_n`$ fold one at a time from $U = 0$, each landing a credit and adding it to $U$;
$`\mathit{granted}`$ is the credits' sum, and $`\mathit{paid}`$ the sum of the credits above zero.
For $0 \le E$:

| theorem | statement |
|---|---|
| `granted_le_entitlement` | $`\mathit{granted} \le E`$, gated or not |
| `paid_le_entitlement` | gated, $`\mathit{paid} \le E`$ |
| `paid_le_entitlement_of_nonnegative` | ungated, $`\mathit{paid} \le E`$ when every $`c_i \ge 0`$ |
| `granted_is_the_largest_total` | gated, $`\mathit{granted} = \min(\max(0, c_1, \ldots, c_n), E)`$ |
| `a_negative_claim_refills_the_ungated_chain` | for $0 < a < E \le C$, the filings $a, -a, C$ pay $E + a$ ungated and $E$ gated |

Behind the gate, the laws for a restatement, a refiling, a reordering, and a split follow from
`granted_is_the_largest_total`: `a_claim_filed_twice_is_credited_once`,
`reordered_filings_credit_alike`, `split_filing_credits_no_more_than_filing_once` (parts of zero
or more), `a_restatement_credits_what_it_adds`, and `a_total_filed_repeatedly_grants_it_once`.

The entitlement itself is a function of the contract and the period's telemetry, in integer
cents. For a covered fee of zero or more, `entitlement_le_cap` bounds it by the contract's cap
percent of that fee, for any tiers and any telemetry. For a fixed contract with a covered fee of
zero or more and a fixed period length, `entitlement_mono` says that fewer minutes up, with every
deadline already missed still missed, earns no less, and a deadline met may turn to missed. It
takes the minutes up and the two deadline flags as inputs; how they are computed from the
incidents is not part of it. `lines_sum_eq_entitlement` says the line items a statement shows
add up to the entitlement.

**Proof.** The cap is an invariant of the fold, $U \le E$. A filing lands at most $E - U$
(`landed_le_left`, by cases on the three branches of $`\mathit{proposed}`$ and the gate), so the
next $U$ is at most $E$, and induction on the filings carries the bound to the end
(`total_le_entitlement`). The memos' bound needs every credit to be zero or more: the gate lands
nothing below zero, and without it a claim of zero or more proposes nothing below zero; then
the memos are the credits and their sum is $`\mathit{granted}`$. The exact form strengthens the
invariant: behind the gate, with $m$ the maximum of zero and the totals filed so far, the chain
has granted $\min(m, E)$. A filing of $c$ moves it to $\min(\max(m, c), E)$, which each branch of
$`\mathit{proposed}`$ checks by arithmetic (`total_restated`). The largest of a list ignores the
list's order, which is [`council`](../sketches/council.md)'s lemma.

**Anchors.** `formal/lean/AgentFirm/Cap.lean`: `proposed`, `landed`, `credits`, `granted`,
`paid`, `landed_le_left`, `total_le_entitlement`, `total_restated`, and the theorems in the
table. `formal/lean/AgentFirm/Entitlement.lean`: `entitlement`, `lines`,
`lines_sum_eq_entitlement`, `entitlement_mono`, `entitlement_le_cap`, `entitlement_le_half`,
`lines_nonneg`. `formal/lean/FirmVectors.lean` writes both models' rows to
`formal/firm_vectors.json`. `formal/quint/sla_cap.qnt`: `capHolds`, `reachedStale`,
`reachedBothDone`, at two instances, and the tooth that sets `atomic: false`.

**Code.** `src/examples/agentfirm/sla/contract.py`: `entitlement`.
`src/examples/agentfirm/sla/claim.py`: `admitted` reads the chain's head (`latest`), proposes
(`proposed`), and commits through `commit`, by default `committed`, which claims the revision
with `claim_ledger`: of two credits proposed at one revision, the first append holds it and the
other comes back `StaleCredit`, and `admitted` reads again.

**Tests.** `tests/test_agentfirm_contract.py`: `test_the_entitlement_is_the_lean_models` runs
every entitlement row. `tests/test_agentfirm_claim.py`: `test_the_shared_cap_is_the_lean_models`
files every cap row through `admitted`, gated and not. `tests/test_agentfirm_cap_schedules.py`
runs two claims as two tasks on two worker threads, holding each at its ledger reads and writes:
`test_every_schedule_of_two_claims_keeps_the_cap` over every schedule with two switches, and
`test_some_schedule_breaks_the_cap_without_the_guard` with the commit that appends; the two
replays of the checker's counterexample are worked through in
[`quint/traces/README.md`](../quint/traces/README.md).

**Totality.** In Lean, `proposed` and `landed` are case splits and `credits` recurses on the
list of filings, so each is total. In Python, `admitted` returns
`Credit | Exhausted | AlreadyGranted | Contended` when it completes, with `assert_never` arms `ty`
proves dead. Its outer loop makes at most `attempts` proposals, and `Contended` is the answer
when they run out; each proposal's `latest` reads successive revisions until one is absent, so
completing also rests on those reads and the commit finishing. A credit the gate's
`positive-amount` policy refuses propagates as `Refused`; the vector test counts a refused filing
as a credit of zero, which is the Lean model's `landed` on a gated chain. The
entitlement's hypotheses are refusals in the code: a contract with a negative covered fee or
percent, or a cap above 50%, fails validation when it is read (a `ValidationError`), as does
telemetry outside its period (`test_a_contract_outside_the_bounds_its_proofs_assume_is_refused`,
`test_telemetry_outside_its_period_is_refused`).

**Assumptions.** Each is in `Cap.lean`'s module docstring with the place it enters:
- a filing's check and its commit are one step: the Lean fold takes the filings one at a time;
- every credit passes the gate, so complete mediation holds;
- the contract and the telemetry are one snapshot for the whole fold;
- a claim restates the customer's total for the period, so a filing never adds to the last.

**Bounded checks.** They exercise the guard that the first assumption needs. The code reads and
commits in two steps, and two claims can interleave between them; `committed`'s revision claim is
the guard. TLC checks `sla_cap.qnt`'s `capHolds` over every reachable state of two instances, each
with two claimants and four attempts: an entitlement of 12 with claims among 5, 12, and 30, and one
of 7 with claims among 3, 7, and 9. With `atomic: false` the checker finds the schedule that posts
17 against 12. Its replay on `admitted` with the guard removed compares each step's action,
claimant, and commit answer, and the credits each claimant ends with; the same schedule run with
the guard in place checks that the credits stay within the entitlement. On SQLite, the sweep runs
every schedule of two claims with at most two preemptive switches at the ledger reads and writes,
for claims among 5, 12, and 30. These are evidence about the code on those instances and schedules;
none shows that the code refines the Lean model's atomic fold.

The two models share the entitlement, the chain, and the claims, and each names them as its tool
reads best:

| the notion | `Cap.lean` | `sla_cap.qnt` |
|---|---|---|
| the entitlement | `E` | `ENTITLED` |
| what the chain has granted | `U`, a number | `granted(chain)`, the sum of the chain's revisions |
| a claim's total | `c`, any integer | `claimed`, one of the positive `AMOUNTS` |
| what a claim proposes | `proposed E U c` | `more`, in `read`, zero or less when nothing is proposed |
| reading and committing | one step of the fold | `read`, then `commit` |
| what the memos come to | `paid` | the sum of `posted` |

**Exclusions.**
- The Lean model says nothing of interleavings; the Quint model has two claimants, and with two a
  commit finds its revision held at most once, so `Contended` is never reached there.
- The model's read is a snapshot of the chain; that the code's `latest` reads one, as the chain
  grows only at its head, is argued in the model's header, not checked.
- The telemetry is taken as given: whether the outage it records happened is outside the model.

**Leads to.** Who runs a claim's work is [`claim-ownership`](../sketches/claim-ownership.md)'s, and a
settlement at the ERP [`erp-claim`](../sketches/erp-claim.md)'s.
