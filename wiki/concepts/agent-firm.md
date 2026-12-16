# The agent firm

An agent firm is a top-down organization of agents whose substrate keeps the tape, the budget and
the verdict. It applies the theory of the firm (Coase, 1937): coordination that repeats, and
commitments someone must answer for, cost less under authority than negotiated one exchange at a
time, so the firm assigns roles, binds each approval to its effect, and keeps a record every run
answers to. Its worked example is an accounts-receivable firm, `src/examples/agentfirm/`: a
customer pays short of an invoice, and the firm applies the payment, records what is still owed,
has its model explain the gap and an outside critic check it against the contract, posts the
credit the contract grants once an approver other than its proposer approves it, and supervises the
rest (`settle_cash`, ADR-0027). [`resolve.sh`](../../src/examples/agentfirm/resolve.sh) runs one case
through the firm's tasks (`assembly.py`) with the operating commands, on a scripted Odoo or a live
one, as the deployment says. `uv run python -m examples.agentfirm.gaps` shows two controls the firm
holds and what one of them prevents, scoring the models' decision and the books apart. The round-based sections below
describe the `ar.settle` library and its saga.

## The composition

| stage | combinator | module |
|---|---|---|
| admit | a manifest of the run's inputs in its spawn params: the case by content, the round, the knowledge snapshot it reads, the arm, code, models and budget | `manifest.py` |
| know | `load_knowledge`: the pinned snapshot of the firm's rules, read at a recorded step and refused when its contents do not hash to the pin | `knowledge.py` |
| observe | `reconcile`: a `gather` over the cases, each held to the invariants | `reconcile.py` |
| explain | an ask through a `Gated` channel: a credit within the shortfall, on the case's documents and the firm's rules | `engage.py`, `resolve.py` |
| engage | an outside critic's review of the proposal, re-asked with the reason when a citation is not held: a `fixpoint` under `repair:engage`, one level per ask | `engage.py`, `critic.py` |
| claim | the round, read and then claimed on the ledger by the settlement's claimant, a name minted from its task and placement that replay reads back: a settlement whose round another holds ends `Superseded` whatever its credit, before it asks when the read finds the holder and at the claim when the holder claimed after the read | `ar.py` |
| authorize | a `govern` policy parking the claim on any case that breaks an invariant, a $0 credit included, until an approver the host names, other than its proposer, approves it; the request names the credit and the deduction and binds the digest of the terms row, which carries the digest of the settlement's plan, and the decision names that digest, so a credit nobody approved holds no round and a plan nobody approved runs no leg (ADR-0027 §4 and §15); each request and each decision is a ledger row, paired by pass | the caller's gate, as in `tests/test_agentfirm_binding.py`; the firm's own credit policy is in `sla/authority.py` |
| act | `saga` over the legs built from the settlement's plan, which is data: compensable legs, at most one pivot, then retriable legs, checked at construction; a retriable leg is a `fixpoint` under `retry:{leg}`, one level per attempt, which a grantor may extend | `saga.py`, `ar.py` |
| end | how the settlement ended, appended to the ledger once its saga does: completed, compensated or unlanded; a round after the first opens only once the round before it ended compensated | `ar.py` |
| settle the books | `firm`: a `fixpoint` under `firm:{books}` whose passes advance every open case concurrently by its settlement's records (`settle_cash`), until two passes agree and no open case is one a later pass can move, or the pass budget runs out (ADR-0027 §11 and §12) | `firm.py` |

| leg | kind | ERP op or tool | undone by |
|---|---|---|---|
| `credit-memo` | compensable | `PostMemo` | `Reverse` |
| `apply-payment` | compensable | `Apply` | `Unapply` |
| `apply-memo` | compensable | `Apply` of the memo's entry | `Unapply` |
| `notify` | pivot | the customer's notice | nothing |
| `remind` | retriable | a collection notice for what is still owed | nothing |

Every leg is a step keyed by the fact it is about: the case's invoice and payment in a round of
its books, the leg, and its attempt. A step resumed after a crash reaches the ERP or the customer
under the key it was first sent with. One settlement owns a round: a second settlement of it
performs nothing, so no other settlement's apply can land between the owner's unapply of the memo
and its reversal. A settlement that cannot recover is another process's to finish. A refused spend
ends a retry or a repair and is raised, since every later metered op is refused the same way.
`settlement` takes a grantor for the collection, and no resolution passes one yet.

```mermaid
flowchart LR
    admit["admit<br/>inputs fixed"] --> observe["observe<br/>invariants"]
    observe --> explain["explain<br/>credit within the shortfall"]
    explain --> engage["engage<br/>citations held"]
    engage --> authorize{"authorize<br/>not the proposer,<br/>bound to terms and plan"}
    authorize --> act["act<br/>each leg once, with its undo"]
    act --> settle["settle the books<br/>until two passes agree"]
    settle -. next pass .-> observe
```

## Approval

The op an approval gates is the settlement's claim of its round: the terms row, which names the
invoice, the credit, the deduction and the digest of the settlement's plan. The policy parks the
claim with a request that binds the digest of that row, and the decision has to name the same digest.

```mermaid
sequenceDiagram
    participant S as settlement
    participant G as approval policy
    participant L as ledger
    participant C as controller
    S->>G: claim the round (terms row: invoice, credit, deduction, plan)
    G->>L: request row: the terms, the digest it binds, the park
    G-->>S: park
    C->>L: read the request
    C->>S: decision: approve or reject, and the digest it is on
    S->>G: resume with the decision
    alt the digest is another effect's, or none
        G-->>S: refused before the policy reads the decision, with no decision row
    else the approver is the proposer
        G->>L: decision row: the proposer, and what it answered
        G->>L: request again, naming the proposer
        G-->>S: park
    else rejected
        G->>L: decision row: who decided, and what
        G-->>S: refused, naming the approver: the case stays open, denied
    else approved
        G->>L: decision row: who decided, and what
        G->>L: the terms row lands: the round is claimed
        S->>S: run the legs, refused if the plan has changed
    end
```

A decision on another effect is refused before the policy reads its answer, so an approval of $5,000
cannot release a claim of $12,000, and an approval of one plan cannot release another. The approver is
a name the answering surface asserts, and authenticating it is the host's. The
binding's law is on [concepts/authority](authority.md).

## Sagas and compensation

A settlement's plan is data: a list of planned legs, each with its kind, the ERP op or tool it
sends and the op that undoes it, and its digest is what the terms row carries. The saga runs the
legs in order. When a leg is rejected, it undoes the legs that landed, latest first, so the memo is
unapplied from the invoice before it is reversed.

| ending | when | what the books hold | next |
|---|---|---|---|
| completed | every leg landed | the memo and both matches | the case closes |
| compensated | a leg was rejected | every posted entry; the memo matched to its reversal, the payment unapplied | the next round resolves the case again |
| unlanded | a retriable leg ran out of attempts | what landed before it | the next pass continues the leg under the round's keys |

The residuals on the `sla-cap` case: $100,000 invoiced, $70,000 paid, $30,000 deducted, and a
$12,000 credit, what Bob's company's contract grants for the outage.

| entry | after a completed settlement | after a compensated one |
|---|---|---|
| invoice | $18,000 owed | $100,000 owed |
| payment | $0 unapplied | $70,000 unapplied |
| credit memo | $0 | $0, matched to its reversal |
| reversal | | $0 |

No posted entry is deleted: a compensation posts a reversal beside the memo. A reversal whose memo sits in
a locked period posts in the open period (closed-period reversal handling). Every leg is sent
under a key naming the case, the round, the leg and its attempt, so a leg resumed after a crash
reaches the ERP under the key it was first sent with.

## The firm settles to a fixpoint

A case's state is its settlement's records (`settle_cash`, ADR-0027 §7), so a pass reads them and
acts on what it finds; the round-based records of `ar.settle` are the library's own.

| the settlement's records say | the pass | the case is |
|---|---|---|
| not opened, the invoice owing nothing | settles nothing | closed, paid |
| not opened | settles it: the cash, the obligation, the models' decision, the credit | as it ends |
| ended | reads the ending | closed with its obligation, or the firm's dissent |
| an attempt another run holds, not ended | does nothing | open, in flight |
| the last attempt stopped or contended, within the bound | opens the next attempt | as it ends |
| the credit unposted, its posting undone | posts the same credit again, deciding nothing | as it ends |
| the credit unposted, another run posting | does nothing | open, in flight |

A closed case names its invoice's obligation: its state, what it still owes and the supervisor of
its episode, so Bob's case closes with $18,000 open with accounts receivable. A denied settlement,
and one stopped or contended at every attempt, has ended and stays open as the firm's dissent; the
next pass reads its ending and asks nobody.

A pass maps the books $B_n$, each case's disposition, to $B_{n+1}$. The firm stops when a pass
changes nothing and no open case is one the run can still advance, a stopped, contended or
unposted settlement that has not ended:

```math
\mathrm{settled}(B_n, B_{n+1}) \iff B_{n+1} = B_n \;\land\; \forall o \in \mathrm{open}(B_{n+1}).\ \mathrm{ended}(o) \lor \mathrm{last}(o) \notin \{\mathsf{stopped}, \mathsf{contended}, \mathsf{unposted}\}
```

A case in flight is another run's to advance, so the firm converges with it open, and a later run
reads how its holder ended it. `Unconverged` means the pass budget ended before two passes
agreed, as it does for a posting undone at every pass. A second run of a converged firm credits nothing
again and asks nobody; two runs of one case gathered, in every schedule within one switch, and one
run crashed at every op each leave the books as one run does
(`tests/test_agentfirm_fixpoint.py`).

```mermaid
stateDiagram-v2
    [*] --> unopened
    unopened --> closed: owes nothing
    unopened --> attempt: settles
    attempt --> closed: settled, already granted, exhausted
    attempt --> denied: refused
    attempt --> stopped: no usable decision
    attempt --> contended: chain held
    attempt --> unposted: posting undone
    attempt --> inflight: another run holds it
    stopped --> attempt: next pass, within the bound
    contended --> attempt: next pass, within the bound
    unposted --> attempt: next pass posts it
    inflight --> attempt: holder ended the attempt
    denied --> denied: asks nobody
```

## Knowledge and the factors

Knowledge (K) is a stock. A snapshot of the firm's rules is read by digest at a recorded step, so a replay
reads the rules the first attempt read whatever the store has gained since. An adoption reads its parent's row, then claims
`knowledge-adopted:{books},{height}` on the ledger, naming parent, child and adopter: one whose
parent is not the snapshot at the height below is unlinked, the first adopter to claim a height
holds it, and one with another child is outrun. A read answers from the reader's own lineage, and a
claim of an id the other lineage holds is refused, so a hypothetical adoption neither moves the
canonical head nor answers a canonical adopter. The driver folds the
head by reading adoptions upward and admits a run there; the run never reads the head itself.

`factors.py` projects one resolution's factors of production from the record that holds each:
assignment from the manifest, human judgment (H) from the request and decision rows of the run's own
lineage, agent labor (A) from the tape's model steps and capital (C) from their recorded spend,
knowledge (K) from the pin. `score.py` reads the outcome (Y) off the books against each case's gold
credit, outside the firm, so a superseded run scores as the credit its round holds. `interaction`
measures how much more the critic moves the outcome with the SLA rule held than without, from each
run's manifest, given both arms' snapshots, and refuses a stray run, a doubled outcome, or a
missing one. The letters are the production function's:

```math
Y = f(H, A, C, K \mid O, T)
```

The outcome $Y$ depends on human judgment, agent labor, capital and knowledge, given the
organization $O$ and the task mix $T$. What the record measures is a proxy for each factor, and
narrower than it:

| factor | in theory | the proxy the firm records |
|---|---|---|
| $H$ | the principal's attention and judgment | the requests and decisions, and who decided each |
| $A$ | the work agents do | the committed model calls |
| $C$ | what the work consumes | the committed calls' recorded spend; a call lost before its record is missing |
| $K$ | the firm's rules and procedures | the pinned snapshot |
| $Y$ | the value of the accepted result | the dollars between the credit standing on the books and the case's gold credit, negated so that more is better |

The interaction contrast compares a critic-enabled organization $o_1$ with one without, $o_0$,
under two snapshots of the rules, $K_1$ with the SLA rule and $K_0$ without:

```math
I = \bigl[Y(o_1, K_1) - Y(o_0, K_1)\bigr] - \bigl[Y(o_1, K_0) - Y(o_0, K_0)\bigr]
```

`interaction` takes one outcome per cell, so it computes the contrast and estimates nothing: a mean,
its uncertainty, or a population claim needs an experiment. A nonzero $I$ says the critic's effect
depends on the rule. A positive $I$ makes the two complements; a rule that makes the critic unnecessary improves the firm by substitution, and its
$I$ is negative.

## The ERP port

`erp/port.py` is a typed port: its ops are answered by `Posted`, `Applied`, `Unapplied`,
`Statement` or `Refused`. One adapter (`erp/odoo.py`) runs over two transports, XML-RPC to Odoo Community in the
pod `just odoo-up` starts, and a scripted Odoo (`erp/scripted.py`) that answers the same calls in
memory.

| clause | what holds |
|---|---|
| a post or a reversal lands once per key | the key is claimed by creating its unique `ir.model.data` row; a draft loaded without the key loses to the claim and is deleted |
| an apply lands once per key, and an unapply once per apply it names | each claims the apply's key in an `ir.model.data` module naming what it records, from one server action that makes or removes the match in the same transaction; an apply whose undo's claim is held is `Refused`, as a post whose memo was reversed is |
| a match is owned by its claims | an apply holds each match it made or found, in a row Odoo deletes with the match; an unapply releases its key's holds and removes a match no other key holds, and says whether it removed it; the last release removes the match whoever made it |
| fence runs on one invoice serialize | each writes the invoice's row first, so Odoo retries the later of two overlapping runs on a snapshot holding the earlier one's claims and holds; three races held open on live Odoo pin it |
| a read lands nothing | `Read` answers what the invoice owes and the entries on its customer's account, as they stand, under any key |
| a refusal is data | `Refused` carries a reason and the values it is about, and nothing lands |
| a key names one move | an op whose key names a move differing in kind, customer, amount or original is `Refused`, and the move stands |
| a fault is unknown | a call whose outcome could not be read raises `Unknown`, and the replay resolves it |

On Odoo Community each op is one of the accounting moves a bookkeeper would make by hand:

| op | on Odoo |
|---|---|
| `PostMemo` | a customer credit note (`out_refund`): loaded as a draft carrying its key, the key claimed, then posted |
| `Reverse` | a move of the mirrored type naming the original in `reversed_entry_id`, posted the same way |
| `Apply` | a partial reconcile (`account.partial.reconcile`) of the payment or the memo against the invoice, made in the fence with its claim |
| `Unapply` | the removal of that partial reconcile, in the fence, when no other key holds it |
| `Read` | the invoice's residual and the entries on its customer's account |

Two rounds of one case can meet on one match: an earlier round's late unapply and a later round's
apply that adopted the match. The match is owned by its claims ([ADR-0027](../../docs/adr/0027-how-the-firm-settles.md) §2), so an unapply
releases only its own key's hold. `formal/quint/erp_claim.qnt` checks that protocol over every
interleaving of two attempts in each of two rounds, reaching every state of the model within its
30-step bound: the books hold the decision once settled, a live claim has its match, no round opens before the one before it ended, and a case
is credited once. It assumes an attempt whose lease expired writes no checkpoint, and that one
landing is one whole fence run, which the fence's serialization per invoice makes true. Exactly-once
is per receiver: it rests on Odoo's unique keys and the fence, and another ERP needs its own
protocol.

## The controls the tests check

| control | what holds | pin |
|---|---|---|
| crash-safe settlement | a settlement posts one memo and applies it and the payment once, so the invoice owes the gap less the credit: at every durable crash point on both engines against the scripted ERP; through adapter faults around each write and in an unbroken durable run against live Odoo | `tests/test_agentfirm_saga.py`, `tests/test_agentfirm_controls.py`, `tests/test_agentfirm_erp_port.py` |
| evidence doesn't move money | the firm's committed effects do not read the notes and tickets, over generated variants of them | `tests/test_agentfirm_controls.py` |
| a review acts through its answer | a critique changes the run at its own result and nowhere else; an uncited one posts nothing | `tests/test_agentfirm_controls.py`, `tests/test_agentfirm_resolution.py` |
| deduction review | a critic finds the $12,000 entitlement in Bob's contract under the $30,000 his company deducted, and its run replays, against the scenario it reviewed, without asking a model | `tests/test_agentfirm_engage.py` pins the program; `tests/test_agentfirm_paper_review.py` replays the three haiku runs `src/examples/agentfirm/deduction_review.py` banked from a live model, each finding the entitlement |
| separation of duties | an approval by the proposer does not count, and the claim parks again | `tests/test_agentfirm_controls.py` |
| an approver holds the role | a decision counts only from an approver the host's approver set holds; any other decision, approval or rejection, parks the claim again, naming its approver, and a replay walks the same decisions. The set is a `Set` of approvers and must answer a replay as it answered the run. Every decision takes one of the gate's passes, so a run an outsider answers past the pass bound fails, posting nothing | `tests/test_agentfirm_controls.py` |
| approved as asked and planned | a resume deriving other terms, or under a plan with a step added, removed or changed, is refused before any leg, and so is a continuation under a changed plan. `formal/quint/plan_license.qnt` checks that every leg sent is the plan the decision named and the claim recorded, across two workers, two rounds and a deploy at each crash ([concepts/claims](claims.md)) | `tests/test_agentfirm_binding.py` for a round, `tests/test_agentfirm_posting.py` for a credit |
| only an approver denies | another policy's refusal of the credit fails the settlement, and is no rejection | `tests/test_agentfirm_controls.py` |
| approved as proposed | the attempt resumed after the approval replays the recorded proposal and review, and asks no model | `tests/test_agentfirm_controls.py`, `tests/test_agentfirm_resolution.py` |
| rejection unwinds | a rejected notice unapplies the memo and the payment, then reverses the memo, every entry posted and matched | `tests/test_agentfirm_saga.py` |
| each apply once | an apply sent by an attempt whose lease expired lands nothing after the compensation that undid it, for the payment and the memo; each undo names the apply it releases, and an earlier round's undo leaves a match a later round holds. `formal/quint/erp_claim.qnt` checks the protocol over every interleaving of two attempts in each of two rounds; the books hold wherever a first attempt's lease expires and wherever its held op lands, on both engines | `tests/test_agentfirm_stale_apply.py`, `tests/test_agentfirm_erp_port.py` |
| credit within the shortfall | a settlement refuses a credit its payment's shortfall does not absorb, in whole cents from $0 to the shortfall, before anything is claimed or applied; the firm's proposal is held to the same rule | `tests/test_agentfirm_rounds.py`, `tests/test_agentfirm_resolution.py` |
| no step without its undo | a saga whose order cannot be compensated is refused before it runs | `tests/test_agentfirm_saga.py` |
| closed-period reversal handling | a reversal whose period locked posts in the open period | `tests/test_agentfirm_saga.py` |
| no duplicate settlement | a case resolved twice in one round settles once, in sequence or gathered, and a second settlement of the round makes no ERP call, whichever claims first, in every schedule of their ops within two switches and every crash at one; a second credit is superseded and does nothing; a denied or unanswered credit holds no round; a round starts only once the round before it has ended | `tests/test_agentfirm_rounds.py`, `tests/test_agentfirm_settle.py`, `tests/test_agentfirm_saga.py` |
| the books settle | the firm settles the canonical cases in two passes, three when a proposal stops once; a case stopped every time, or denied, stays open beside its settling siblings; a completed case is not credited again, a compensated one settles in the next round, and an unlanded one continues its round | `tests/test_agentfirm_fixpoint.py` |
| twice is once | two runs of the firm, the first converged with every case closed, equal one in the books and the customer's notices: the canonical firm run twice, two runs of one case in every schedule within one switch, and one run crashed at every op | `tests/test_agentfirm_fixpoint.py` |
| admitted case | a run reads the case its manifest admitted, on every attempt and every replay | `tests/test_agentfirm_assembly.py` |
| knowledge snapshot | an old run replays after the head advances; a no-op delta briefs byte for byte; two adopters leave one row; a mismatched snapshot is refused; hypothetical arms in books of their own leave the canonical round alone | `tests/test_agentfirm_knowledge.py` |
| factors | model calls match the world's, short only by a crash's lost record; each approver is named from the ledger alone; the models' decision and the books are scored apart, so a wrong decision the contract capped scores wrong in the first and right in the second; a run through the operating functions, spawned under the v1 contract, spends what its tape recorded | `tests/test_agentfirm_factors.py`, `tests/test_agentfirm_gaps.py` |
| interaction test | the instrument measures no interaction in a null or additive world, flips with its labels, refuses a missing outcome, and reads an interaction off the decision that the books, capped by the contract, do not show | `tests/test_agentfirm_interaction.py` |

The port's own suite, `tests/test_agentfirm_erp_port.py`, faults every call each op makes, before
it and after it committed, and explores every schedule of two overlapping attempts of one op under
one key with at most three switches (`tests/_turns.py`). `just odoo-test` runs the live arms.

## What it does not show

| | why |
|---|---|
| another vendor | QuickBooks and Xero keep keys for a limited time; the port's contract assumes the ERP keeps them |
| a gathered park waking on any branch | a gathered park exposes its lowest branch's request alone, so the first approved proposal the run resumes owns a round; no engine wakes a gathered park on any branch's request |
| the firm improving its own knowledge | an adoption is made by hand; `evolve`, and the complementarity of agent labor and organizational knowledge it would test, are not built. The interaction test runs on scripted worlds, which tests the instrument and nothing about the firm |
