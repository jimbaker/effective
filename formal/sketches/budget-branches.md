# A budget per branch makes the work schedule-independent

**Needs.** [`run-induction`](run-induction.md), [`distinct-names`](distinct-names.md).

**What can go wrong.** A run with a measured ceiling of $14 has spent $4 when it gathers two
branches, each asking twice at $6. If every branch's calls are checked against one meter, the order
decides which calls are refused. With branch 0's two asks first, both run and branch 1's first ask
is refused; with the branches alternating, each runs one ask and is refused its second. A replay
that schedules the branches differently would refuse different calls from the run it replays.

**Claim.** Give each branch, when the `gather` begins, a share of what the run has left, and check
each of a branch's model calls against the branch's own spend before it runs. Then every run that
finishes the branches, under every schedule, ends with each branch having run the same calls,
been refused the same calls, and spent the same as when it runs alone. A branch may catch a
refusal and go on, and what it does next may depend on the gate's answer. The barrier folds the
branches' spend into the run's in branch-index order, so the run's spend after the `gather` is
fixed too.

**Why it holds.** No step reads another branch's spend. The proof uses a conserved quantity: what
the run has done, plus what each running branch will still do when run alone from where it
stands. A call that runs or is refused moves one event from its branch's part to what has
happened, and a branch that finishes moves its spend to the finished spends, so no step changes
the total. At the start the total is what each branch does alone; once every branch has finished,
it is what happened. With one shared meter there is no such quantity, since a branch's gate reads
a meter its siblings write, and the example above shows that the order matters even when each
read and update of the meter is one atomic step.

**Where it stops.** Costs are whole numbers in the model. The code's spend is floating point, whose
addition depends on its order, so the run's spend after the barrier is independent of the order
the branches finished in because the code folds in a fixed order, not because addition commutes.
The proof covers one level of `gather`; the code splits a branch's share again for a `gather`
inside it, which the proof does not reach. A run spawned before branch shares runs its branches
unchecked, as it was recorded.

**Basis.** `drained_run_eq_alone` in `formal/lean/Effective/Budget.lean`, with `a_run_drains` for
the existence of runs that finish, and `shared_gate_order_dependent` for one shared meter.
`formal/quint/budget_confluence.qnt` checks the rules around the `gather` that the proof leaves
out, on one instance: `branchesDecideAlone`, with each share's base taken from a call before the
`gather`, and `lastUnderCeiling`, that the run's next call is gated by every dollar the round
spent, refused or not. Each has a tooth, and the model's schedules replay on both engines
(`tests/test_budget_replay.py`). The code is `DurableHandler._run_gather` and `_enforce_measured`
(`src/effective/handlers/durable.py`), with `govern.Share`; `tests/test_schedule_axis.py`'s row
for the root meter's bits checks the fold's order with the branches finishing in index order and
in reverse, on both engines.
The rest is on the [correspondence page](../correspondence/budget-branches.md).
