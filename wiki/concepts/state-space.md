# Reducing a model check's states

TLC enumerates every state an instance reaches, and each independent choice in a model multiplies
them. This page says, of each of Effective's larger models, what it would cost to enumerate whole,
what stands in place of the enumeration, and what that rests on: a theorem Lean proves, a fact TLC
checks, or an argument. [`formal/quint/README.md`](../../formal/quint/README.md) says what each model
means.

The counts are of distinct reachable states. Those of checks in the gate were measured on 2026-11-29 at
`49c3e68`, and `just formal-verify` prints the count of each entry it explores whole. A count of a model
or a check no longer in the tree is marked; the write-off's is from 2026-11-28, and the others from
2026-11-29. A ratio is the count of the whole over the count of the part, rounded.

## What was enumerated, and what stands for it

| the subject | enumerated whole | enumerated now | what carries the rest |
|---|---|---|---|
| a write-off across its collectors' deaths | 141,738,662 (two deaths, a check no longer run) | 3,232,864 (one death) | Lean: safety for any number of deaths, and a bound on the chain |
| a clearing over two generations, with who may approve it | 46,681,216 (a model no longer in the tree) | 3,541,890, 34,845, and 167 | Lean: any number of generations, and where escalation ends |
| a race, its choice, and its stops | 23,763,344 (a model no longer in the tree) | 159,260 and 135,661 | a split, argued; TLC checks the fact it rests on |

### The write-off

| what stands for the two-death enumeration | by |
|---|---|
| every step keeps an invariant, `Inv`, for any number of collectors, deaths, and revisions (`Inv.step`, `Reachable.inv`). `writtenOffHeld`, `writeOffsRecorded`, `approvedWriteOffs`, and `nothingAfterWriteOff` follow in every reachable state, and `memosAccounted` in a quiet one | Lean, [`WriteOff.lean`](../../formal/lean/AgentFirm/WriteOff.lean) |
| a run lands at most `17 + 7 * maxCrashes + 2 * maxRefusals` revisions after the first (`head_le`), so a chain with room for more never drops a write | Lean, [`WriteOffBound.lean`](../../formal/lean/AgentFirm/WriteOffBound.lean), under `Start` |
| `safe`, twelve of `Inv`'s clauses, and the bound's `lone`, of one death (`safeAndInv`) | TLC, on `write_off_one` |
| under a stated map of the states, Lean's model takes every step the Quint model takes, and some more | argued, by reading the two; a clause that a reached state of the instance makes false fails in TLC, and one translated too weakly passes |

`Inv` is what makes the second death cheap. A dead collector's late step is its own step, taken late, so
a death adds no case to that proof, where in TLC the second death multiplied the states by 44. What `Inv`
left for enumeration was `withinBound`, that no run fills the model's chain; `head_le` is the proof of it,
and the instances with a death take its number as `BOUND`, with room for one more.

`Start` is what the bound asks: a collector stops when the head is another episode's, none is spawned while
one of its episode runs, at most one reads at the start, the invoice is above zero, and the chargeback is
not negative. The code can break the second (`settle._abandoned`), and `Inv` needs none of them.

### The clearing

| what stands for the enumeration of two generations and the authority together | by |
|---|---|
| the net credits of any finite number of generations come to at most one, given five facts of them (`Generations.creditedOnce`) | Lean, [`Clearing.lean`](../../formal/lean/AgentFirm/Clearing.lean) |
| the five facts, under their names: `compensatedStarted`, `compensatedIsOff`, `unstartedIsOff`, and `atMostOne` are of one generation, and `startsAfterCompensated` is of two | TLC, on `clearing_one` (34,845 states) and `clearing_two` (3,541,890) |
| what TLC finds of one generation's reachable states holds of that generation within a system of many (`run_of_part`, `holds_of_part`) | Lean, where each step of the system is, in that part, a step the part could take alone, or leaves it as it was |
| that the books are such a system | argued, with at most two clearings and two corrections by a clerk in all |
| repeated escalation reaches a principal who may rule, or nobody (`buck_stops`, `ruled_or_unheld`), over finitely many holders and for an escalation that meets their premises | Lean |
| those premises, `climbs` and `covers`, and `keeps` before any limit changes; and that a request ends, under fairness | TLC, on `clearing_authority` (167 states) |
| that no property of the books reads who approved, so the books' model leaves it free | argued |

The five facts are what divide the work: four of them need one generation. The second, which multiplies
the states by 102, is what gives `startsAfterCompensated` something to say, and `clearing_two` checks the
conclusion, `creditedOnce`, and the other properties of the books with it. `clearing_one` also leaves out a record
that only the observations read; `clearing_seen` keeps it, and has 62,386 states. The
[case study](../../formal/case-studies/clearing.md) gives these in full.

### The race

| what stands for the race enumerated whole | by |
|---|---|
| a saved choice's winners have ended (`exactlyWanted`, a conjunct of `safe`) | TLC, on `race_choice.qnt` |
| what a race does to its losers, whatever choice of branches that ended is saved | TLC, on `race_stop.qnt` |
| each run of the race, with the steps a half does not see left out, is a run of that half | argued, by the table below |
| the race returns: each half's `liveness` is TLC's, and the two together are the race's | argued in [`formal/quint/README.md`](../../formal/quint/README.md) |

| a step of the whole race | in `race_choice.qnt` | in `race_stop.qnt` |
|---|---|---|
| a branch's admission, its row, its stop | left out | the same |
| a checkpoint, not the branch's last | left out | the same |
| a branch's last checkpoint | `end` | the same |
| the parent's first read, or one that decides | `wake` | `propose` |
| a later read that decides nothing | `wake` | left out |
| the save | `save` | `save` |
| the flag, the nested race's choice, the barrier | left out | the same |
| a tick of the clock | `tick` | left out |
| a crash | `crash` | `crash` |

No theorem carries this reduction. What caused it is that the properties of a race's losers do not read why
a choice was made: none names both a batch and an admission. `race_stop.qnt` therefore leaves out the
batches, the outcomes, and the clock, and takes any choice the other half could save.
[`Choice.lean`](../../formal/lean/Effective/Choice.lean) proves the choosing rule, under each theorem's
premises, beside it. Five of its names are invariants of `race_choice.qnt` too, of a saved choice rather
than of one call; the [correspondence page](../../formal/correspondence/race-choice.md) sets the two side by
side.

Fixing one part of the whole race at a time, of 23,763,344:

| the part fixed | states | ratio |
|---|---|---|
| two branches for three | 464,116 | 51 |
| no crash | 1,139,376 | 21 |
| one set of outcomes for eight | 2,826,406 and 2,925,182 | 8 |
| one op per branch for two | 3,337,784 | 7 |
| the clock to 1 for 3 | 5,963,864 | 4 |
| no nested race | 8,548,640 | 3 |

The split keeps every one of these. The table shows what each part costs, and the boundary came from
asking which choices the other properties read.

## What small models take from a theorem

These have not been enumerated larger, so no ratio is claimed. The table tells what each theorem
establishes from the bounds the model chose and the arguments that connect the two.

| model | states | what Lean proves | what it lets the model do, and what is argued |
|---|---|---|---|
| `gather.qnt` | 430 | a recorded op answers its record, whatever else holds (`Step.replay_stable`); the keys one walk places are distinct (`Keys.walk_nodup`) | number its steps in place of naming them, and run no effect for a recorded one; each is an `assume`. That a checkpoint is kept as membership alone rests on the model's workflow, which branches on no step's result |
| `budget_confluence.qnt` | 65 | a run that drains its branches ends with the events, as a multiset, and the final spends that each branch has alone (`Budget.drained_run_eq_alone`), for any branches | check one program, for the order of a branch's events, whether a branch ends by raising, the share's base, and the barrier's fold, which the theorem does not speak of |
| `sla_cap.qnt` | 277 for each of two entitlements | filings folded one at a time credit at most an entitlement that is not negative (`granted_le_entitlement`), and pay at most it when gated or when no claim is negative | nothing about its size: no theorem makes two claimants enough for any number. That successful commits follow the fold is argued; TLC checks `capHolds` of two claimants |
| `cash_ownership.qnt`, `erp_claim.qnt`, `plan_license.qnt` | 10,638, 2,020, and 1,118,069 | along a run, the row a key holds stays (`Ledger.rows_stay`), of a sequential relation | take the first row as the one every later claim reads; each is an `assume`. Later claims of a key are still modeled |

Nothing checks an `assume` against its theorem.

## What is large now

| entry | states | what is known |
|---|---|---|
| `retry.qnt` | 3,782,708 | two of its variables serve no invariant and no decision: `met`, the outcomes met so far, for the witnesses, and `last`, the action taken, for the replay. With both held fixed `safe` has 274,251, a ratio of 14 |
| `clearing_two` | 3,541,890 | one fact names two generations; Lean has any number |
| `write_off_one` | 3,232,864 | it checks the translation, and liveness |
| `plan_license.qnt` | 1,118,069 | its properties each name one round or one send, so an induction could carry its rounds, workers, and crashes; none is written |

Fixing one part of `retry.qnt` at a time, of 3,782,708:

| the part fixed | states | ratio |
|---|---|---|
| one op for two | 51,233 | 74 |
| `met` and `last` | 274,251 | 14 |
| steps only, of three kinds of op | 649,908 | 6 |
| `met` | 726,442 | 5 |
| two attempts for three | 748,772 | 5 |
| no layer | 888,291 | 4 |
| `last` | 1,410,436 | 3 |
| a value stored only as itself | 1,532,713 | 2 |

`Retry.lean` proves the fact the retry rule rests on, that a run which read only the record ends the same
under any environment (`replay_without_fresh_or_unrecorded_reraises`), and the retry decision's rows. No
theorem yet carries a part of this model. Keeping `met` and `last` out of the invariants' instance, as
`clearing_one` does, needs none.

## What a reduction rests on

| the link from the instance to the claim | who holds it |
|---|---|
| a proof over every state that has the invariant | Lean, and the axiom audit |
| a hypothesis of that proof | TLC, under the hypothesis's name, on one instance; or a construction; or an assumption the page states |
| the model's transitions and Lean's | reading; TLC, for the clauses Quint can state |
| an abstraction that allows more runs | an argument, and it carries safety: a replay needs runs the code has, and liveness the whole's fairness |
| a fact taken as given | the theorem cited, and review |

An instance keeps one of what a proof carries. One death shows a late step landing beside a successor, and
two generations are what `startsAfterCompensated` is about.
