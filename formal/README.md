# Effective's formal work: an introduction and four proof sketches

This page introduces Effective's formal models and four of the proofs about them, with how each
meets the code and the tests, and where each stops. It is written for a reader with a strong
undergraduate background in computer science: induction, sets and functions, and reading code,
but not necessarily inference rules, operational semantics or model checking. The notation
section introduces what the sketches use; each sketch introduces its own symbols.

The sketches are a sample of four claims, chosen to cover the kinds of argument the formal work
makes. They are not all of it: [`lean/README.md`](lean/README.md) lists every Lean theorem, and
[`quint/README.md`](quint/README.md) every Quint model and the properties it checks.

| sketch | what it shows | technique | tools |
|---|---|---|---|
| [1](#1-replay-reproduces-a-run) | replaying a recorded run gives the same outcome without re-running its effects, and the ledger only grows | operational semantics; case analysis on rules; induction on runs | Lean |
| [2](#2-the-config-combinators-algebra) | `union` composes configs as a commutative, idempotent, associative partial operation; `over` is an ordered update, with right identity and no associativity | algebraic laws of a partial operation; counterexample witnesses; test vectors | Lean, conformance tests |
| [3](#3-budget-accrual-under-gather-is-schedule-independent) | with a budget per branch, the branches of a `gather` run the same ops whatever order their steps interleave in; with one shared budget, even behind a lock, which ops run depends on the order | interleavings; a conserved quantity | Lean and Quint |
| [4](#4-a-write-off-survives-its-collectors-death) | a write-off is accounted for whatever collectors die, and whenever their late steps land | transition systems; an inductive invariant; one model admitting every run of another | Lean and Quint together |

## Contents

- [The approach](#the-approach)
- [Notation](#notation)
- [How a proof meets the code](#how-a-proof-meets-the-code)
- [How to read a sketch](#how-to-read-a-sketch)
- The four sketches
- [Keeping the sketches true](#keeping-the-sketches-true)

## The approach

An Effective workflow is a Python generator. It does no I/O of its own: it *yields* operations
(ops), such as "call this tool under this name", "wait for this event" or "append this row to the
ledger", and a *handler* interprets each op and sends the answer back into the generator. The
durable handler keeps two records as it goes:

- the **checkpoints** $C$, a map from an op's name to its recorded result, so a run that crashes
  and restarts can replay what it already did instead of doing it again;
- the **ledger** $L$, an append-only list of business rows (a credit granted, an obligation's
  revision), which is the canonical record of what the firm decided.

Three questions follow, and each needs a different kind of mathematics.

1. **What does one op do to the state?** That is an *operational semantics*: a relation from a
   state and an op to the next state, written as inference rules. Proofs about it go by cases
   over the rules and by induction over runs (sketch 1).
2. **How do parts compose?** Configs combine with `union` and `over`; branch spends fold at a
   barrier; a gate's verdicts fold over its policies. Each is an *algebra*: a set with operations
   and laws such as associativity. Laws over infinitely many values are proved once, by
   induction and case analysis, in Lean (sketch 2).
3. **What happens when steps interleave or crash?** Branches run concurrently, workers die, and a
   dead worker's last call may land later. That is a *transition system*: states, a start, and
   steps that may be taken in any order. Its safety properties are proved with *inductive
   invariants* in Lean when the argument generalizes to any number of participants, and checked
   by *model checking* in Quint, which explores every interleaving of a bounded instance
   (sketches 3 and 4).

The work divides between three tiers:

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

### Sets, partial functions and lists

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
whose leaves are axioms. Two proof methods follow from that definition, and every sketch below
uses them:

- **Case analysis on the last rule** (*inversion*): if a judgment holds, some rule concluded it,
  and that rule's premises held. To show something of every derivation of a judgment, consider
  each rule that could conclude it.
- **Induction on derivations**: to show $P$ of every derivable judgment, show that each rule
  preserves $P$ from its premises to its conclusion. This is structural induction over the
  derivation tree. For the two rules above it is ordinary induction on $\mathbb{N}$: a base case
  for $\textsf{Zero}$ and a step for $\textsf{Succ}$.

In Lean an inductive relation *is* a set of rules: each constructor is one rule, its hypotheses
the premises. `Step.lean` writes the rule $\textsf{Replay}$ of sketch 1 as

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

- $`\kappa \to^{*} \kappa'`$, the **reflexive-transitive closure** of $\to$: zero or more steps.
  It is itself defined by two rules: $`\kappa \to^{*} \kappa`$, and if
  $`\kappa \to^{*} \kappa'`$ and $\kappa' \to \kappa''$ then $`\kappa \to^{*} \kappa''`$. So a
  property preserved by one step holds along any run, by induction on $`\to^{*}`$ (Lean:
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

### Interleavings, transition systems and invariants

When several branches run at once, a **schedule** picks which branch takes the next step; an
**interleaving** is the sequence of steps one schedule produces. Replay needs the result to be
**schedule-independent**: every run from the same start to the end yields the same observable,
since a replay may schedule the branches differently from the recorded run. (The general notion,
*confluence*, asks that any two diverging runs can be brought back together; the sketches need
only the agreement of complete runs.)

A **transition system** is a set of states $S$, a set of initial states $\mathit{Init} \subseteq S$,
and a step relation $\to$ on $S$. A state is **reachable** when some run from an initial state
reaches it: $`\mathit{Reach} = \{ s \mid \exists s_0 \in \mathit{Init}.\; s_0 \to^{*} s \}`$. A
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

The first two make $I$ hold of every reachable state, by induction on the run; the third gives $P$.
The property you care about is seldom inductive by itself: a step can break it from a state that
satisfies it but that no run reaches. Finding $I$ means *strengthening* $P$ with facts that rule
such states out, until each step preserves the conjunction. Sketch 4 shows one such fact at work.

**Model checking** decides $\mathit{Reach} \subseteq P$ for a finite instance by visiting every
reachable state. Quint writes a transition system as a set of state variables, an `init` action,
and a `step` action relating each variable `x` to its next value `x'`; TLC, the checker run here,
enumerates the reachable states and returns a counterexample trace when a property fails.

## How a proof meets the code

A proof is about a model, so each sketch says how the model corresponds to the Python. Four
mechanisms carry that correspondence, and the gate runs each:

| mechanism | what it is | example |
|---|---|---|
| **vectors** | a Lean program evaluates the model on finite inputs and writes the answers to JSON; a pytest runs the same inputs through the Python and compares | `ConfigVectors.lean` writes `formal/config_vectors.json`; `tests/test_config_conformance.py` reads it |
| **teeth** | a design rule in a Quint model is a boolean; the gate flips it to the rejected design and requires the checker to find a counterexample | `budget_confluence.qnt`'s `sharedMeter`, `write_off.qnt`'s `takeBack` |
| **witnesses** | a property stating that some situation never happens, registered as one that must *fail*: the checker must reach that situation, so a passing invariant was checked over runs that matter | `budget_confluence.qnt`'s `neverAtTerminal`, `write_off.qnt`'s `neverLate` |
| **trace replay** | a counterexample trace is replayed against the code as a test | `sla_cap_unguarded.trace.txt`, replayed by `tests/test_agent_firm_cap_schedules.py` |

`just formal` builds the Lean and type-checks the Quint; `just formal-verify` runs every registered
check, witness and tooth in `scripts/formal_checks.sh`, in a network-less container, and
`just formal-verify-slow` the slower checks in `scripts/formal_checks_slow.sh`.

## How to read a sketch

Each sketch has the same fields:

| field | what it holds |
|---|---|
| **Claim** | the property, and what is compared when it says two things agree |
| **Example** | a concrete instance |
| **Statement** | the judgment or equation, in the notation above |
| **Proof** | the key steps, and the idea that makes them go through |
| **Anchors** | the Lean theorems and Quint properties |
| **Code** | the Python that implements the rule |
| **Tests** | the tests that run the code against the claim |
| **Assumptions** | what the proof takes as given |
| **Exclusions** | stronger readings that are not proved, or are false |

---

## 1. Replay reproduces a run

**Claim.** One op in one state has at most one outcome; once an op's result is recorded, its step
returns the recorded result without asking the effect again; and along any run the ledger only
grows, with no event id twice. Together these are why a crashed run, restarted against its
checkpoints, retraces what it did.

**Example.** A workflow calls `search` under the name $n$ and the call returns $v$, recorded as
$C(n) = v$. The worker dies. On restart the workflow yields the same op; the handler finds $C(n)$
and returns $v$ without calling `search`, so the workflow's next op is the one it yielded the
first time.

**Statement.** The model fixes the effects as an *oracle* $\omega$: a function giving the result a
call under each name would return. A state is $\sigma = \langle C, L, E\rangle$: checkpoints
$C : \mathsf{Name} \rightharpoonup \mathsf{Val}$, the ledger $L$ a list of event ids, delivered
events $E : \mathsf{Event} \rightharpoonup \mathsf{Val}$. The judgment
$`\omega \vdash \langle o, \sigma\rangle \Rightarrow r`$ has three kinds of result:
$\mathsf{next}(v, \sigma')$ resumes the workflow with $v$; $\mathsf{commit}(\sigma')$ follows a
ledger write; $\mathsf{parked}(e)$ suspends until event $e$. The rules, one per constructor of
`Step.lean`'s `Step`:

$$
\frac{C(n) = \bot}{\omega \vdash \langle \mathsf{step}\,n, \sigma\rangle \Rightarrow
  \mathsf{next}(\omega(n),\, \sigma[C := C[n \mapsto \omega(n)]])}\;\textsf{(Run)}
\qquad
\frac{C(n) = v}{\omega \vdash \langle \mathsf{step}\,n, \sigma\rangle \Rightarrow
  \mathsf{next}(v,\, \sigma)}\;\textsf{(Replay)}
$$

$$
\frac{E(e) = v}{\omega \vdash \langle \mathsf{await}\,e, \sigma\rangle \Rightarrow
  \mathsf{next}(v,\, \sigma)}\;\textsf{(Resume)}
\qquad
\frac{E(e) = \bot}{\omega \vdash \langle \mathsf{await}\,e, \sigma\rangle \Rightarrow
  \mathsf{parked}(e)}\;\textsf{(Park)}
$$

$$
\frac{i \notin L}{\omega \vdash \langle \mathsf{ledger}\,i, \sigma\rangle \Rightarrow
  \mathsf{commit}(\sigma[L := L \cdot i])}\;\textsf{(Append)}
\qquad
\frac{i \in L}{\omega \vdash \langle \mathsf{ledger}\,i, \sigma\rangle \Rightarrow
  \mathsf{commit}(\sigma)}\;\textsf{(Idem)}
$$

A forward move $\sigma \to_\omega \sigma'$ is any op whose result continues into $\sigma'$
(`Advances`): $\mathsf{next}(v, \sigma')$ or $\mathsf{commit}(\sigma')$, never $\mathsf{parked}$.
The theorems:

1. *Determinism* (`step_deterministic`): $`\omega \vdash \langle o, \sigma\rangle \Rightarrow
   r_1`$ and $`\omega \vdash \langle o, \sigma\rangle \Rightarrow r_2`$ imply $r_1 = r_2$.
2. *Replay stability* (`replay_stable`): if $C(n) = v$ and
   $`\omega \vdash \langle \mathsf{step}\,n, \sigma\rangle \Rightarrow r`$, then
   $r = \mathsf{next}(v, \sigma)$; $\omega(n)$ does not occur in $r$.
3. *Append-only* (`ledger_monotone`): $`\sigma \to_\omega^{*} \sigma'`$ implies
   $L \sqsubseteq L'$; and *no duplicates* (`advance_nodup`): if $L$ has no repeated id, neither
   has $L'$ after a forward move.

**Proof.**

1. Case analysis on both derivations. Each op has two rules, so there are few pairs to consider.
   Two different rules for the same op have contradictory premises: $C(n) = \bot$ against
   $C(n) = v$, $E(e) = v$ against $E(e) = \bot$, $i \notin L$ against $i \in L$. No state
   satisfies both, so the pair cannot occur. The same rule twice produces the same result, since
   each rule's result is a function of its inputs. The rules were written so that each op's
   guards are mutually exclusive, and the theorem checks that they are; in Lean it is one line,
   `cases h₁ <;> cases h₂ <;> simp_all`.
2. Case analysis on the one derivation. $\textsf{Run}$ needs $C(n) = \bot$, contradicting
   $C(n) = v$, so the rule was $\textsf{Replay}$, whose result is $\mathsf{next}(v, \sigma)$.
3. First one step: by case analysis on the rule, every rule but $\textsf{Append}$ leaves $L$
   unchanged, and $\textsf{Append}$ gives $L \cdot i$, of which $L$ is a prefix
   (`advance_ledger_mono`). Then induction on $`\to_\omega^{*}`$: for zero steps
   $L \sqsubseteq L$; for a run extended by one step, the induction hypothesis
   $L \sqsubseteq L'$ and the one-step lemma $L' \sqsubseteq L''$ give $L \sqsubseteq L''$ by
   transitivity of $\sqsubseteq$. No duplicates is the same case analysis: $\textsf{Append}$ adds
   $i$ only under the premise $i \notin L$.

Why replay follows: replay is the same relation run again with $C$ populated. By (2) a recorded
step never reads $\omega$, and by (1) every step has one outcome, so a replay that yields the same
ops reaches the same results. That the workflow yields the same ops is the generator's
determinism, an assumption below.

**Anchors.** `formal/lean/Effective/Step.lean`: `Step`, `step_deterministic`, `replay_stable`.
`formal/lean/Effective/Ledger.lean`: `advance_ledger_mono`, `ledger_monotone`, `advance_nodup`,
`ledger_idem`. The full relation also has rules for `sleep` and `gather`, which this model leaves
out.

**Code.** `DurableHandler._handle` (`src/effective/handlers/durable.py`) sends each checkpointed
op, a step, a ledger append or read, a stored artifact, through `_checkpoint` and so through
`ctx.step(name, thunk)`; waits, sleeps and the structural ops take their own paths.
`SqliteTaskContext.step` (`src/effective/engines/sqlite.py`) returns the stored checkpoint when
one exists ($\textsf{Replay}$) and otherwise runs the thunk and writes its result ($\textsf{Run}$).
`SqliteLedger.append` (`src/effective/engines/sqlite.py`) and `PostgresLedger.append`
(`src/effective/ledger.py`) insert with `ON CONFLICT (event_id) DO NOTHING` ($\textsf{Append}$,
$\textsf{Idem}$), and a trigger on each engine refuses `UPDATE` and `DELETE`.

**Tests.** `tests/test_conformance.py`: `test_crash_at_every_op_replays_to_identical_outcome`
crashes a run before each op in turn, on SQLite and Postgres, and checks the replay's outcome;
`test_ledger_is_append_only` checks the idempotent append and the refused update and delete.

**Assumptions.**
- The effects are an oracle $\omega$ fixed for the run: determinism is relative to the answers
  the world gives.
- The workflow generator is deterministic: given the same answers it yields the same ops. This is
  argued, and checked by the workflow lint, not modeled.
- Names are injective: two different ops never share a checkpoint name. `Keys.lean` proves this
  of the key structure; that serializing a key to a string keeps it injective is held by
  construction and by tests, not proved.

**Exclusions.**
- An effect runs at most once only if its result was recorded. A crash after a call returned and
  before its checkpoint was written runs the call again on replay
  (`test_post_thunk_crash_re_runs_a_landed_effect`); idempotency keys are what make that second
  call safe.
- `sleep`, `gather` and the other compound ops are not in this model. Branch naming under
  `gather` is `Keys.lean`'s, and its interleavings `gather.qnt`'s.
- One task writes the ledger here. Several attempts of one task writing it, and the engine's
  refusal of a superseded attempt's append, are outside this model; `tests/test_ledger_fence.py`
  tests that refusal on both engines.

---

## 2. The config combinator's algebra

**Claim.** `union` composes configs as a partial operation that is commutative, associative
wherever defined, and, on well-formed configs, idempotent with the empty config as its identity: a
partial commutative idempotent monoid on well-formed configs. `over` applies an ordered update:
it has a right identity, no left identity, and is not associative. "Equal" here compares whether
the result is defined and, when it is, every name's schema, value and history of layers.

**Example.** In the README's example, `FIRM` binds `critic` to `True`.
`NO_CRITIC = cfg.over(FIRM, cfg.given("critic", False), layer="no-critic")` updates it, and
the history records the layer: `cfg.history(NO_CRITIC, 'critic') == ('no-critic',)`. Composing
instead, `cfg.union(FIRM, cfg.given("critic", False))` refuses with `Conflict`: `union`
combines parts that agree, and these two bind one name to two values.

**Statement.** A config is a function $c : \mathsf{Path} \to \mathsf{Entry}_\varepsilon$, where
$\varepsilon$ marks a path the config does not declare, and an entry holds a schema and, when the
name is bound, a value and its history of layers. A config is *well-formed*, $\mathsf{WF}(c)$, when
no declared path is a proper prefix of another. Composition can refuse, written $\bot$, which is
distinct from $\varepsilon$: composing two parts that both leave a path undeclared succeeds, with
the path undeclared. `union` is defined pointwise. At one path, taking the first case that applies:

$$
\varepsilon \sqcup y = y \qquad x \sqcup \varepsilon = x \qquad
e_1 \sqcup e_2 =
\begin{cases}
\bot\ \text{(mistyped)} & \text{if } e_1, e_2 \text{ declare different schemas}\\
\bot\ \text{(conflict)} & \text{if both bind, to different values}\\
\text{the schema, unbound} & \text{if neither binds}\\
\text{the schema and the one binding} & \text{if exactly one binds}\\
\text{the schema, the value, the histories joined} & \text{if both bind the same value}
\end{cases}
$$

and $a \sqcup b$ is defined when it is defined at every path and the result is well-formed. The
laws, the first two for any configs, the others for well-formed $a$:

| law | statement | theorem |
|---|---|---|
| commutative | $a \sqcup b \simeq b \sqcup a$ | `both_comm` |
| associative where defined | $(a \sqcup b) \sqcup c \simeq a \sqcup (b \sqcup c)$ | `both_assoc` |
| idempotent | $a \sqcup a = a$ | `both_idem` |
| identity | $\varnothing \sqcup a = a = a \sqcup \varnothing$, where $\varnothing$ declares nothing | `both_empty_left`, `both_empty_right` |

For `over`, write $a \triangleleft_\ell b$ for "update the base $a$ with the change $b$ at layer
$\ell$". Every path $b$ declares, bound or not, must be one $a$ declares, or the update refuses
(`Undeclared`); each value $b$ binds must be admitted by $a$'s schema for that path, or it refuses
(`mistyped`). The result keeps $a$'s declarations, takes $b$'s values, and appends $\ell$ to the
history of each path $b$ binds.

| law | statement | theorem |
|---|---|---|
| right identity | $a \triangleleft_\ell \varnothing = a$ | `over_empty` |
| no left identity | when at least one schema exists, no $e$ has $e \triangleleft_\ell c = c$ for every $c$ | `over_no_left_identity` |
| not associative | some $a, b, c$ have $(a \triangleleft_B b) \triangleleft_C c$ defined and $a \triangleleft_B (b \triangleleft_C c)$ refused | `over_not_assoc` |
| disjoint updates commute | updates binding disjoint paths give the same config in either order | `over_disjoint_comm` |
| a later update overwrites | when the compositions succeed and the later update binds a path wherever the earlier one does, the value is the later update's alone, and the history is the base's followed by each layer that bound the path, in order | `over_overwrites` |

**Proof.** Two ideas carry the `union` laws.

*Reduce to one path.* Each law of configs follows from the same law at a single path, because
`union` works path by path. At one path each argument has one of three shapes (undeclared,
declared and unbound, bound), so associativity there has $3^3 = 27$ cases (`bothD_assoc`). Each
closes by deciding the schema and value equalities and by the associativity of the history join
`hjoin`. That join treats an empty history as neutral, so a chain of layers applied in order keeps
its order; two nonempty histories join by `hmerge`, which keeps them when they agree and otherwise
takes the sorted set of their layers. Rather than compare `hmerge`'s two groupings directly, both
are shown equal to one three-way merge (`hmerge_left`, `hmerge_right`), a common technique: prove
each side equal to a normal form.

*Lift, then check well-formedness.* Lifting a pointwise law to configs needs the composition
defined at every path (`lift_eq_some`). Well-formedness is the one condition that is not
pointwise: it speaks of two paths at once. Suppose $(a \sqcup b) \sqcup c = d$, defined. At each
path, pointwise associativity gives a successful $b \sqcup c$ there, and these assemble into a
config. The other grouping needs that config well-formed, which nothing on the first side checked.
It holds because it declares only paths $d$ declares (`bothD_isSome`), and a config declaring a
subset of a well-formed config's paths is well-formed (`WF_mono`). The symmetric argument gives the
converse.

The `over` non-laws are witnesses. *No left identity*: a left identity $e$ would give
$e \triangleleft \varnothing = \varnothing$, so $e = \varnothing$ by the right identity; but
$\varnothing \triangleleft c$ refuses any $c$ that declares a path, since the empty base declares
nothing, and such a $c$ exists once there is a schema to declare it with. *Not associative*: let
$a$ bind `x` and `y`, $b$ bind `x`, and $c$ bind `y`, every value admitted (the theorem instantiates
the schemas as one schema and the values as natural numbers). Updating $a$ by $b$ and then by $c$
succeeds. Grouping the updates first computes $b \triangleleft c$, which refuses: $b$ does not
declare `y`. Regrouping updates can change whether the composition succeeds.

**Anchors.** `formal/lean/Effective/Config.lean`: the laws above, `within_both` (a prefix
distributes over `both`, the Lean model's name for Python's `union`) and `canonical_perm` (the digest's input
ignores the order names were bound in). `formal/lean/Effective/ConfigRefine.lean` proves that the
finite evaluator the vectors run (`bothF`, `overF`) computes this algebra, so a vector row is the
algebra's answer and not only an evaluator's.

**Code.** `union` and `over` in `src/effective/config/combinator.py`, read as `cfg.union` and
`cfg.over`. The Lean model names the operation `both`, so its theorems are `both_comm` and the rest.

**Tests.** `tests/test_config_conformance.py` runs every row of `formal/config_vectors.json`
through the Python and, over each row's parts, checks that `union` commutes, groups either way, and
that `within` distributes over it. `tests/test_config_laws.py` states the laws and non-laws
directly, `test_over_is_not_associative` among them.

**Assumptions.**
- Values and schemas are abstract types with decidable equality, and "this schema admits this
  value" is an abstract predicate: the laws hold for any value language. The vectors instantiate
  both.
- Python raises an exception where the model refuses. When several paths refuse at once, which
  exception Python raises first can depend on dictionary order, so the laws are about definedness.
  The conformance test accepts any refusal the model lists for the exception's type, except
  `Undeclared`, which `over` raises before anything else and must name every undeclared path.

**Exclusions.**
- The laws speak of whether a composition is defined, not of which refusal it raises.
- A value's canonical form and the secret's tag are `ConfigValue.lean`'s; the digest's hash
  function is not modeled.

---

## 3. Budget accrual under `gather` is schedule-independent

**Claim.** Give each branch of a `gather` its own budget, and every run that drains the branches
executes the same multiset of op ids, whatever order the branches' steps interleave in. Give them
one shared budget instead, and which ops execute depends on the order, even when each read and
update of the shared meter is atomic. The observable compared is the multiset of executed op ids:
which ops ran, not in what order, and not what they spent.

**Example.** Two branches: $a = [a_1, a_2]$ and $b = [b_1]$, each op costing 6. With one shared
meter and a limit of 10, an op runs while the spend so far is under the limit. The schedule
$a_1, a_2, b_1$ runs $a_1$ (spend 6) and $a_2$ (spend 12) and refuses $b_1$; the schedule
$a_1, b_1, a_2$ runs $a_1$ and $b_1$ and refuses $a_2$. Both spend 12, but they ran different
ops, so a replay that schedules differently would decide differently. With a budget of 5 per
branch, branch $a$ runs $a_1$ and refuses $a_2$, and branch $b$ runs $b_1$, on every schedule:
$`\{a_1, b_1\}`$.

**Statement.** An op $o$ has an id $\mathsf{id}(o)$ and a cost $\mathsf{cost}(o) \in \mathbb{N}$.
Let $\mathsf{ran}_p(s, \ell)$ be the ids of the ops of the list $\ell$ that run under a meter that
starts at $s$ with budget $p$: walk $\ell$, running each op while the meter is under $p$ and
adding its cost, and stop at the first op that finds the meter at $p$ or over. A configuration is
$\kappa = \langle B, X\rangle$: a multiset $B$ of running branches, each a pair (remaining ops,
meter), and the multiset $X$ of ids executed so far. With per-branch budget $p$, the interleaved
semantics has three rules, and the schedule is the choice of which branch in $B$ steps:

$$
\frac{s < p}
     {p \vdash \langle (o :: r,\, s) :: B,\; X\rangle \to
      \langle (r,\, s + \mathsf{cost}(o)) :: B,\; X \uplus \{\!\{\mathsf{id}(o)\}\!\}\rangle}\;\textsf{(Run)}
$$

$$
\frac{s \ge p}
     {p \vdash \langle (o :: r,\, s) :: B,\; X\rangle \to \langle B,\; X\rangle}\;\textsf{(Halt)}
\qquad
\frac{}{p \vdash \langle ([\,],\, s) :: B,\; X\rangle \to \langle B,\; X\rangle}\;\textsf{(Drained)}
$$

Here $x :: B$ is $B$ with $x$ added, and since $B$ is a multiset a rule may pick *any* branch. The
start is $\kappa_0$, every branch with meter 0 and nothing executed:

$$
\kappa_0 = \langle \{\!\{(b, 0) \mid b \in \mathit{branches}\}\!\},\; \{\!\{\}\!\}\rangle .
$$

The theorem (`operational_run_eq_executedB`) concerns runs that drain every branch:

$$
p \vdash \kappa_0 \to^{*} \langle \{\!\{\}\!\},\, X\rangle
\quad\implies\quad
X = \biguplus_{b \in \mathit{branches}} \mathsf{ran}_p(0, b).
$$

So every draining run, under every schedule, ends with the same $X$, and two draining runs agree
(`operational_confluent`).

**Proof.** There are $(km)!/(m!)^k$ interleavings of $k$ branches of $m$ ops each. The proof
avoids enumerating them by exhibiting a **conserved quantity**, a value no step changes, like a
loop invariant over the whole run:

$$
\Phi(\langle B, X\rangle) \;=\; X \;\uplus\; \biguplus_{(r,\, s) \in B} \mathsf{ran}_p(s, r),
$$

what has run, plus what each branch will still run from where it is. Each rule preserves $\Phi$:

- $\textsf{Run}$: since $s < p$, $`\mathsf{ran}_p(s, o :: r) = \mathsf{id}(o) :: \mathsf{ran}_p(s
  + \mathsf{cost}(o), r)`$. The step moves $\mathsf{id}(o)$ from the branch's remaining
  contribution into $X$, and the total is unchanged.
- $\textsf{Halt}$: since $s \ge p$, $\mathsf{ran}_p(s, o :: r) = [\,]$. The branch removed
  contributed nothing.
- $\textsf{Drained}$: $\mathsf{ran}_p(s, [\,]) = [\,]$, likewise.

Each case is a computation on one branch, and that is why no case depends on the schedule: no
step reads another branch's meter. By induction on $`\to^{*}`$, $\Phi$ at the end equals
$\Phi(\kappa_0)$. At the start $X$ is empty, so $`\Phi(\kappa_0) = \biguplus_b \mathsf{ran}_p(0,
b)`$; at a drained end $B$ is empty, so $\Phi = X$. Hence $`X = \biguplus_b \mathsf{ran}_p(0, b)`$
(`step_preserves_finalFrom`, then `operational_run_eq_executedB`).

The shared meter fails for the reason this argument works: its gate reads a meter every branch
writes, so it computes a fold over the *ordered* sequence of steps, and the example above is the
witness (`shared_gate_order_dependent`). Making each read-and-update atomic, a lock, changes
nothing: the model's steps are already atomic, and the two schedules still run different ops
(`shared_lock_insufficient`). A lock prevents lost updates to the meter; it cannot make the trip
point independent of the order.

**Lean and Quint together.** Lean proves the claim for every set of branches and every budget.
`formal/quint/budget_confluence.qnt` writes the same gate as a Quint transition system on the
example's branches, with the design as a boolean `sharedMeter`, and TLC visits every interleaving.
The encoding differs in small ways: ids are unique in the example, so a set of ids replaces the
multiset, and a drained branch stays in the list as an empty one rather than leaving it.

- `confluent`, "every terminal state executed $`\{a_1, b_1\}`$", holds with per-branch meters;
- the tooth flips `sharedMeter` to `true`, and TLC returns the schedule $a_1, a_2, b_1$: the Lean
  witness found again by stepping a model written apart from the proof;
- the witness `neverAtTerminal` must fail, so a terminal state is reached and `confluent` does not
  hold merely because no run ends.

Lean's theorem covers every input; the Quint run shows the divergence is reachable by stepping the
model, and that the model's gate agrees with Lean's on the example.

**Anchors.** `formal/lean/Effective/Budget.lean`: `Step`, `finalFrom`,
`step_preserves_finalFrom`, `operational_run_eq_executedB`, `operational_confluent`,
`shared_gate_order_dependent`, `shared_lock_insufficient`. `formal/quint/budget_confluence.qnt`:
`confluent`, the tooth on `sharedMeter`, the witness `neverAtTerminal`.

**Code.** `DurableHandler._run_gather` (`src/effective/handlers/durable.py`) runs each branch in a
child handler with a meter of its own, and at the barrier adds each child's meter into the
parent's, in branch-index order. The handler's built-in measured-budget check is off inside a
branch (`_enforce_measured` does nothing there). A budget policy in a gate still runs in a branch,
and reads the root handler's meter, which counts the branches' spend only once the barrier folds
it: a policy can refuse a budget already spent before the `gather`, and no branch's spend moves the
reading during it. There is no built-in gate on a branch's own accumulating subtotal, so the
per-branch gate the theorem covers is not built; the shared gate it rules out is not built either.
The code's spend is a float (`Usage` in `src/effective/cost.py`), and float addition is not
associative, so the fold's fixed branch-index order, not commutativity, is what makes the total
independent of the order the branches finished in, for fixed recorded usage. Lean's costs are
natural numbers; it does not prove the floating-point accumulation.

**Tests.** `tests/test_budget_accrual.py::test_v1_gather_folds_branch_subtotals_into_parent_in_index_order`;
`tests/test_gate_meter.py::test_a_gate_in_a_branch_reads_the_root_spend` runs a nested `gather`
under whatever schedule the run gives and under two forced ones, the leaves in order and reversed,
on both engines, and checks that each leaf's gate reads the same spend, the spend from before the
outer `gather`.

**Assumptions.**
- An op's cost is known when it runs, and a branch accrues only into its own meter.
- A branch whose budget is spent stops: its remaining ops do not run (the model's $\textsf{Halt}$).
- The compared runs start from the same branches with the same costs.

**Exclusions.**
- The order ops run in, and when, are schedule-dependent; only the multiset of ids run is not.
- What is proved about runs is for runs that drain every branch, not for a run cut off midway.
- A spend pool shared across tasks is not built.

---

## 4. A write-off survives its collector's death

**Claim.** An obligation's collector writes off what an invoice still owes: it claims a
`writing-off` revision on the ledger, posts a credit memo at the ERP (the accounting system),
applies the memo to the invoice, and keeps the write-off only if the invoice then owes nothing;
otherwise it unapplies and reverses the memo and takes the write-off back. Collectors die, a
successor takes up the work, and a dead collector's one step in flight, an ERP call or a ledger
write, may land at any later time. Whatever the number of collectors, deaths, revisions, refusals
and retries, every reachable state satisfies the properties below. *Quiet* means no collector is
running or could be spawned, the settlement's credit has ended posted or unposted, no discharged
obligation is still owed money, and the head of the revision chain is not `writing-off`.

| property | in words |
|---|---|
| `memosAccounted` | in a quiet state, every memo posted is reversed, or matched in full under a written-off head, or recorded stranded under a breached one, and a retired key posted none |
| `writtenOffHeld` | a written-off head's memo stands, applied |
| `writeOffsRecorded` | a write-off is kept only on a statement owing nothing, and in a quiet state a debt a memo forgave is not recorded as discharged |
| `approvedWriteOffs` | a write-off is claimed only on the revision a person approved, or held again by a successor under the same keys |
| `nothingAfterWriteOff` | no credit lands on a written-off obligation |

Lean proves `writtenOffHeld` of every reachable state; the Quint model states it of quiet states
only.

**Example.** Collector 1 is approved to write off 18,000 dollars, claims revision $w$, posts memo
$M$ under $w$'s key, sends the apply of $M$, and dies with that apply in flight. Collector 2 reads
the head, $w$, a write-off it did not start. It lands a revision of its own on $w$, then retires
$w$'s memo key at the ERP, which answers that $M$ was posted under it; it unapplies $M$, which
marks the apply's key undone even though no apply has landed, reverses $M$, records what is still
owed, and asks for approval again. Collector 1's apply then lands, finds its key undone, and
changes nothing. A dead collector's late ledger write is a separate trace: it was writing on $w$,
the head has moved to collector 2's revision, and it lands nothing.

**Statement.** The model is a transition system whose state holds the ledger's chain of
revisions, the ERP's memo and match per key, each collector's stage, and the settlement's credit.
Its steps are each collector's action (`Act`), the environment's (`Env`: a death, a spawn, the
settlement, a payment, a chargeback), and the two ends of a death: a dead collector's step in
flight lands late (`late`) or is lost (`lost`). The theorems:

$$
\mathit{Init}(s_0) \implies \mathit{Inv}(s_0)
\qquad
\mathit{Inv}(s) \wedge s \to s' \implies \mathit{Inv}(s')
\qquad
s \in \mathit{Reach} \implies \mathit{Inv}(s)
$$

(`Inv.init`, `Inv.step`, `Reachable.inv`). From $\mathit{Inv}$ follow `writtenOffHeld`,
`writeOffsRecorded`, `approvedWriteOffs` and `nothingAfterWriteOff` in every reachable state, and
`memosAccounted` in every reachable quiet state. The collectors are any type $\iota$, so the
theorems are for any number of them; the bounds on deaths, refusals and retries are parameters
with no fixed value.

**Proof.** The properties are not inductive alone, and the proof strengthens them to an invariant
$\mathit{Inv}$ of 27 clauses, each a definition. Three clauses carry the safety argument, about
one memo key and the head of the chain:

| clause | says |
|---|---|
| `AppliedPosted` | a match stands only under a memo that stands |
| `PostedHead` | a memo stands only under the head's key, with the head writing-off, written-off or breached |
| `WrittenOffHead` | under a written-off head the memo is matched in full and nothing is owed |

The rest make those three inductive. One case shows how. Consider a state in which a memo is
posted and applied, and a collector's next step is to reverse it. That state satisfies
`AppliedPosted`, since the memo stands. Reversing it would leave a match standing under a memo
that no longer stands, breaking `AppliedPosted`. So `AppliedPosted` alone is not inductive. No run
reaches that state, because a collector unapplies before it reverses, and the clause
`ReverseAfterUnapply` says so: a collector about to reverse a memo has its apply's key undone.
With that clause in the invariant, the reverse step preserves `AppliedPosted`, and the lemma
`AppliedPosted.act` takes exactly the two clauses as hypotheses. The other strengthening clauses
say what each collector's stage implies about the revision it holds: each collector past its
claim holds a `writing-off` revision of its own, keyed as its ERP steps are (`Holds`,
`HoldsApart`); the collector that claimed a key holds that key's first revision, so while that
revision is the head no other collector sends a step under the key (`ClaimerKey`); a collector
closes only over a key reversed or retired (`MemoGone`).

$\mathit{Inv}.\mathsf{step}$ is case analysis on the step, and each clause's preservation is a
lemma whose hypotheses name the clauses it uses, so the lemmas' signatures are the dependency
graph of the induction. Two modeling choices keep the proof small:

- *A late step reuses the live step's proof.* A dead collector's step in flight is modeled as that
  collector's own action taken late, after which the collector halts. So the `late` case is the
  action's preservation proof (`Inv.act`) followed by halting (`Inv.halt`), and the `lost` case is
  halting alone. Halting only takes a collector out of the stages the clauses speak of.
- *The ledger serializes writers.* A revision lands only on the head it follows, as
  `claim_ledger` makes it, so of two collectors writing at once one lands and the other reads the
  head again. A successor's own revision on a dead collector's head is what makes the dead
  collector's late revision miss.

**Lean and Quint together.** `formal/quint/write_off.qnt` is the same system, written first, with
four collectors, bounded deaths, refusals and retries, and each design rule a boolean. The two
cover each other's gaps:

- *Lean generalizes the bound.* TLC checks the model's `safe` with one death in the gate and two
  in the slow gate; Lean proves the properties for any number. `WriteOff.lean`'s module docstring
  maps the Quint model's state to Lean's, and under that map, with every design rule on, Lean's
  `Step` admits every step the Quint model takes and some more: a late unapply may be refused, and
  a dead collector's late step may update its own fields. What Lean proves of every run therefore
  holds of every run of the Quint model. The map is justified by reading the two models side by
  side, not by a mechanized refinement proof, and it transfers safety properties only.
- *Quint checks part of the translation.* Twelve of the invariant's clauses are written again in
  the Quint model's vocabulary (`leanInv`), and the gate's check is `safeAndInv`: TLC confirms
  that those clauses hold of every state the bounded instance reaches. A clause mistranslated into
  something false there fails with a trace; a clause mistranslated into something weaker passes,
  so the check catches some translation errors, not all.
- *Quint shows the dangers are real.* The witnesses `neverLate` and `neverLateLedger` (a dead
  collector's ERP call, or ledger write, lands late), `neverTookBack` (a successor finds a memo
  another collector left) and the others must fail, so the invariant was checked over runs that
  reach those situations.
- *Quint shows each rule is needed.* The teeth switch off one design rule each, such as
  `takeBack` (a successor takes back another's write-off rather than resuming it) or `retireKey`
  (it retires an unused key so a late memo cannot post under it), and each must break a property.
- *Quint checks what Lean does not.* `liveness`, that a credit's settlement ends under weak
  fairness of the settlement's steps taken together (`settlementStep`), and `withinBound` are
  checked only by TLC, on the bounded instance.

**Anchors.** `formal/lean/AgentFirm/WriteOff.lean`: `Step`, `Init`, `Reachable`, `Quiet`, `Inv`,
`Inv.init`, `Inv.step`, `Reachable.inv`, `AppliedPosted.act`, and the five property theorems.
`formal/quint/write_off.qnt`: `safe`, `leanInv`, `safeAndInv`, `liveness`, the witnesses, and the
teeth in `scripts/formal_checks.sh`.

**Code.** `src/examples/agent_firm/qtc/collect.py`: `_written_off` claims and posts the write-off;
`_taken_back` takes back a write-off another collector left, and `_retired` retires its key. The
revision chain's claims are `qtc/obligation.py`'s `written`.

**Tests.** `tests/test_agent_firm_collect.py`:
`test_a_successor_takes_back_a_dead_collectors_write_off_and_its_late_call_lands_nothing` captures
a dead collector's ERP call, lets the successor take the write-off back, then performs the captured
call and checks it lands nothing; `test_a_collector_past_its_lease_lands_nothing_over_its_successors_take_back`
holds a collector's ledger write on a thread while its lease expires and a successor takes over.

**Assumptions.** Each enters the proof at a named place, listed in `WriteOff.lean`'s module
docstring. Among them:
- the settlement's credit is strictly positive (`Params.credit_pos`): a zero credit could land on a
  written-off obligation owing zero;
- a revision lands only on the head it follows (the ledger's claim);
- the ERP lands each memo, apply, unapply and reverse at most once per key;
- each approval, ledger read or write, and ERP call is one atomic step;
- no chargeback while a keep is in flight or after one landed.

**Exclusions.**
- `withinBound` is not proved in Lean: it is false without a bound on deaths. Liveness is checked
  by TLC on the bounded model only.
- The model lets a dead collector's ledger write land late. The engine refuses a ledger write from
  an attempt another has superseded (sketch 1's exclusions), so the code admits fewer of those runs
  than the model, and the properties proved of the model's runs cover them.
- The correspondence between the model's steps and `collect.py` is by naming and by the tests
  above, not proved.

---

## Keeping the sketches true

A sketch is a specification maintained beside the code, and a green build does not show that its
prose still states the right claim. When a change touches a theorem's statement or premises, a
model's steps or bounds, or the code a sketch names, update that sketch in the same change: its
statement, its assumptions and exclusions, and its anchors.
