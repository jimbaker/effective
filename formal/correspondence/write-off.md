# A write-off stays accounted for when its collector dies

**Rests on.** *Uses* [`run-induction`](../sketches/run-induction.md)'s `Invariant.along`:
`Reachable.inv` lifts the step lemma `Inv.step` along a run with it. *Reuses*
[`budget-branches`](../sketches/budget-branches.md)'s question, now of collectors that die and
resume, and the idea of a successor that resumes a dead attempt; the model is its own, and a
successor here is not an instance of [`futile-retry`](../sketches/futile-retry.md)'s theorem.

**Claim.** An obligation's collector writes off what an invoice still owes: it claims a
`writing-off` revision on the ledger, posts a credit memo at the ERP (the accounting system),
applies the memo to the invoice, and keeps the write-off only if the invoice then owes nothing;
otherwise it unapplies and reverses the memo and takes the write-off back. Collectors die, a
successor takes up the work, and a dead collector's one step in flight, an ERP call or a ledger
write, may land at any later time. Whatever the number of collectors, deaths, revisions, refusals,
and retries, every reachable state satisfies the properties below. *Quiet* means no collector is
running or could be spawned, the settlement's credit has ended posted or unposted, no discharged
obligation is still owed money, and the head of the revision chain is not `writing-off`.

| property | in words |
|---|---|
| `memosAccounted` | in a quiet state, every memo posted is reversed, or matched in full under a written-off head, or recorded stranded under a breached one, and a retired key posted none |
| `writtenOffHeld` | a written-off head's memo stands, applied |
| `writeOffsRecorded` | a write-off is kept only on a statement owing nothing, and in a quiet state a debt a memo forgave is not recorded as discharged |
| `approvedWriteOffs` | a write-off is claimed only on the revision a person approved, or held again by a successor under the same keys |
| `nothingAfterWriteOff` | no credit lands on a written-off obligation |

Lean proves `writtenOffHeld` of every reachable state; the Quint model states it of quiet states
only.

**Example.** Collector 1 is approved to write off 18,000 dollars, claims revision $w$, posts memo
$M$ under $w$'s key, sends the apply of $M$, and dies with that apply in flight. Collector 2 reads
the head, $w$, a write-off it did not start. It lands a revision of its own on $w$, then retires
$w$'s memo key at the ERP, which answers that $M$ was posted under it; it unapplies $M$, which
marks the apply's key undone even though no apply has landed, reverses $M$, records what is still
owed, and asks for approval again. Collector 1's apply then lands, finds its key undone, and
changes nothing. A dead collector's late ledger write is a separate trace: it was writing on $w$,
the head has moved to collector 2's revision, and it lands nothing.

**Statement.** The model is a transition system whose state holds the ledger's chain of
revisions, the ERP's memo and match per key, each collector's stage, and the settlement's credit.
Its steps are each collector's action (`Act`), the environment's (`Env`: a death, a spawn, the
settlement, a payment, a chargeback), and the two ends of a death: a dead collector's step in
flight lands late (`late`) or is lost (`lost`). The theorems:

$$
\mathit{Init}(s_0) \implies \mathit{Inv}(s_0)
\qquad
\mathit{Inv}(s) \wedge s \to s' \implies \mathit{Inv}(s')
\qquad
s \in \mathit{Reach} \implies \mathit{Inv}(s)
$$

(`Inv.init`, `Inv.step`, `Reachable.inv`). From $\mathit{Inv}$ follow `writtenOffHeld`,
`writeOffsRecorded`, `approvedWriteOffs`, and `nothingAfterWriteOff` in every reachable state, and
`memosAccounted` in every reachable quiet state. The collectors are any type $\iota$, so the
theorems are for any number of them; the bounds on deaths, refusals, and retries are parameters
with no fixed value.

**Proof.** The properties are not inductive alone, and the proof strengthens them to an invariant
$\mathit{Inv}$ whose clauses are each a definition of their own. Three clauses carry the safety
argument, about one memo key and the head of the chain:

| clause | says |
|---|---|
| `AppliedPosted` | a match stands only under a memo that stands |
| `PostedHead` | a memo stands only under the head's key, with the head writing-off, written-off, or breached |
| `WrittenOffHead` | under a written-off head the memo is matched in full and nothing is owed |

The rest make those three inductive. A breached head is either a refused write-off's, keyed by no
write-off, or a stranded one's; `ZeroUnused` says that no memo is sent under that empty key. One case shows how. Consider a state in which a memo is
posted and applied, and a collector's next step is to reverse it. That state satisfies
`AppliedPosted`, since the memo stands. Reversing it would leave a match standing under a memo
that no longer stands, breaking `AppliedPosted`. So `AppliedPosted` alone is not inductive. No run
reaches that state, because a collector unapplies before it reverses, and the clause
`ReverseAfterUnapply` says so: a collector about to reverse a memo has its apply's key undone.
With that clause in the invariant, the reverse step preserves `AppliedPosted`, and the lemma
`AppliedPosted.act` takes exactly the two clauses as hypotheses. The other strengthening clauses
say what each collector's stage implies about the revision it holds: each collector past its
claim holds a `writing-off` revision of its own, keyed as its ERP steps are (`Holds`,
`HoldsApart`); the collector that claimed a key holds that key's first revision, so while that
revision is the head no other collector sends a step under the key (`ClaimerKey`); a collector
closes only over a key reversed or retired (`MemoGone`).

$\mathit{Inv}.\mathsf{step}$ is case analysis on the step, and each clause's preservation is a
lemma whose hypotheses name the clauses it uses, so the lemmas' signatures are the dependency
graph of the induction. Two modeling choices keep the proof small:

- *A late step reuses the live step's proof.* A dead collector's step in flight is modeled as that
  collector's own action taken late, after which the collector halts. So the `late` case is the
  action's preservation proof (`Inv.act`) followed by halting (`Inv.halt`), and the `lost` case is
  halting alone. Halting only takes a collector out of the stages the clauses speak of.
- *The ledger serializes writers.* A revision lands only on the head it follows, as
  `claim_ledger` makes it, so of two collectors writing at once one lands and the other reads the
  head again. A successor's own revision on a dead collector's head is what makes the dead
  collector's late revision miss.

**Lean and Quint together.** `formal/quint/write_off.qnt` models the same system, with
four collectors, bounded deaths, refusals, and retries, and each design rule a boolean. The two
cover each other's gaps:

- *Lean generalizes the instance.* TLC checks the model's `safe` with one death; Lean proves the
  properties for any number. `WriteOff.lean`'s module docstring
  maps the Quint model's state to Lean's, and under that map, with every design rule on, Lean's
  `Step` admits every step the Quint model takes and some more: a late unapply may be refused, and
  a dead collector's late step may update its own fields. What Lean proves of every run therefore
  holds of every run of the Quint model. The map is justified by reading the two models side by
  side, not by a mechanized refinement proof, and it transfers safety properties only.
- *Quint checks part of the translation.* Twelve of the invariant's clauses, and the bound's
  `Lone`, are written again in the Quint model's vocabulary (`leanInv`), and the gate's check is `safeAndInv`: TLC confirms
  that those clauses hold of every state the bounded instance reaches. A clause mistranslated into
  something false there fails with a trace; a clause mistranslated into something weaker passes,
  so the check catches some translation errors, not all.
- *Quint reaches each situation the invariant must survive.* On the instance with up to two deaths,
  the observations `reachedLate` and
  `reachedLateLedger` (a dead collector's ERP call, or ledger write, lands late), `reachedTookBack`
  (a successor finds a memo another collector left), and the others are each reached. `safeAndInv` has
  entries of its own, with one death and with none, and no check explores two deaths whole.
- *Quint shows each rule is needed.* The teeth switch off one design rule each, such as
  `takeBack` (a successor takes back another's write-off rather than resuming it) or `retireKey`
  (it retires an unused key so a late memo cannot post under it), and each must break a property.
- *Lean bounds the chain.* `head_le` (`formal/lean/AgentFirm/WriteOffBound.lean`) bounds the revisions
  a run lands by `17 + 7 * maxCrashes + 2 * maxRefusals`, whatever the number of collectors and
  retries, and the Quint instances with a death take that for their chain's room. Its measure adds what the collectors
  may land from the head as it stands, what the settlement's own write may add, the dead collectors'
  steps in flight, and what each death, refusal, and change of what the invoice owes may add to those;
  each step lowers the sum by at least the revisions it lands. It needs a collector to watch its
  episode, and none to be spawned while one of its episode runs. The tooth `watchEpisode` breaks the
  bound, and `spawnsAlone` breaks the fact it rests on, that one collector of an episode runs at a time
  (`lone`). TLC checks the bound of one instance with a death (`withinBound`), whose
  longest chain lands 11 revisions of the 26, and a tighter one, 8 for Lean's 19, with none.
- *Quint checks what Lean does not.* `liveness`, that a credit's settlement ends under weak
  fairness of the settlement's steps taken together (`settlementStep`), is checked only by TLC, on the
  instance with one death.

**Anchors.** `formal/lean/AgentFirm/WriteOff.lean`: `Step`, `Init`, `Reachable`, `Quiet`, `Inv`,
`Inv.init`, `Inv.step`, `Reachable.inv`, `AppliedPosted.act`, `a_writeOff_is_reachable`, and the
five property theorems. `formal/lean/AgentFirm/WriteOffBound.lean`: `Start`, `Measure.step`, `head_le`,
and `room_left`.
`formal/quint/write_off.qnt`: `safe`, `leanInv`, `safeAndInv`, `liveness`, the witnesses, and the
teeth in `scripts/formal_checks.sh`.

**Code.** `src/examples/agentfirm/qtc/collect.py`: `_written_off` claims and posts the write-off;
`_taken_back` takes back a write-off another collector left, and `_retired` retires its key. The
revision chain's claims are `qtc/obligation.py`'s `written`.

**Tests.** `tests/test_agentfirm_collect.py`:
`test_a_successor_takes_back_a_dead_collectors_write_off_and_its_late_call_lands_nothing` captures
a dead collector's ERP call, lets the successor take the write-off back, then performs the captured
call and checks it lands nothing;
`test_a_collector_past_its_lease_lands_nothing_over_its_successors_take_back` holds a collector's
ledger write on a thread while its lease expires and a successor takes over.

**Assumptions.** Each enters the proof at a named place, listed in `WriteOff.lean`'s module
docstring. Among them:
- the settlement's credit is strictly positive (`Params.credit_pos`): a zero credit could land on a
  written-off obligation owing zero;
- a revision lands only on the head it follows (the ledger's claim);
- the ERP lands each memo, apply, unapply, and reverse at most once per key;
- each approval, ledger read or write, and ERP call is one atomic step;
- no chargeback while a keep is in flight or after one landed.

**What the models take in of the approver and the offer.** An approver may refuse, which breaches the
revision asked of (`Act.denyLands`). The ERP may refuse a memo of its own accord, and the collector then
retires the key before it closes (`Act.memoDeclined`, as `_cleared` does). The settlement may leave an
open revision as it is, which stands for an obligation offered to another office
(`Env.settleOffered`).

**Code mutants.** No run of either model is replayed. A code form of each design rule fails
the firm's tests:
- `claimOnHead`: `test_a_write_off_lands_only_on_the_revision_approved`;
- `settlementYields`: `test_the_settlement_records_nothing_over_a_write_off_in_flight`, where the mutant
  also goes around the obligation's own refusal to move a `writing-off` revision;
- `takeBack`: `test_a_successor_takes_back_a_dead_collectors_write_off_and_its_late_call_lands_nothing`;
- `retireKey`: `test_a_post_and_the_retire_of_its_key_agree_in_every_schedule`;
- `keepOnResidual`: `test_a_collector_crashed_at_a_write_off_op_resumes_its_own_write_off`;
- `keepOnStatement`:
  `test_a_write_off_whose_statement_still_owes_is_taken_back_though_its_memo_is_spent`, on both engines;
- `watchEpisode`: `test_a_collector_of_an_earlier_episode_stops_once_the_obligation_reopens`;
- `reclaimFirst`:
  `test_a_dead_collectors_late_keep_lands_nothing_over_the_take_back_of_its_memo`, on both engines;
- the approver's refusal: `test_a_refused_write_off_breaches_against_the_office_that_held_it`;
- a refused memo's key retired: `test_a_refused_memo_leaves_no_key_for_its_expired_attempt_to_post_under`;
- an offered obligation left alone:
  `test_a_credit_posted_while_the_obligation_is_offered_is_left_out_of_its_write_off`.

**Exclusions.**
- The engine's retry of a collector that crashed, which replays its record and goes on under its own
  keys: here a crash ends a collector.
- The bound is not tight: with one death and one refusal it is 26, and TLC's longest chain lands 11.
- The bound assumes that no collector is spawned while one of its episode runs. The code can break that:
  a settlement that spawns a collector and ends before recording it leaves the claim to be taken over,
  and the takeover spawns another beside it (`settle.py`, `_abandoned`). The bound does not cover that
  run, where each collector is bounded by its own watch budget (`Supervision.watches`); the safety
  properties do, under any rule for spawning.
- Liveness is checked by TLC on the instance with one death only.
- The model lets a dead collector's ledger write land late. Both engines refuse a superseded attempt's
  append, holding the check through the write (`src/effective/ledger.py`), so this is a run the code does
  not have, and the rules hold without that fence.
- The settlement's credit, compensated, whose undo the ERP rejects: its task fails with the generation
  open (`saga.UndoRejected`), where the model's refused credit can be tried again.
- The correspondence between the model's steps and `collect.py` is by naming and by the tests
  above, not proved.

**Totality.** The model is a relation: in a state, any enabled step may be taken, and a quiet
state may stutter. Its safety is about every reachable state, so it says something only if the
states it speaks of are reached: that is non-vacuity, not totality. The Quint observations
(`reachedLate`, among others) show TLC reaches them in the bounded model. In Lean,
`a_writeOff_is_reachable` runs one collector from a start state to a written-off head with its
memo posted, for one choice of parameters.

**Leads to.** The firm's other shared resource is a cap that claims draw on together:
[`cap-maximum`](../sketches/cap-maximum.md). The gaps that remain are the coverage map's open cells
([in `coverage.md`](../coverage.md#coverage-by-operation)): a standalone semantics for
`SleepUntil`, models for `StoreArtifact` and `Respawn`, Lean models for what only Quint covers
(a race's flag and crash, a `gather`'s interleavings).
