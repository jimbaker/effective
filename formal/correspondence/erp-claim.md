# Calls that land late leave the books as decided

**Rests on.**
- *Uses* [`replay`](../sketches/replay.md): an attempt that takes over a round replays its checkpoints.
- *Uses* [`ledger-window`](../sketches/ledger-window.md): the first ending row at a key keeps it.
- *Uses* [`plan-license`](../sketches/plan-license.md): a round's legs are those of one plan.

**Model.** TLC checks [`erp_claim.qnt`](../quint/erp_claim.qnt) over every reachable state of two rounds
of one case, each worked by up to two attempts, with a match a person made standing or not at the
start. [`quint/README.md`](../quint/README.md) states its invariants and teeth.

| step                        | in the code                                                          |
|-----------------------------|----------------------------------------------------------------------|
| `start`, `heardApply`       | the apply leg, and its answer's checkpoint                           |
| `decide`                    | whether a later leg is rejected, which turns the saga to compensate  |
| `heardUnapply`              | the unapply, and its answer's checkpoint                             |
| `hear`                      | the reminder's answer, the recorded answers of its tries             |
| `remind`, `stall`           | the ending row that answer gives: completed, or unlanded             |
| `expire`                    | the engine's retry after a lease expires; after a stall, `resume`    |
| `open`                      | the next round's `settle`, which reads the earlier round's ending    |
| `land`                      | `FENCE`, one transaction                                             |

The model's `decide` is free to keep or compensate, since which later leg the world rejects is not the
settlement's choice. Only the reminder is retriable: when its tries run out the saga returns `Unlanded`,
and a compensable leg rejected turns it to compensation.

The attempt's ending follows from what it recorded, so an earlier attempt's ending row in flight is the
same row its retry writes, and the model sends none. A model that let a retry choose its reminder's answer
again needed the engine's ledger fence, which the code's recorded answers make unnecessary here.

**Code.** `FENCE` (`src/examples/agentfirm/erp/odoo.py`), which the scripted ERP
(`src/examples/agentfirm/erp/scripted.py`) follows; `settle`, `resume`, and `_ended_of`
(`src/examples/agentfirm/ar.py`).

**Tests.** No run of the model is replayed.
`test_an_op_sent_by_an_expired_attempt_lands_once_wherever_it_lands`
(`tests/test_agentfirm_stale_apply.py`) holds an expired attempt's op and lands it at each point its
successor can have reached. A code form of each tooth fails the firm's tests but where said:
- `claimed`: `test_an_op_sent_by_an_expired_attempt_lands_once_wherever_it_lands`, on both engines;
- `counted`: `test_an_earlier_rounds_undo_leaves_the_match_a_later_round_adopted`, on the scripted ERP;
- `waits`: `test_a_round_waits_for_the_earlier_round_to_end`;
- `continues`: `test_a_round_does_not_open_after_one_that_completed_or_ended_unlanded`, on both engines;
- `keyedByContinuation`: `test_an_unlanded_settlement_continues_at_its_leg_under_fresh_attempts`, on both
  engines.

**Exclusions.**
- A compensation the ERP rejects, which fails the task and leaves the round open
  (`saga.UndoRejected`): an unapply always lands here.
- An apply the ERP refuses, its invoice owing nothing or its entry spent. `FENCE` claims such a key as
  refused, where the model's apply always lands.
- `FENCE` marks an undo that removed no match `released`; the model has one mark, undone.
- Installments, and a match a person replaces.
- How often the customer is told.
