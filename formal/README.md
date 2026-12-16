# Effective's formal work

Lean proofs and Quint models of Effective's durable handler, its combinators, and the agent firm,
each held to the Python by a test. Each sketch below takes one claim, and its correspondence page
holds the exact statements, the proofs, the assumptions, and every tie to the code in detail. A
written sketch says what can go wrong, what is guaranteed and under which conditions, the idea that
makes the proof go through, and where the guarantee stops. It ends in a Basis paragraph that names
the Lean theorem, the Quint model and its invariants, the code, and the test that ties them to one
another. A sketch not yet written links its correspondence page alone.

## How a crashed run recovers

An Effective workflow is a Python generator. It does no I/O of its own: it yields operations
(ops), such as "call this tool" or "append this row to the ledger", and the durable handler
answers each one, recording most answers under the op's name. When a worker dies, a successor runs
the generator again: an op whose answer is recorded gets that answer back without running again,
an unbounded wait reads the event already delivered, and every other op runs by its own rules.

The sketches take the obligations this raises in the order a run meets them: a property every step
keeps must hold along every run that starts with it; each op needs a name of its own, and keeps it
when stored; a recorded answer must replay unchanged, a ledger append must survive a crash between
its write and its checkpoint, and a task must fail at once when an immediate retry against the same
record would raise the same error again. Then come the decisions a run makes, the budget its
branches share, the configs it composes, the credentials it must not record, and the agent firm's
claims and write-offs.

## How the proofs and the models are tied to the code

| tie | what it holds | where |
|---|---|---|
| a Lean proof | a theorem of a model, for every input its hypotheses admit; `formal/lean/Audit.lean` fails the build when a declaration it imports from `Effective` or `AgentFirm` rests on an axiom beyond Lean's standard three | `formal/lean/` |
| a Quint model, checked by TLC | an invariant over every reachable state of a bounded instance | `formal/quint/` |
| a tooth: the model, changed to a design the code rejects | the changed model breaks the safety or liveness property it names | `scripts/formal_checks.sh`, `scripts/formal_teeth.py` |
| vectors | a Lean function's rows, run through the live Python function | `formal/*_vectors.json`, each read by a conformance test |
| a replay | a model's witness or counterexample runs, compared step by step with the code through an adapter; each test states its engines and what it compares | `tests/_replay.py` and the tests that use it |

Lean and Quint share their subjects: `Budget.lean` and `WriteOff.lean` prove properties of
interleaved transition systems in Lean, and Quint checks bounded instances of models Lean does not
state. What ties each sketch to the code, and what each tie observes, is on its correspondence
page. The coverage op by op, how a proof meets the code, and what the formal work has found are in
[`coverage.md`](coverage.md); the background and notation are in [`notation.md`](notation.md).

## The sketches in reading order

A sketch lists under **Needs** the sketches whose result or concept it uses, and each comes
earlier in this order. `just docs-check` fails when one does not.

<!-- order: the sketches in reading order -->
| | sketch | the idea |
|---|---|---|
| 0 | [A property that every step keeps holds along every run that starts with it](sketches/run-induction.md) | induction on the number of steps |
| 1 | [Distinct operations get distinct names](sketches/distinct-names.md) | structural induction with a stronger hypothesis |
| 2 | [Storing a name keeps it distinct](sketches/name-encoding.md) | unique decoding |
| 3 | [A recorded answer is replayed unchanged](sketches/replay.md) | mutually exclusive rules, and an invariant along a run |
| 4 | [An append survives the gap between its write and its checkpoint](sketches/ledger-window.md) | rows that stay, and the same writer recognized |
| 5 | [A bounded wait in a branch answers as the engine's own wait would](sketches/branch-wait.md) | the cases the store fixes decided at once, and the one the wake decides left to the engine |
| 6 | [A revocation the check finds stops the approved op](sketches/revocation.md) | a first answer recorded and read back |
| 7 | [A race keeps one choice, and stops losers only for it](sketches/race-choice.md) | a first answer recorded before anyone acts on it |
| 8 | [A retry that cannot succeed fails now](sketches/futile-retry.md) | induction over reads answered from the record |
| 9 | [The order of a race's branches does not decide whether it answers](sketches/race-errors.md) | two runs of one race compared |
| 10 | [A permission cascade allows an op only when a tier or its default allows it](sketches/cascade.md) | recursion and induction on the tiers |
| 11 | [A council rules as its strictest member, in any order](sketches/council.md) | a fold of the largest |
| 12 | [A run overshoots its budget by at most one call](sketches/budget-trip.md) | induction on the calls |
| 13 | [A budget per branch makes the work schedule-independent](sketches/budget-branches.md) | a conserved quantity |
| 14 | [Configs regroup when composition permits it](sketches/config-regrouping.md) | local laws and global well-formedness |
| 15 | [No credential reaches the record](sketches/credential-exclusion.md) | an invariant over what is recorded, and a trust hypothesis |
| 16 | [Repeated claims grant the capped maximum](sketches/cap-maximum.md) | a strengthened fold invariant |
| 17 | [Concurrent claims are serialized by revision](sketches/concurrent-claims.md) | a revision claimed at its head |
| 18 | [One invocation runs the work behind a claim](sketches/claim-ownership.md) | a token replayed from the record |
| 19 | [A settlement sends only the plan its approval names](sketches/plan-license.md) | a check at each place another plan can enter |
| 20 | [Calls that land late leave the books as decided](sketches/erp-claim.md) | a claim written with what it claims |
| 21 | [A write-off stays accounted for when its collector dies](sketches/write-off.md) | strengthening an invariant until it is inductive |
| 22 | [A decision's record says whether it took effect](sketches/decision-outcome.md) | a first write read back after it is made |
<!-- /order -->

## The sketches by proof technique

<!-- techniques: the sketches by proof technique -->
| technique | sketches |
|---|---|
| case analysis | [A permission cascade allows an op only when a tier or its default allows it](sketches/cascade.md) |
| a fold of the largest | [A council rules as its strictest member, in any order](sketches/council.md), [Repeated claims grant the capped maximum](sketches/cap-maximum.md) |
| structural induction | [Distinct operations get distinct names](sketches/distinct-names.md) |
| unique decoding | [Storing a name keeps it distinct](sketches/name-encoding.md) |
| induction on a list | [A run overshoots its budget by at most one call](sketches/budget-trip.md), [A race keeps one choice, and stops losers only for it](sketches/race-choice.md) |
| induction along a run | [A property that every step keeps holds along every run that starts with it](sketches/run-induction.md), [A recorded answer is replayed unchanged](sketches/replay.md), [An append survives the gap between its write and its checkpoint](sketches/ledger-window.md) |
| induction over what a run reads or records | [A retry that cannot succeed fails now](sketches/futile-retry.md), [No credential reaches the record](sketches/credential-exclusion.md) |
| a conserved quantity | [A budget per branch makes the work schedule-independent](sketches/budget-branches.md) |
| local laws and a global condition | [Configs regroup when composition permits it](sketches/config-regrouping.md) |
| every reachable state of one instance | [A bounded wait in a branch answers as the engine's own wait would](sketches/branch-wait.md), [A revocation the check finds stops the approved op](sketches/revocation.md), [A race keeps one choice, and stops losers only for it](sketches/race-choice.md), [The order of a race's branches does not decide whether it answers](sketches/race-errors.md), [One invocation runs the work behind a claim](sketches/claim-ownership.md), [A settlement sends only the plan its approval names](sketches/plan-license.md), [Calls that land late leave the books as decided](sketches/erp-claim.md), [A decision's record says whether it took effect](sketches/decision-outcome.md) |
| strengthening an invariant | [Repeated claims grant the capped maximum](sketches/cap-maximum.md), [Concurrent claims are serialized by revision](sketches/concurrent-claims.md), [A write-off stays accounted for when its collector dies](sketches/write-off.md) |
<!-- /techniques -->

## Case studies

A case study follows one problem from the question to its models and proofs, and says how Lean and
Quint divide it.

- [Clearing an unfinished posting](case-studies/clearing.md): the agent firm's coordination and
  accountability meet where a settlement can do no more. The problem divides into two models and an
  induction over generations, and escalation is read as a fixed point. The design is not yet code.

## Other formal documents

- [`lean/README.md`](lean/README.md): the Lean modules, each with the sketches that cite it, and
  how to build them.
- [`quint/README.md`](quint/README.md): the Quint models, their invariants, teeth, and traces, and
  how to check them.
- [`quint/traces/README.md`](quint/traces/README.md): the traces the replays read.
