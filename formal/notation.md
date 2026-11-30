# Background and notation

This page introduces the ideas and notation used in the sketches and correspondence pages.

## The approach

An Effective workflow is a Python generator. It does no I/O of its own: it *yields* operations
(ops), such as "call this tool under this name", "wait for this event", or "append this row to the
ledger", and a *handler* interprets each op and sends the answer back into the generator. The
durable handler keeps two records as it goes:

- the **checkpoints** $C$, a map from an op's name to its recorded result, so a run that crashes
  and restarts can replay what it already did instead of doing it again;
- the **ledger** $L$, an append-only list of business rows (a credit granted, an obligation's
  revision), which is the canonical record of what the firm decided.

The questions that follow each need a different kind of mathematics.

1. **What does one op do to the state?** That is an *operational semantics*: a relation from a
   state and an op to the next state, written as inference rules. Proofs about it go by cases
   over the rules and by induction over runs ([`replay`](sketches/replay.md)).
2. **How do parts compose?** Configs combine with `union` and `over`; branch spends fold at a
   barrier; a gate's verdicts fold over its policies. Each is an *algebra*: a set with operations
   and laws such as associativity. Laws over infinitely many values are proved once, by induction
   and case analysis, in Lean ([`council`](sketches/council.md) and
   [`config-regrouping`](sketches/config-regrouping.md)).
3. **What happens when steps interleave or crash?** Branches run concurrently, workers die, and a
   dead worker's last call may land later. That is a *transition system*: states, a start, and
   steps that may be taken in any order. Its safety properties are proved with *inductive
   invariants* in Lean when the argument generalizes to any number of participants, and checked
   by *model checking* in Quint, which explores every interleaving of a bounded instance
   ([`budget-branches`](sketches/budget-branches.md) and [`write-off`](sketches/write-off.md)).

The work divides among Lean, Quint, and the tests:

| tier | owns | strength | limit |
|---|---|---|---|
| Lean 4 | laws and invariants over unbounded domains | a proof for every input, every number of collectors | the model is ours to write, and a wrong model proves the wrong thing |
| Quint, checked by TLC | interleavings, crashes, liveness under fairness | finds a counterexample trace mechanically; no proof to write | only a bounded instance: so many collectors, so many deaths |
| tests | the correspondence between a model and the Python | runs the real code | samples; proves nothing about the cases it does not run |

The tiers check each other. Lean's laws let a Quint model assume facts instead of re-deriving
them in every state, which keeps its state space small; a Quint counterexample is a concrete
trace a test can replay against the code; and a Lean model's test vectors are run against the
Python by a conformance test.

## Notation

### Sets, partial functions, and lists

| notation | meaning |
|---|---|
| $A \rightharpoonup B$ | the set of *partial* functions from $A$ to $B$: some inputs have no output |
| $A_\bot$ | $A \cup \{\bot\}$, an optional $A$, with $\bot$ for "no value" (Lean: `Option A`, with `none`) |
| $f[x \mapsto v]$ | the function $f$ updated at $x$ to $v$ |
| $\sigma[C := C']$ | the record $\sigma$ with its field $C$ replaced by $C'$ |
| $x :: \ell$, $\ell \cdot x$ | the list $\ell$ with $x$ added at the front, and at the end |
| $\ell \sqsubseteq \ell'$ | $\ell$ is a prefix of $\ell'$ (Lean: `l <+: l'`) |
| $`\{\!\{a, a, b\}\!\}`$ | a *multiset* (bag): order forgotten, repetition kept (Lean: `Multiset`) |
| $X \uplus Y$, $`\biguplus_i X_i`$ | multiset union, which adds multiplicities; a list used where a multiset is expected is read as the bag of its elements |
| $e \simeq e'$ | *Kleene equality* of two expressions that may be undefined: both are undefined, or both are defined and equal |

### Judgments and inference rules

A **judgment** is a statement of a fixed shape that a set of rules says is derivable. For example,
$`\omega \vdash \langle o, \sigma\rangle \Rightarrow r`$ reads "with the effects answered by
$\omega$, op $o$ in state $\sigma$ yields result $r$". The symbol $\vdash$ separates what is held
fixed (left) from what is claimed (right).

An **inference rule** has premises above a line and a conclusion below it, and a name:

$$
\frac{}{0 \in \mathbb{N}}\;\textsf{(Zero)}
\qquad
\frac{n \in \mathbb{N}}{n + 1 \in \mathbb{N}}\;\textsf{(Succ)}
$$

reads "$0$ is a natural number", and "if $n$ is one, so is $n + 1$" (a rule with no premises is
an *axiom*). A judgment holds exactly when it has a **derivation**: a finite tree of rule uses
whose leaves are axioms. Two proof methods follow from that definition, and the proofs use
both:

- **Case analysis on the last rule** (*inversion*): if a judgment holds, some rule concluded it,
  and that rule's premises held. To show something of every derivation of a judgment, consider
  each rule that could conclude it.
- **Induction on derivations**: to show $P$ of every derivable judgment, show that each rule
  preserves $P$ from its premises to its conclusion. This is structural induction over the
  derivation tree. For the two rules above it is ordinary induction on $\mathbb{N}$: a base case
  for $\textsf{Zero}$ and a step for $\textsf{Succ}$.

In Lean an inductive relation *is* a set of rules: each constructor is one rule, its hypotheses
the premises. `Step.lean` writes the rule $\textsf{Replay}$ of [`replay`](sketches/replay.md) as

```lean
| replay {n v σ} (h : σ.C n = some v) : Step ω (.step n) σ (.next v σ)
```

and the Lean tactics `cases h` (case analysis on the last rule) and `induction h` (induction on
derivations) are the two methods above.

### Operational semantics

A **small-step operational semantics** describes a program by how it moves between
configurations, one step at a time. A configuration $\kappa$ bundles the program still to run with
the state it acts on, and the **transition relation** $\kappa \to \kappa'$ is defined by inference
rules, one or more per kind of op. Two derived notions:

- $`\kappa \to^{*} \kappa'`$, the **reflexive-transitive closure** of $\to$: zero or more steps. It
  is itself defined by two rules: $`\kappa \to^{*} \kappa`$, and if $`\kappa \to^{*} \kappa'`$ and
  $\kappa' \to \kappa''$ then $`\kappa \to^{*} \kappa''`$. So a property preserved by one step
  holds along any run that starts with it, by induction on $`\to^{*}`$ (Lean:
  `Relation.ReflTransGen`, with cases `refl` and `tail`).
- A relation is **deterministic** when $\kappa \to \kappa_1$ and $\kappa \to \kappa_2$ imply
  $\kappa_1 = \kappa_2$: the relation is the graph of a partial function.

### Algebras of composition

An **algebra** is a set with operations and the equations they obey. The laws used here, for a
binary operation $\oplus$:

| law | equation |
|---|---|
| associative | $(a \oplus b) \oplus c = a \oplus (b \oplus c)$ |
| commutative | $a \oplus b = b \oplus a$ |
| idempotent | $a \oplus a = a$ |
| identity $e$ | $e \oplus a = a = a \oplus e$; *left* and *right* identity separately |

A set with a total associative operation and an identity is a **monoid**. A commutative monoid is
what a fold over a bag needs: the fold's result cannot then depend on the order of the bag's
elements. Integers under $+$ and $0$, and multisets under $\uplus$ and the empty bag, are
commutative monoids.

Many of Effective's operations can **refuse**: two configs that bind a name to different values do
not combine. Such an operation is **partial**, $\oplus : A \times A \to A_\bot$, and its laws are
stated with $\simeq$: "associative" means both groupings refuse, or both succeed with equal
results, where a grouping refuses as soon as an inner composition does. A law that fails is shown
by a **witness**: concrete arguments on which the two sides differ. A witness is a theorem too,
and it keeps the documentation from promising a law the code does not have.

### Interleavings, transition systems, and invariants

When several branches run at once, a **schedule** picks which branch takes the next step; an
**interleaving** is the sequence of steps one schedule produces. Replay needs the result to be
**schedule-independent**: every run from the same start to the end yields the same observable,
since a replay may schedule the branches differently from the recorded run. (The general notion,
*confluence*, asks that any two diverging runs can be brought back together; the sketches need
only the agreement of complete runs.)

A **transition system** is a set of states $S$, a set of initial states
$\mathit{Init} \subseteq S$, and a step relation $\to$ on $S$. A state is **reachable** when some
run from an initial state reaches it:
$`\mathit{Reach} = \{ s \mid \exists s_0 \in \mathit{Init}.\; s_0 \to^{*} s \}`$. A
**safety property** $P$ says nothing bad ever happens: $\mathit{Reach} \subseteq P$. A **liveness
property** says something good eventually happens. It usually needs a **fairness** assumption:
*weak fairness* of an action says that if the action stays enabled (some step of it is possible)
from some point on, it is eventually taken.

An **invariant** is a property of every reachable state. The standard way to prove one is to find
an **inductive invariant** $I$:

$$
\mathit{Init} \subseteq I
\qquad\text{and}\qquad
\forall s, s'.\; s \in I \wedge s \to s' \implies s' \in I
\qquad\text{and}\qquad
I \subseteq P .
$$

The start and the step conditions make $I$ hold of every reachable state, by induction on the run,
and $I \subseteq P$ then gives $P$. The property you care about is seldom inductive by itself: a
step can break it from a state that satisfies it but that no run reaches. Finding $I$ means
*strengthening* $P$ with facts that rule such states out, until each step preserves the
conjunction. [`write-off`](sketches/write-off.md) shows one such fact at work.

**Model checking** decides $\mathit{Reach} \subseteq P$ for a finite instance by visiting every
reachable state. Quint writes a transition system as a set of state variables, an `init` action,
and a `step` action relating each variable `x` to its next value `x'`; TLC, the checker run here,
enumerates the reachable states and returns a counterexample trace when a property fails.
