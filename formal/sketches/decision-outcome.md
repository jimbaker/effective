# A decision's record says whether it took effect

**Needs.** Nothing on this ladder: the first write under an event's name stands on both engines, a
property of the engines that `tests/test_conformance.py` measures.

**What can go wrong.** A write-off waits on the controller's approval. Its run is suspended on a
park: a registration naming the event it awaits. Delivery or cancellation removes the park from the
store's list. Two people pipe the same `approval list` into `approval approve -` and
`approval reject -` at once. Each reads the store's parks, finds the approval waiting, and delivers
its decision under the park's name. The engine keeps the first decision delivered and discards the
second, but each command answers with a decision record, so both people believe they decided.

**Claim.** Consider one approval under fixed policies, with no revocation, and two submissions by
approvers the policies name, one approving and one rejecting. Let each approver read the parks,
deliver its decision under the park's name, and then read back the decision the name holds, and let
its record say whether that decision has its approver and answer. With a cancel and a worker, in
any interleaving of those steps: at most one record says its decision took effect, every record
says so truly, an approver that finds the park gone decides nothing, and a run a worker resumes
ends as the decision that took effect says.

**Why it holds.** The name holds the first decision delivered and never changes afterwards, so a
read back after delivery sees the decision that stands, whichever approver delivered first. A
record compares that decision with its own, so it is true, and two records cannot both match one
decision. A delivery takes the park off the store's list, so an approver that reads the parks
afterwards is refused before it delivers.

**Where it stops.** The model checks one approval and two approvers, one approving and one
rejecting. Two identical submissions by one approver both match the decision the name holds, so
both records say it took effect; the model's approvers differ, and it leaves that case out. An
approver that read the park before a cancel still delivers, and its record says its decision took
effect while the run stays canceled: the record speaks of the approval, and `run show` speaks of
the run. The model does not cover a revision of the store's policies during a batch
(`PartlyDecided`), or a revocation.

**Basis.** `oneStands`, `recordsTrue`, `refusedDecidesNothing`, and
`runFollowsTheDecisionThatStood` in `formal/quint/operating_pipe.qnt`. Each is broken by a design
the code rejects: the first two by a record that reports every decision it delivered,
`refusedDecidesNothing` by a check of the park after delivery, and `runFollowsTheDecisionThatStood`
by a later delivery that overwrites the name. The code is `decide` and `_stood`
(`src/effective/operating.py`) over `runread.delivered`. `tests/test_operating_laws.py` replays
three of the model's runs on both engines, step by step, and states the same laws as conformance
tests.
