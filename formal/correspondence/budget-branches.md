# Budget accrual under `gather` is schedule-independent

**Rests on.** *Uses* [`run-induction`](../sketches/run-induction.md)'s `Invariant.along`, which
carries the conserved quantity (`finalFrom_conserved`). *Requires*
[`distinct-names`](../sketches/distinct-names.md): the model gives each branch its own spend as a
separate part of the state. In the code each branch runs in a child handler with a meter of its
own, and its recorded usage is kept apart from its siblings' because branches are named apart.
*Reuses* [`budget-trip`](../sketches/budget-trip.md)'s per-call bound: that claim bounds how much a
run spends, and this one decides which calls run.

**Claim.** Give each branch of a `gather` its own limit, and check each of its metered ops against
the branch's own spend before it runs. Then every run that drains the branches, under every
schedule, ends with what each branch does when run alone: the same events, each the branch's
index, the op's id, and whether the op ran or was refused, and the same final spend for each
branch. A branch's program may go on after a refusal, and its next op may depend on what the gate
answered. Give the branches one shared meter instead, and which ops run depends on the order, even
when each read and update of the meter is atomic.

**Example.** A run with a ceiling of 14 spends 4 and gathers two branches, $`a = [a_1, a_2]`$ and
$`b = [b_1, b_2]`$, each op a model call costing 6. With one shared meter an op runs while the
run's spend so far is under 14. The schedule $`a_1, a_2, b_1, b_2`$ runs $`a_1`$ and $`a_2`$ and
refuses both of $b$'s; the schedule $`a_1, b_1, a_2, b_2`$ runs $`a_1`$ and $`b_1`$ and refuses the
rest. Each branch's share is instead $(14 - 4)/2 = 5$: on every schedule each branch runs its first
op and is refused its second.

**Statement.** An op $o$ has an id $`\mathsf{id}(o)`$, a flag saying whether it is metered, and a
cost; it adds $`\mathsf{spend}(o)`$, its cost if metered and 0 otherwise. The gate admits $o$ at
spend $s$ under limit $p$ when $o$ is not metered or $s < p$: $`\mathsf{admits}_p(s, o)`$. A
branch's program is $`\mathsf{done}`$, or an op $o$ with a continuation $k$ from the gate's answer,
$`\mathsf{ran}`$ or $`\mathsf{refused}`$. A running branch is $(i, P, s, p)$: its index, its
program, its spend, and its limit. A configuration $\langle B, X, S\rangle$ holds the multiset $B$
of running branches, the multiset $X$ of events so far, and the multiset $S$ of finished branches'
spends, each with its index. The interleaved semantics has three rules, and the schedule is the
choice of which branch in $B$ steps:

$$
\frac{\mathsf{admits}_p(s, o)}
     {\langle (i,\, o \cdot k,\, s,\, p) :: B,\; X,\; S\rangle \to
      \langle (i,\, k(\mathsf{ran}),\, s + \mathsf{spend}(o),\, p) :: B,\;
        X \uplus \{\!\{(i, \mathsf{id}(o), \mathsf{ran})\}\!\},\; S\rangle}\;\textsf{(Run)}
$$

$$
\frac{\neg\,\mathsf{admits}_p(s, o)}
     {\langle (i,\, o \cdot k,\, s,\, p) :: B,\; X,\; S\rangle \to
      \langle (i,\, k(\mathsf{refused}),\, s,\, p) :: B,\;
        X \uplus \{\!\{(i, \mathsf{id}(o), \mathsf{refused})\}\!\},\; S\rangle}\;\textsf{(Refuse)}
$$

$$
\frac{}{\langle (i,\, \mathsf{done},\, s,\, p) :: B,\; X,\; S\rangle \to
        \langle B,\; X,\; S \uplus \{\!\{(i, s)\}\!\}\rangle}\;\textsf{(Finish)}
$$

Here $x :: B$ is $B$ with $x$ added, and since $B$ is a multiset a rule may pick *any* branch. Let
$`\mathsf{alone}(b) = (E_b, s_b)`$ be what branch $b$ does run alone from where it stands: its
events and its final spend, by structural recursion on its program. The theorem
(`drained_run_eq_alone`) concerns runs from a start with nothing done that drain every branch:

$$
\langle B_0, \{\!\{\}\!\}, \{\!\{\}\!\}\rangle \to^{*} \langle \{\!\{\}\!\}, X, S\rangle
\quad\implies\quad
X = \biguplus_{b \in B_0} E_b
\;\;\text{and}\;\;
S = \{\!\{(\mathsf{idx}(b), s_b) \mid b \in B_0\}\!\}.
$$

So every draining run, under every schedule, ends with the same events and the same spend for
each branch, and two draining runs agree (`operational_confluent`).

**Proof.** There are $(km)!/(m!)^k$ interleavings of $k$ branches of $m$ ops each. The proof
avoids enumerating them by exhibiting a **conserved quantity**, a value no step changes, like a
loop invariant over the whole run:

$$
\Phi(\langle B, X, S\rangle) \;=\;
\Bigl(X \uplus \biguplus_{b \in B} E_b,\;\; S \uplus \{\!\{(\mathsf{idx}(b), s_b) \mid b \in B\}\!\}\Bigr),
$$

what has happened, plus what each running branch will still do from where it stands. Each rule
preserves $\Phi$ (`step_preserves_finalFrom`):

- $`\textsf{Run}`$: since the gate admits $o$, the branch's events alone are
  $`(i, \mathsf{id}(o), \mathsf{ran})`$ followed by those of $`k(\mathsf{ran})`$ from the new
  spend, and its final spend is that continuation's. The step moves the one event into $X$.
- $`\textsf{Refuse}`$: likewise with $`\mathsf{refused}`$ and the spend unchanged.
- $`\textsf{Finish}`$: a done branch has no events left, and its final spend is its spend, which
  the step moves into $S$.

Each case is a computation on one branch, and that is why no case depends on the schedule: no step
reads another branch's spend. By induction on $`\to^{*}`$, $\Phi$ at the end equals its value at
the start: "$\Phi$ has its starting value" is an invariant of every step (`finalFrom_conserved`,
through [`run-induction`](../sketches/run-induction.md)'s `Invariant.along`). At the start $X$ and
$S$ are empty, and at a drained end $B$ is, which gives the theorem.

The theorem speaks of runs that drain every branch, so it needs such a run to exist, or it would
hold of nothing. `a_run_drains` builds one from any configuration, draining one branch at a time
(`branch_drains`, by induction on the program). `caught_refusal_goes_on` computes a branch that is
refused its second ask, catches the refusal, and calls a tool, which the gate does not check.

With a shared meter, what a branch admits depends on the schedule: its gate reads a meter every
branch writes, so it computes a fold over the *ordered* sequence of steps. The example above shows
it, and `shared_gate_order_dependent` proves the same of three ops under a limit of 10. Making each
read-and-update atomic, as a lock does, leaves that dependence in place: the model's steps are
already atomic, and the two schedules still run different ops (`shared_lock_insufficient`). A lock
prevents lost updates to the meter; it cannot make the trip point independent of the order.

**Model.** `formal/quint/budget_confluence.qnt` checks, on the example, the rules around the
`gather` that the proof takes as given: each branch's share is computed from the run's spend when
the `gather` began, $(14 - 4)/2$; branch 0 catches its refusal and calls a tool, and branch 1 does
not catch, so the round raises; the barrier folds the branches' spend into the run's meter
whether or not the round raised, and the run, catching the round's refusal, makes its last call
under the run's ceiling. TLC visits every interleaving. Its invariants, each broken by a tooth:
- `branchesDecideAlone`: once the round is over, each branch's events, spend, and raise are those
  of a fold over its program alone under its share; the tooth `sharedMeter` gives every branch one
  meter, the run's spend with the branches' spend so far;
- `lastUnderCeiling`: the run's last call runs only while what the run has spent is under the
  ceiling; the tooth `foldRefused: false` leaves a raised round's spend out of the run's meter,
  as a run spawned before `cost.Feature.BUDGET_SHARES` does, and the last call then passes the
  ceiling.

Its observations, each reached: `reachedDone`, `reachedCaughtGoesOn`, `reachedRoundRaised`, and
`reachedLastRefused`.

**Code.** `DurableHandler._run_gather` (`src/effective/handlers/durable.py`) runs each branch in a
child handler with a meter of its own, and at the barrier folds each branch's actual spend into the
parent's, in branch-index order, when the round completes and when it raises without a park. A run
spawned with `cost.Feature.BUDGET_SHARES` holds each branch to its `Share`
(`src/effective/govern.py`): an equal part of what its parent had left when the `gather` began,
checked by `_enforce_measured` before each of the branch's own model calls, which raises
`BudgetRefused` into the branch once the branch's spend reaches its share. A tool call is not
checked. That is the per-branch gate the theorem covers. The handler's measured-budget gate reads
each branch's own spend; a `cost.CostBudget` shared by the branches, which `MeteredInterpreter`
checks before each call, is a gate of the shared kind the theorem rules out. A run spawned without
`BUDGET_SHARES` runs its branches as it was recorded, with the measured-budget check off inside
them and a raised round's spend left out. The code's spend is a float (`Usage` in
`src/effective/cost.py`), and float addition is not associative, so the fold's fixed branch-index
order, not commutativity, is what makes the total independent of the order the branches finished
in, for fixed recorded usage. Lean's costs are natural numbers; it does not prove the
floating-point accumulation.

**Tests.**
- *Replay*: the model's three witness schedules (branch 0 first, branch 1 first, and alternating)
  are forced on the code by a turnstile and replayed on both engines, comparing after each step
  which ops ran or were refused, the checkpoints written, and the last call's outcome
  (`tests/test_budget_replay.py`). It compares the checkpoints by name, not their recorded usage,
  and no spend values. Three code mutants each fail the replay: a share's base that leaves out the
  run's spend, a branch's calls left unchecked, and a raised round folded without its spend.
- *The fold's order*: `tests/test_schedule_axis.py`'s row for the root meter's bits runs three
  branches whose costs' float sum depends on the order they are added in, with the branches
  finishing in index order and in reverse index order, and reads the run's spend from the refusal
  of the ask after the barrier: on both engines and under both schedules it has the bits of the
  index-order sum. A mutant that folds in reverse order fails it.
- *Shares*: `test_each_branch_spends_an_equal_share_of_what_the_run_has_left` runs programs under a
  ceiling and checks which asks each branch ran before its share refused one, on both engines;
  `test_a_share_counts_a_grant_made_before_its_gather` and
  `test_a_run_spawned_before_shares_runs_its_branches_as_it_was_written` cover a grant before the
  `gather` and a run recorded before shares.

The tooth `sharedMeter` has a seam, a `cost.CostBudget` shared across the branches, but its arm
cannot follow the model: it raises `BudgetExceeded`, a `RuntimeError`, inside the step, which no
branch catches as a refusal.

**Assumptions.**
- An op's cost is known when it runs, and a branch accrues only into its own spend.
- Each branch's limit is fixed when the `gather` begins; the code computes it from the run's spend
  then and the grants made before it, and a branch never parks for a grant.
- The compared runs start from the same branches with the same costs.

**Totality.** $`\mathsf{alone}`$ is total by structural recursion on the program, and each step's
gate either admits an op or refuses it, as `_enforce_measured` either returns or raises
`BudgetRefused`.

**Exclusions.**
- The order ops run in, and when, are schedule-dependent; only each branch's events and spend are
  not.
- What is proved about runs is for runs that drain every branch, not for a run cut off midway;
  `a_run_drains` shows that from any start some schedule drains them.
- A `gather` nested in a branch, whose branches split that branch's share again, is outside the
  proof and the model.
- A branch that parks: a round with a parked branch folds none of its spend, and the task replays
  it whole on resume, which `gather.qnt` models.

**Leads to.** The [`write-off`](../sketches/write-off.md) model follows collectors that interleave,
crash, and resume while sharing the ledger.

**Anchors.** `formal/lean/Effective/Budget.lean`: `Step`, `alone`, `finalFrom`,
`step_preserves_finalFrom`, `finalFrom_conserved`, `drained_run_eq_alone`,
`operational_confluent`, `a_run_drains`, `branch_drains`, `caught_refusal_goes_on`,
`shared_gate_order_dependent`, `shared_lock_insufficient`. `formal/quint/budget_confluence.qnt`:
`branchesDecideAlone`, `lastUnderCeiling`, the teeth on `sharedMeter` and `foldRefused`, and the
observations `reachedDone`, `reachedCaughtGoesOn`, `reachedRoundRaised`, `reachedLastRefused`.
