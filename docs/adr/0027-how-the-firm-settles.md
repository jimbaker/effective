# ADR-0027: How the firm settles

- **Date:** 2026-10-13 (the fixpoint), 2026-10-14 (an approval binds its effect), 2026-11-15
  (the firm settles through `settle_cash`, and the three records merged into this one; the
  numbers 0028 and 0029 are retired), 2026-11-16 (the notice log, its delivery bound, and who
  replaces a collector when no settlement is coming, in §14).
- **Status:** Accepted, 2026-11-15; built in part, as the table below says.
- **Relates to:** [ADR-0025](0025-race-and-quorum.md) (the gather a pass's cases run in),
  [ADR-0018](0018-measured-spend-accrual.md) (the recorded format an answer is read under), the
  agent firm ([`wiki/concepts/agent-firm.md`](../../wiki/concepts/agent-firm.md)), and the quote to
  cash's design record, kept in effective-workspace (its section "One settlement").

## What is built

| § | built |
|---|---|
| 1 | the firm's passes, the command line, the gaps example and the test month settle through `settle_cash`, their tasks registered under one gate (`assembly.py`); the round-based `resolve` stays for the knowledge, factors and interaction suites until §13 |
| 2 to 6 | yes |
| 7 | yes |
| 8 | yes |
| 9 | yes |
| 10 | the credit's mandate and the positive-amount policy, the write-off's mandate on the collector, and the posting plan's digest and date on the credit row, checked before any leg (`sla.posting`) |
| 11 | yes; the ending attempt logs and hands its notice before its ending row, so a pass finds no ended settlement whose notice is unlogged, and a notice handed while another settlement holds the collector's claim waits for that settlement's spawn, or for the claim's takeover once that settlement has ended without one (§14) |
| 12 | yes, with §11's exception |
| 13 | no |
| 14 | the obligation's supervisor spawned before an attempt can park on its approval, a successor for one that ended, write-offs held while a filing's settlement is open, a write-off held by a revision of its own and kept only when its memo matched what was owed, a successor taking back a write-off its predecessor left under way, a supervisor of an earlier episode stopping, and the notices and reminders; a settlement that finds the supervisor claimed by another settlement, its task not yet recorded, ends naming no supervisor rather than staying in flight: its notice waits for the supervisor the claim's holder spawns, and once the holder's task ends with none spawned, the next settlement of the invoice, or the next call on this one, takes the claim over and spawns it, a takeover whose own holder ends without spawning being taken over in turn; a supervisor the ended settlement spawned and did not record can run beside the takeover's, and the delivery keys keep each notice sent once; not the recovery pass for an obligation no settlement is coming for |
| 15 | yes |
| 16 | the settlement, resolution, fixpoint and assembly suites, and the README, example, config and gaps tests on the command line's new route; the posting plan's tests; the notices' tests (`tests/test_agentfirm_notices.py`); not the decision score's tests, `gaps`'s setting that turns the entitlement off, or the round-based suites' controls still to port |

## 1. The decision

The firm settles every case through `settle_cash`, repeating passes over the open cases until two
passes agree and no case can advance, or the pass budget runs out. A settlement applies the cash and records what the invoice
still owes before any model runs; the models' decision is evidence for the approver and is
scored, and the credit is what the contract computes. An approval covers exactly the effect it
was asked about: the approver's ruling names the digest of that effect, and the gate refuses the
op unless its effect has that digest. `ar.settle` stays as a library: an example of round
ownership and of a compensable, pivot and retriable saga, with its own tests (§15).

| question | answered by |
|---|---|
| who owns an ERP match two settlements share | every live claim on it; the last release removes it (§2) |
| what an approval names, and where the check runs | the digest of the gated op's effect, checked in `govern` when a ruling arrives (§3, §4) |
| who refused | every refusal names its policy and its ruler (§5) |
| what an older record does | an answer to a binding ask without a digest is refused by name (§6) |
| what is recorded of a settlement, and where | §7 |
| what a case's request is | §8 |
| what the credit is, and what the models decide | §9 |
| what each act's authority is | §10 |
| what a pass reads, in what precedence | §11 |
| when the firm has converged | §12 |
| what the experiments measure | §13 |
| who tells the customer | §14 |
| how the round-based workflow settles a case | §15 |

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
| settlement complete | the settlement's ending row is written (§7) |
| obligation discharged | the invoice's obligation in state discharged (`qtc.obligation`) |

## 2. The match is owned by its claims

An apply claims its key in the ERP, in the transaction that makes the match or finds it standing.
A claim records the partial reconciles it made or adopted, so the claims on one match can be
counted. An unapply releases its key's claim, and removes the match only when that claim was the
last live one; it reports which happened. In Odoo the claim is a row on the invoice and each match
it holds a row on the match, which Odoo deletes with the match, whoever removes it. Every fence
run on an invoice writes that invoice's row first, so two runs on one invoice serialize: Odoo
retries the later one on a snapshot holding the earlier one's claims and holds.

| the unapply finds | it | and answers |
|---|---|---|
| other live claims on the match | releases its claim, leaves the match | released, not removed |
| no other live claim | releases its claim, removes the match | released and removed |

The last release removes the match whoever made it, a match a person made by hand and the firm
adopted included: a compensation undoes the books to what they were before the round's claims,
and the ERP cannot tell an adopted match's history from its own. A match a person removes takes
its holds with it, so the claims on it own nothing until a key holds a match again.

**Falsified if:** through the firm's own ops, an earlier round's late unapply removes a match a
later round's live claim holds; an unapply reports removing a match it held that still stands; or
two fence runs at once leave a match no claim holds, or a hold on a match that is gone.
**Checked by** `test_an_earlier_rounds_undo_leaves_the_match_a_later_round_adopted` and
`test_an_unapply_says_whether_it_removed_the_match`, on scripted and live Odoo, the three races in
`tests/test_agentfirm_erp_port.py` that hold a fence run open on live Odoo, and the claim model
`formal/quint/erp_claim.qnt`'s `liveClaimHasMatch`. The model finds the count and the ending to be
two layers: with rounds that wait and an unlanded round continued, no two rounds' claims are live
at once, so the count is what keeps a match when rounds overlap. The model's step is one whole
fence run, which the serialization makes true.

## 3. An effect has a digest

`effect_of(op)` is the canonical value an approval is about: a tool and its arguments, a ledger row,
a wake time. The digest of an effect is `digest_atom(effect_of(op))`, an algorithm-prefixed atom.
Two effects that differ in any field digest apart; the idempotency key is outside the effect, so a
retried step keeps its digest.

## 4. A binding ask, and the ruling that answers it

An `Ask` may bind the effect it asks about: `binds` holds the op's digest, and the ask's row shows
it beside the terms. A ruling on a binding ask names the effect it rules on under `effect`, for an
approval and a denial alike.

| the ruling | the gate |
|---|---|
| names the bound digest | hands the answer to the policy, as for any ask |
| names another digest | refuses the op, `Unbound`, naming the policy, the ruler and both digests |
| names no digest | refuses the op the same way |

The check runs when the ruling arrives, before the gate records who ruled and before any policy
reads the answer, so a ruling on another effect reaches no policy. Its refusal is not a denial: the
ruler rejected nothing, and the op changed under the ruling.

The park's name does not change. A name carrying the digest would park a resumed claim again
under a fresh name after the claim had committed, and nothing would answer it.

The case this closes is a resume that derives different terms. A run approved for credit C crashes
after the ruling and before its claim commits; a resume whose code or knowledge derives C′ parks
under the same name, replay delivers the ruling on C, and the gate refuses C′.

An approver finds the digest on the firm's ask row, which names its park and the frames it runs
under, so two gathered settlements of one case are told apart.

## 5. A refusal names who refused

A gate folds every refusing policy into one verdict, so one refusal can carry several reasons. Each
reason is a `Refusal`: the policy, the sentence, and who ruled when a ruling caused it. `Refused`
carries the tuple; a refusal the substrate raises outside any policy carries none. A binding
refusal gives one per policy whose ask the ruling missed, with a fixed sentence; its message names
the digests.

| the firm reads | as |
|---|---|
| the approval policy refusing alone, with a ruler | a denial, `Denied`, naming the ruler |
| a binding refusal | raised: the op changed under its ruling |
| a budget refusal | raised: every later metered op is refused the same way |
| any other policy's refusal | raised |

A child's refusal climbs a spawn tree with its type and message; its rulers stay in the child.

## 6. Format

An answer to a binding ask that names no digest is refused by name. The recorded format that
carries rulings has not shipped with a binding ask, and no banked run parks at one, so the rule
needs no new format version.

## 7. A settlement is a record of its own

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
| credit | `credit:{customer},{service},{period},rev=r` | at admission, gated | the admitted credit, its posting plan's digest, and the date the plan posts it on (§10) |
| attempt ending | `settlement-attempt-ended:{invoice},{payment},n` | at the attempt's end | stopped; contended; unposted, naming the credit, its generation, and compensated or held; or the terminal result |
| notice | `notice:{obligation},n={position}`, the obligation's next free position in its notice log (§14) | before the settlement ends | the settlement's identity and the notice's frozen content |
| ending | `settlement-ended:{invoice},{payment}` | last | the terminal result: settled, denied, already granted, exhausted, contended or stopped past its attempts, or unposted once the invoice's obligation is written off |

Attempt n+1 opens only once attempt n has ended, and only while the settlement has no ending; the
latest attempt's rows say where the settlement stands. The engine's retry of an attempt's
invocation resumes it from its rows after a crash; a crash after the cash and before the obligation is recovered by the
resume, which reads the statement and writes the obligation before it does anything else.

The process's `settlement_attempts` bounds decision and admission work: an attempt that ends
stopped or contended with the bound reached ends the settlement so, as the firm's dissent.
Recovering a posting is not bounded by it: an attempt that only posts an admitted credit opens
whenever the credit's posting allows, with no decision and no admission, and each run of the firm
stays bounded by its pass budget, so a run that spends it leaves the admitted credit recoverable
and answers `Unconverged`. Within one attempt, `sla.claim.admitted`'s own attempts bound the
chain's contention, as today.

An attempt that ends unposted leaves its credit admitted. The next attempt posts the same admitted
credit, with no new decision and no new admission; a generation another invocation holds stays
that invocation's to resume (`sla.posting`), and the attempt ends unposted, held, again. A credit whose
posting completed under another settlement (a later filing posting an earlier credit) is read as
posted by the attempt that finds it.

A denial is the settlement's ending, so it outlives the pass and the run that made it. A later
filing for the same period is a settlement of its own, with its own identity and request; the
denial does not bar it, and the period's one entitlement bounds what any of them credits.

## 8. A case's request

A case gains `terms`, the structured terms the firm settles under and the day its invoice falls
due, held beside the documents a model reads. The due date sits in the terms, not on the invoice,
since a model is shown the invoice and the banked reviews were shown it without one. A case with
no terms makes no request:

| `terms` holds | the request | its credit |
|---|---|---|
| only the due date | `PaidInFull` | none |
| a `DiscountTerm` | `EarlyPaymentDiscount` | the term's, when the payment is on time and covers the discounted balance |
| a contract and the period's telemetry | `SlaFiling`, by deduction, with the payment | admitted on the period's chain (§9) |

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
test holds the paper's documents and terms to each other (`tests/test_agentfirm_paper_review.py`).

## 9. The contract decides the credit

A filing's claimed total is the customer's deduction. Filings share one entitlement per customer,
service and period; each positive increase in the claimed total, capped at the entitlement,
admits only the amount above prior grants. The models' decided credit moves no money: the
approver reads it beside the admitted credit, and the experiments score it (§13).

| run | decided | admitted and posted | open |
|---|---|---|---|
| the critic | $12,000 | $12,000 | $18,000 |
| no critic, the proposal as deducted | $30,000 | $12,000 | $18,000 |
| a proposal below the entitlement | $5,000 | $12,000 | $18,000 |

A decision above the deduction is refused by the proposal's or the critique's channel, as today.
A claimed total of zero or less is refused by the positive-amount policy before anyone is asked;
an admitted credit above every ruler's mandate is refused unasked (`effective.permission.mandate`). Both end the
settlement `denied`, naming the policy and no ruler. A discount is the term's and asks nobody.

## 10. Each act's authority

| act | authority |
|---|---|
| the cash's application | the remittance itself: the customer's payment against its invoice |
| the discount | the deal's agreed term |
| an admitted credit and its posting | `credit_mandate`: a ruler other than the proposer whose limit, in cents, covers it, approving the credit row |
| the obligation's revisions | its accountable office (`qtc.obligation`) |
| collection, notices and write-offs | the obligation's supervisor (`qtc.collect`), and the write-off mandate |

The binding of §4 holds for the credit: the ruling names the digest of the credit row's effect.
The credit row carries `plan`, the digest of the posting plan, and the plan covers the credit's
posting only, where `ar.settle`'s terms row covers its whole saga (§15). The cash, the discount,
the notices and collection are under the authorities above, not the credit's approval.

The posting plan is data, executed by `sla.posting`'s one interpreter. It fixes, at admission,
the posting date and every argument of each step and its undo, and names by reference what a
step's arguments take from the run: the memo an earlier leg posted, and the apply key of the
generation running it. A generation is the plan's parameter, so one approved plan covers every
generation of the credit. `posted` compares the plan it would run with the digest on the admitted
credit's row, as read from the ledger, and refuses, `Replanned`, before any leg; a later
settlement that posts an earlier settlement's credit is held to that credit's plan.

## 11. What a pass reads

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
| its notice not yet handed to a supervisor | hands it (§14) | as before the hand |

An attempt belongs to the invocation that claimed it, by a token minted for that invocation and
recorded on the attempt's row: the engine's retry of the same task resumes it, and another task,
or another branch of one gather, finds it held even under the same executor's name. The attempt
claims its credit's posting generation with the same token, so a generation is held the same way;
an open generation whose row holds no token is refused, `Untokened`, for a person. An invoice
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
| a generation unfinished, this invocation's | resumes it under that generation's keys |
| a generation unfinished, another invocation's, under any executor | does nothing: open, in flight |

"Closed, with its obligation" names the obligation's state, what it owes, and the supervisor of its
current episode, whose own records say whether it is running, ended settled, or ended out of
watches. An offered obligation keeps the office that offered it, and its supervisor. A discount
the ERP refused leaves its $400 on the obligation, for the supervisor to collect.

The cash is applied once, keyed by the invoice and the payment, so the apply carries no round,
where `ar.settle` keys its payment's apply by its round (§15). §2, a match owned by its claims,
holds of the port for both.

## 12. Convergence

`firm(books, cases)` is the substrate's `fixpoint`, scoped `firm:{books}` so the `retry:` and
`repair:` fixpoints inside a settlement keep their own levels; each iteration is a pass over the
open cases. The fixpoint's value is each case's disposition, with its attempt, the credit's
revision and generation, and the supervisor it names. The firm converges when two passes leave the
same dispositions and no case is one a pass can advance: an attempt this invocation may resume or
open, an admitted credit whose posting is unclaimed or compensated (read from its generations, as
§11 does), or a notice not yet handed. A case waiting on another invocation's attempt or generation
is not advanceable by this run, and is reported in flight. A case stopped at every attempt ends
stopped once the bound is reached, so it converges as dissent, as the round-based workflow's stopped case does;
until then each pass asks again. Denied and stopped settlements are reported apart, as the firm's
dissent; what the firm is still owed is reported from the obligations, beside the dispositions.

Under fixed external inputs (the supervisors stopped, no remittance arriving), the round-based
fixpoint's falsifiers (§15) hold of the firm, restated: a second run of a converged firm credits
nothing again and tells the customer nothing again; a replay reads no external state; a denial
leaves its siblings settling; the firm does not converge while a case can still be advanced.

## 13. What the experiments measure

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

## 14. Telling the customer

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

The notices of an obligation, and its supervisors' reminders, are one log on the ledger
(`qtc.notices`), a position claimed per entry. A supervisor delivers the log on each watch and, as
it ends, claims the next free position as closed, so a notice logged before its close is one it
tries until sent or out of tries, and one logged after is one it never reads; a settlement whose
notice lands after the latest supervisor's close treats that supervisor as ended. A notice is tried
at most the process's `deliveries` times, so a supervisor ends with each notice sent or left
unconfirmed for a person, its tries on the ledger. A supervisor reminds the customer of an overdue
debt once per amount owed and due date, after reading the obligation's latest revision. A settlement
that finds the supervisor's claim held by a settlement whose task has ended with no supervisor
recorded takes the claim over in a numbered takeover, the first at each number holding it, and
spawns the supervisor; a takeover whose holder also ends without one is taken over in turn.

When no settlement of the invoice is coming, a recovery pass over the firm's unsettled obligations
replaces a supervisor that ended with its obligation unsettled. It runs on a trigger the ledger
records, a dispute resolved, a payment or a deadline passed, rather than on every pass of the
firm, so a supervisor stopped by a dispute that has not changed stays stopped and the firm's
passes still converge. Until that pass is built, a person replaces the supervisor.

The supervisor watches while a filing's credit waits on its ruling, so a filing's attempt opens
the settlement's dispute on the invoice before it can park, and the attempt that ends the
settlement resolves it (`qtc.disputes`): a credit left unposted holds every write-off until it
posts. Before a write-off is asked and again once it is approved, the supervisor reads the
obligation's latest revision, the disputes and the statement: a dispute still open stops it
`disputed`, and the invoice's next settlement spawns its successor; a revision or a statement that
moved hands the next watch the amount now owed.

Approval of revision `r` lands a `writing-off` revision `w` on `r`, or nothing when another writer
moved `r` first. The memo, its application and their undo use keys derived from `w`, and a
settlement writes no revision over `w`. The write-off is kept only when the memo, applied, has
nothing left to match and the invoice owes nothing; otherwise the memo is unapplied and reversed,
`w` taken back to what the statement then shows owed, and the write-off asked again.

A supervisor that reads a `writing-off` head another supervisor left takes that write-off back,
whatever the other had done, and never keeps it. It first lands a revision of its own on the head,
keyed as `w`. A revision the dead attempt was landing lands nothing: the engine refuses a ledger
write from an attempt whose claim is lost, and the revision's id is taken in any case. The dead
attempt's ERP call has no such fence, so the supervisor then retires the memo's key at the ERP
(`Retire`), which answers the memo the key posted or holds the key so that no memo posts under it
later, unapplies and reverses a memo that stands, takes its revision back, and asks again. A memo
the ERP refuses is taken back the same way, from its key's retirement on, since an earlier attempt's
post of it may still be in flight. A memo the ERP will not take back is recorded under the revision
held, which is then breached; a supervisor that reads that record under a `writing-off` head
breaches it. Each supervisor receives its episode in its spawn parameters, and stops `superseded`
when its first read of the head, or a later read, finds another episode.

A dispute opened after the second read is not seen; a credit that then finds the obligation
written off ends its settlement unposted, with nothing posted against the forgiven debt. A
chargeback after a write-off is kept leaves a written-off debt owed, which nothing reopens. The
model `formal/quint/write_off.qnt` checks this design against a supervisor's death at every step,
its late ERP calls, a reopened episode, a payment and a chargeback.

## 15. The round-based workflow: rounds of the books

The round-based workflow repeats `reconcile`, `resolve` and `ar.settle` over the open cases until
its fixpoint converges or its budget runs out. Each pass is a round of the books, a round starts
only when the one before it has ended, and what it cannot settle comes back as dissent rather than
as an error. `ar.settle` runs one round's saga; its payment's apply is keyed by its round, which
keeps adoption inside it; the firm's cash apply carries no round (§11).

### Rounds end in the ledger

A settlement appends one more ledger row after its saga, naming its round and its ending:
`completed`, `compensated` or `unlanded`, and a continuation of an unlanded round appends its own.
A round opens only when the round before it, or its last continuation, ended compensated; `settle`
answers `Unopened` otherwise, and a run that finds the earlier round claimed and not ended leaves
the case open as in flight.

| round k ended | round k+1 |
|---|---|
| completed | closes the case |
| superseded | follows its holder's ending, which is the round's |
| compensated | reopens the case, under round k+1's keys |
| stopped (a model gave no usable answer) | asks again |
| unlanded (a retriable leg ran out) | continues round k's retriable leg under round k's keys; no new round |
| denied (the approver refused) | leaves the case open, denied |

Within one round, the first approved proposal the run resumes owns it. A gathered park exposes one
wake, its lowest parked branch's, and no engine waits on any of several events, so an approver who
wants a different proposal to own the round refuses the first.

**Falsified if:** a round's settlement starts before the earlier round's ending is a row; a
completed case is credited again; an unlanded case opens a new round.
**Checked by** `test_a_round_waits_for_the_earlier_round_to_end`,
`test_a_round_does_not_open_after_one_that_completed_or_ended_unlanded`, a pin per ending in
`tests/test_agentfirm_fixpoint.py`, and the claim model's `noRoundBeforeEnded` and `creditedOnce`.

### What a round's pass reads

A case's state is the ledger's: its latest round's terms and ending. A settled case can owe money
(a credit smaller than the deduction leaves the rest owed and reminded), so the books cannot say
whether the run is done with it. The books say what it did not do, such as a second payment,
through a recorded port op, `Read(invoice) -> Statement`, which a replay serves without the ERP.

**Falsified if:** a pass reopens a settled case because its invoice still owes; or a replay calls
the ERP to read.
**Checked by** `test_a_read_answers_the_books_as_they_stand_under_any_key` on both arms,
`test_a_case_whose_invoice_was_paid_closes_asking_no_model`, and
`test_a_replayed_pass_reads_what_the_run_read`.

### The fixpoint over rounds, and dissent

Each iteration is a pass over the open cases, and each case is in the round its ledger says. The
value compared between two passes is the open cases, each with its round and what keeps it open,
and the run does not converge while an open case is unlanded or compensated, since a pass can
still run it:

| an open case's last disposition | means |
|---|---|
| stopped | a model gave no usable answer |
| denied | the approver refused the proposal |
| in flight | another run holds a round that has not ended |
| unlanded | a retriable leg ran out; the next pass continues it |
| compensated | the settlement was undone; the next pass resolves the case in the next round |

`Converged` with open cases is preserved dissent, each open case stopped, denied or in flight:
what was agreed and what was not. `Unconverged` is the budget running out while a case still
moved or could still be run. A denial is a value of its case, and only the approval's refusal of
the round's claim is one, so one denied case leaves its siblings settling.

Two runs over the same books, the first converged with every case closed, equal one in the books
and in what the customer is told. A case the first left stopped is asked again by the second, and
may settle there. They differ in recorded reads and ERP calls, since each read is a step of the run
that made it.

**Falsified if:** a run again after it converged with every case closed changes the books or tells
the customer again; a denial ends the run; the run converges with a case unlanded or compensated;
it fails to converge on the canonical cases within two passes, three with a stopped case.
**Checked by** the convergence pins and the done pins in `tests/test_agentfirm_fixpoint.py`: the
canonical firm run twice, two runs of one case in every schedule within one switch, and one run
crashed at every op, each settling a credit that leaves the invoice owing.

### The round's plan is data, and rides in its terms

A settlement is a plan: one entry per leg, each naming the step it sends and the step that undoes
it.

| a step | its form |
|---|---|
| the step's name, the tool and the arguments | data |
| an argument an earlier leg landed, such as the memo's entry | the name of the leg that landed it |

An argument is a JSON value, the form the digest reads, so two plans that digest alike send the
same values; each send gets its own copy, so what a tool does with its arguments leaves the plan as
approved.

One executor builds the saga's legs from the plan. The terms row the approval gates carries `plan`,
the digest of the whole plan, so approving the row approves every step the settlement can send and
every undo. A deploy that changes a step changes the digest:

| where the changed code meets the run | what happens |
|---|---|
| before the claim, or after it on a resume | the gate re-reads the approval and refuses before any leg |
| a continuation of an unlanded collection | `resume` compares the plan with the row's and refuses, `Replanned`, before its leg |
| a resume whose code finds the case clean | the terms ask nobody, so the gate passes them unasked; `settle` compares the plan with the round's claim and refuses, `Replanned`, before any leg |

A refused run fails, and its round stays claimed with no ending, so no later round opens over it;
settling what its landed legs left is a decision for whoever deployed the change.

The executor is the code the approval trusts, as it trusts the ERP adapter: a plan binds what the
legs send, and the executor is the one function that sends it. A grantor is outside the plan, since
it decides how many attempts a collection gets, and the attempts send the step the plan names.

## 16. What changes in the tests

| tests | change |
|---|---|
| `tests/test_agentfirm_resolve.py` | the act stage's results are `settle_cash`'s; cash and the obligation before the models; the decision recorded |
| `tests/test_agentfirm_settle.py` | the settlement's rows and attempts of §7, crashes after each, and its resume |
| `tests/test_agentfirm_posting.py` | the plan as data: the digest across generations, a changed date or undo argument refused, an earlier credit posted by a later filing |
| `tests/test_agentfirm_fixpoint.py` | every disposition of §11, its precedence, convergence and its falsifiers (§12); concurrent firm runs, an invocation's resume, another invocation's block under any executor |
| `tests/test_agentfirm_binding.py` | its `ar.settle` pins stay; credit-row binding pins are added |
| `tests/test_agentfirm_notices.py` | notices and reminders, refused and unknown deliveries, the delivery bound, and a notice handed to a running, a claimed, an ended and a closed supervisor |
| `factors`, `score`, `interaction`, `gaps`, `config` and example tests | the books score and the decision score; `gaps`'s setting |
| `tests/test_agentfirm_saga.py`, `tests/test_agentfirm_stale_apply.py` | unchanged: they test `ar.settle` |
| the README's firm section | its diagram, the no-critic row ($12,000 credited, $18,000 open), and the output from the example as it then runs |

The round-based formal claims (`formal/quint/erp_claim.qnt`'s `noRoundBeforeEnded`,
`creditedOnce`) stay scoped to `ar.settle`. `sla_cap.qnt` covers admission and the shared
entitlement cap; the posting tests' forced schedules cover posting-generation ownership and
recovery.

Witnesses the change adds: a stopped attempt then a settled one; contention across passes up to the
bound; a compensated posting recovered by a later invocation's attempt; a notice reaching a
supervisor that has ended; a claimed supervisor whose task is not yet recorded.

## 17. What this does not rule

| question | what holds |
|---|---|
| waking a gathered park on any branch's ask | not built; no engine wakes a gathered park on any branch's ask |
| `settle` as a substrate combinator choosing within an envelope | not built; the firm's loop is named `firm` |
| a separate authorization type beside the answer's `effect` | not taken; one surface approves, and the answer's `effect` carries its digest |
| the `human` tier's park, which names its op by key | `permission`'s own question; its ask binds nothing |
| revoking an approval | not built |
| a recorded `Proceed`, which would keep a committed op's verdict across a deploy | not built |
| a park a fork renamed, which the ask row's lookup does not find | not built |
| a race branch's refusal, re-served with its sentence alone | not built |
| the ruler of a budget's `stop`, which its refusal does not name | not built |
| a dashboard reader of the firm's ask row | not built |

## 18. Decisions

The user's rulings, 2026-11-15, and the record accepted the same day:

1. The experiments report the books score and a decision score, apart.
2. The contract decides the credit; a decision moves no money.
3. The cash is applied, and the obligation recorded with its owner, before any model runs.
4. The obligation's supervisor sends the settlement's notice and the reminders.
5. The firm's three records (the fixpoint, an approval binding its effect, settling through
   `settle_cash`) are one record, this one.
