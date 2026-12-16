# A decision's record says whether it took effect

**Rests on.** Nothing on this ladder. The engines' first-write-wins delivery under a name is
measured, on both, by `tests/test_conformance.py`.

**Model.** TLC checks [`operating_pipe.qnt`](../quint/operating_pipe.qnt) over every reachable
state of one approval, two approvers (one approving, one rejecting), a cancel, and a worker. The
model declares `oneStands`, `recordsTrue`, `refusedDecidesNothing`, and
`runFollowsTheDecisionThatStood`.

| step       | in the code                                                                    |
|------------|--------------------------------------------------------------------------------|
| `read`     | `_waiting` (`src/effective/operating.py`) reads the engine's parks, and raises |
|            | `NotWaiting` when the approval's park is gone                                  |
| `deliver`  | `parked.answer`, under the park's name                                         |
| `readBack` | `_stood`, over `runread.delivered`, compares the decision the name holds with  |
|            | the submission's approver and answer                                           |
| `cancel`   | `operating.cancel`                                                             |
| `work`     | a worker's claim of the ready run, which resumes it under the decision the     |
|            | name holds                                                                     |

| the design                                                     | breaks                           |
|----------------------------------------------------------------|----------------------------------|
| `readBack` false: a record reports every decision it delivered | `oneStands`, `recordsTrue`       |
| `checkFirst` false: an approver checks it after it delivers    | `refusedDecidesNothing`          |
| `firstWriteWins` false: a later delivery overwrites the name   | `runFollowsTheDecisionThatStood` |

**Code.** `decide` and `_stood` (`src/effective/operating.py`); `delivered` in
`src/effective/runread.py`, on both engines' readers.

**Tests.** `test_each_run_of_the_operating_model_decides_as_the_model_on_both_engines`
(`tests/test_operating_laws.py`) replays three of the model's runs on both engines, each approver
on a thread of its own held between its steps, and compares the store and the records with the
model's state after every step. The same file states the laws as conformance tests on both engines,
and the `readBack` design's code form, `_stood` returning true, fails both.

**Exclusions.**
- Two identical submissions by one approver, whose records both say their decision took effect.
- A revision of the store's policies during a batch, which refuses a later decision
  (`PartlyDecided`).
- More than one approval in a stream; each is decided on its own, after every one is read.
