# Repeated claims grant the capped maximum

**Needs.** [`council`](council.md).

**What can go wrong.** A contract entitles a customer to $12,000 for a period's outage. The customer
deducts $5,000 from a payment, then files for $7,000 by email. Read as a sum, the filings would pay
$12,000 for what the customer says is $7,000. Read in any order but with a negative claim among
them, they can pay more than the entitlement: $5,000, then -$5,000, then $30,000 posts $17,000,
because the negative claim hands entitlement back.

**Claim.** Each claim states the customer's total for the period, and each is granted by how much
its total, capped at the entitlement, exceeds what was granted already. Take claims filed one at a
time, in any order, any number of times, whole or in parts, against an entitlement of zero or more.
The chain of credits sums to at most the entitlement. When the gate refuses every credit of zero or
less, the credits sum to the largest total claimed, or zero if that is larger, capped at the
entitlement. The entitlement is at most the contract's cap percent of the covered fee, when that fee
is zero or more.

**Why it holds.** A credit is at most what is left, so the sum stays within the entitlement: that is
an invariant of the fold over the filings. The exact value needs a stronger invariant. With the gate,
after each filing the chain has granted the smaller of the entitlement and the largest total so far,
and a filing moves the largest total and nothing else. The largest of a list ignores the list's order
([`council`](council.md)), so refiling and reordering claims leave the credit as it was. A total split
into parts of zero or more is granted the largest part, capped at the entitlement: no more than
filing it once.

**Where it stops.** The proof takes one filing at a time, its check and its commit together; two
claims at once are [the next sketch](concurrent-claims.md)'s. The contract and the telemetry are one
fixed snapshot, and whether the outage happened is outside it. Posting the credit in the accounting
system (the ERP) is [`erp-claim`](erp-claim.md)'s question.

**Basis.** `granted_is_the_largest_total` and `granted_le_entitlement` in
`formal/lean/AgentFirm/Cap.lean`, and `entitlement_le_cap` in
`formal/lean/AgentFirm/Entitlement.lean`. The code is `admitted`
(`src/examples/agentfirm/sla/claim.py`) and `entitlement`
(`src/examples/agentfirm/sla/contract.py`).
`test_the_shared_cap_is_the_lean_models` (`tests/test_agentfirm_claim.py`) and
`test_the_entitlement_is_the_lean_models` (`tests/test_agentfirm_contract.py`) run both models' rows
through the code. The rest is on the [correspondence page](../correspondence/cap-maximum.md).
