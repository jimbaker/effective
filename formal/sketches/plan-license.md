# A settlement sends only the plan its approval names

**Needs.** [`replay`](replay.md), [`claim-ownership`](claim-ownership.md).

**What can go wrong.** A person approves a credit of $12,000. The worker dies, the code is deployed
with a change, and the retry computes $30,000. If the approval is only a yes, it covers whatever the
retry sends. A deploy can also find that the case needs no credit at all; its plan asks nobody, so no
approval stands in its way, and the retry would send the clean plan under a round a person approved
for something else.

**Claim.** Let a settlement's terms carry the digest of its plan, the decision name the plan it
decides on, and the claim of the round record the plan it was taken for. Take two workers, two
rounds, two crashes, and a deploy at each that may change the plan. Then every leg sent, and every
undo, sends the plan the round's claim recorded and, unless that plan asks nobody, the plan its
decision named. An undo or a first send is the claim holder's. A round whose plan asks for approval
is claimed only on another's approval, never on a rejection or the proposer's own.

**Why it holds.** The plan is checked at each place a worker can arrive with another: the gate
compares the decision's plan with the one the worker derived, the claim compares the plan it
recorded with the one the worker runs, and a continuation of an unlanded round compares the plan
again before it sends. The round's claim is the approved op, so nothing is sent before it.

**Where it stops.** The executor that turns a plan's leg into a call is trusted. An undo the ERP
rejects fails the run for good and leaves the legs before it landed; a person closes that round. The
model takes a leg and its answer as one step, so a leg sent twice across a crash is
[`erp-claim`](erp-claim.md)'s question. It checks two rounds, two workers, and two crashes.

**Basis.** `licensed` and `approvedByAnother` in `formal/quint/plan_license.qnt`, each with a tooth
for every check above. No run of the model is replayed on the code. The code is `settle` and
`resume` (`src/examples/agentfirm/ar.py`), `refuse_an_unbound_decision`
(`src/effective/govern.py`), and the approval policy's rule on approvers
(`src/effective/permission.py`).
`tests/test_agentfirm_binding.py` resumes a settlement under changed plans. The rest is on the
[correspondence page](../correspondence/plan-license.md).
