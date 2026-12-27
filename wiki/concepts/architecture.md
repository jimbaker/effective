# Architecture map

Where each subsystem lives and what to open first. Sizes are not here: `tokei` or `wc` answers
that, and it is not what a reader arrives needing.

| subsystem | what it is | open first |
|---|---|---|
| **effective-core** | the op alphabet, authoring API, layers, channels, cost and permission, the ReAct loop, the SQLite engine and the ledger | `api.py`, `ops.py`, `channels.py`, `layers.py`, `react.py`, `sqlite.py` |
| **effective-handlers** | the three interpreters, and the single injective op-key producer they share | `handlers/{recording,replay,absurd,base}.py` |
| **effective-interpreters** | what answers a domain op: model callers, a judge, a shell, the web | `interpreters/{openai,cli,jev,shell,web}.py` |
| **effective-cards** | the view axis: a frozen `CardSpec` IR and pure renderers | `cards/spec.py`, `cards/render_*.py`, `cards/tstring.py` |
| **agent** | evaluation: Pareto scoring, bench harnesses, subagent runtimes | `runtime.py`, `eval.py`, `bench*.py` |
| **examples** | packaged example agents, the AR firm on an ERP port, and the single-file examples | `src/examples/coder/`, `src/examples/deep_research/`, `src/examples/agentfirm/` ([concepts/agent-firm](agent-firm.md)), `src/examples/software_factory/`, [`examples/first_workflow.py`](../../examples/first_workflow.py) |
| **tui** | a terminal view over a durable run | [`src/tui/app.py`](../../src/tui/app.py), `just tui-demo` |
| **formal** | Lean for the pure facts, Quint for the interleaving space | `just formal`, `formal/lean/`, `formal/quint/` |
| **tests** | cross-backend conformance, and the crash/suspend/permission proofs | `_conformance.py`, `_durable.py`, `just check` |
| **infra-scripts** | the recipe index, pinned tool infra, migrations, the gate scripts | `justfile`, `infra/*/PIN.txt`, `scripts/` |

## Capabilities by module

All under `src/effective/` unless noted.

| capability | where |
|---|---|
| the op set and the authoring API: `step`, `ask_llm`, `call_tool`, `await_event`, `await_until`, `sleep_until`, `append_ledger` | `ops.py`, `domain.py`, `api.py` |
| typed prompt channels: `render`, `Gated`, `Repair`, cache and role directives, skill disclosure | `channels.py`, `skills.py` |
| identity: every op key composed from a t-string by one injective grammar, and numbered where it repeats, so two positions in a run never share one | `keys/` |
| concurrency: `gather`, `race`, `quorum` | `api.py`, `choice.py` |
| combinators: `recurse`, `route`, `descend`, `fixpoint` and `mutual` (loops in constant stack), `respawn` (a long loop as a chain of tasks), `hoisted` (a skill activated once above a fan-out), and sandboxed code as an effect (`run_code`, on Pydantic Monty) | `combinators.py`, `code.py`, `monty.py` |
| judgments: `judge` and `select` ask typed questions from a t-string | `judgment.py`, `api.py` |
| layers: retry, permission, budgets and telemetry as generator middleware, and `govern` to compose them | `layers.py`, `govern.py` |
| the ReAct agent loop, with a typed answer repaired inside the loop, interrupts, steering, and in-flight cancellation | `react.py`, `interrupts.py`, `steering.py`, `cancel.py` |
| child tasks, and a parent that hears how its child ended | `spawning.py` |
| permission: a fail-closed cascade of rules, and a gate that asks a person | `permission.py`, `govern.py`, `parked.py` |
| cost: metered model calls, spend caps that survive a crash, a cache | `cost.py`, `budget.py`, `spend.py`, `cache.py` |
| telemetry: OTLP/JSON spans under the OpenTelemetry GenAI conventions, joined to the run by key | `telemetry.py` |
| counterfactuals: fork a recorded run at an op, change one result, run the rest live | `fork.py`, `counterfactual.py` |
| optimization: `improve` (reflective prompt evolution) over a Pareto frontier of cost, quality and latency | `improve.py`, `pareto.py`, and the benches in `src/agent/` |
| the read side: a run as a graph, cards, a dashboard, a terminal viewer | `graph/`, `cards/`, `dashboard.py`, `runview.py`, `src/tui/` |
| stories: a workflow's functions declare what they are for, and a replay over a run's record tells what came of each ([ADR-0032](../../docs/adr/0032-a-run-told-as-a-story.md)) | `story.py` declares, `storyread.py` rebuilds, `story_text.py` puts it in words, `story_page.py` shows it |
| operating: the shared verbs, their CLI and HTTP adapters, the served pages, login, and deployment files | `operating.py`, `operating_api.py`, `serving.py`, `signin.py`, `config/files.py` |
| pages: what a page reads, where a person can go next, and several systems behind one login | `screens.py`, `navigation.py`, `together.py` |
| interpreters for ops: OpenAI, the `claude -p` and `codex exec` CLIs, a judge service, a shell, and the web | `interpreters/` |

## The dependency rule

The dependency rule runs on one discriminator: which side of the effect boundary a module sits on.
What YIELDS an op is substrate and lives in `effective`; what ANSWERS one is an interpreter in
`effective.interpreters`, its vendor behind an extra and imported only by its own module.
Dependencies are one-way, from consumers to the substrate, and `just lint` checks the direction
(`effective.lint --deps`, rule `seam-dep-direction`).

### The substrate

**effective-core.** A workflow yields the closed `WorkflowOp` union (`ops.py`); handlers interpret it. Two composition seams, op-layer and domain-layer, driven by `drive_through` (`layers.py`), carry `permission` (a fail-closed cascade of rules, and the `govern` gate that asks a person), `cost` (`MeteredInterpreter`, the `Usage` monoid, `BudgetExceeded`) and `telemetry` (the `traced` domain layer, the OTLP span file under the GenAI conventions). The data axis is `channels.py`: the `render(t"...", output=...) -> Prompt[S]` processor with `Gated` guardrails, `Repair`, skill disclosure, and cache and role directives. `code.py`, `monty.py`, `skills.py` and `combinators.py` layer sandboxed execution and skill-pack machinery on existing ops with no new replay machinery. `run_agent` (`react.py`) is a plain-generator ReAct loop that yields `ask_llm`/`call_tool`/`await_event`, so the handlers make a whole trajectory durable and replayable: record once, replay with no model. `ledger.py` (Postgres) and `SqliteLedger` are the canonical append-only bookkeeper. A workflow reads it only through `read_ledger`, an op of its own (`ReadLedgerRow`) whose answer is checkpointed like an append's, from the reader's own lineage, and an append of an id the other lineage holds is refused; the AR firm forced it, to check that an adoption's parent is the snapshot its books hold. `__init__.py` re-exports only the control-axis core. An await or sleep inside a `gather` branch parks on an engine whose ctx can peek an event (the embedded SQLite engine, `ConcurrentAbsurdCtx`); a ctx without that capability refuses it with `NotImplementedError`.

**effective-handlers.** One generator, three meanings. `RecordingHandler` runs with no I/O (canned responses, in-memory ledger, each op recorded to a `TraceEntry`; an unmet `AwaitEvent` parks as `Suspended`). `ReplayHandler` re-runs the generator against that trace, raising `ReplayMismatch` on divergence. `DurableHandler` (`handlers/durable.py`) is the durable path, mapping ops onto the `TaskContext` protocol that both Absurd/Postgres and the embedded SQLite engine satisfy, with Pydantic checkpoint serde. The Absurd engine's ctx lives in `engines/absurd.py`: `ConcurrentAbsurdCtx` at the SDK boundary, which the handler builds over a raw SDK ctx, so a gather's tools overlap while its writes serialize, and `SdkCtx`, the same adapter without the lock, for branches in index order. The keystone is the key pair: `op_key` (`base.py`) over `compose_key` (`effective.keys`: `grammar` holds the key itself, `marker` the `Tag`/`Segment`/`AuthorityTag` family, `processor` the composer, `frame` frames and arms, `registry` the source map) is the *single* injective key producer all three paths share, so a recorded key and a durable checkpoint key are the same string by construction. The `handlers` package facade under-states the surface: `DurableHandler` is reached by importing `effective.handlers.durable`, and `TaskContext` and `canonical_form` by importing `effective.handlers.base`.

**effective-cards.** The view axis, sibling to `channels`. A card is *data*: a frozen `CardSpec` IR (`spec.py`, no intra-package imports) with a `Metric`/`Interval`/`Badge`/`Action`/`VegaChart`/`Slot` vocabulary. Pure renderers lower one spec to a self-contained HTML fragment (`render_html` plus a one-time `VEGA_BOOTSTRAP`), a Markdown fallback, a Shiny `htmltools` tag tree (`render_shiny`, the only file allowed to import htmltools), and an inspectable `manifest`. A PEP 750 face, `card(t"...")` (`tstring.py`), builds the same spec. Charts ride in as dicts, so the core imports no charting library.

**agent.** The bench and evaluation half. `runtime.py` and `compose.py` supply three subagent regimes (opaque, durable-inline, spawned-task), HITL-as-suspend, and `code_act`. `eval`, `scoring` and `effective.pareto` score a cost/quality/latency frontier; `bench` and `bench_telemetry` show that replay is free; `bracket`, `gsm8k`, `hotpotqa`, `skillsbench` and `contrastbench` are concrete harnesses.

### Examples and supporting subsystems

**examples.** `src/examples/coder` is a small coding agent: four tools, one working state, and a test suite that decides when the work is done. `src/examples/deep_research` is a frontier search over leads, stopped when two sites settle every cell of the answer. `src/examples/software_factory` holds the branch archaeology's classifications (the live line, landing, rot, dependents) as pure operations over a captured snapshot of a repo's refs, checked on a synthetic repo built with each trap. [`examples/first_workflow.py`](../../examples/first_workflow.py) is the workflow [`docs/first-workflow.md`](../../docs/first-workflow.md) walks through. [`examples/smol_agent.py`](../../examples/smol_agent.py), `smol_door.py` and `smol_durable.py` are a house agent in miniature: the bare loop, a judged door, and the durable form with interruption.

**formal.** Machine-checked operational semantics. Lean 4 proves the pure facts durable replay rests on: key injectivity (`Keys.lean`, including a reproduced cross-gather collision), scope-string injectivity (`Scopes.lean`), step determinism and replay stability (`Step.lean`), and the append-only idempotent ledger (`Ledger.lean`). Quint model-checks the interleaving space: `gather.qnt` reproduces the suspend-in-gather totality bug and adds fairness-conditional liveness. The fast gate (`just formal`: `lake build` plus quint typecheck) takes seconds; the Apalache/TLC verification (`just formal-verify`) takes minutes and runs on demand. Open edges: gather-by-scope composition, determinism and append-only for compound ops, and an obligation on serialized writes that only tests discharge.

**tests.** The ground truth for what is built; no `src/` module imports `tests/`. The core: `_conformance.py` (one workflow set, identical assertions on SQLite and Absurd/Postgres through the same handler) and `_durable.py` (crash-at-every-op, suspend/resume, permission surviving worker death). Coverage is always reported; the 90% gate (`just cov`) runs against real Postgres. **A test carries a role** (unit, spine, journey, adversarial, conformance), and the role decides what a passing run proves: *minimize overlap* applies to the unit role only, and an adversarial pass counts only if the test could have failed.

**infra-scripts.** The operational surface at the top of the dependency graph; nothing imports it back. The `justfile` is the recipe index; [`scripts/setup_absurd.sh`](../../scripts/setup_absurd.sh) makes the local role and database and runs `effective store init`, which installs the schema vendored in `src/effective/engines/absurd_schema`; the gate scripts (`link_check.py`, `wiki_lint.py`, `key_sweep.py`, `preflight.py`) are what `just check` runs, with `python -m effective.gates`: ruff, ty, the `effective.lint` modes and the `effective.sweeps` modules, each over the roots `[tool.effective.lint.gates]` names. Supply-chain discipline lives in pinned `infra/<tool>/` directories: `tdom` vendored, `pg-test` and `redis-test` digest-pinned, `formal` a hash-gated sandbox.
