# ADR-0029: The firm settles through `settle_cash`

- **Date:** 2026-11-15
- **Status:** Accepted, 2026-11-15; built in part, as the table below says.
- **Amends:** [ADR-0027](0027-the-firm-settles-to-a-fixpoint.md) §3 to §5 (rounds, what a pass
  reads, the fixpoint's dispositions) and its §6 row on keying the payment's apply;
  [ADR-0028](0028-an-approval-binds-its-effect.md) §4 (what a credit's approval covers).
- **Relates to:** the quote to cash's design record, kept in effective-workspace (its section
  "One settlement").

## What is built

| § | built |
|---|---|
| 1 | the firm's passes, the command line, the gaps example and the test month settle through `settle_cash`, their tasks registered under one gate (`assembly.py`); the round-based `resolve` stays for the knowledge, factors and interaction suites until §8 |
| 2 | the settlement's records and attempts; no notice row, and no plan on the credit row |
| 3 | yes |
| 4 | yes |
| 5 | the credit's mandate and the positive-amount policy, and the write-off's mandate on the collector; not the posting plan's digest |
| 6 | yes, but for the notice handoff |
| 7 | for the settlement's dispositions; not the part that waits on a notice |
| 8 | no |
| 9 | no |
| 10 | the settlement, resolution, fixpoint and assembly suites, and the README, example, config and gaps tests on the command line's new route; not the posting plan's, the notices' or the decision score's tests, `gaps`'s setting that turns the entitlement off, or the round-based suites' controls still to port |

## 1. The decision

The firm settles every case through `settle_cash`. A settlement applies the cash and records what
the invoice still owes before any model runs; the models' decision is evidence for the approver
and is scored, and the credit is what the contract computes. `ar.settle` stays as a library: an
example of round ownership and of a compensable, pivot and retriable saga, with its own tests.

| question | answered by |
|---|---|
| what is recorded of a settlement, and where | §2 |
| what a case's request is | §3 |
| what the credit is, and what the models decide | §4 |
| what each act's authority is | §5 |
| what a pass reads, in what precedence | §6 |
| when the firm has converged | §7 |
| what the experiments measure | §8 |
| who tells the customer | §9 |

Why: the paper's settlement applies the undisputed cash whatever the ruling, takes one entitlement
per period however a claim is filed, and hands what is left to an accountable office. `ar.settle`
applies the payment only with the credit, as a compensable leg, so a denied credit leaves $100,000
open and $70,000 unapplied, and nothing owns the remainder.

The terms this record uses, one notion each:

| term | means |
|---|---|
| decided credit | the credit the models' decision names: the critique's, else the proposal's |
| admitted credit | a credit row on the period's chain (`sla.claim`) |
| posted credit | an admitted credit whose posting generation completed (`sla.posting`) |
| settlement complete | the settlement's ending row is written (§2) |
| obligation discharged | the invoice's obligation in state discharged (`qtc.obligation`) |

## 2. A settlement is a record of its own

A settlement is identified by the case's invoice and the payment it settles (a filing by email by
the invoice, the claim's channel and its claimant). Its identity and its request are fixed when it
opens; it is worked in numbered attempts, since a ledger row, once claimed, never changes:

| row | key | written | holds |
|---|---|---|---|
| opened | `settlement:{invoice},{payment}` | first | the request and the process settings it runs under |
| cash | the ERP's apply, keyed by the invoice and the payment | once, at the first attempt | (the ERP's record) |
| obligation | `obligation:{invoice},rev=n` | after the cash, and at each attempt that changes the balance | the balance the statement shows, its office |
| attempt | `settlement-attempt:{invoice},{payment},n` | claimed by the attempt's executor | the executor |
| decision | `settlement-decision:{invoice},{payment},n` | after the attempt's models answer | the decided credit and what it cites, or why the models stopped |
| credit | `credit:{customer},{service},{period},rev=r` | at admission, gated | the admitted credit and its posting plan's digest (§5) |
| attempt ending | `settlement-attempt-ended:{invoice},{payment},n` | at the attempt's end | stopped; contended; unposted, naming the credit, its generation, and compensated or held; or the terminal result |
| notice | `settlement-notice:{invoice},{payment}` | before the settlement ends | the notice's frozen content (§9) |
| ending | `settlement-ended:{invoice},{payment}` | last | the terminal result: settled, denied, already granted, exhausted, contended or stopped past its attempts |

Attempt n+1 opens only once attempt n has ended, and only while the settlement has no ending; the
latest attempt's rows say where the settlement stands. An attempt's executor resumes it from its
rows after a crash; a crash after the cash and before the obligation is recovered by the
resume, which reads the statement and writes the obligation before it does anything else.

The process's `settlement_attempts` bounds decision and admission work: an attempt that ends
stopped or contended with the bound reached ends the settlement so, as the firm's dissent.
Recovering a posting is not bounded by it: an attempt that only posts an admitted credit opens
whenever the credit's posting allows, with no decision and no admission, and each run of the firm
stays bounded by its pass budget, so a run that spends it leaves the admitted credit recoverable
and answers `Unconverged`. Within one attempt, `sla.claim.admitted`'s own attempts bound the
chain's contention, as today.

An attempt that ends unposted leaves its credit admitted. The next attempt posts the same admitted
credit, with no new decision and no new admission; a generation another executor holds stays its
executor's to resume (`sla.posting`), and the attempt ends unposted, held, again. A credit whose
posting completed under another settlement (a later filing posting an earlier credit) is read as
posted by the attempt that finds it.

A denial is the settlement's ending, so it outlives the pass and the run that made it. A later
filing for the same period is a settlement of its own, with its own identity and request; the
denial does not bar it, and the period's one entitlement bounds what any of them credits.

## 3. A case's request

A case gains `terms`, the structured terms the firm settles under and the day its invoice falls
due, held beside the documents a model reads. The due date sits in the terms, not on the invoice,
since a model is shown the invoice and the banked reviews were shown it without one. A case with
no terms makes no request:

| `terms` holds | the request | its credit |
|---|---|---|
| only the due date | `PaidInFull` | none |
| a `DiscountTerm` | `EarlyPaymentDiscount` | the term's, when the payment is on time and covers the discounted balance |
| a contract and the period's telemetry | `SlaFiling`, by deduction, with the payment | admitted on the period's chain (§4) |

| request field | from |
|---|---|
| `Billed` (id, issued, amount in cents) | the case's invoice |
| `Billed`'s due date | the case's terms |
| the remittance (payment, amount in cents, received) | the case's payment |
| the claim (customer, service, period, channel `deduction`, claimed) | the contract, the telemetry's period, and the deduction: the case's gap in cents |
| the claimant | the settlement's executor |
| the recipient | the contract's first payee |
| `Settlement` (executor, proposer, attempts, supervision, remittances read) | the run and the process's settings, pinned in the admitted manifest |

The documents stay what explain and engage read; the terms are what the firm's records hold (the
contract system, the service records), so no model supplies a figure money is computed from. A
test holds the paper's documents and terms to each other (`tests/test_agent_firm_paper_review.py`).

## 4. The contract decides the credit

A filing's claimed total is the customer's deduction. Filings share one entitlement per customer,
service and period; each positive increase in the claimed total, capped at the entitlement,
admits only the amount above prior grants. The models' decided credit moves no money: the
approver reads it beside the admitted credit, and the experiments score it (§8).

| run | decided | admitted and posted | open |
|---|---|---|---|
| the critic | $12,000 | $12,000 | $18,000 |
| no critic, the proposal as deducted | $30,000 | $12,000 | $18,000 |
| a proposal below the entitlement | $5,000 | $12,000 | $18,000 |

A decision above the deduction is refused by the proposal's or the critique's channel, as today.
A claimed total of zero or less is refused by the positive-amount policy before anyone is asked;
an admitted credit above every ruler's mandate is refused unasked (`mandate.py`). Both end the
settlement `denied`, naming the policy and no ruler. A discount is the term's and asks nobody.

## 5. Each act's authority

| act | authority |
|---|---|
| the cash's application | the remittance itself: the customer's payment against its invoice |
| the discount | the deal's agreed term |
| an admitted credit and its posting | `credit_mandate`: a ruler other than the proposer whose limit, in cents, covers it, approving the credit row |
| the obligation's revisions | its accountable office (`qtc.obligation`) |
| collection, notices and write-offs | the obligation's supervisor (`qtc.collect`), and the write-off mandate |

ADR-0028's binding is unchanged for the credit: the ruling names the digest of the credit row's
effect. ADR-0028 §4 is narrowed: the credit row carries `plan`, the digest of the posting plan,
and the plan covers the credit's posting only. The cash, the discount, the notices and collection
are under the authorities above, not the credit's approval.

The posting plan is data, executed by `sla.posting`'s one interpreter. It fixes, at admission,
the posting date and every argument of each step and its undo, and names by reference what a
step's arguments take from the run: the memo an earlier leg posted, and the apply key of the
generation running it. A generation is the plan's parameter, so one approved plan covers every
generation of the credit. `posted` compares the plan it would run with the digest on the admitted
credit's row, as read from the ledger, and refuses, `Replanned`, before any leg; a later
settlement that posts an earlier settlement's credit is held to that credit's plan.

## 6. What a pass reads

A case's state is the ledger's, read in this order; the first row that applies decides:

| the ledger says of the case | the pass | the case is |
|---|---|---|
| no opened row, and the invoice's statement owes nothing | settles nothing | closed, paid |
| no opened row | settles it | as it ends |
| an ending | does nothing | closed, with its obligation; denied and stopped as dissent |
| its latest attempt held by another invocation, not ended | does nothing | open, in flight |
| its latest attempt this invocation's, not ended | resumes it from its rows | as it ends |
| its latest attempt ended stopped or contended, within the bound | opens the next attempt | as it ends |
| its latest attempt ended unposted | reads the credit's posting now (below) | as that says |
| its notice not yet handed to a supervisor | hands it (§9) | as before the hand |

An attempt belongs to the invocation that claimed it, by a token minted for that invocation and
recorded on the attempt's row: the engine's retry of the same task resumes it, and another task,
or another branch of one gather, finds it held even under the same executor's name. An invoice
paid in full before any settlement opened closes its case unasked, since a filing by deduction
against it would claim a deduction no payment made; once a settlement has opened, its records
decide the case whatever the statement shows since.

An attempt's unposted ending records what happened; the credit's posting generations say what
remains possible, and the pass reads them:

| the credit's posting now | the pass |
|---|---|
| completed, under this settlement or another | ends this settlement from the recorded posting |
| its last generation compensated | opens an attempt that posts the same admitted credit in the next generation |
| no generation claimed | opens an attempt that posts it |
| a generation unfinished, this executor's | resumes it under that generation's keys |
| a generation unfinished, another executor's | does nothing: open, in flight |

"Closed, with its obligation" names the obligation's state, what it owes, and the supervisor of its
current episode, whose own records say whether it is running, ended settled, or ended out of
watches. An offered obligation keeps the office that offered it, and its supervisor. A discount
the ERP refused leaves its $400 on the obligation, for the supervisor to collect.

The cash is applied once, keyed by the invoice and the payment, so the apply carries no round:
ADR-0027 §6's "keying the payment's apply without the round" is taken. ADR-0027 §2, a match owned
by its claims, still holds of the port.

## 7. Convergence

The fixpoint's value is each case's disposition, with its attempt, the credit's revision and
generation, and the supervisor it names. The firm converges when two passes leave the same
dispositions and no case is one a pass can advance: an attempt this executor may resume or open,
an admitted credit whose posting is unclaimed or compensated (read from its generations, as §6
does), or a notice not yet handed. A case waiting on another executor's attempt or generation is
not advanceable by this run, and is reported in flight. A case stopped at every
attempt ends stopped once the bound is reached, so it converges as dissent, as today's stopped case
does; until then each pass asks again. Denied and stopped settlements are reported apart, as the
firm's dissent; what the firm is still owed is reported from the obligations, beside the
dispositions.

Under fixed external inputs (the supervisors stopped, no remittance arriving), ADR-0027's
falsifiers hold, restated: a second run of a converged firm credits nothing again and tells the
customer nothing again; a replay reads no external state; a denial leaves its siblings settling;
the firm does not converge while a case can still be advanced.

## 8. What the experiments measure

The books score stays the settlement's outcome: the credit standing in the ERP against the
case's independent credit (`score.scored`). A decision score is added, named apart: the decided
credit against the contract's credit, measured before the contract decides. Under the paper's
case the critic and no-critic runs settle to the same books, and their decisions differ; the
experiments report both, with each run's model spend and the approver's work.

`gaps` keeps its weakened control by disabling the entitlement's enforcement in its second run: a
setting of the process, recorded in the admitted manifest, under which the admitted credit is the
decided credit at most the deduction. Approval, the positive-amount policy, the deduction bound,
the chain's atomic admission and its once-per-period protection stay in force. Its books must
show the overcredit.

## 9. Telling the customer

A settlement writes its notice row, with the notice's frozen content, before its ending, and hands
it to the obligation's supervisor; the obligation's supervisor sends it and every reminder, from
its own durable records: a delivery row per attempt holds its delivery key and its outcome. A
delivery the channel definitely refused is sent again under a new delivery key; one whose outcome
is unknown is asked again under the same key. A notice's failure compensates nothing.

The hand is durable, and the settlement need not wait for the delivery:

| the obligation's supervisor | the hand |
|---|---|
| running | the notice row is the supervisor's to read; it sends every unsent notice of its obligation on its next watch |
| claimed by another settlement, its task not yet recorded | the case stays in flight until the task is recorded |
| none, or ended (settled, or out of watches) | the settlement spawns a supervisor for the obligation's notices, claimed once per notice, which sends them and ends when the obligation is settled and no notice is unsent |

A supervisor ends only once every notice of its obligation is sent, or is in a delivery row a
successor will read.

## 10. What changes in the tests

| tests | change |
|---|---|
| `tests/test_agent_firm_resolve.py` | the act stage's results are `settle_cash`'s; cash and the obligation before the models; the decision recorded |
| `tests/test_agent_firm_settle.py` | the settlement's rows and attempts of §2, crashes after each, and its resume |
| `tests/test_agent_firm_posting.py` | the plan as data: the digest across generations, a changed date or undo argument refused, an earlier credit posted by a later filing |
| `tests/test_agent_firm_fixpoint.py` | every disposition of §6, its precedence, convergence and its falsifiers (§7); concurrent firm runs, same-executor resume, another executor's block |
| `tests/test_agent_firm_binding.py` | its `ar.settle` pins stay; credit-row binding pins are added |
| `tests/test_agent_firm_collect.py` | notices and reminders, refused and unknown deliveries, a successor taking unsent notices |
| `factors`, `score`, `interaction`, `gaps`, `config` and example tests | the books score and the decision score; `gaps`'s setting |
| `tests/test_agent_firm_saga.py`, `tests/test_agent_firm_stale_apply.py` | unchanged: they test `ar.settle` |
| the README's firm section | its diagram, the no-critic row ($12,000 credited, $18,000 open), and the output from the example as it then runs |

The round-based formal claims (`formal/quint/erp_claim.qnt`'s `noRoundBeforeEnded`,
`creditedOnce`) stay scoped to `ar.settle`. `sla_cap.qnt` covers admission and the shared
entitlement cap; the posting tests' forced schedules cover posting-generation ownership and
recovery.

Witnesses the change adds: a stopped attempt then a settled one; contention across passes up to the
bound; a compensated posting recovered by a later executor's attempt; a notice reaching a
supervisor that has ended; a claimed supervisor whose task is not yet recorded.

## 11. Decisions

The user's rulings, 2026-11-15, and the record accepted the same day:

1. The experiments report the books score and a decision score, apart.
2. The contract decides the credit; a decision moves no money.
3. The cash is applied, and the obligation recorded with its owner, before any model runs.
4. The obligation's supervisor sends the settlement's notice and the reminders.
