# Case study: clearing an unfinished posting

The agent firm's settlement can fail partway through posting a credit, and leave the posting open.
This page describes a procedure for closing it, called clearing, and shows how the Quint models and
the Lean proofs of that procedure support one another. The procedure is designed and not yet written
as code. Quint models what a clearing may record
([`clearing_books.qnt`](../quint/clearing_books.qnt)) and who may approve it
([`clearing_authority.qnt`](../quint/clearing_authority.qnt)), and Lean proves general theorems from
facts those models check ([`Clearing.lean`](../lean/AgentFirm/Clearing.lean)).

## A posting left open

The firm posts a service credit in two steps at the ERP: it posts a credit memo, and applies the
memo to the invoice. When the ERP refuses the application, the settlement reverses the memo, records
that this attempt at posting ended compensated, and may post again. Each such attempt is a
generation of the posting. When the ERP refuses the reversal as well, the settlement fails
(`saga.UndoRejected`) and the generation has no recorded ending. Later attempts find the generation
held, and stop.

Accountants have a remedy. Someone with the authority examines what the books hold, corrects them if
need be, and closes the item. They call it clearing, and it is the keystone of the firm's
coordination and its accountability.

**Coordination.** When a clearing begins, the settlement may have failed, its worker may have died,
or it may be slow. The record looks the same in each case. Calls the settlement has sent may reach
the ERP late, or twice, or after a clerk has changed the memo.

**Accountability.** The approval that the settlement acted under covered the posting and its
reversal. Recording any other ending takes a principal with the authority to clear: a person, an
agent under a mandate, or another system, other than the one who proposed the credit. A principal
who cannot rule escalates the request. "The buck stops here", said the sign on Truman's desk, and a
well-defined escalation ends with someone who can say so.

The principal rules on which ending to record, and the ERP supplies the evidence for it. The
clearing records the ending when the two agree:

```mermaid
sequenceDiagram
    participant S as settlement
    participant L as ledger
    participant E as ERP
    participant C as clearing
    participant P as principal
    S->>L: claim the generation
    S->>E: post the memo
    E-->>S: posted
    S->>E: apply it
    E-->>S: refused
    S->>E: reverse it
    E-->>S: refused
    Note over S,L: the settlement fails, its generation open
    C->>P: may "compensated" be recorded?
    P-->>C: approved
    C->>E: examine the reversal's key
    E-->>C: held void, so no reversal lands late
    C->>E: examine the memo's key
    E-->>C: the memo, and every correction to it
    alt canceled net of its corrections, and unmatched
        C->>L: record compensated
    else any other state
        Note over C,L: the generation stays open until the books are corrected
    end
```

## Events the models represent

The settlement, the ERP, the clerk, and the principals act independently, and each event below can
fall between any two others. TLC, the model checker, explores every order of them within the bounds
of a model.

| event | consequence |
|---|---|
| the network delivers a call late, or delivers it twice | a post can land after the settlement has recorded that it was refused |
| a post or a reversal claims its key with a draft, and posts the draft in a second step | a worker that dies in between leaves a draft, which a late delivery can post |
| the adapter checks that a memo is unmatched when its reversal first arrives, and skips that check when it retries the reversal's draft | a clerk can match the memo in between |
| a clerk matches, unmatches, or reverses a memo, or reverses its reversal | whether the credit stands depends on all the corrections together |
| a clerk resets a memo to a draft, edits it, posts it, or deletes it | the entry under the key can differ from the one approved |
| a worker dies, or a clearing stops partway | the calls it made remain in effect |
| a principal escalates a request, or the firm changes its limits | a credit admitted under one limit can exceed every limit in force later |

How faithfully the models represent the adapter was judged by reading each action against its code,
and by running the adapter on the scripted Odoo.

## Invariants as hypotheses

A Quint invariant states a fact about every reachable state of a model, and TLC checks it over a
finite instance. A Lean theorem takes the same fact as a hypothesis and proves a conclusion for
instances of any size. The fact has the same name in both, so a reader can look up, for each
hypothesis of a theorem, the invariant that checks it.

```mermaid
flowchart LR
    subgraph quint [Quint]
        A[actions of the model] --> I["invariant, checked in<br/>every reachable state"]
        T["rejected design"] -. breaks .-> I
    end
    subgraph lean [Lean]
        H["hypothesis"] --> C["theorem"]
        X["counterexample with the<br/>hypothesis removed"] -.-> H
    end
    I == same name ==> H
```

### At most one credit across generations

A new generation posts the credit again after an earlier one has ended compensated, and the customer
should be credited at most once in all. TLC checks this of two generations. Lean proves it of any
number, from five facts about each generation.

Quint states the facts over its own state. `GENS` is the set of generations. Of each
generation, `pc` is where its settlement has reached, `ending` is the ending recorded, and `memo` is
its memo, of which `net` is the number of credits it leaves on the account:

```
def opens(g: int): bool =
  if (GENS.contains(g - 1)) ending.get(g - 1) == "compensated" else true

invariant startsAfterCompensated: bool =
  GENS.forall(g => pc.get(g) != "idle" implies opens(g))
invariant compensatedIsOff: bool =
  GENS.forall(g => ending.get(g) == "compensated" implies net(memo.get(g)) == 0)
invariant unstartedIsOff: bool =
  GENS.forall(g => pc.get(g) == "idle" implies net(memo.get(g)) == 0)
invariant compensatedStarted: bool =
  GENS.forall(g => ending.get(g) == "compensated" implies pc.get(g) != "idle")
invariant atMostOne: bool = GENS.forall(g => net(memo.get(g)) <= 1)
```

In Lean the same five facts are the fields of a structure, and the theorem holds of any structure
that has them. A Quint state gives such a structure by reading `started g` as `pc.get(g) != "idle"`,
`compensated g` as `ending.get(g) == "compensated"`, and `net g` as `net(memo.get(g))`:

```lean
structure Generations where
  started : ℕ → Prop
  compensated : ℕ → Prop
  net : ℕ → ℤ
  startsAfterCompensated : ∀ g, started (g + 1) → compensated g
  compensatedStarted : ∀ g, compensated g → started g
  compensatedIsOff : ∀ g, compensated g → net g = 0
  unstartedIsOff : ∀ g, ¬ started g → net g = 0
  atMostOne : ∀ g, net g ≤ 1

variable (p : Generations)

theorem Generations.creditedOnce (n : ℕ) : ∑ g ∈ Finset.range n, p.net g ≤ 1
```

The proof supposes that two generations each leave a credit, and reaches a contradiction. Each fact
supports one step of it, and the right-hand column gives a design that Quint shows to break the
fact:

| step of the proof | fact | a design that breaks the fact |
|---|---|---|
| both generations have started | `unstartedIsOff` | (holds by construction: a settlement sends its first call when it starts) |
| every generation before the later one ended compensated | `startsAfterCompensated` | `waits: false`: a generation starts beside an open one |
| and each of those had itself started, so the step above repeats down to the first | `compensatedStarted` | `onStarted: false`: a clearing closes a generation that has yet to start |
| so the earlier of the two leaves no credit, a contradiction | `compensatedIsOff` | `reads: false`: a clearing takes the principal's word for what the ERP holds |
| the one generation that leaves a credit leaves at most one | `atMostOne` | a reversal may be reversed twice |

The two tools agree about `startsAfterCompensated`. With the field removed, Lean's
`no_wait_credits_twice` gives two generations that each leave a credit and satisfy the other four
facts. With the rule removed from the model, TLC finds a run that credits the customer twice.

#### From two generations to many

The theorem is about a single state. Applying it to a posting with many generations takes four
further steps. TLC checks the first, Lean proves the second, and the third and fourth are argued
here:

1. **TLC checks one generation.** The instance `clearing_one` has 34,845 states. It checks every fact
   except `startsAfterCompensated`, which concerns a pair of generations. The instance `clearing_two`
   has 3,541,890 states, and checks that fact and the conclusion, `creditedOnce`.
2. **Lean carries a fact about one generation to each of many.** Suppose that every step of a system
   either moves one part of it by a step that the part could take alone, or leaves that part
   unchanged. Then a property of the part's reachable states holds of the part within the system:

   ```lean
   theorem holds_of_part (π : σ → τ)
       (moves : ∀ {s t}, step s t → own (π s) (π t) ∨ π s = π t) {P : τ → Prop} {init : σ}
       (checked : ∀ t, ReflTransGen own (π init) t → P t) {s : σ}
       (h : ReflTransGen step init s) : P (π s)
   ```

   TLC's result has the form of `checked`, since TLC examines reachable states, and the theorem asks
   no more than that. A step need only keep the five facts in states that can be reached. A state
   with a compensated generation and a post still in flight satisfies all five, and landing the post
   breaks one. The model's settlement retires the post's key before it records, so that state is
   unreachable.
3. **The models fit the theorem.** Add to the state a count of each generation's clearings and
   corrections. The part `π` for a generation consists of its memo, calls, place, ending, and
   counts, and reads a clearing of another generation as no clearing. An action of another
   generation leaves all of this unchanged. Where generations share something, `clearing_one` allows
   at least as many runs as the part has: waiting for another generation's clearing only delays an
   action, the counts stay within the shared bounds, and a start in `clearing_one` waits for nothing.
4. **`startsAfterCompensated` holds of every consecutive pair.** A generation starts only when the
   one before it has ended compensated, and a recorded ending is never changed.

The result covers any number of generations, with at most two clearings and two clerk's corrections
in all.

### Escalation to a principal who may rule

A request to clear (`ask`, in the models) is held by one principal at a time. Let `up(p)` be the
principal who holds it after `p` escalates. The buck stops at a principal with `up(p) = p`, a fixed
point of escalation. A request can be ruled on when escalation reaches a fixed point and the
principal there may rule.

Quint's authority model has the credit's proposer, two approvers, and limits that the firm may change.
It defines `up` and `mayRule` and checks three facts of them:

```
invariant climbs: bool = PRINCIPALS.union(Set("nobody")).forall(p => {
  val q = up(p, amount, topLimit)
  q != p implies rank(p) < rank(q)
})
invariant covers: bool = PRINCIPALS.forall(p =>
  up(p, amount, topLimit) == p implies mayRule(p, amount, topLimit))
invariant keeps: bool = changes == 0 implies
  PRINCIPALS.forall(p => PRINCIPALS.contains(up(p, amount, topLimit)))
```

Lean takes the three as hypotheses, for any finite set of principals. Before any limit has changed,
`keeps` supplies the hypothesis of that name. A request keeps the limits it was made under, so a
single `up` applies to it throughout.

```lean
theorem buck_stops [Finite α] (up : α → α) (rank : α → ℕ)
    (climbs : ∀ a, up a ≠ a → rank a < rank (up a)) {principal mayRule : α → Prop}
    (keeps : ∀ a, principal a → principal (up a))
    (covers : ∀ a, principal a → up a = a → mayRule a) {a : α} (h : principal a) :
    ∃ n, up (up^[n] a) = up^[n] a ∧ principal (up^[n] a) ∧ mayRule (up^[n] a)
```

Each escalation climbs in rank, and a finite set has only so many ranks to climb, so escalation ends
(`escalation_ends`). `keeps` then says that the request is still with a principal, and `covers` that
this principal may rule. Each hypothesis excludes one way for a request to go unanswered:

| hypothesis | without it | in Lean | a design that breaks it in Quint |
|---|---|---|---|
| `climbs` | the request circulates | `circulates`: two principals who escalate to each other have no fixed point | `acyclic: false`: the top approver escalates down |
| `keeps` | the request can reach nobody | `ruled_or_unheld`: it ends with a principal who may rule, or with nobody | `topCovers: false`: the top approver's limit is below the credit |
| `covers` | it can rest with a principal who may not rule | | `yields: false`: the top approver keeps a request over its limit |

The theorem says where escalation leads, and a request gets there when principals act on it. Quint
states their acting as fairness: if a holder that can rule or escalate eventually does one of them,
every request ends (`everyAskEnds`).

#### Requests that reach nobody

A firm's configuration cannot anticipate everything, and a request can reach nobody. Suppose the
firm admits and clears credits up to 100, and later lowers both limits to 10. Each configuration
satisfies the hypotheses of `buck_stops`, and a credit of 100 that was admitted under the first and
needs clearing under the second has no one to clear it.

Nobody is a fixed point of `up` as well (`nobody_is_fixed`), and the models treat reaching it as an
error to be recorded:

| period | what the models establish |
|---|---|
| while no limit has changed | every request reaches a principal who may rule (`noAskReachesNobody`) |
| after a limit has changed | a request reaches a principal who may rule, or nobody (`ruled_or_unheld`) |
| once a request has reached nobody | the ledger records it (`neverLostSilently`), and the generation stays open |
| once a limit allows it | a later request can be approved (`reachedApprovedAfterNobody`) |

### Books and authority as separate models

What a clearing may record depends on the ERP, and who may approve it depends on principals and
limits. The books model therefore lets a principal approve or reject any request at any time. Every
run that escalation permits is among those it explores, so its invariants hold whatever the rule of
authority. The authority model, freed of the ERP, has 167 states.

The books model has a clearing examine the ERP after it has been approved. In the code, the gate on
the clearing's ledger row will enforce that order.

### Questions suited to each tool

| question | Quint | Lean |
|---|---|---|
| can a late call undo a recorded ending? | explores every order of events within its bounds | |
| do all generations together leave at most one credit? | checks two generations | proves it of any number with the five facts |
| does escalation reach a principal who may rule? | checks the three hypotheses of its own `up`, and that requests end | proves it of any finite set with the three hypotheses |
| is a rule necessary? | finds a run that breaks a property when the rule is removed | gives a counterexample when the hypothesis is removed |
| can a given situation arise? | finds a run that reaches it (an observation) | |

Whether the code follows the models is a question for vectors, replayed runs, and tests on both
engines, once the code is written.

Removing a rule can also show that other rules already secure a property. The ledger keeps the first
ending written for a generation. With `firstStands: false` the last one stands instead, and every
property still holds, because the fence and the examination already make a settlement and a clearing
agree. When the fence or the examination is removed as well, `endingStands` breaks. Similarly, an
examination may post an unchanged draft (`postsNothing: false`) with every property kept. Comparing
the entry with the approved one is what protects the books.

An observation exhibits a run. `reachedReposted` asks for a credit posted in generation 1 after
generation 0's reversal was refused and the generation cleared. In the run that TLC finds, the clerk
matches the memo, the settlement's reversal is refused, and the settlement fails. The clerk then
unmatches the memo, and a second delivery of the same reversal cancels it. The clearing, asked for
`compensated`, examines a canceled memo and records that ending. Had the clearing come before the
second delivery, it would have voided the reversal's key, the reversal would have been refused, and
the memo would still stand. In either order, no later delivery of the reversal changes what the
clearing examined.

## A refused post

A post of the memo ends in one of three ways. When it lands, the settlement applies the memo. When
the call raises, the engine retries it under the same key. When the ERP refuses it, an earlier
delivery of the same post may still be on its way, so the settlement retires the memo's key before
it records an ending:

| what `Retire` finds under the key | its answer | what the settlement does next |
|---|---|---|
| nothing | the key is void, and a late post is refused | records compensated |
| a draft of the memo, which it posts | the memo, standing | applies the memo |
| the memo posted, and standing | the memo, standing | applies the memo |
| an entry that a clerk has edited, posted or a draft | a refusal, the entry left as it was | leaves the generation open for a clearing |
| a posted memo that someone has reversed | the memo, reversed | leaves the generation open for a clearing, since the reversal may have been corrected |
| a draft it cannot post, or a claim it cannot read | an exception | retries, and leaves the generation open if its retries run out |

The books model has the first three rows, as a clerk edits or reverses a memo only once its
settlement has ended, and an ERP in the model always answers. The adapter compares a draft and posts
it in two calls, so a draft edited between them is posted, and then refused.

The posting and the round post their memo this way (`ar.posted_memo`). The early-payment discount
does too, and takes a reversed memo for a refused discount, since its key is the invoice's and the
memo may be one an earlier settlement took back. The design
`settlementRetires: false` records compensated after any refusal and leaves the key as it is, and it
breaks `compensatedIsOff` and `creditedOnce`. A delayed post then credits the customer twice:

```mermaid
sequenceDiagram
    participant S as settlement
    participant E as ERP
    participant L as ledger
    S->>E: post the memo (the first attempt's call is held up)
    S->>E: post it again, under the same key
    E-->>S: refused
    Note over E: the key stays unused
    S->>L: generation 0 compensated
    Note over E: the held call lands, and memo 1 stands
    S->>E: generation 1: post the memo, and apply it
    E-->>S: memo 2, applied
    S->>L: generation 1 completed
```

With the retire removed, `posted` run in this order on the scripted Odoo leaves two $12,000 memos for
one credit, on SQLite and on Postgres (`tests/test_agentfirm_refused_post.py`). The write-off also
retires the key of a refused memo, and takes back what it finds rather than keep it (`qtc/collect.py`,
`_cleared`), since its revision is asked and approved again.

## What an examination establishes

A clearing needs to read an entry without changing it. `Retire` posts a draft that it finds, and
reports whether some entry reverses the memo. The design adds an op to the firm's ERP port,
`Examine`, which voids an unused key, and for a used one reports the entry, its matches, its
reversals, and any reversals of those.

The clearing examines the reversal's key first. An unused key is voided, and a key that is void or
whose reversal has posted can land nothing more, so in these cases the clearing goes on to the memo.
A draft can still post and an unreadable claim may hide one, so in these cases the clearing stops
and the generation stays open. Each state of the memo then falls in one row:

| the memo's key and entry | evidence for | if `compensated` was approved | if `completed` was approved |
|---|---|---|---|
| no entry, the key now void | `compensated` | records it | stays open |
| a draft | | stays open | stays open |
| posted, its credit canceled net of every correction, and unmatched | `compensated` | records it | stays open |
| posted, never reversed, and as approved | `completed`, once it is applied | stays open | applies the memo: records the ending if the apply lands or finds the match, and stays open if it is refused |
| posted, in any other state | | stays open | stays open |
| unreadable | | stays open | stays open |

The books model's `examine` makes the same division, apart from the unreadable rows, which the
model's ERP does not produce.

## Assumptions

- A clerk matches a memo at any time before its generation ends, and makes other changes to it once
  the settlement has ended and while no approved clearing of it is under way.
- A credit is counted as one unit, whatever its amount. `completedIsOn` says separately that a
  completed memo is the one approved.
- A reversal is itself reversed at most once. The adapter allows more: reversing one reversal twice,
  under two keys, left $24,000 of net credit for a $12,000 memo on the scripted Odoo.
- A memo matches in full, an approval once given stands, and the posting is the only saga cleared. The
  round's settlement has its own legs, which a clearing would fence and examine one by one.

## Further work

- **An inductive invariant for the books.** It would lift the bounds on clearings and corrections, as
  [`WriteOff.lean`](../lean/AgentFirm/WriteOff.lean) does for the write-off. It would rest on two
  facts: a voided key lands nothing, and a recorded ending determines which keys may still land.
- **Accountability during a handover.** In the model, escalation passes a request at once. The firm's
  obligations use an offer and an acceptance (`qtc/obligation.py`), and the offering office remains
  accountable until the other accepts.
- **Learning from clearings.** Each clearing records why a settlement stopped and what was found. If
  several requests reach nobody, each over a limit that was lowered, the limit is too low for credits
  already admitted. If most clearings find the same clerk's correction, a step of the settlement
  handles that correction badly. The firm adopts rules through a recorded procedure (`knowledge.py`),
  and these records could be its evidence.
