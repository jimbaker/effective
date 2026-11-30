# A settlement sends only the plan its approval names

**Rests on.**
- *Uses* [`claim-ownership`](../sketches/claim-ownership.md)'s claim: the first claim of a round keeps
  it, and a retry meets its own claim as itself.
- *Uses* [`replay`](../sketches/replay.md): a ruling and a claim are read back on every attempt.

**Model.** TLC checks [`plan_license.qnt`](../quint/plan_license.qnt) over every reachable state of two
workers, two rounds, and at most two crashes, each of which may restart its worker on other code.
[`quint/README.md`](../quint/README.md) states its invariants.

| step      | in the code                                                                           |
|-----------|---------------------------------------------------------------------------------------|
| `begin`   | the terms derived, with `planned`'s digest, and the gate's park on the approval       |
| `rule`    | the approver's answer, naming an effect, or none                                      |
| `gate`    | the mandate's verdict, and `refuse_an_unbound_ruling`                                 |
| `claim`   | the round's `claim_ledger`, and `superseded`'s comparison of the plan                 |
| `act`     | a leg of `saga`, through `legs_of`                                                    |
| `undo`    | `_compensate`; an undo rejected raises `UndoRejected`, the model's `failed`           |
| `carryOn` | `resume`, with its own comparison of the plan                                         |

| the design                                                 | breaks              |
|------------------------------------------------------------|---------------------|
| `bindRuling` false: a gate that ignores the plan named     | `licensed`          |
| `checkContinuation` false: a continuation compares no plan | `licensed`          |
| `executorFromPlan` false: code sends other than its plan   | `licensed`          |
| `checkClaimedPlan` false: a claim compares no plan         | `licensed`          |
| `anotherRules` false: the proposer's approval passes       | `approvedByAnother` |
| a gate that reads a ruling's plan and not its verdict      | `approvedByAnother` |

**Where the model and the code part.** The code reads a round's claim before its gated claim, so a
worker that finds the round held stops without asking the approver. The model lets that worker park
and be ruled on first, and its claim then finds the round held, so the model's runs include the code's.

**Code.** `settle`, `resume`, and `legs_of` (`src/examples/agentfirm/ar.py`);
`refuse_an_unbound_ruling` (`src/effective/govern.py`); the mandate's rule on rulers
(`src/effective/permission.py`).

**Tests.** No run of the model is replayed. A code form of each tooth fails the firm's tests but where
said:
- `bindRuling`: `test_a_settlement_resumed_under_another_plan_is_refused_before_any_leg`, on both
  engines;
- `checkContinuation`: `test_a_continuation_under_another_plan_is_refused_before_its_leg`, on both
  engines;
- `checkClaimedPlan`: `test_a_settlement_resumed_as_clean_is_refused_before_any_leg`, on both engines;
- `anotherRules`: `test_the_proposers_approval_does_not_count_within_its_own_mandate`, a test of the
  mandate and not of the firm;
- `executorFromPlan`: an executor that changes a memo's amount fails the settlement's crash sweeps, and
  one that changes its reason passes every firm test. The executor is trusted.

No test runs a gate that reads a ruling's plan and not its verdict.

**Exclusions.**
- A plan with no credit, whose legs are the payment's apply and the notice, and one that owes nothing
  after its credit, which has no reminder. The model always sends five legs.
- An approval revoked after it was given ([`revocation`](../sketches/revocation.md)).
