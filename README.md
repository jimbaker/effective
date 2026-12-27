# Effective

Build, operate, and improve agentic workflows by composing ordinary Python. Effective combines
agent judgment with deterministic procedures: code coordinates the work, governs consequential
actions, and records the results for replay and inspection.

## The parts

The words this page uses, each in one line; [the introduction](docs/intro.md) builds them up in
order.

| part | what it is |
|---|---|
| **workflow** | a Python generator that yields an op for each effect, and returns the outcome |
| **op** | a description of one effect: ask a model, call a tool, wait for an event or a person, append to the ledger |
| **t-string** | a prompt whose interpolations are typed channels: inputs render in, and outputs declare the schema the response is parsed into |
| **handler** | the code that answers each op, so one workflow runs against canned answers in a test, replays a recording, or runs durably |
| **run** | one execution of a workflow, started from a request with a key, so a request sent twice starts one run |
| **tape** | the run's recorded answers, by op name, which replay serves after a crash |
| **ledger** | the run's append-only record of what it decided, including each approval asked and given |
| **store** and **queue** | where runs, tapes, and ledgers are kept (a SQLite file, or Postgres), and a named line of runs within it |
| **worker** | a process that claims a queue's ready runs and works them until each ends or waits |
| **approval** | a run waiting for a person whose role and limit cover the decision |
| **deployment** | the configuration a target runs under: store, people and their roles, limits, telemetry |
| **verb** | something a system offers, declared once as a function on a **noun**, and answered on the command line, over HTTP, and on pages alike |

## What a workflow is responsible for

A workflow can research a question, complete a coding task, or organize agents and people into an
agent firm. Each needs a way to reach an outcome, account for its decisions, and improve from
experience. The scope of those responsibilities grows with the work:

| responsibility | a research workflow | an agent firm |
|---|---|---|
| coordination | search, read, reconcile evidence, and choose what to investigate next | coordinate proposals, reviews, approvals, external actions, and continuing obligations |
| accountability | preserve sources, apply acceptance criteria, respect resource limits, and explain why the run stopped | act for the people it serves under delegated authority, enforce approval policies, and record who authorized each consequential action |
| learning | compare research strategies by their evidence, coverage, cost, and latency | evaluate procedures, the allocation of human and agent work, and the knowledge the firm uses |

Composition carries through the system. Workflows combine smaller workflows. Deployments combine
configuration and policies. Applications combine their own commands with shared operating
commands and a dashboard. Projections combine recorded execution with telemetry so you can see
what happened and what it consumed.

## Try two examples

Install the development environment with [uv](https://docs.astral.sh/uv/); it supplies the pinned
Python 3.14:

```sh
git clone https://github.com/jimbaker/effective && cd effective
uv sync && source .venv/bin/activate

mkdir -p build/trial && cd build/trial
bash ../../src/examples/deep_research/kestrel.sh
bash ../../src/examples/agentfirm/resolve.sh
```

Both run offline with scripted outside parties, without keys or spend. Each is an ordinary script
over the same operating commands, and what it leaves in `build/trial` is there to inspect.

**Deep research.** Give the workflow a question and the facts a satisfactory answer must
establish. It searches for leads, reads pages, checks quotations, and pursues conflicting
evidence. Code applies the stopping rule: a fact settles when one value is quoted by at least two
sites and more sites than any rival. The report states the evidence and what remains unsettled.
[The example](src/examples/deep_research/README.md) compares five workflow frameworks this way,
and shows how to measure whether more judgment is worth its cost.

**The agent firm.** An agent firm organizes work for **principals**, the people or organizations
whose objectives it serves: they delegate work and authority, set limits, and keep the decisions
the agents cannot make. [The example](src/examples/agentfirm/README.md) resolves a short payment: a
customer pays $70,000 against a $100,000 invoice and claims a $30,000 service credit. An agent
proposes a credit, a reviewer checks its evidence, and the contract computes the $12,000
entitlement, which a controller other than the proposer approves before it posts to the books. The
remaining $18,000 stays with a collector. The books are scripted, or Odoo Community with the
example's `deploy/odoo.yaml` layer.

## A first workflow

A workflow describes effects; a handler performs them. A model call, tool call, human wait, or
ledger append is an explicit operation. The same workflow can run against scripted answers in a
test or under a durable handler that records results and serves them again on replay.

This workflow asks a model for a thermostat setpoint, checks the answer, and calls the tool:

<!-- source: examples/first_workflow.py -->
```python
def set_temperature(request_id: str, request: str, ceiling: float = 30) -> Effect[float | Repair]:
    celsius = Gated(float, lambda c: 10 <= c <= ceiling, "celsius outside the allowed range")
    prompt = t"The occupant said: {request}\nSet the thermostat to {celsius}"
    setpoint = render(prompt, output=Setpoint)
    response = yield from ask_llm("setpoint", setpoint.messages, dict)
    match setpoint.resolve(response):
        case Repair() as repair:
            return repair
        case Setpoint(celsius=target):
            yield from call_tool("thermostat", {"celsius": target}, str)
            ...
```

The prompt is a t-string: its interpolations are typed channels. Inputs render into the
prompt; outputs declare what the response must contain. `Gated` checks the answer, and `Repair`
lets the workflow decide whether to ask again, escalate, or stop.

```sh
uv run python examples/first_workflow.py
```

It runs as a task on the embedded SQLite engine, in a temporary file, and prints three lines;
[the walkthrough](docs/first-workflow.md) explains each step:

| line | what it shows |
|---|---|
| `run` | each op is a checkpointed step, and the keys printed are the checkpoints |
| `resume` | the thermostat is offline on the first attempt; the retry replays the setpoint from the file and asks the model nothing more |
| `guardrail` | the model responds with 45°C, the `Gated` check fails, and the workflow returns a `Repair` before it reaches the thermostat |

## An agent loop is a state machine

A ReAct agent reasons, acts, and observes, and something drives it: it calls the model, runs the
tool, and sends the result back. Agent frameworks customize that machine with hooks on its edges.
Python already has a construct that holds a state machine's state: a generator. Each `yield` is an
edge, and the suspended frame is the state. Effective's hooks are generators too, called layers,
which see each op on its way out and its result on the way back.
[The introduction](docs/intro.md) builds the model in five steps, with code you can run.

## Compose the workflow

`yield from` composes a workflow with another. Between effects, ordinary Python computes the next
step without I/O, clock reads, or randomness; handlers supply those effects.

| compose | with | result |
|---|---|---|
| a sequence of tasks | `yield from` | reuse a workflow inside a larger one |
| concurrent work | `gather`, `race`, `quorum` | collect all answers or proceed with enough successful answers |
| repeated investigation or reconciliation | recursion and `fixpoint` combinators | keep working under explicit bounds and stopping criteria |
| controls around effects | layers and `govern` | compose checks that proceed, wait, or refuse |
| deployment settings | compatible configuration parts and named overrides | specialize a deployment while retaining the source of each setting |

These operations have defined composition rules; you can use them without learning their formal
notation. [The introduction](docs/intro.md) develops the programming model, and
[Effective 101](docs/effective-101.md) describes the combinators in depth.

## Durable execution

A durable handler records an operation's result before returning it to the workflow. After a
crash, a worker runs the workflow from the beginning and serves recorded results under their
operation keys:

```mermaid
sequenceDiagram
    participant W as Workflow
    participant H as Handler
    participant T as Tape
    participant M as Model
    W->>H: yield ask_llm("setpoint")
    H->>M: ask
    M-->>H: {"celsius": 22}
    H->>T: append the result
    H-->>W: send {"celsius": 22}
    Note over W,M: the worker crashes, and a new one runs the workflow from the top
    W->>H: yield ask_llm("setpoint")
    H->>T: read setpoint
    T-->>H: {"celsius": 22}
    H-->>W: send {"celsius": 22}, and the model is never asked
```

No generator frame is serialized. Pure computation runs again; completed model calls need not be
repeated. A durable handler finds each recorded result **by the op's name**: a changed prompt or
tool argument keeps the name and is served the recorded result, and a changed result type
validates that result against the new type.

An external action can succeed before its result is recorded. Its adapter must handle that
uncertainty, for example with receiver-side idempotency keys. Changing workflow code also requires
care: stable operation names identify recorded results, and replay tests check changes to the
operation sequence. [Testing](wiki/concepts/testing.md) explains these boundaries.

A durable handler runs on one of two engines, which hold the tape: embedded SQLite, one process
and one file, or [Absurd](https://github.com/earendil-works/absurd) on Postgres, for many workers
over named queues. Both pass one conformance suite through the same handler, and the durable
tests crash a run at every op and resume it; [the semantics](wiki/concepts/semantics.md) state the
rules and grade each law: proved in Lean, model-checked in Quint, tested, or open.

## Declare a system, and operate it

A system on Effective declares what it offers once, as verbs on its nouns, and every surface
answers them: the command line, HTTP, and web pages. The agent firm finds the invoices past due
with one function, whose options model gives each flag, default, and help, and whose docstring is
the verb's help ([`invoices.py`](src/examples/agentfirm/invoices.py)):

<!-- source: src/examples/agentfirm/invoices.py -->
```python
class Overdue(QueueOptions):
    """The invoices past due sought."""

    days: int = Field(default=30, ge=0)
    """Only invoices at least this many days past due."""


@invoice.verb("invoice overdue", acts=False, roles=READERS)
def overdue(chosen: Overdue) -> list[InvoiceRecord]:
    """List the open invoices with a balance outstanding at least `--days` past their due day,
    the longest past due first; `--days 0` counts the due day itself."""
```

`firm invoice overdue --days 30` prints the invoices as a table or JSON; a server answers
`GET /invoice/overdue?days=30` with the same records, and offers a form for it to each person
whose roles grant it. [The firm's own verbs](src/examples/agentfirm/README.md#the-firms-own-verbs)
show both outputs.

Beside its own verbs, a system gets Effective's: start, work, list, and cancel runs; decide and
revoke approvals; grant budget and set policies; read the ledger, a run's history, and its graph
measured by telemetry; compare runs across configs. Its pages in its own words sit beside the
operating pages, as Django's admin sits beside a site. A person logged in to the firm lands on its
invoices:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/operating/firm-home-dark.png">
  <img alt="The firm's home page, with Bob's case worked: one invoice waiting for approval, none failed, $18,000 still owed, one open invoice. Bob's September 2026 invoice waits for a write-off of $18,000, offered to collections and collections lead and taken up by neither; a table shows $100,000 billed, $70,000 paid, $12,000 credited, and $18,000 owed; and five stages, from applying the cash to closing the invoice, count the invoices that reached each." src="docs/images/operating/firm-home-light.png" width="720">
</picture>

[Operating a workflow](docs/operating.md) covers declaring a system, its deployment, roles,
approvals, budgets, telemetry, and hosting.

## Tell a run as a story

A story shows what each part of a run was for and what came of it.

**Define it.** Put `story.step` on a function of your workflow, and each call of it is a step of the
story. Here a supplier quotes a price, so the outcome is marked as claimed
([`examples/operated_workflow.py`](examples/operated_workflow.py)):

<!-- source: examples/operated_workflow.py -->
```python
@story.step(
    "Ask the supplier's price",
    reason="The price decides who may allow the order",
    outcome=lambda price, wanted: story.Outcome(
        t"${price} for {wanted.count} of {wanted.item}", standing="claimed"
    ),
)
def priced(wanted: Order) -> Effect[int]:
    return (yield from call_tool("quote", wanted.terms, int))
```

**Read it.** Use `run story`, or open the run's Story page. `TASK_ID` is the run's id in `run list`:

```sh
uv run python examples/operated_workflow.py run story TASK_ID --store orders.db
firm run story TASK_ID --store firm.db
deep-research run story TASK_ID --store .kestrel/runs.db
```

**What it looks like.** The step above is the second of this order's four:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/images/operating/order-story-dark.png">
  <img alt="The Story page of an order of 12 filters, completed, with buttons for the Story, Happy path, and Issues views. Four numbered steps each give their reason: the order number is confirmed; the supplier's price of $480 is claimed, in a dashed box; the order is approved by lead; and the supplier's word that o-1 is placed is confirmed." src="docs/images/operating/order-story-light.png" width="720">
</picture>

Effective rebuilds a story from the workflow and the run's recorded answers, and asks no model or tool
again. You can declare steps after a run was recorded, as long as the workflow can still use its record.
[Tell a run as a story](docs/operating.md#tell-a-run-as-a-story) shows what a terminal prints, explains
the views that show only the happy path or only the issues, and says who may read an outcome.

## Learn from execution

Use execution as evidence for the next version of a workflow. Locate repeated or expensive work,
compare outcomes, propose a change, evaluate it, and decide whether to adopt it. The same loop can
improve a research strategy or the procedures of an agent firm.

| record or instrument | question it helps answer |
|---|---|
| execution tape | which operations ran, and which results can replay serve? |
| canonical ledger | what did the workflow decide and record, including approval requests and decisions? |
| telemetry joined by operation key | where did calls, time, tokens, and measured cost accumulate? |
| graphs across runs of one workflow | which steps recur, and how does their measured work add up? |
| `run compare` across configs | which nodes does a change of settings add or remove, and what do they cost? |
| replay, scoring, and forks | does a change preserve required behavior, or improve an evaluated outcome? |

The tape, ledger, and telemetry have different purposes. Telemetry can be incomplete; a missing
measurement is unknown, and the read side reports gaps. The ledger remains the canonical decision
record. [Records and telemetry](wiki/concepts/tapes.md) describe the separation.

Effective provides evaluation and optimization components, including `improve` over cost, quality,
and latency. Adopting changes remains an explicit process: the agent firm's knowledge adoption is
manual, and an automatic cycle that learns and promotes organizational knowledge is not built.
[Evaluation](wiki/concepts/evals.md) describes the available instruments and their limits.

## Building with a coding agent

Start with a task a capable coding agent has done once. Use its execution evidence to identify the
steps worth making repeatable. The agent writes the workflow and tests; you decide the acceptance
criteria, permitted actions, and resource limits. A workflow that performs no I/O runs offline
against canned answers, every seam has a backend that runs in the agent's own sandbox (SQLite for
the engine, Monty for sandboxed code), and a test holds the clock its commands read
(`with HeldClock()`), so the agent checks its own work, deadlines and sleeps included, with no
container, no key, and no spend. [Testing](wiki/concepts/testing.md#time-sleeps-and-other-nondeterminism)
says how each source of nondeterminism enters a run and how a test supplies it;
[co-development](docs/co-development.md) follows the process from a first workflow to deployment.

## Not yet in the box

| missing | where it stands |
|---|---|
| memory between runs | a run's record is durable and forkable, and nothing carries what one run learned into the next; open is whether recall is a recorded op or a layer that fills the prompt, and how a write to memory is authorized |
| MCP servers as tools | an MCP tool would reach the loop through an interpreter for `CallTool`, under the permission cascade, with its result recorded; not built |

## Examples

| run | what it is | needs |
|---|---|---|
| `uv run python examples/first_workflow.py` | the first workflow | nothing |
| `uv run python examples/react_toy.py`, `examples/hooks_as_layers.py` | the agent loop and a layer, from [the introduction](docs/intro.md) | nothing |
| `uv run python examples/operated_workflow.py --help` | a small system with its commands, approvals, and pages, built step by step in [`docs/operating.md`](docs/operating.md#what-the-operating-pages-need-from-you) | nothing; Podman for the drawn graphs |
| `bash src/examples/agentfirm/resolve.sh` | the agent firm ([README](src/examples/agentfirm/README.md)) | nothing; Odoo Community with its `deploy/odoo.yaml` layer |
| `bash src/examples/deep_research/kestrel.sh`, `frameworks.sh` | deep research, offline and live ([README](src/examples/deep_research/README.md)) | nothing offline; search, model, and judge keys live |
| `bash src/examples/together/together.sh` | the agent firm and deep research on one server, [behind one login](docs/operating.md#serve-several-systems-behind-one-login) | nothing |
| `uv run python -m examples.coder PROJECT GOAL` | a coding agent whose test suite decides when the work is done ([README](src/examples/coder/README.md)) | `OPENAI_API_KEY`, Podman |
| `uv run examples/smol_agent.py <url>`, `examples/smol_durable.py` | a whole agent in a few lines, ported from Thomas Schranz's `smol.clj`, then durable and interruptible | an OpenAI-compatible endpoint; nothing offline |

## Learn more

Read in this order; [`docs/README.md`](docs/README.md) says what each page is for.

| read | for |
|---|---|
| [First workflow](docs/first-workflow.md) | one workflow, line by line: run, resume, guardrail |
| [Introduction](docs/intro.md) | generators, handlers, tapes, layers, and combinators |
| [Effective 101](docs/effective-101.md) | the authoring API and the composition rules |
| [Operating a workflow](docs/operating.md) | declaring a system, its commands and pages, governance, deployment, and hosting |
| [Co-development](docs/co-development.md) | building with a coding agent, from a first workflow to deployment |
| [The examples](src/examples/agentfirm/README.md) | the agent firm, [deep research](src/examples/deep_research/README.md), and the [coder](src/examples/coder/README.md) |
| [Testing](wiki/concepts/testing.md), [semantics](wiki/concepts/semantics.md) | replay tests, crash sweeps, engine conformance, and the formal models |
| [Context](wiki/concepts/context.md), [evaluation](wiki/concepts/evals.md), [records and telemetry](wiki/concepts/tapes.md) | typed prompts, skills, caching, `improve`, and what each record answers |
| [Rosetta](wiki/concepts/rosetta.md) | DSPy, Pydantic AI, and LangGraph, term by term |
| [Architecture](wiki/concepts/architecture.md) | the capabilities and where their implementations live |
| [Changelog](docs/CHANGELOG.md) | changes a caller must make when upgrading |

## Contributing

[`AGENTS.md`](AGENTS.md) is the contributor guide, for people and coding agents alike: what to
install, the layout, every recipe, the invariants, and the code-prose rules. `just check` is the
gate.

## License

MIT. See `LICENSE`. Copyright (c) 2026 Jim Baker.
