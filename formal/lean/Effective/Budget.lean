import Mathlib.Data.Multiset.Bind
import Mathlib.Data.Multiset.Basic
import Mathlib.Data.List.Perm.Basic
import Mathlib.Algebra.BigOperators.Group.List.Basic
import Mathlib.Logic.Relation
import Effective.Core.Run

/-!
# Effective: a measured budget under `gather`, and why each branch decides alone

When the branches of a `gather` spend against a measured budget, the question is whether what
they do depends on how their steps interleave. Replay is sound only if it does not.

The code gives each branch a share of the budget when the `gather` begins
(`govern.Share`, read by `DurableHandler._enforce_measured`). The gate checks a metered op, a
model call, against the branch's own spend before it runs, and refuses it once that spend has
reached the share. A tool call is not checked and adds nothing to the measured spend. A refusal
is delivered into the branch as `BudgetRefused`, which the branch may catch and go on from. The
barrier folds each branch's spend into the run's, in branch-index order.

The model below has those rules. A branch is a program that runs an op and goes on by what the
gate answered, so it may catch a refusal; each branch carries its own spend and its own limit,
the share it was given. The theorem `drained_run_eq_alone` says that every run that drains the
branches, under every schedule, ends with what each branch does when run alone: the same events
(which op of which branch ran or was refused) and the same final spend for each branch. Each
branch's spend is therefore fixed before the barrier folds it, so the fold's result is too.

The proof is a conservation law. `finalFrom` is what the run has done plus what each branch will
still do from where it stands; no step changes it, since a step reads one branch's spend alone.

With one meter shared by every branch, which ops run depends on the order, even when each read
and update of the meter is atomic (`shared_gate_order_dependent`, `shared_lock_insufficient`).
The handler's measured-budget gate reads each branch's own spend; a `cost.CostBudget` shared by
the branches is a gate of the shared kind.
-/

namespace Effective.Budget

open Relation

/-! ## A branch's program and the gate -/

/-- What the gate tells a branch of one of its ops: the op ran, or the branch's share refused it. -/
inductive Outcome
  | ran
  | refused
  deriving DecidableEq

/-- An op of a branch: its id, whether the gate checks it, and its cost. In the code a metered op
    is a model call, checked against the branch's share; a tool call is not checked. -/
structure Op where
  id : ℕ
  metered : Bool
  cost : ℕ

/-- What an op adds to the measured spend when it runs: its cost if it is metered, and nothing
    otherwise. -/
def Op.spend (o : Op) : ℕ := if o.metered then o.cost else 0

/-- The gate: an op runs when it is not metered, or when the spend so far is under the limit. -/
def admits (limit spent : ℕ) (o : Op) : Bool := !o.metered || decide (spent < limit)

/-- A branch's program. It is done, or it runs an op and goes on by the gate's answer. A refusal
    is delivered into the branch, which may catch it and go on, as a workflow may catch
    `BudgetRefused`; a branch that does not catch it is done. -/
inductive Prog
  | done
  | op (o : Op) (k : Outcome → Prog)

/-- A running branch: its index in the `gather`, its program from here, what it has spent, and
    its limit, the share it was given when the `gather` began. -/
structure Branch where
  idx : ℕ
  prog : Prog
  spent : ℕ
  limit : ℕ

/-- What happened at one op: the branch's index, the op's id, and the gate's answer. -/
abbrev Event := ℕ × ℕ × Outcome

/-- What a branch does when it runs alone from a spend: its events, and its final spend. -/
def alone (i limit : ℕ) : ℕ → Prog → Multiset Event × ℕ
  | spent, .done => (0, spent)
  | spent, .op o k =>
    if admits limit spent o then
      ((i, o.id, .ran) ::ₘ (alone i limit (spent + o.spend) (k .ran)).1,
        (alone i limit (spent + o.spend) (k .ran)).2)
    else
      ((i, o.id, .refused) ::ₘ (alone i limit spent (k .refused)).1,
        (alone i limit spent (k .refused)).2)

/-- What a running branch will still do, run alone from where it stands. -/
def contrib (b : Branch) : Multiset Event × ℕ := alone b.idx b.limit b.spent b.prog

/-! ## The interleaved run -/

/-- A configuration of the `gather`: the bag of running branches (the order among them is
    forgotten, which is the concurrency), the events so far, and the final spend of each branch
    that has finished, by its index. -/
structure Config where
  bag : Multiset Branch
  exe : Multiset Event
  spends : Multiset (ℕ × ℕ)

/-- One step of some branch in the bag. `run`: the gate admits the branch's op, which runs and
    adds its spend. `refuse`: the gate refuses it, and the branch goes on by its refusal.
    `finish`: a branch that is done leaves the bag with its spend, which the barrier folds. Which
    branch steps is the schedule. -/
inductive Step : Config → Config → Prop
  | run {i o k spent limit bag exe spends} (h : admits limit spent o = true) :
      Step ⟨⟨i, .op o k, spent, limit⟩ ::ₘ bag, exe, spends⟩
        ⟨⟨i, k .ran, spent + o.spend, limit⟩ ::ₘ bag, (i, o.id, .ran) ::ₘ exe, spends⟩
  | refuse {i o k spent limit bag exe spends} (h : admits limit spent o = false) :
      Step ⟨⟨i, .op o k, spent, limit⟩ ::ₘ bag, exe, spends⟩
        ⟨⟨i, k .refused, spent, limit⟩ ::ₘ bag, (i, o.id, .refused) ::ₘ exe, spends⟩
  | finish {i spent limit bag exe spends} :
      Step ⟨⟨i, .done, spent, limit⟩ ::ₘ bag, exe, spends⟩ ⟨bag, exe, (i, spent) ::ₘ spends⟩

/-- The conserved quantity: the events and the final spends the run will have once every branch
    has finished. It is what has happened so far, plus what each running branch will still do
    from where it stands. -/
def finalFrom (c : Config) : Multiset Event × Multiset (ℕ × ℕ) :=
  (c.exe + (c.bag.map (fun b => (contrib b).1)).sum,
    c.spends + c.bag.map (fun b => (b.idx, (contrib b).2)))

/-- Each step keeps `finalFrom`. A `run` or a `refuse` moves one event from the branch's part to
    what has happened; a `finish` moves the branch's spend to the finished spends. Each case
    reads one branch, so none depends on the others. -/
theorem step_preserves_finalFrom {c c'} (h : Step c c') : finalFrom c' = finalFrom c := by
  cases h with
  | @run i o k spent limit bag exe spends hgate =>
    simp only [finalFrom, contrib, alone, hgate, ite_true, Multiset.map_cons, Multiset.sum_cons]
    simp only [Multiset.cons_add, Multiset.add_cons]
  | @refuse i o k spent limit bag exe spends hgate =>
    simp only [finalFrom, contrib, alone, hgate, Bool.false_eq_true, ite_false,
      Multiset.map_cons, Multiset.sum_cons]
    simp only [Multiset.cons_add, Multiset.add_cons]
  | @finish i spent limit bag exe spends =>
    simp only [finalFrom, contrib, alone, Multiset.map_cons, Multiset.sum_cons, zero_add,
      Multiset.cons_add, Multiset.add_cons]

/-- `finalFrom` keeps its starting value along every run, since every step keeps it. -/
theorem finalFrom_conserved {s t : Config} (h : ReflTransGen Step s t) :
    finalFrom t = finalFrom s := by
  have keeps_start : Run.Invariant Step (fun c => finalFrom c = finalFrom s) :=
    fun _ _ hc hstep => (step_preserves_finalFrom hstep).trans hc
  exact keeps_start.along h rfl

/-- **Each branch decides alone.** Every run from the start that drains the bag, under any
    schedule, ends with the events each branch makes when run alone, and with each branch's final
    spend as it is when run alone. -/
theorem drained_run_eq_alone (bag : Multiset Branch) {t : Config}
    (h : ReflTransGen Step ⟨bag, 0, 0⟩ t) (ht : t.bag = 0) :
    t.exe = (bag.map (fun b => (contrib b).1)).sum ∧
      t.spends = bag.map (fun b => (b.idx, (contrib b).2)) := by
  have hc := finalFrom_conserved h
  simp only [finalFrom, ht, Multiset.map_zero, Multiset.sum_zero, add_zero, zero_add,
    Prod.mk.injEq] at hc
  exact hc

/-- Two draining runs from the same start agree, on the events and on every branch's spend. -/
theorem operational_confluent (bag : Multiset Branch) {t t' : Config}
    (h : ReflTransGen Step ⟨bag, 0, 0⟩ t) (ht : t.bag = 0)
    (h' : ReflTransGen Step ⟨bag, 0, 0⟩ t') (ht' : t'.bag = 0) :
    t.exe = t'.exe ∧ t.spends = t'.spends := by
  obtain ⟨he, hs⟩ := drained_run_eq_alone bag h ht
  obtain ⟨he', hs'⟩ := drained_run_eq_alone bag h' ht'
  exact ⟨he.trans he'.symm, hs.trans hs'.symm⟩

/-! ## Draining runs exist -/

/-- One branch finishes: from any spend, some run takes the branch out of the bag, each of its ops
    run or refused. Induction on the program. -/
theorem branch_drains (bag : Multiset Branch) (i limit : ℕ) :
    ∀ (p : Prog) (spent : ℕ) (exe : Multiset Event) (spends : Multiset (ℕ × ℕ)),
      ∃ exe' spends', ReflTransGen Step ⟨⟨i, p, spent, limit⟩ ::ₘ bag, exe, spends⟩
        ⟨bag, exe', spends'⟩ := by
  intro p
  induction p with
  | done => exact fun spent exe spends => ⟨exe, _, ReflTransGen.single Step.finish⟩
  | op o k ih =>
    intro spent exe spends
    cases hgate : admits limit spent o
    · obtain ⟨exe', spends', hrun⟩ :=
        ih .refused spent ((i, o.id, .refused) ::ₘ exe) spends
      exact ⟨exe', spends', ReflTransGen.head (Step.refuse hgate) hrun⟩
    · obtain ⟨exe', spends', hrun⟩ :=
        ih .ran (spent + o.spend) ((i, o.id, .ran) ::ₘ exe) spends
      exact ⟨exe', spends', ReflTransGen.head (Step.run hgate) hrun⟩

/-- **A run drains.** From any configuration some schedule empties the bag, so the theorems above,
    which speak of draining runs, speak of runs that exist. Induction on the bag, one branch at a
    time. -/
theorem a_run_drains (c : Config) : ∃ t, ReflTransGen Step c t ∧ t.bag = 0 := by
  obtain ⟨bag, exe, spends⟩ := c
  induction bag using Multiset.induction_on generalizing exe spends with
  | empty => exact ⟨⟨0, exe, spends⟩, ReflTransGen.refl, rfl⟩
  | cons b bag ih =>
    obtain ⟨exe', spends', h₁⟩ := branch_drains bag b.idx b.limit b.prog b.spent exe spends
    obtain ⟨t, h₂, ht⟩ := ih exe' spends'
    exact ⟨t, h₁.trans h₂, ht⟩

/-! ## A branch that catches its refusal

A witness that the model's runs include the code's case: a branch with a limit of 5 asks (cost
6), is refused its second ask, catches the refusal, and calls a tool, which the gate does not
check. -/

/-- A model call of cost 6. -/
def ask (id : ℕ) : Op := ⟨id, true, 6⟩

/-- A tool call, which the gate does not check. -/
def tool (id : ℕ) : Op := ⟨id, false, 0⟩

/-- Ask, ask again, and call the tool whatever the second ask's answer was. -/
def askAskTool : Prog :=
  .op (ask 1) fun _ => .op (ask 2) fun _ => .op (tool 3) fun _ => .done

theorem caught_refusal_goes_on :
    alone 0 5 0 askAskTool =
      ((0, 1, .ran) ::ₘ (0, 2, .refused) ::ₘ (0, 3, .ran) ::ₘ 0, 6) := rfl

/-! ## One meter shared by every branch -/

/-- An op for the shared meter: an id and a cost. -/
abbrev SharedOp := ℕ × ℕ

/-- One meter shared by every branch, read in the order the ops ran: an op runs while the spend
    so far is under `limit`, and once it is not, this op and every later one is refused. Returns
    the ids that ran. -/
def ranShared (limit : ℕ) : ℕ → List SharedOp → List ℕ
  | _, [] => []
  | spent, o :: rest =>
    if spent < limit then o.1 :: ranShared limit (spent + o.2) rest
    else []

/-- **A shared meter depends on the order.** Two orders of the same ops run different ids: with a
    limit of 10 and each op costing 6, `[a₁, a₂, b₁]` runs `a₁` and `a₂` and refuses `b₁`, while
    `[a₁, b₁, a₂]` runs `a₁` and `b₁` and refuses `a₂`. The meter's read and update are one step,
    as a lock makes them, so the difference survives a lock. -/
theorem shared_gate_order_dependent :
    ∃ l l' : List SharedOp, l.Perm l' ∧ ranShared 10 0 l ≠ ranShared 10 0 l' := by
  refine ⟨[(10, 6), (11, 6), (20, 6)], [(10, 6), (20, 6), (11, 6)], ?_, ?_⟩
  · decide
  · decide

/-- **A lock does not restore the order's independence.** The two orders are permutations, given
    by their constructors so the proof uses no axiom, and each runs two ops before the meter
    trips, so they spend the same; yet they run different ids. A lock makes the meter equal what
    was spent, and here the totals already agree, so a lock cannot see the difference. -/
theorem shared_lock_insufficient :
    let l : List SharedOp := [(10, 6), (11, 6), (20, 6)]
    let l' : List SharedOp := [(10, 6), (20, 6), (11, 6)]
    l.Perm l' ∧ (ranShared 10 0 l).length = (ranShared 10 0 l').length ∧
      ranShared 10 0 l ≠ ranShared 10 0 l' := by
  refine ⟨(List.Perm.swap (20, 6) (11, 6) []).cons (10, 6), ?_, ?_⟩
  · rfl
  · decide

/-! ## Trust check -/

#print axioms drained_run_eq_alone
#print axioms operational_confluent
#print axioms a_run_drains
#print axioms caught_refusal_goes_on
#print axioms shared_gate_order_dependent
#print axioms shared_lock_insufficient

end Effective.Budget
