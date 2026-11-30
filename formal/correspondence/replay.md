# A recorded answer is replayed unchanged

**Rests on.** *Uses* [`run-induction`](../sketches/run-induction.md)'s `Invariant.along`
(`formal/lean/Effective/Core/Run.lean`), and *requires*
[`distinct-names`](../sketches/distinct-names.md): its rules read the record by name, so distinct
ops must have distinct names. It fixes the vocabulary the later sketches use, and the tape of
recorded results (`formal/lean/Effective/Core/Tape.lean`).

**Claim.** One op in one state has at most one outcome; once an op's answer is recorded, it
returns the recorded answer without running its effect, waiting, or writing again; along any run,
crashes included, the checkpoints keep every answer and the delivered events stay. Together with
[`ledger-window`](ledger-window.md) these are why a crashed run, restarted against its checkpoints
and its ledger, retraces what it did.

**Example.** A workflow calls `search` at the placed name $n$ and the call returns $v$, recorded
as $C(n) = v$. The worker dies; on restart the workflow yields the same
ops, and the handler finds $C(n)$ and returns $v$ without calling `search`.

**Statement.** The model fixes the effects as an *oracle* $\omega$: a function giving the result a
call under each name would return. One task $t$ runs; a state is
$\sigma = \langle C, L, E, W\rangle$: checkpoints $C : \mathsf{Name} \rightharpoonup \mathsf{Ans}$,
the ledger $L : \mathsf{Eid} \rightharpoonup \mathsf{Row}$, a row being its writer (the task and
placement that wrote it, or none the store knows) and its payload, delivered events
$E : \mathsf{Event} \rightharpoonup \mathsf{Val}$, and $W$ the bounded waits the clock woke in this
attempt. An answer $\mathsf{Ans}$ is a value, $\mathsf{expired}$, or $\mathsf{absent}$. $C$ is a
*tape*: recording under $n$ writes $n$ and leaves every other name as it was (`record_same`,
`record_other`). The judgment $`\omega, t \vdash \langle o, \sigma\rangle \Rightarrow r`$ has three
kinds of result: $\mathsf{next}(a, \sigma')$ answers $a$ and goes on; $\mathsf{parked}$ suspends;
$\mathsf{refused}$ fails the run. Each op carries its placed name $n$, and its rules, one per
constructor of `Step.lean`'s `Step`, read $C(n)$ first:

$$
\frac{C(n) = a}{\omega, t \vdash \langle o_n, \sigma\rangle \Rightarrow \mathsf{next}(a,\,
  \sigma)}\;\textsf{(Replay)}
\qquad
\frac{C(n) = \bot}{\omega, t \vdash \langle \mathsf{step}\,n, \sigma\rangle \Rightarrow
  \mathsf{next}(\omega(n),\, \sigma[C(n) := \omega(n)])}\;\textsf{(Run)}
$$

$$
\frac{C(n) = \bot \quad E(e) = x}{\langle \mathsf{await}\,n\,e, \sigma\rangle
  \Rightarrow \mathsf{next}(x,\, \sigma)}\;\textsf{(Resume)}
\qquad
\frac{C(n) = \bot \quad E(e) = \bot}{\langle \mathsf{await}\,n\,e, \sigma\rangle
  \Rightarrow \mathsf{parked}}\;\textsf{(Park)}
$$

$$
\frac{C(n) = \bot \quad n \notin W \quad E(e) = x}{\langle \mathsf{await}^{\le}\,n\,e, \sigma\rangle
  \Rightarrow \mathsf{next}(x,\, \sigma[C(n) := x])}\;\textsf{(Arrive)}
\qquad
\frac{C(n) = \bot \quad n \in W}{\langle \mathsf{await}^{\le}\,n\,e, \sigma\rangle \Rightarrow
  \mathsf{next}(\mathsf{expired},\, \sigma[C(n) := \mathsf{expired}])}\;\textsf{(Expire)}
$$

$$
\frac{C(n) = \bot \quad n \notin W \quad E(e) = \bot}{\langle \mathsf{await}^{\le}\,n\,e,
  \sigma\rangle \Rightarrow \mathsf{parked}}\;\textsf{(Wait)}
\qquad
\frac{C(n) = \bot \quad L(i) = \bot}{\langle \mathsf{append}^{c}\,n\,i\,p, \sigma\rangle \Rightarrow
  \mathsf{next}(p,\, \sigma[L(i) := \langle w_c, p\rangle,\, C(n) := p])}\;\textsf{(Land)}
$$

$$
\frac{C(n) = \bot \quad L(i) = r \quad \mathsf{takes}(t, n, c, r)}{\langle \mathsf{append}^{c}\,n\,i\,p,
  \sigma\rangle \Rightarrow \mathsf{next}(r.p,\, \sigma[C(n) := r.p])}\;\textsf{(Held)}
\qquad
\frac{C(n) = \bot \quad L(i) = r \quad \neg\,\mathsf{takes}(t, n, \bot, r)}{\langle
  \mathsf{append}\,n\,i\,p, \sigma\rangle \Rightarrow \mathsf{refused}}\;\textsf{(Refuse)}
$$

where $\mathsf{await}$ is an unbounded await, which records nothing, since a delivered event never
changes; $\mathsf{await}^{\le}$ a bounded wait, which settles once; $\mathsf{append}^{c}$ an
append that is a claim when $c$ holds; $w_c$ the writer it hands the store, none for a claim and
$\langle t, n\rangle$ otherwise (`writerOf`); and $\mathsf{takes}(t, n, c, r)$ holds when $c$ does,
or $r$'s writer is unknown, another task, or $\langle t, n\rangle$ (`Takes`, `Leaves`). A read
records $L(i)$'s payload, or $\mathsf{absent}$
($\textsf{ReadRow}$). A run of $t$ over the program $P$, the ops it places, is a sequence of moves
(`Move`): an op of $P$ steps and goes on; an attempt dies after an append of $P$ wrote $L(i)$ and
before it recorded $C(n)$ (`crash`); an attempt dies anywhere else, or restarts, and the next
walks $P$ again from its first op, forgetting $W$ (`restart`); an event is delivered; the clock
wakes a bounded wait of $P$; another task's row lands under a free id. The theorems:

1. *Determinism* (`step_deterministic`):
   $`\omega, t \vdash \langle o, \sigma\rangle \Rightarrow r_1`$ and
   $`\omega, t \vdash \langle o, \sigma\rangle \Rightarrow r_2`$ imply $r_1 = r_2$.
2. *Replay stability* (`replay_stable`): if $C(n) = a$ and
   $`\omega, t \vdash \langle o_n, \sigma\rangle \Rightarrow r`$, then
   $r = \mathsf{next}(a, \sigma)$: no $\omega$, $E$, or $L$ occurs in $r$.
3. *Rows, answers, and events stay* (`rows_stay`, `answers_stay`, `events_stay`): along any run
   $\sigma \to^{*} \sigma'$, $L(i) = r$ implies $L'(i) = r$, $C(n) = a$ implies $C'(n) = a$, and
   $E(e) = x$ implies $E'(e) = x$.

**Proof.**

1. The proof compares the two derivations by case analysis. Two different rules for one op have
   contradictory premises: $C(n)$ held against $C(n) = \bot$, a bounded wait against an unbounded
   one, $n \in W$ against $n \notin W$, $E(e) = x$ against $E(e) = \bot$, $L(i) = \bot$ against
   $L(i) = r$, $\mathsf{takes}$ against its negation. The same rule twice gives the same result,
   since each rule's result is a function of its inputs. Lean does the case analysis with `cases h₁
   <;> cases h₂ <;> simp_all`.
2. $\textsf{Replay}$ is a derivation of $\mathsf{next}(a, \sigma)$, so determinism (1) makes it the
   only one.
3. The proof first considers one move (`move_keeps`). Every rule writes $L$ only under an id with
   no row, $C$ only under a name with no answer, and $E$ only under an event not yet delivered, so
   each row, answer, and event the state held is still held. The result extends to a run by
   `Invariant.along`: a property every move preserves holds at the end of every run that starts
   with it, by induction on $`\to^{*}`$.

Why replay follows: replay is the same relation run again with $C$, $L$, and $E$ populated. By (2)
a recorded op never reads $\omega$, $E$, or $L$; by (3) nothing a run recorded or was delivered is
lost, so an unbounded await whose event arrived answers alike; by
[`ledger-window`](ledger-window.md)'s window's retry the one write a dead attempt leaves unrecorded
is answered as it was written; and by (1) every op has one outcome. So a replay that yields the
same ops reaches the same answers for every op answered before, except a bounded wait the clock
woke whose attempt died before settling it, which the next attempt decides afresh. That the
workflow yields the same ops is the generator's determinism, an assumption below.

**Anchors.** `formal/lean/Effective/Step.lean`: `Step`, `Takes`, `Leaves`, `writerOf`,
`step_deterministic`, `replay_stable`. `formal/lean/Effective/Ledger.lean`: `Move`, `move_keeps`,
`rows_stay`, `answers_stay`, `events_stay`. `formal/lean/Effective/Core/Tape.lean`: `Tape`,
`record`, `record_same`, `record_other`. `formal/lean/Effective/Core/Run.lean`: `Invariant`,
`Invariant.along`.

**Code.** `DurableHandler._handle` (`src/effective/handlers/durable.py`) sends a step, a ledger
append, and a ledger read through `_checkpoint` and so through `ctx.step(name, thunk)`;
`SqliteTaskContext.step` (`src/effective/engines/sqlite.py`) returns the stored checkpoint when one
exists ($\textsf{Replay}$) and otherwise runs the thunk and writes its result. An unbounded await
goes through `_await` to `ctx.await_event`, which reads the event by its name and writes no
checkpoint at the op's placement; a bounded one to the engines' `await_until`, which settles once
at the op's placement and expires a wait the clock woke in this attempt (a reclaim clears the wake,
`SqliteTaskContext`'s `waiting_event`).

**Tests.** `tests/test_replay_crash.py`:
`test_crash_at_every_op_replays_to_identical_outcome` crashes a run before each op in turn and
checks the replay's outcome.

**Totality.** `Step` is a deterministic relation, the graph of a partial function: an op in a state
has at most one outcome. `appendStep` states the append's rules as a total function. The code's
`_handle` answers the op, suspends, or raises: a refusal raises `PlacedWriterCollision`, and a
ledger read with no ledger held raises `UnreadLedger`, an ending the model does not have.

**Assumptions.**
- The effects are an oracle $\omega$ fixed for the run: determinism is relative to the answers
  the world gives.
- The workflow generator is deterministic: given the same answers it yields the same ops. This is
  argued, and checked by the workflow lint, not modeled.
- Names are injective: two different ops never share a checkpoint name. The tape takes names as
  given; [`distinct-names`](../sketches/distinct-names.md) proves it of the walk that names ops,
  and [`name-encoding`](../sketches/name-encoding.md) of the string a name is stored under, on the
  premises they state.

**Exclusions.**
- An effect runs at most once only if its answer was recorded. A crash after a call returned and
  before its checkpoint was written runs the call again on replay (`tests/test_conformance.py`'s
  `test_post_thunk_crash_re_runs_a_landed_effect`); idempotency keys are what make that second call
  safe. The model's oracle gives the second call the first's answer.
- `sleep`, `gather`, `race`, `scoped`, and the other compound ops are not in this model, nor is a
  stored artifact, whose checkpoint is its content's. Branch naming is `Keys.lean`'s, and a
  gather's interleavings `gather.qnt`'s. When the clock wakes a bounded await is the engine's
  decision, outside this model.

**Leads to.** The rules read the tape by name ($\textsf{Replay}$ before every other rule), and
replay is correct only if distinct ops have distinct names:
[`distinct-names`](../sketches/distinct-names.md). A ruling an op computes is replayed only if it
is a function of what the tape holds: [`cascade`](../sketches/cascade.md) and
[`council`](../sketches/council.md). A retry reads the same tape as an effect:
[`futile-retry`](../sketches/futile-retry.md).
