# Index

The catalog of the wiki and the docs. The wiki holds the arguments: each concept page says what is
true now and why, and is rewritten in place when that changes. The docs hold the maintained
deliverables written from it.

## Docs

| document | what it holds |
|---|---|
| `docs/first-workflow.md` | a first workflow on the package, recorded and replayed with no model |
| `docs/intro.md` | the model in ten minutes: an agent loop as a generator, the handler, the tape, layers as hooks, combinators |
| `docs/effective-101.md` | the core concepts in order: the two seams, the op set, the author surface, waiting, forking, and ending a task, the combinator algebra, the t-string grammars, the read side, the invariants |
| `docs/operating.md` | a system people operate: its verbs on nouns, its deployment, the operating commands and pages, governance, telemetry, and hosting |
| `docs/co-development.md` | building with a coding agent, from a first workflow to deployment |
| `docs/effective-design.md` | the substrate written down whole: the op alphabet, the small-step semantics the handlers refine, the identity grammar, the combinator algebra, the channel processor, the formal models and proofs |
| `docs/repertoire-axis.md` | the repertoire axis: declare the vocabulary a workflow may draw on, resolve it against a deployment, record what was resolved |
| `docs/README.md` | what `docs/` and `wiki/` each hold, and the reading order |

Read `docs/effective-design.md` when you need the semantics rather than a subsystem, or before
proposing anything that changes what a handler owes an op.

## Decisions

The architecture decision records in `docs/adr/`, each the definitive statement of one decision.
A document cites one by number (`ADR-0020 §3`), so a citation survives a rename; code, tests and
models cite none, and state their invariants in their own words. Numbers with no row have no record.

| ADR | status | decision |
|---|---|---|
| 0001 | Accepted | the channel processor: a typed function on `Template` |
| 0002 | Accepted | the harness as a layer stack: two seams, one combinator idiom |
| 0004 | Accepted | the ReAct loop as a durable driver over a typed step |
| 0005 | Accepted | the optimizer is a coding agent in a loop |
| 0006 | Proposed | two-stage marginal selection, promoted by Pareto dominance |
| 0007 | Proposed | channel discovery by filesystem convention and a typed manifest |
| 0008 | Accepted | dynamic workflows as agent-layer ops; applicative parallelism (`gather`) |
| 0009 | Accepted | the durable backend: two regimes over one `TaskContext` |
| 0010 | Accepted | the card `CardSpec` IR, rendered to many targets |
| 0011 | Accepted | a Shiny-native render target for the card IR |
| 0014 | Accepted | RLM combinators: sandboxed code execution as an effect |
| 0016 | Accepted | formalization: three proof tiers and the operational semantics |
| 0017 | Accepted | tunable seams take data; closures are for fixed policy |
| 0018 | Accepted | measured-spend accrual |
| 0019 | Accepted | `govern` and `serve`, the two composition combinators |
| 0020 | Accepted | one grammar for identity: structurally-aware key composition |
| 0021 | Accepted | dynamic graphs: three growth axes, one projection |
| 0022 | Accepted | dashboard projections: the read side of the graph |
| 0023 | Accepted | test roles: what a test is for decides what its pass proves |
| 0024 | Proposed | the walk: one mint, many interpreters |
| 0025 | Accepted | race and quorum |
| 0026 | Accepted | in-flight cancellation |
| 0027 | Accepted | how the firm settles: through `settle_cash`, to a fixpoint, each approval bound to its effect |
| 0030 | Accepted | pages as programs over read verbs: a choice of steps, and navigation from grants |
| 0031 | Accepted | several systems behind one login: the login gives a name, and each system grants its own roles |
| 0032 | Accepted | a run told as a story: the workflow declares what its steps are for, and a replay rebuilds what came of them |

## Concepts

| page | what it holds |
|---|---|
| [concepts/architecture](concepts/architecture.md) | where each subsystem lives, what to open first, and the dependency direction |
| [concepts/machine](concepts/machine.md) | the EFSM shape, its two refusals, and why durable suspend is replay |
| [concepts/tapes](concepts/tapes.md) | three tapes joined by one address, two disciplines, and where the order obligations land |
| [concepts/graph](concepts/graph.md) | three projections that are two relational operations, over a run tape |
| [concepts/flatten](concepts/flatten.md) | why a `Template` has no `__str__`, where each grammar's processor lives, and the one position an f-string is still right |
| [concepts/python-314](concepts/python-314.md) | read 3.14 syntax as a feature; verify before "fixing" it |
| [concepts/judgment](concepts/judgment.md) | the `Judge` op and its interpreters: the template as the request, what the probes measured, retrieval and replay |
| [concepts/sources](concepts/sources.md) | a fact carries the source that asserted it: the tiers, a source as a tool, authority by corroboration, reuse by content |
| [concepts/recursion-shapes](concepts/recursion-shapes.md) | classic shapes as semantic probes, classified by the topology they add and the error kinds they need |
| [concepts/building-with-effective](concepts/building-with-effective.md) | what to build: real applications mapped onto the shapes, runnable startup workflows, and the boundaries |
| [concepts/watchers](concepts/watchers.md) | supervisor, watchdog, monitor and deadline, split by what each one watches |
| [concepts/bounded-wait](concepts/bounded-wait.md) | what decides a wait that names a deadline: the ordered arms, the wake's lifetime, the slot, and where it is refused |
| [concepts/forced-schedules](concepts/forced-schedules.md) | what a schedule instrument can decide and what it cannot, and why a race is outside it |
| [concepts/witness-quotient](concepts/witness-quotient.md) | the admission witness as a quotient of what a checkpoint keeps, its one runtime obligation, and the classes it merges |
| [concepts/enforcer-domain](concepts/enforcer-domain.md) | a gate is bounded by what it scans: where its domain falls short, and what a green licenses |
| [concepts/testing](concepts/testing.md) | testing a workflow: an instrument per question, replay as the strict judge, why production resume is lenient, the test roles |
| [concepts/state-space](concepts/state-space.md) | what each large model check would cost whole, what stands for it, and the theorem, the checked fact, or the argument that rests on |
| [concepts/key-order](concepts/key-order.md) | `Key.covers` as a partial order that injectivity makes antisymmetric, the allow-set's canonical form, and the lift to attenuation |
| [concepts/agent-firm](concepts/agent-firm.md) | the AR firm: its combinators, its ERP port's contract, and the questions its tests answer |
| [concepts/template-shape](concepts/template-shape.md) | a processor reads a template's structure once per call site: the statics plus each hole's expression, conversion and evaluated spec, the spec being the part that looks static and is not |
| [concepts/authority](concepts/authority.md) | the verdict fold as a join over kinds, what a decision's binding to its effect establishes, and attenuation and conservation as proposed |
| [concepts/claims](concepts/claims.md) | each law the agent firm rests on: what it observes, where it holds, what it assumes, and whether it is proved, model-checked, tested, sampled or not built |
| [concepts/context](concepts/context.md) | context engineering as seams: channels as the prompt's regions, cache order, skills, code and files, memory and MCP as open |
| [concepts/evals](concepts/evals.md) | what evaluates a workflow: judgments, `improve` over a Pareto frontier, the benches, fork as a counterfactual, and what is not built |
| [concepts/rosetta](concepts/rosetta.md) | DSPy, Pydantic AI and LangGraph mapped term by term onto Effective, with a DSPy module ported and pinned |
| [concepts/semantics](concepts/semantics.md) | the handler as the transition relation: the op set as syntax, each handler a refinement of one relation, replay as resume, and the grade of each law |

## References

[references](references.md): work this project builds on, follows or ships, with full citations, and background
reading. Source code names that work by a bare proper noun; the page resolves it.
