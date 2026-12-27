# Operating a workflow

Operating a workflow means giving it work, supervising progress, resolving decisions it cannot
make alone, and inspecting the result. Effective supplies shared commands, an HTTP API, and a
dashboard for these tasks. An application composes that support with its own workflows and domain
commands, so operating it does not require building each interface from scratch.

The dashboard serves a role similar to Django's built-in admin: declarations supply a useful
interface for inspecting and acting on the application's work. The same operating verbs support
CLI automation and web interactions. Workflow gates enforce the authority needed for the actions
those interfaces request.

This guide uses two applications. Deep research shows the needs of a focused agentic workflow;
the agent firm shows the additional coordination and delegated authority of an organization.

| application | available now | integration boundary |
|---|---|---|
| [deep research](../src/examples/deep_research/README.md) | `research` and its other commands composed with the shared operations and pages, configured acceptance criteria and budgets, execution records, telemetry, and policy comparisons against a kept corpus | a budget stop returns the report; the run does not wait for a grant |
| [agent firm](../src/examples/agentfirm/README.md) | domain commands composed with shared operations, a persistent local deployment, operating pages, and a factory for a hosted server | its packaged deployment scripts the models and books; a layer over it keeps the books on Odoo |

## What an application gains

Mount the shared operating commands with the application's workflow registration. Add the server
with its people and role grants. The resulting interface covers:

| capability | use it to |
|---|---|
| stores and queues | set a store up, and keep each queue's runs, policy, and events apart |
| runs and workers | queue work, inspect its state, work a queue's ready runs, deliver events, and cancel |
| approvals | read the terms awaiting a decision, approve or reject, and revoke an approval before its effect |
| policies and budgets | inspect governance, revise policy for newly admitted runs, and grant resources to runs waiting for them |
| history and graphs | inspect the execution tape, fold repeated operations, and aggregate runs of one workflow |
| telemetry joins | attach measured calls, time, tokens, and cost to recorded steps, on the CLI and the pages |
| comparison | compare one workflow's runs node by node across the configs they carried |
| login | a local chooser for one machine, or an OpenID Connect issuer for a hosted server |
| ledger | inspect the canonical decisions and other domain events a workflow records |
| structured output | read tables as a person or pass records between commands as a program |

An operation such as a budget grant applies only when the workflow uses the corresponding wait
protocol.

### The words this guide uses

[The README's parts](../README.md#the-parts) names the workflow, run, store, queue, worker,
approval, ledger, and deployment. This guide adds:

| word | what it is | explained in |
|---|---|---|
| **role** | a name a deployment gives a set of verbs; a person holds roles, and may do what they grant | [Exercise authority](#exercise-authority) |
| **noun** and **verb** | a verb is one thing a system offers, declared once as a function on a noun, with its options a Pydantic model; effective's own are `run list`, `approval approve`, and the rest | [Compose an application's operating interface](#compose-an-applications-operating-interface) |
| **`System`** | the one declaration every surface mounts: the system's nouns, its words for runs and approvals, its views, its pages, and its theme | the same section |
| **view** | a run's graph regrouped in a system's own terms, such as the firm's phases | [Inspect execution and telemetry](#inspect-execution-and-telemetry) |
| **page** | a served page in the system's words, beside the operating pages | [Add the application's own pages](#add-the-applications-own-pages) |
| **telemetry** | spans that measure each call's time, tokens, and cost, joined to the run by op key | [Telemetry destinations](#telemetry-destinations) |

## Deep research, operated

Deep research runs on the same commands as the firm below. Its
[README](../src/examples/deep_research/README.md) runs `kestrel.sh` offline against a fictional
web, shows `config show` resolving a live run's settings before it spends, and says how a run's
dollar limit is shared among its leads. Two operating facts differ from the firm's: a budget stop
returns the evidence gathered so far, so a run never waits for a `budget grant`; and a command
whose deployment lacks a key its runs need is refused before it starts or claims one.

## Operate an agent-firm case

The firm resolves a customer's short payment under contractual and approval limits. Its deployment
supplies shared books, rules, and operator identities. The local example scripts outside parties,
so this walkthrough needs no credentials and sends no customer messages.

### Run the script

The firm's [`resolve.sh`](../src/examples/agentfirm/resolve.sh) takes the case from its request to
the second decision it waits on, offline; [its README](../src/examples/agentfirm/README.md#running-it)
shows the script. Activate the checkout's environment (`source .venv/bin/activate`), and run it
from an empty directory, where it keeps its store, books, and spans.

`case request` is the firm's own command. It writes the case as a run request, pinned to the firm's
knowledge, config, and code, and `run start -` starts it. The request names its key, so a saved one
sent twice starts one run. Every other line is a command any system gets from Effective.

The firm applies a $70,000 payment to a $100,000 invoice and posts the contract's $12,000 credit
once the controller approves it. $18,000 stays owed, and the collector's request to write it off
waits for a decision.

### Use the dashboard

To make the approval yourself, start the case and serve it, from an empty directory:

```sh
firm case request sla-cap --store firm.db | firm run start - --store firm.db
firm serve --store firm.db
```

Open `http://127.0.0.1:8000`. The login page lists people from the deployment, and each lands on
the firm's invoices: what waits for approval, what failed, what is still owed, and where each invoice
stands. An approver can decide there, under `Approvals`. Every page's bar also leads to `Runs`, for a person
who may list them, and to `Admin`, which lists each kind of thing the person's roles open: runs,
approvals, policies, workers. Follow the case through them:

| act as | action | inspect |
|---|---|---|
| `ops` | under `Admin`, open `Workers` and start one | the ready case runs until it needs approval |
| `controller` | under `Admin`, open `Approvals` and inspect the credit request | the $12,000 credit, invoice, recipient, and supporting terms |
| `controller` | approve that credit request | the server starts a worker to continue the run |
| `auditor` | under `Runs`, open the run, then its graph, story, details, history, and ledger | the completed resolution and the collector's remaining $18,000 write-off request |

Log out to log in as someone else. The local login asks no password and is
restricted to this machine; hosted authentication is covered below. The auditor can read
graphs, and so can `ops`; the approver has narrower grants.

The controller's Approvals page under Admin shows Bob's case waiting for approval of a $12,000 credit. The
summary is the firm's description of the request; each structured field, such as the request's terms,
shows its opening, which expands to the whole JSON:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/operating/approval-list-dark.png">
  <img alt="The Approvals page, which the controller opens from Admin: one run of the resolve workflow waiting on a decision, summarized as a credit of $12,000.00 on INV-BOB-2026-09, with Approve and Reject buttons." src="images/operating/approval-list-light.png" width="720">
</picture>

The auditor's Runs page once the credit is approved and worked: the resolution completed, one
collector completed, and its successor waiting on the $18,000 write-off. Each row links to the
run's graph:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/operating/run-list-dark.png">
  <img alt="The Runs page: three runs, a collect run waiting on a write-off decision, a completed collect run, and the completed resolve run, each with what it is about, such as collect what is owed on INV-BOB-2026-09, and each summary and task id a link." src="images/operating/run-list-light.png" width="720">
</picture>

### Use the CLI

Use this as an alternative to the dashboard walkthrough, from another empty directory: the local
books, spans, and SQLite store must all belong to the same trial. The script approves every request
it lists; to choose one, inspect it and name its run:

```sh
firm case request sla-cap --store firm.db | firm run start - --store firm.db
firm worker start --store firm.db --until-empty
firm approval list --store firm.db
```

Copy the credit request's `task_id` into `TASK_ID`, inspect the request, and approve that run:

```sh
TASK_ID='<task_id from the credit request>'
firm run show "$TASK_ID" --store firm.db
firm approval approve "$TASK_ID" --store firm.db --by controller
firm worker start --store firm.db --until-empty
firm run list --store firm.db
firm approval list --store firm.db
```

Expect the resolution to complete and the collector to wait for a write-off decision. A successful
approval submission makes a run ready; the CLI needs a worker to continue it. On the web, the host's
worker callback handles that step. Read the resulting run state: a submitted decision can still be
refused by the workflow's gate.

A finished settlement and an outstanding receivable are compatible. The principal's business
objective includes the remaining obligation, which the collector continues to supervise.

## Supervise progress

Start by identifying what prevents the next useful action:

| question | command | interpretation |
|---|---|---|
| what is active or waiting? | `run list`, `run show TASK_ID`, `queue show` | inspect the run's state and the queue before intervening |
| what needs human judgment? | `approval list` | read the terms and evidence of the particular request |
| what needs more resources? | `budget show` | inspect the waiting run and the budget axis it exhausted |
| what happened before this point? | `run history TASK_ID`, `run graph TASK_ID` | read recorded execution, including the current wait where available |
| what was each part of the work for, and what came of it? | `run story TASK_ID`, with `--view happy-path` or `--view issues` | read the workflow's own account of the run: what worked, or its issues and what resolved each ([an example](#tell-a-run-as-a-story)) |
| what decisions were recorded? | `ledger show RUN_ID` | use the run record's `run_id`, which can differ from its task id |
| what workflows can this application run? | `workflow list`, `workflow show NAME` | inspect registration and governance |

Use the application prefix, such as `uv run firm`, and `--store firm.db` with store operations.
Each queue keeps its own runs, policy, and events, on SQLite as on Postgres; `--queue` names one,
and `default` is used when none is named. `queue show` counts the runs in each state on every
queue, and an acting command reading records from `-` refuses one from a queue other than its
own.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/operating/queue-show-dark.png">
  <img alt="The Queues page: the default queue holds two completed runs and one waiting." src="images/operating/queue-show-light.png" width="480">
</picture>

`worker start --until-empty` drains ready work; without the flag, the CLI worker waits for more.
`run cancel` changes the run's state; a running attempt observes cancellation at its next checkpoint.
Cancellation does not undo an external action that has already happened.

`event send` delivers an event by name. Inside a `gather` or a fork, Effective adds prefixes to the
name, so a workflow that waits on `review:m1` may appear in `run list` as waiting on
`gather:0,1;review:m1`. `event send review:m1 --run TASK_ID` looks up the full name. A run id also
works, if exactly one of its tasks is waiting on that event.

Every run waiting on the full name receives the event. Put the message's id in the name of each
review event, for example, so that reviews of different messages stay separate.

## Exercise authority

An agent firm acts for principals under delegated authority. The deployment and workflows encode
who may act, what they may authorize, and the evidence required. A simpler workflow can use the
same mechanisms for a spending limit or a consequential tool call.

Three decisions remain separate:

| question | where it is decided |
|---|---|
| who is making the request? | the host authenticates the person or service |
| may this identity invoke the operation? | the web API checks role grants |
| does this decision authorize this effect? | the workflow checks its policies, approvers, limits, and binding to the proposed action |

The firm's controller can approve a credit within their limit and cannot be its proposer. An
identity granted the `approver` role can submit a decision, but a decision from someone outside the
workflow's approver set makes the workflow ask again. A role granting a command does not confer the
authority to approve every business action.

The default web roles are:

| role | grants |
|---|---|
| `operator` | start, list, show, graph, and cancel runs; deliver events; start workers; read workflows and the queue |
| `approver` | list approvals, approve, and reject; list and show runs |
| `auditor` | read runs, histories, graphs, comparisons, approvals, ledgers, policies, budget waits, workflows, and the queue |
| `manager` | the auditor's reads plus policy changes, budget grants, and approval revocation |
| `admin` | every verb, the system's own among them |

A deployment gives people only the roles its workflows have a use for:

| role | needed when | in the agent firm | in deep research |
|---|---|---|---|
| `operator` | always: someone starts the work and keeps it moving | `ops` | `researcher`, `controller`, and `cfo`, who ask the questions |
| `approver` | a workflow waits for a person's approval | `controller`, who approves a credit | nobody: its runs ask for no approval |
| `auditor` | someone reads the work and must not change it | `auditor`; also `ops`, to see the approvals that wait | `auditor`, who reads every answer; also whoever asks, to see how each was found |
| `manager` | approvals or budgets follow a policy someone sets, a run can wait for a grant, or an approval can be withdrawn | `cfo` | nobody: a run stops at its limit and waits for no grant |
| `admin` | someone looks after the whole deployment | `admin` | `admin` |

An `admin` holds every other role's verbs, and a manager reads all an auditor does; the rest overlap
without containing one another. A manager sets limits and grants budgets, and an approver decides
requests, so neither of those roles alone both sets a limit and approves under it. A person with two
jobs is given both roles: `ops` operates the runs and reads what the auditor does.

Each system's deployment gives its own roles, so a person may do more in one than in another. The
`controller` decides credits in the firm and asks questions in deep research, where `ops`, who
operates the firm, has no role.

The `admin` role grants the verbs, and the workflow says whose decision counts: the firm accepts an
approval from a person `approvers` names, whose limit covers the credit and who did not propose it.
It asks again after an approval from anyone else, and a store whose policy names approvers refuses to
record a decision by someone it does not name.

The CLI takes an asserted identity in `--by`; it relies on access to the store and the host's trust
boundary. The web API supplies `by` from authentication and refuses a caller-supplied override.
Workflow authority checks apply to the decisions delivered through either interface.

### Change policy or grant budget

Choose the operation that matches the scope of the change:

| change | mechanism | scope |
|---|---|---|
| set governance for future work | `policy set FILE --by NAME` | new admissions; existing runs retain their admitted policy |
| give a waiting run more resources | `budget grant TASK_ID --by NAME --add-dollars N` | the current budget request, for a workflow that supports grants |
| stop extending a waiting run | `budget grant TASK_ID --by NAME --stop` | answer its budget request without granting more |
| withdraw an approval | `approval revoke` with the request and a reason | prevents the effect if revocation is recorded before its gate checks; does not reverse an effect already performed |

A grant can add dollars, depth, generations, or rounds, according to what the workflow asks for.
For a workflow waiting on a dollar grant, inspect `budget show`, select a request, and use
`budget grant TASK_ID --by NAME --add-dollars 5`. The firm's configured model budget uses this
measured-budget protocol, which parks by default at sequential model calls. Its local
deployment reports no model spend and sets no budget, so the walkthrough asks for no grant. Deep research's
budget stop returns its report without waiting for a grant.

Inspect `policy list`, `policy show NAME`, and `policy history` before revising governance. The
policy input is governance JSON; `policy set -` reads it from standard input. Role grants permit
invoking the operation, and the store's governance also controls who can make the change or grant.
Changing a deployment file is distinct from changing the policy recorded in a store.

## Inspect execution and telemetry

Three records answer different questions:

| record | holds | use |
|---|---|---|
| execution tape | checkpointed operation results | replay and execution history |
| ledger | canonical domain events, including decisions and approvals | accountability and domain projections |
| telemetry | observations of calls, duration, tokens, and cost | diagnosis and evaluation; measurements may be incomplete |

`run graph` projects the execution tape and can join spans by operation key. A graph describes
observed execution; its edges reflect recorded order, which should not be read as proof that
concurrent operations depend on one another.

For the firm walkthrough, use the same task id and the span file named by its local deployment:

```sh
uv run firm run graph "$TASK_ID" --store firm.db --view cycles --spans spans.jsonl
```

| view | shows |
|---|---|
| `unrolled` | individual recorded operations |
| `cycles` | repeated work folded using the key grammar's declared axes |
| `projected` | a grouping based on variation found in the run's keys |
| `phases` | the firm's own view: the eight phases of an SLA settlement, each counted once; it refuses a run whose ops take another order |

An application names views of its own beside these (`System(views=...)`, which its
commands and its server both mount): each is a function of the run's unrolled graph, built from `restrict` and
`regroup` in `effective.graph.view`, or from `phased`, which draws a run in phases a person
would name. An application gives `phased` the name of each op's phase, by its key: the firm's `phases`
names them by the step that opens each phase
([`phases.py`](../src/examples/agentfirm/phases.py)). `operating.phase_counts` counts many runs in
such a view at once: for each phase, the runs that reached it, those waiting in it, and those that
failed after it, with the runs the view refuses apart. A view named like one of effective's is
refused when the commands are built. The `cycles` view and `run compare` fold keys by the key map,
which a checkout builds with `just key-registry` (`just test` builds it first) and an installed
copy does not ship yet; without it, each refuses and says so. The server answers with the view's records.

A run's page draws the same views. It opens with the phases of the first of the application's views that
draws the run, where one does. In a wide window they are one row, with an arrow to the next where the
run went there; a narrow one wraps them and draws no arrows. Under them is one graph:

| the page's address | the graph drawn |
|---|---|
| names a view that draws the run | that view |
| names any other | none: the page says why |
| names none, and the key map is at hand | the run with its loops folded |
| names none, and there is no key map | the run step by step |

Choose a phase or a step, and each view marks what it holds of the choice. A panel shows the time and
cost of the chosen steps, and to someone who may read `run history`, what the first 20 of them recorded.
The list under the graph has every step.

| you | the choice becomes |
|---|---|
| click a node | that node alone |
| click the node that is the whole choice | nothing |
| Shift-click a node none of whose steps, or only some, are chosen | what it was, and the rest of the node |
| Shift-click a node chosen whole | what it was, without the node |

The address holds the choice, so a link to a phase can be sent, and it takes in the steps the run records
there later. Drag a graph that is larger than its frame to move around it. In a browser that runs
scripts, and for a person who may read `run show`, the page of an unfinished run reads it again every
five seconds, until they choose Pause updates:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/operating/run-graph-dark.png">
  <img alt="The page of the settled run, with its phases as a strip across the top and links to its graph, story, details, history, and ledger. The Phases view draws eight boxes top to bottom, with measured times where spans exist, no time on the approval wait, and the scripted model cost on the propose-and-review phase." src="images/operating/run-graph-light.png" width="720">
</picture>

Each phase sums the measured spans of its ops. The models in this walkthrough are scripted, the
$0.0100 included, so each phase's time is the framework's own; `approve` is a wait and its ledger
rows, which no span measures.

Fold several runs of the same workflow into one graph by passing run records:

```sh
uv run firm run list --store firm.db --workflow resolve --format jsonl \
  | uv run firm run graph - --store firm.db --view cycles --spans spans.jsonl
```

The graph sums nodes, edges, and measurements and retains the runs and execution keys represented
by each node. Mixing workflows is refused. Compare like tasks and configurations when drawing
conclusions; summed durations are accumulated operation time, not necessarily elapsed time.

Missing spans remain unmeasured. A span with no matching step or a source that cannot be read
produces a diagnostic. The tape can still be inspected without telemetry.

The served pages measure a run's graph by the deployment's own telemetry: its span file, its
Cloud Trace project, or its Cloud Storage archive, read under the run's task id. A request cannot
name a source, so a page never opens a file of a requester's choosing; a source that cannot be
read is reported by its kind as a diagnostic. `serve` draws the graph with the pinned elkjs, in a
container with no network, so the machine needs Podman and the image that `just elk-image` builds
from a checkout. Where either is missing, the page says the graph could not be drawn, and lists
its nodes. A server built with `server`, `hosted`, or `api` draws no graph unless it is given an
engine: `layout=effective.graph.layout.elkjs.layout`.

## Compose operating procedures

The CLI writes tables for a terminal and structured records for a pipe; `--format jsonl` makes
that choice explicit. Commands that accept records read them from `-`. You can list, select,
inspect, and then act using the same data, preserving the request's identity and terms.

Read-only composition, such as the multi-run graph above, is a useful first pipeline. For actions,
select and review the intended approval requests before passing their saved records to the acting command.
An approval record names the particular request; the command rechecks whether it is still waiting.
The workflow then checks the decision's authority and binding.

| condition | behavior |
|---|---|
| the same approval is submitted again after delivery | the repeat is refused and the first decision remains |
| competing decisions target one request | the first delivered decision stands; read the returned records and subsequent workflow state |
| a saved request is no longer waiting | the action refuses it |
| an action fails after processing part of a batch | records of submitted actions accompany the refusal; the batch is not a transaction |
| a compatible command consumes records | CLI and HTTP adapters supply the input to the shared verb implementation |

These are composition rules with operational consequences. The
[operating law tests](../tests/test_operating_laws.py) check stale requests, competing decisions, and
revocation on both engines, including traces replayed from a Quint model.

## Improve the work

Use records and telemetry to choose a change worth testing. Compare outcomes as well as resource
use; an inexpensive run that fails to establish the requested facts has not achieved the same
result as a successful one.

| application | candidate change | evidence to examine |
|---|---|---|
| deep research | change lead selection or add claim reconciliation | settled cells, supporting evidence, unresolved conflicts, calls, cost, and latency |
| agent firm | add or remove the reviewer | quality of evidence presented to the controller, interventions, and resource use |

A run that carries its config (`effective.config.carried`) records the config's digest as `config`
on its run record. The firm's settlements carry the deployment, and the runs `research` starts
carry the settings each was asked with; a `reconcile` run carries no config. `run list --config DIGEST` lists one config's runs, and
`run compare` compares one workflow's runs node by node across two or more configs:

```sh
uv run firm run compare --store firm.db --config DIGEST_A --config DIGEST_B
uv run firm run list --store firm.db --workflow resolve --format jsonl \
  | uv run firm run compare - --store firm.db
```

Each record names a node by its key and gives, for each config, how many of its runs reached the
node, their mean cost and duration over the runs whose spans measure every step the node stands
for, and how many runs it could not measure. A node reached only by the runs of one config is one
the other configs' runs never ran. A comparison describes cost and structure; it does not score
outcomes, and an unmeasured node is counted as such, never as zero. Piped records must be runs of
one workflow.

The runs compared share one store, and the store's ledger is shared by every run in it. Runs that
act on the same records, such as two settlements of one firm case, see each other's entries: the
second settlement finds the first's obligation already supervised and ends early. Compare runs
whose work is independent, such as research runs on different questions or firm cases on
different invoices.

Replay checks required behavior; scoring and forks support evaluating alternatives; `improve`
explores candidates over multiple objectives. Select appropriate cases, evaluate the change, and
adopt it through the process governing your application. The firm's knowledge adoption is manual;
automatic organizational learning and promotion are not built. See
[evaluation](../wiki/concepts/evals.md) for the available components and their limits.

## Configure a deployment

A deployment combines defaults with one or more YAML files. Compatible configuration parts can
be joined; named overrides deliberately change earlier values. A run can carry the resulting
settings and their digest so you can identify the configuration under which it began.

The firm reads files named by `FIRM_CONFIG`, separated by `:`, or its packaged
[`deploy/local.yaml`](../src/examples/agentfirm/deploy/local.yaml):

<!-- source: src/examples/agentfirm/deploy/local.yaml -->
```yaml
books: {kind: scripted, at: books.json}
critic: true
budget: null
approvers:
  - {name: controller, limit: 50000}
telemetry:
  sink: {kind: otlp-jsonl, at: spans.jsonl, content: false}
operating:
  people:
    - {name: controller, roles: [approver]}
    - {name: ops, roles: [operator, auditor]}
    - {name: auditor, roles: [auditor]}
    - {name: cfo, roles: [manager]}
    - {name: admin, roles: [admin]}
```

The controller's limit is in dollars. The default telemetry archive is `null`. Add or redefine
web roles under `operating.roles`; other roles remain available:

```yaml
operating:
  roles:
    clerk: [run list, run show, approval list]
```

From the repository root, layer a deployment of your own over the packaged file:

```sh
FIRM_CONFIG=src/examples/agentfirm/deploy/local.yaml:/absolute/path/to/override.yaml \
  uv run firm worker start --store "$STORE"
```

Use the same deployment and working directory across processes, or use absolute paths. The local
books and span files resolve relative to the working directory. A new SQLite filename alone does
not isolate the deployment's books; use a separate directory or override `books.at` and the span
path for an independent trial. The firm refuses a request or a worker whose deployment has other books
than the one that first used the store, since every queue of a store shares one ledger.

`case request` puts the deployment's digest in the run it requests. Read it with `run show`.
`config show` and `config check` before a command inspect or validate that command's options
without running it; those options are distinct from the deployment carried by a run.

### Stores, workers, and identity

Use `--store` with a SQLite file or a `postgresql://` URL. Separate processes can admit, work, decide,
and inspect the same runs when they share the store and the deployment's resources. A SQLite
file is created by the first command that starts a run, or by `store init`; the other commands
refuse a file that does not exist. A Postgres database is set up once, by `store init`, which
installs the engine's pinned schema, creates the queue, and brings a database an earlier release
set up to this one; it is safe to run again. A queue `store init` creates on Postgres appears in
`queue show` at once; on SQLite, a queue appears once it holds its first run, event, or revision
of the root. Pass the URL from the environment, so its password
stays out of the shell's history:

```sh
uv run firm store init --store "$FIRM_STORE"
uv run firm store init --store "$FIRM_STORE" --queue reviews
```

A command run against a database that `store init` has not set up, or against a queue the database
lacks, is refused with a message naming `store init`.

`serve` listens only on loopback, at `127.0.0.1:8000` by default, while its login is the local
chooser: anyone who can reach it can select any configured person. Restarting the server
invalidates its sessions. [Host a deployment](#host-a-deployment) covers serving other people.

Credentials are named by reference (`effective.config.SecretRef`). The host resolves them from
an environment, file, mounted directory, Google Cloud Secret Manager, or AWS Secrets Manager.
The firm's scripted deployment reads no credentials. See
[`effective.config.stores`](../src/effective/config/stores.py) for the supported stores.

### Telemetry destinations

| configuration | destination |
|---|---|
| `sink: {kind: otlp-jsonl, at: PATH, content: BOOL}` | a local OTLP/JSONL file |
| `sink: {kind: cloud-trace, project: P, content: BOOL}` | a Google Cloud project's Cloud Trace |
| `archive: {bucket: B, content: BOOL}` | Cloud Storage, one batch for each worker claim; `null` disables archival |

`content: false` retains measurements and operation names, replaces other names with keyed
digests, and drops messages, fields, and error text. Telemetry export and archival are separate
from workflow durability; an export failure does not change the claim's outcome, and missing
measurements must remain visible in analysis.

The `gcp` extra supplies the Google Cloud integrations, using the host's Application Default
Credentials. An override can send spans to Cloud Trace and archive them in a bucket:

```yaml
telemetry:
  sink: {kind: cloud-trace, project: example-project, content: false}
  archive: {bucket: example-spans, content: false}
```

Both destinations receive the claim's emitted spans. The archive is written alongside the live
sink; it is not a scheduled export from Cloud Trace. Deploy the appropriate cloud resources and
permissions before using these settings.

## Compose an application's operating interface

An application supplies its workflow registration, its own verbs, its deployment, and optional
human-readable descriptions. Each verb is a function on a noun, its options a Pydantic model:
[the firm's own verbs](../src/examples/agentfirm/README.md#the-firms-own-verbs) shows
`invoice overdue` declared, and what the command line and the server answer for it. The firm
declares the rest once, as a `System`, and composes its CLI from it. This excerpt from [`operate.py`](../src/examples/agentfirm/operate.py) shows the
declaration and the assembly:

<!-- source: src/examples/agentfirm/operate.py -->
```python
FIRM = System(
    nouns=(case, invoice),
    provides={Requests: lambda: Firm(deployment_config())},
    describe=described,
    views=VIEWS,
    pages=PAGES,
)
...
def program() -> Command:
    """The `firm` command line."""
    return configurable(
        group(
            "firm",
            **FIRM.commands(production, spans=_spans),
            serve=serving(production, lambda: deployment().operating, spans=_spans, system=FIRM),
        )
    )
```

`production` registers the workflows on an engine. `FIRM` declares the firm once for every
surface: its `case` noun, whose `case request` is declared in
[`cases.py`](../src/examples/agentfirm/cases.py), and the deployment it is provided;
`described`, which says what an approval asks for and what a run is about, in language such as "a
credit of $12,000.00"; `VIEWS`, which adds the firm's `phases` view to `run graph`; and its own
`PAGES`. The deployment's telemetry measures a run's graph on the served pages.
`configurable` adds configuration inspection. `FIRM.commands` adds the shared command groups, and
`serving` adds the local dashboard and API. Each verb, effective's or the firm's, declares its
inputs and outputs once, and the CLI and HTTP adapters execute those same verbs.

| composition | rule |
|---|---|
| operating verbs | each name has one declaration; duplicate declarations are refused |
| a verb's help | the function's docstring is the verb's help, and each options field's docstring (`use_attribute_docstrings`, as `QueueOptions` sets) or `Field(description=...)` is its option's; a verb without a docstring raises `Undocumented`, and an option without a description `Undescribed`, when it is declared |
| a verb's page | a verb that reads fills its form from the query (`visit.to("view/run/list", state="failed")`); one that acts on the rows of a list leads to that list, where the person is granted it; any other that acts opens a form on `GET` with the id its link names filled in, such as the run to cancel, and nothing else; a page of the application's that offers an act on one item posts a form with the item in hidden inputs |
| record pipelines | the receiving verb validates the records and current conditions |
| web operations | the host supplies identity, store, queue, and grants; workflow policies still apply |
| projections | views derive from execution records; changing a view does not change the workflow |

Deep research composes the same parts with its `research` and `question request` commands, over its
own deployment
([`deploy/local.yaml`](../src/examples/deep_research/deploy/local.yaml)).

### What the operating pages need from you

The operating pages come from the application's registration, so most of what they show takes no
code. What each run is about, which phases its work goes through, and what each part of it is for are
the application's to say.

| the pages | what you supply |
|---|---|
| list workflows, runs, approvals, queues, and the ledger, each with the actions the person's roles grant | nothing |
| lead to each of those from the list of kinds, and from a run in its list to its graph, story, details, history, and ledger | nothing |
| offer the states, workflows, and views as menus, and leave out a column no record fills | nothing |
| draw each run's graph, from top to bottom | nothing, with `serve`; `layout=` with `server`, `hosted`, or `api` |
| measure each step of the graph, in time and dollars | `spans`, the deployment's telemetry |
| say what each run is about, in the list and on its graph | `describe`, for runs |
| say what each approval asks for | `describe`, for approvals |
| show a run's phases by name above its graph | `views` |
| tell what each part of a run was for and what came of it | `story.step` on the workflow's functions |

[`examples/operated_workflow.py`](../examples/operated_workflow.py) is a complete system to copy from.
It prices an order, asks a person to allow it, and places it, with a supplier in the same file, so it
needs no key and no service. Read that file beside this section: the parts below are its own,
and it holds the workflow, its approval policy, and its imports as well.

**1. Register each workflow.** The commands and the server both call this function, on either engine:

<!-- source: examples/operated_workflow.py -->
```python
def register(engine: Any) -> None:
    """Each workflow by name, on either engine. The commands and the server both call this."""

    @engine.register_task("order", governance=BUYING)
    def order(params: dict[str, Any], ctx: Any) -> str:
        wanted = Order.model_validate(params)
        with engines.ledger(engine, wanted.run_id) as ledger:
            handler = DurableHandler(
                ctx, MeteredInterpreter(llm=no_model, tools=world), ledger=ledger
            )
            return handler.run(lambda: ordering(wanted))
```

Read a run's params through a model, as `Order.model_validate` does: Effective keeps entries of its
own beside yours, such as the run's root and its config, and a model takes only the fields it names.
Name the subject's own id `run_id` in the params and open the ledger by it, so the id `run list`
shows is the one `ledger show` finds the run's rows by.

**2. Describe each run and each approval.** `describe` is one function, given to both
`nouns.commands` and `serving`. It receives an `ApprovalRecord` or a `RunStatus`, and returns a
short phrase, or `None` when it has no words for that one. A run's `task_name` is its workflow, and
its `params` are what it was started with. An approval's `detail` holds the terms each policy asks
about, as text, the terms as the approver is shown them. The policy itself compared the typed
values; a page or a `describe` that compares an amount converts it first (`Decimal(price)`):

<!-- source: examples/operated_workflow.py -->
```python
def described(asked: ApprovalRecord | RunStatus) -> str | None:
    """An approval or a run in the words of the people who order supplies, or `None` for one this
    system did not write."""
    match asked:
        case RunStatus(task_name="order", params={"item": item, "count": count}):
            return plain(t"order {count} of {item}")
        case RunStatus():
            return None
        case ApprovalRecord(detail=[{"item": item, "price": price}, *_]):
            return plain(t"spend ${price} on {item}")
        case ApprovalRecord():
            return None
        case unreachable:
            assert_never(unreachable)
```

- Match on the workflow and on the params you expect, and return `None` for the rest. The store may
  hold a run that an earlier release started, and an exception from `describe` fails the whole list.
- Put in the phrase only what everyone who may list runs may read. An approver and an auditor see
  it too.
- Keep to the words that tell one run from another. A cell folds a line longer than 160 characters.

**3. Name the phases.** A view is a function from a run's graph to a smaller graph, and
`effective.graph.view.phased` makes one from a function that names each step's phase by its key.
`run history` prints a run's keys. Raise `operating.OutsideView` for a key that is not yours:

<!-- source: examples/operated_workflow.py -->
```python
PHASES: Mapping[str, str] = {"tool:quote": "price it", "tool:place": "place the order"}


def phase(key: str) -> str:
    """The phase a recorded step belongs to, by the step's key."""
    if key == GOVERNED.display() or "ledger;requested:" in key:
        return "price it"
    if "ledger;supply:" in key:
        return "get it allowed"
    for step, named in PHASES.items():
        if key.endswith(step):
            return named
    raise OutsideView("these are not an order's steps")


def phases(graph: RunGraph) -> RunGraph:
    return view.phased(graph, phase)


VIEWS = {"phases": phases}
```

A run's page tries your views in the order `VIEWS` lists them:

| your view | a run's page |
|---|---|
| draws some of the run | shows its phases, if it is the first to |
| draws none of it, or raises `OutsideView` | goes on to the next |
| raises `MapUnbuilt`, as one that folds keys does without the key map | says so, and goes on to the next |
| raises anything else | fails: the view has a defect |

Name a phase for what it holds, and keep a step in the same phase as the run goes on:
a person's link to a phase names it.
The command line draws step by step unless `--view` names a view.

**4. Say what each part of the work is for.** Put `story.step` on each function whose work a reader
should follow. The run's Story page and `run story` then show each call, why the workflow made it, and
what came of it.
[Tell a run as a story](#tell-a-run-as-a-story) shows how the orders workflow does this, in the code and
on the page.

**5. Compose the commands and the server:**

<!-- source: examples/operated_workflow.py -->
```python
def program() -> Command:
    return group(
        "supplies",
        **SUPPLIES.commands(register),
        serve=serving(register, operators, system=SUPPLIES),
    )
```

`SUPPLIES = System(describe=described, views=VIEWS)` declares the system once, and its commands
and its server both mount it. With `register` and `operators`, it is all this system needs.
`operators` says who may do what, as [Exercise authority](#exercise-authority) describes. A
system with telemetry also passes `spans=`: to `System.commands` and `serving`, a function that
returns the deployment's `SpanSource`, and to `server`, `hosted`, and `api`, the `SpanSource`
itself.

**Check it.** From the checkout, take one order through:

```sh
supplies() { uv run python examples/operated_workflow.py "$@"; }
supplies run start order --store orders.db --key o-1 \
    --params '{"run_id": "o-1", "item": "filter", "count": 12}'
supplies worker start --store orders.db --until-empty
supplies approval list --store orders.db          # spend $480 on filter
supplies approval list --store orders.db | supplies approval approve - --by lead --store orders.db
supplies worker start --store orders.db --until-empty
supplies run list --store orders.db               # order 12 of filter, completed
supplies run graph TASK_ID --view phases --store orders.db
supplies run story TASK_ID --store orders.db
supplies serve --store orders.db
```

`TASK_ID` is the run's id in `run list`. Open `http://127.0.0.1:8000`, log in as `ops`, open `Runs`,
and go from the run to its graph, which shows its phases. Before a worker
has claimed a run, it has recorded no steps, so it has no graph. `tests/test_operated_workflow.py`
makes the same checks, and is the test to copy: what each record is called, the phases in order, and
`None` for a run the system did not write.

The firm ([`phases.py`](../src/examples/agentfirm/phases.py)) and deep research
([`phases.py`](../src/examples/deep_research/phases.py)) name the phases of longer runs in the same
way.

### Add the application's own pages

The operating pages show runs and approvals in the operator's words. An application adds pages in
its own words in its `System` (`System(pages=PAGES)`), which `serving`, `hosted`, `server`, and
`effective.operating_api.api` take as `system=`. The firm's are its invoices, its approvals, and a
page for each invoice, from [`pages.py`](../src/examples/agentfirm/pages.py):

<!-- source: src/examples/agentfirm/pages.py -->
```python
PAGES = (
    Page("/", "Invoices", home, needs=HOME, style=HOME_CSS),
    Page(APPROVALS, "Approvals", approvals, needs=DECIDES, style=CARD_CSS),
    Page(plain(t"{INVOICES}/{{invoice}}"), "One invoice", invoice, needs=ONE, style=INVOICE_CSS),
)
```

| field | meaning |
|---|---|
| path | where the page is served: `/`, where a person lands once logged in; lowercase segments such as `/cases`; or those and a last parameter, as in `/invoices/{invoice}`. Without a page at `/`, `server` sends a person to the index, and a host that builds on `api` serves `/` itself |
| title | its heading, the words of its link in the bar on every page, for a page whose path has no parameter, and the start of its title in the browser, which the app's name ends. A page that shows one of many gives its own from `show`, as `Titled(title, body)` |
| `show` | a function of the `Visit` (who asks, the store and queue, the path's parameters, and the query's options) that gives the page's body as a template, or raises `NotFound` |
| `needs` | the verbs a person's roles must grant to open it, among them each verb that tells what the page tells (`invoice list` for the firm's home page); a person they do not grant neither opens the page nor sees its link. Call `visit.may` before showing more, as deep research does with `run history` before each round's searches |

A page acts through the verbs: a form on it posts to a verb's page, as
`/view/approval/approve`, with the page's address as `back`, its query included, and the person returns to the page once
the act takes effect.

**A page asks before it decides.** `Approve`, `Reject`, `Revoke`, and a grant of budget show what they
act on and what was typed before anything is recorded, with a button that decides and one that goes back. A form with `hx-boost="true"`
opens them in a dialog over the page, which keeps what was typed elsewhere. Without scripts, the browser
opens them as a page. Once the act is done, the application's page it was sent from says so.
The command line and the JSON routes, such as `/approval/approve`, act at once.

Your deployment chooses which acts ask, your own nouns' among them:

| the act | its page |
|---|---|
| is under `ask` in `operating.confirm` | asks first |
| is under `skip` there | acts at one press |
| is under neither, and is declared with `@noun.verb(..., confirms=True)`, as `approval approve` is | asks first |
| is any other | acts at one press |

```yaml
operating:
  confirm:
    ask: [run cancel]
    skip: [approval reject]
```

A server refuses to start when `confirm` names an act under both lists, an act it does not offer, or a verb
that only reads. Without the question, one press approves a payment or grants
more budget, so turn it off only for an act that can be undone.

`effective.page_parts` has what most such pages show: `tiles` for figures to
act on, `bars` for totals, `phase_map` for the runs `operating.phase_counts` counts in each phase,
and `phase_path` for one run's way through them.

**Build the page around what its reader works on.** A person who collects invoices knows Bob's
September invoice, and not the three runs about it. So the firm's pages gather what the ledger
holds about each invoice into its account ([`accounts.py`](../src/examples/agentfirm/accounts.py)):
`Reads.of_kind` gives the rows of a kind, each with the run that wrote it and when, and a row belongs to
the invoice it names, or else to the one its run is about. An invoice's page links to its runs for whoever has to look inside them.
Deep research's pages gather the runs that asked one question into its answers
([`answers.py`](../src/examples/deep_research/answers.py)), and say nothing of a run until their
last section.

**Let a page prepare an act, and a person take it.** Deep research's form
([`pages.py`](../src/examples/deep_research/pages.py)) is a plain `GET` back to its own page, which
checks what was typed and shows what it would research and may spend. Only the button under that
posts, to `/view/run/start`, with each run request as a hidden `record`. Each request names a key
made when the page was shown, so pressing the button twice starts one run. Because `Visit.asked`
keeps the last value of a repeated name, a list is typed in one field, an item a line.

`visit.to("view/approval/list")` is the address of an operating page, for a link to it. Its keywords
are the verb's options, so a link to one run is `visit.to_run(str(run.task_id))`, which opens the
first of its pages the person may read, and is plain text where they may read none. A page that
shows several kinds of wait tells them apart by `RunStatus.waiting_on`, the event a parked run waits
on (`reply:A`, `followup:A`), and lists approvals from the approval records, never by counting
parked runs; `operating.runs` reports the same parked run as `waiting`. A person whose roles lack
one of the page's `needs` is refused it. The home page is the exception: it leads that person to
`Admin`, which lists what their roles do open.

A form on one of the application's pages that carries `hx-boost="true"` is answered in place by
[htmx](https://htmx.org), which the server sends itself. When the act returns to the same page, or
is refused, the answer replaces the page's main content and the scroll position holds; when it
returns to another page, the browser goes there. A field marked `hx-preserve` keeps what was typed
in it when the page returned has a field of the same `id`. A browser that runs no script sends the
form and loads the answer.

### Read the pages by keyboard, by ear, or in your own colors

The operating pages work without a mouse and without scripts. What they show by color, position, or
line, they also say:

| on the page | is also |
|---|---|
| a node of a run's graph that stands for twenty steps or fewer, or is a loop or a phase | a link whose name gives its steps, state, time, and cost, and the first few nodes it follows and leads to, unless those are its neighbors in the order of the run |
| the graph | a sentence before it: how large it is, where the run branches, and which nodes wait or failed |
| the lines between nodes | the "leads to" column of the graph's table: each node, how many times the run went there, and whether the two only ran side by side. It folds under the drawing, comes first for a person who sets **Table first**, and stands alone where there is no drawing |
| a box that chooses a row | named for the row's record |
| what is current or chosen | underlined or outlined, so that it stands out in forced colors |
| what is about to be decided | in a dialog named for the question. The keyboard starts on **Go back**, which returns it to the button that was pressed |
| that a decision is recorded, or refused | in a note, which is announced to a screen reader when the answer is shown in place |
| a run that starts to wait, or ends, while its page is open | in a status message, which is announced to a screen reader when the page finds it |

**Display**, at the top of each page, holds what a person chooses for one browser: a run's graph as a
drawing or as a table first, pages that update themselves or only when asked, their spacing, and
light or dark. The choices stay after a logout, for whoever uses that browser next. A page also
follows the browser's own settings for contrast and motion.

A page of your own that shows work under way calls `read_again` from
[`page_parts.py`](../src/effective/page_parts.py) near its top. It then updates itself, and can be
paused, as the operating pages can. Give the element that says how the work stands a
`data-standing` attribute with that in words, and a change to it is put in a status message for a screen
reader. The first such element in `main` is the one watched.

### Give the pages the application's look

A system's `theme`, beside its `pages` in its `System`, is a `Theme` (`effective.theme`) put on
every page, the operating pages and the refusals among them: the application's `name`, its `logo`
as SVG, the `footer` its pages end with, and a `style` that sets its colors and type.

```css
:root {
  --band: #2a7b7b; --band-foreground: #fff;
  --link: light-dark(#2a7b7b, #7fc4c4);
}
```

Each color is a CSS variable, which `effective.theme` lists, with a value for light and one for
dark. For people who work in the operating pages all day, `Theme(..., compact=True)` sets those pages
smaller and closer together; the application's own pages stay as they are.

Write a page in plain HTML: the base look, [Oat](https://oat.ink), styles the elements
themselves, so a page needs few classes, and what one page alone needs is its `Page(style=)`.

### Building a config in code

`effective.config` is the same foundation beneath deployment files and command options:

| operation | use |
|---|---|
| `cfg.given(name, value)` | bind a typed setting |
| `cfg.declare(name, schema)` | require a setting that another part must supply |
| `cfg.union(*parts)` | join parts that agree or bind different names; refuse conflicting values |
| `cfg.over(base, change, layer=L)` | apply a deliberate override and retain the layer in its history |
| `cfg.resolve(config, Model)` | validate and read the configuration as a model |
| `cfg.digest(config)` | identify the resolved values |
| `cfg.SecretRef(...)` | name a credential without storing its value in the configuration |

Use `effective.config.files.deployed` to resolve deployment files, or `deployment_layers` to carry
them into a run. [`examples/configured_research.py`](../examples/configured_research.py)
composes [deep research's settings](../src/examples/deep_research/settings.py) with the facts asked
of every subject, and fills in each subject as a layer of its own. Run it offline with
`uv run python examples/configured_research.py`.

## Tell a run as a story

A story is a numbered account of a run in the workflow's own words. Each call of a function declared
with `story.step` is a step of the story. The step's name says what the function does, its reason
says why, and its outcome says what came of it.

A recorded step, which the graph draws, is one operation whose answer the run kept on its tape. A step
of the story can hold several recorded steps, or none when its function is plain Python.

| to | do this |
|---|---|
| [define it](#define-it) | put `story.step` on the functions of your workflow |
| [read it](#read-it) | run `run story TASK_ID`, or open the run's Story page |
| see [what it looks like](#what-it-looks-like) | read one order's story, on a terminal and on its page |

### Define it

Give `story.step` a name and, if you like, a `reason` and an `outcome`. The `outcome` is a function that
returns a `story.Outcome`: a sentence, and an optional `standing` that says how far to rely on it. This step
of [`examples/operated_workflow.py`](../examples/operated_workflow.py) asks a supplier's price, so
its outcome is what the supplier claims:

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

| in the code | in the story |
|---|---|
| `"Ask the supplier's price"` | the step's name, after its number |
| `reason=` | `Why: The price decides who may allow the order` |
| `outcome=`, called with the function's result and then its inputs | `$480 for 12 of filter` |
| `standing=` | `Claimed` |

Choose the `standing` by what supports the outcome:

| `standing` | what supports the outcome |
|---|---|
| `claimed` | someone said it, such as a model, a customer, or a supplier |
| `checked` | code or a second party held it against a rule or a document |
| `decided` | a person with the authority chose it |
| `confirmed` | the system where the work took place has a record of it, as the books have of a payment |
| `refused` | a rule, a check, or a person turned it away |
| left out | the story does not say |

- Give each part of the work a function of its own. A loop's body, a branch, and plain code can each
  be a step. A step contains the steps it calls: `2.1` is the first step inside step `2`.
- Leave `outcome` out of a step that only asks a person. The story already shows who decided a request
  for approval, and what error a step raised.
- Write the name and the reason as string literals, and put the run's data in the outcome. Some readers
  may see a step's name and reason without [its outcome](#who-may-read-an-outcome).

### Read it

Every system that registers its workflows has the command and the page, and each offers three views of
a story:

| view | shows |
|---|---|
| `story`, unless you choose another | every step |
| `happy-path` | the steps left after taking out those that went wrong, those that undo or repair others, and everything inside them, with the numbers of the steps taken out |
| `issues` | each [issue](#what-counts-as-an-issue), the steps it arose in, and what resolved it or came next |

[The orders example](#what-the-operating-pages-need-from-you) defines `supplies` and places an order.
`TASK_ID` is the run's id in `supplies run list --store orders.db`:

```sh
supplies run story TASK_ID --store orders.db
supplies run story TASK_ID --store orders.db --view happy-path
supplies run story TASK_ID --store orders.db --view issues
```

A terminal shows an outline. A pipe receives a line of JSON about the story, and then one for each
step. `--format md` and `--format jsonl` choose between them.

To read the story on its page, log in as `lead`, open `Runs`, choose the order, and open `Story`. For the
agent firm, the command is `firm run story`, and for deep research, `deep-research run story`.

### What it looks like

On a terminal, `supplies run story TASK_ID --store orders.db` prints:

```text
order TASK_ID: completed

 • 1 Take the order number
   Why: A number is good for one order, however often it is sent
   Confirmed: o-1 is for 12 of filter
 • 2 Ask the supplier's price
   Why: The price decides who may allow the order
   Claimed: $480 for 12 of filter
 • 3 Get the order allowed
   Why: A person answers for what is spent
   Approved by lead (approve-order)
 • 4 Place the order
   Why: What was allowed is what is bought
   Confirmed: The supplier says: placed o-1
```

The Story page shows the same steps, with a link to each view above them. The supplier's claim has a
dashed border, and the two confirmed outcomes have solid ones. A refusal, an error, or a failure would
have a double border. Open `Recorded steps` to see the keys of what the run recorded during that step:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="images/operating/order-story-dark.png">
  <img alt="The Story page of an order of 12 filters, completed, with buttons for the Story, Happy path, and Issues views. Four numbered steps each give their reason: the order number is confirmed; the supplier's price of $480 is claimed, in a dashed box; the order is approved by lead; and the supplier's word that o-1 is placed is confirmed." src="images/operating/order-story-light.png" width="720">
</picture>

### What happened during a step

A run can stop when its worker does, or wait for a person or an event. A later attempt then takes the run
up again: it reads back what the run recorded, and goes on from there. A deployment can also keep a cache,
which stores a call's answer to use again. The story notes each of these under the step where it happened,
or under the next step when it happened between steps:

| the story says that | the evidence is in |
|---|---|
| the run was taken up again after it stopped | the store |
| the run was taken up again after a wait | the deployment's telemetry |
| a call was made again | the deployment's telemetry |
| an answer came from the cache | the deployment's telemetry |

Without telemetry, the story leaves out the last three.

### How a story is rebuilt

The tape holds the answers to a run's recorded steps, and the story is worked out from them each time
someone reads it. Effective runs the workflow again and gives it each answer from the tape, so no model,
tool, or person is asked again. As each declared function returns, Effective calls its `outcome`, if it has
one, with the function's result and inputs.

You can therefore declare steps, or reword them, after a run was recorded, and its story uses the new
words. A larger change to the workflow can leave it unable to use the old record:

| when it is run again, the workflow | the story shows |
|---|---|
| follows the record | each step the run reached, how it ended or where it stopped, its outcome if it has one, and what a waiting run waits for |
| departs from the record, since the workflow has changed | that the workflow has changed |
| cannot start, such as on a host that lacks one of its settings | that the workflow could not be run here |

In the last two cases the outcomes cannot be worked out. If the run's telemetry named its steps, the story
lists their names and reasons as they were then.
[ADR-0032](adr/0032-a-run-told-as-a-story.md) gives the reasons for this design, and what it costs.

### Who may read an outcome

An outcome can hold the run's data, so the Story page shows it only to a person who may read that data:

| the person's roles grant | the Story page shows |
|---|---|
| `run story`, and `run history` or `approval approve` | the outcomes, and all three views, whenever the story can be rebuilt |
| `run story`, and neither of those | the `story` view without outcomes: each step's name and reason, how it ended, and what happened during it |
| anything without `run story` | a refusal |

The command line relies on access to the store, so whoever can run `run story` there reads the outcomes.

### Show a story on your own page

In the `show` function of [a page you add](#add-the-applications-own-pages), call
`visit.story(register, task)` with the function that registers your workflows and the run's task id. It
returns the story's steps as a template to place in the page.

It returns `None` when the person may not read outcomes, when the store holds no such run, or when the
story has no steps. Leave that part of the page out.
[Deep research's question page](../src/examples/deep_research/pages.py) shows a search in this way.

### What counts as an issue

A step went wrong when it was refused, raised an error, or failed. Its issue covers that step and the tries
that followed it. The next try is the first later step with the same name that is at the same level or has
the same inputs. Two steps are at the same level when one step calls them both, or when no step calls
either. Steps in different branches of parallel work are separate, even under one name.

Some steps undo or repair others, such as one that reverses a posting. Declare such a step with
`story.step(..., resolves=True)`. The first row that applies to the last try that went wrong says how the
issue reads:

| what happened | the issue reads |
|---|---|
| a person was asked in that try, and said no | Resolved |
| a repair inside that try went as it should | Resolved |
| the next try went as it should | Resolved |
| the next try is still under way, and a step around the one that went wrong ended as it should | Went on without it |
| the next try is still under way | Unresolved |
| a later repair at the same level, and in no other branch, went as it should | Resolved |
| a step around that try ended as it should | Went on without it |
| anything else | Unresolved |

A step that did not go wrong has an issue too when the run stopped in it, when one of its calls was made
again, or when it made a repair that no other issue mentions. Each of these reads Resolved.

### When an issue is escalated

An escalated issue needs a person to look at it. The story adds `escalated` to how the issue reads, such as
`Resolved, escalated`, and Effective sends no notice.

A `fixpoint` loop repeats its work until the result settles or a limit stops it, and each repetition is a
pass. Its optional [`kind`](effective-101.md#512-loops-in-constant-stack-fixpoint-and-mutual) says why it
takes another pass: a `retry` follows a failure, a `reconcile` follows a change, and a `watch` waits for an
event. A `reconcile` or a `watch` can take several passes when all goes well, so the tries of each pass are
counted apart:

| the story counts | it escalates the issue when |
|---|---|
| tries that went wrong outside a loop, or in a loop whose `kind` is `retry` or not given | there are three in the issue |
| tries that went wrong in a `reconcile` or `watch` loop | there are three in one pass |
| calls that got no answer, as the deployment's telemetry shows | there are three for the same call |
| passes of a loop that a declared step contains, or whose last pass contains one | the loop stops before its result settles, at its limit of passes or of spending |

## Host a deployment

A deployment others reach logs people in through its identity provider, answers only at its
origin, and serves a store it names by reference. Its login is `operating.signin` of the kind
`oidc`, and its store is `operating.store`, read through `operating.stores`, since a Postgres
URL carries its password:

```yaml
operating:
  people:
    - {name: controller@example.com, roles: [approver]}
  signin:
    kind: oidc
    issuer: https://issuer.example.com
    client_id: firm-operating
    origin: https://firm.example.com
    scope: operate
    client_secret: {scope: hosted, name: client_secret, purpose: redeem sign-in codes}
    session: {scope: hosted, name: session, purpose: sign sessions}
    people_by: email
    roles_by: people
    trusted_proxies: [10.0.0.0/8]
    app_tokens: false
  stores:
    hosted:
      kind: environ
      variables: {client_secret: FIRM_CLIENT_SECRET, session: FIRM_SESSION_KEY, store: FIRM_STORE}
  store: {scope: hosted, name: store, purpose: open the run store}
```

| setting | meaning |
|---|---|
| `issuer` | the identity provider, whose discovery document and signing keys the login reads |
| `origin` | the https origin the server answers at; `/signin/callback` under it is the redirect address to register |
| `people_by` | the claim that names a person: one the issuer never reassigns, such as `oid` or `sub`, or `email` once the issuer has verified it |
| `roles_by` | `people`: the roles `operating.people` gives the person; `claim`: the roles in the token's `roles` claim that the deployment defines |
| `trusted_proxies` | the addresses or networks whose forwarded host and scheme the login reads, such as a load balancer's |
| `app_tokens` | whether a program's application token is admitted without the delegated `scope` |

A browser logs in at `/login` and out at `/logout`, which ends its session here and leaves the
identity provider's own; a program sends an access token as a bearer. The firm's hosted
server is a factory for `uvicorn`, over the deployment `FIRM_CONFIG` names:

```sh
FIRM_CONFIG=deploy/local.yaml:deploy/hosted.yaml \
  uvicorn --factory examples.agentfirm.operate:hosted --host 0.0.0.0 --no-proxy-headers
```

`--no-proxy-headers` leaves the forwarded headers to the login, which reads them from the
proxies it trusts. The factory refuses a deployment whose login is local or whose store is not a
readable `postgresql://` or `sqlite://` URL. It reads the deployment and the store's secret once,
when it starts, so a changed setting or a rotated password takes effect at the next start.

The server reaches the identity provider and Google Cloud over HTTPS, and trusts the certificate
authorities of its operating system, or those in the file that `SSL_CERT_FILE` names. A slim
container image may have none: on Debian, install `ca-certificates`.

### From an empty database on Google Cloud

1. Create a Cloud SQL for PostgreSQL instance and a database, and keep its URL, for example
   `postgresql://firm:PASSWORD@/firm?host=/cloudsql/PROJECT:REGION:INSTANCE`, in Secret Manager.
2. Set the database up from a machine that reaches it: `firm store init --store "$FIRM_STORE"`.
3. Register the server with the identity provider, with the redirect address
   `https://ORIGIN/signin/callback`, and keep its client secret and a session key in Secret
   Manager.
4. Write the hosted layer above with a `gcp-secret-manager` store in place of `environ`, and the
   address Cloud Run's front end connects from in `trusted_proxies`.
5. Deploy the server to Cloud Run with the Cloud SQL connection, running the `uvicorn` command
   above on the service's port, and a Cloud Run job, started on a schedule, that runs
   `firm worker start --store "$FIRM_STORE" --until-empty` for runs whose worker stopped.

Telemetry goes to Cloud Trace and a Cloud Storage archive as described under
[Telemetry destinations](#telemetry-destinations); the pages then measure each run's graph from
them.

### Serve several systems behind one login

`effective.together.together` puts systems on one server, each under a path of its own. A person logs
in once and moves between the systems their roles open, from a row above each system's own places.
[ADR-0031](adr/0031-several-systems-behind-one-login.md) says why the systems stay apart.
To try it with the agent firm and deep research, from this repository:

```sh
mkdir -p build/together && cd build/together
bash ../../src/examples/together/together.sh
```

It needs no key and makes no paid call: deep research asks a fictional web, and the costs it reports
are simulated.

Open <http://127.0.0.1:8000> and choose who to be:

| person | in the firm | in deep research |
|---|---|---|
| `controller` | decides credits | asks questions and reads the answers |
| `cfo` | sets policies and reads | asks questions and reads the answers |
| `ops` | starts cases and reads them | refused, and shown no link to it |
| `researcher` | refused, and shown no link to it | asks questions and reads the answers |
| `auditor` | reads | reads |
| `admin` | may use every verb | may use every verb |

Your own server takes each system with what `serving.server` takes for it alone:

<!-- source: src/examples/together/__main__.py -->
```python
def members(firm_store: str) -> list[Member]:
    """The firm over `firm_store`, and deep research over its deployment's own store."""
    credits, questions = firm.deployment(), research.deployment()
    questions.check_keys()
    return [
        Member(
            App("firm", "Agent firm", "Settle what a customer withheld from an invoice."),
            firm_store,
            firm.production,
            credits.operating,
            FIRM,
            spans=credits.telemetry.source(),
            layout=elkjs.layout,
        ),
        Member(
            App("research", "Deep research", "Ask a question, and read its answer with sources."),
            str(questions.store),
            research.production,
            questions.operating,
            DEEP_RESEARCH,
            spans=questions.telemetry.source(),
            layout=elkjs.layout,
        ),
    ]


def serve(chosen: Serving) -> Said:
    """Serve both until the server is stopped."""
    served = members(chosen.firm)
    return listen(
        served[0].operators.signin, chosen, lambda origin: together(served, origin=origin)
    )
```

- **Give each system its own store.** `together` refuses two that name one file or one URL, and cannot
  tell that two URLs reach one database.
- **Each system keeps its own** worker, spans, views, pages, and roles. The firm's API is at
  `/firm/run/list`, and its pages are at `/firm/`.
- **A name is the same person in every system.** The login says who someone is, and each system reads
  their roles from its own `operating.people`. Before you serve deployments together, check that no
  name in one belongs to someone else in another.
- **The systems declare the same `operating.signin`**, and the same stores for its secrets. `together`
  refuses deployments that differ. It also refuses `roles_by: claim`, since a token's roles do not
  say which system they are for.
- **With an identity provider**, register one redirect address: `/signin/callback` under the server's
  origin.

## Reference

```console
$ uv run firm
firm

| subcommand | what it does                                                                |
| ---------- | --------------------------------------------------------------------------- |
| `case`     | request the firm's cases                                                    |
| `invoice`  | list the firm's invoices, show one or its contract, and find those past due |
| `run`      | list runs, show one, and read its history                                   |
| `approval` | the approval requests awaiting a decision                                   |
| `event`    | the facts runs wait on                                                      |
| `ledger`   | a run's canonical record                                                    |
| `policy`   | the policies that govern the runs the store admits to the queue             |
| `budget`   | the runs waiting on more budget                                             |
| `queue`    | the store's queues, each with its runs counted                              |
| `store`    | set a store up for this release                                             |
| `workflow` | the workflows the system registers                                          |
| `worker`   | claim and run the store's ready runs                                        |
| `serve`    | serve the operating pages                                                   |

`config show|check LINE`: print a command line's config, or check that it validates, and run nothing
```

The standalone `effective` CLI offers store operations. An application that supplies registration
also offers `run start`, workflow inspection, and `worker start`; it adds `serve` separately.
Use a command's `--help` for its options. Read
[the firm example](../src/examples/agentfirm/README.md) for adapting cases, models, and books, and
[the architecture](../wiki/concepts/architecture.md) for the implementation map.
