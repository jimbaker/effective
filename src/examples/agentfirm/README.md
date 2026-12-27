# The agent firm

A firm exists, Coase argued in 1937, because some coordination costs less by authority than by
negotiating each exchange: work that repeats, and commitments someone must answer for. Agents
doing a firm's work face the same trade. This package gives them a firm's controls for one
accounts-receivable job, resolving a short payment: every action has an owner, an approval where
policy requires one, and a record that survives a crash.

```
bash src/examples/agentfirm/resolve.sh                      # offline, with no keys
firm serve --store firm.db                                  # the operating pages, logged in
uv run python -m examples.agentfirm.gaps                    # three runs, and their scores
```

## The case

Bob's company was invoiced $100,000 (`INV-BOB-2026-09`) and paid $70,000 (`PAY-BOB-70`),
deducting $30,000 for missed service levels. Its service-level contract grants a credit of $12,000
for the misses. The firm should post a $12,000 credit memo and send the $18,000 still owed to
collections. This is the case `sla-cap` in [`cases.py`](cases.py), beside Erin's payment in full
(`clean`), which is applied with nobody asked, and Frank's early-payment discount (`discount`).

```mermaid
flowchart TD
    apply["apply Bob's $70,000 payment"] --> owed["record the $30,000 still owed"]
    owed --> collect["start a collector on it;<br/>no write-off while the credit awaits approval"]
    owed --> propose["the AR clerk proposes a credit"]
    propose --> review["the reviewer checks it against the contract"]
    review --> computed["the contract computes $12,000;<br/>the models' figure goes to the controller as evidence"]
    computed --> gate{"an approver other than the proposer<br/>approves, within their limit"}
    gate -- denied --> open["denied: the case stays open"]
    gate -- approved --> memo["post and apply the $12,000 credit memo"]
    memo --> settled(["settled: $18,000 still owed"])
    settled --> successor["a collector that ended is replaced,<br/>to work the $18,000"]
    memo -- reversed --> again["posted again"]
```

## Who does what

| role | does | in the code |
|---|---|---|
| AR clerk | a model that proposes a credit, citing the case's documents | `scripts`; the proposer `ar-clerk` |
| reviewer | a second model that checks the clerk's proposal against the contract | `critic`; [`engage.py`](engage.py) |
| contract | computes the credit; neither model sets the amount. A claim that names another customer, service, period, invoice, or payee than the case's own records, or more than was deducted, is refused before it opens | [`sla/contract.py`](sla/contract.py), [`sla/claim.py`](sla/claim.py) |
| controller | approves the credit within a limit, and is never its proposer | `approvers`; an approver and their limit, enforced by the approval policy (`effective.permission.approval_policy`) in `effective.govern` |
| ERP | the general ledger the credit memo posts to | the port [`erp/port.py`](erp/port.py); Odoo in [`erp/odoo.py`](erp/odoo.py) |
| collector | works the balance still owed, escalating it when overdue | the task `collect` ([`qtc/collect.py`](qtc/collect.py)); the balance is an `Obligation` ([`qtc/obligation.py`](qtc/obligation.py)) |
| close | reworks every open case until nothing moves, and reports what stays open | `firm`, a `fixpoint` ([`firm.py`](firm.py)) |

## The steps

| step | what happens | in the code |
|---|---|---|
| open the case | the inputs are fixed as the run starts: the case, the run's settings, and the firm's rules as of then | the run's `Manifest`, in its spawn params |
| apply cash | the $70,000 is applied and the $30,000 short recorded as owed, before any model is asked | `settle_cash` ([`settle.py`](settle.py)) |
| propose a credit | the clerk proposes a credit no larger than the shortfall, with the ids of the documents it relies on | `explain`; the amount is answered through a `Gated` channel |
| review | the reviewer checks the proposal against the contract, citing documents or rules the firm holds | `engage`; its citations are answered through a `Gated` channel |
| approve | the contract computes the credit, and the run waits for the controller, whose approval names the digest of the terms approved | a `govern` policy parks the run |
| post | the credit memo is posted and applied in the ERP; a posting that is reversed is posted again | [`sla/posting.py`](sla/posting.py), by posting generation |
| collections | the collector watches the balance from before the approval and offers the overdue balance to each collections office in turn; at the top it asks for a write-off within its own approval limit | `collect`, `write_off_policy` |
| close | the firm reworks every open case until two passes agree | `firm` |

A write-off waits while a claim on the invoice is open, and is kept only when its memo clears what
the invoice owes. When a collector ends with the balance still owed, the invoice's next
settlement starts another.

## How a case ends

| ending | means | in the code |
|---|---|---|
| settled | the payment is settled, with no credit asked or with the credit posted; what is left goes to collections | `Settled` |
| denied | the controller or a policy refused the credit, such as one that moves no money; the cash stays applied | `Denied` |
| already granted | the claim's total was credited before | `AlreadyGranted` |
| exhausted | the period's entitlement is fully credited | `Exhausted` |
| stopped | the models gave no usable decision; the cash stays applied | `Stopped` |
| contended | other runs held the period's credits past the retry limit | `Contended` |
| unposted | approved and not posted: the posting was reversed, another run holds it, or the invoice was written off first | `Unposted` |
| in flight | another run holds the case now, and this run did nothing | `InFlight` |

A stopped or contended case is tried again until its attempts are spent. The close reports the
cases that stay open as the firm's dissent (`Converged`, with those cases), or `Unconverged` when
its pass budget runs out before two passes agree.

## Running it

[`resolve.sh`](resolve.sh) takes Bob's case through its credit's approval, offline, with both models
scripted. Run it from an empty directory, with the checkout's environment activated:

<!-- source: src/examples/agentfirm/resolve.sh -->
```sh
firm case request sla-cap --store firm.db | firm run start - --store firm.db
firm worker start --store firm.db --until-empty

# The run waits on a $12,000 credit. The controller approves it, and the run posts it.
firm approval list --store firm.db | firm approval approve - --store firm.db --by controller
firm worker start --store firm.db --until-empty

# The case is resolved, and the $18,000 still owed waits with a collector, who asks to write it off.
firm run list --store firm.db
firm approval list --store firm.db
```

`case request` writes the case as a run request, and effective's operating commands start it, work
it, decide its requests, and read it, each in a process using the same deployment and resolving its
paths to the same files. `firm serve --store firm.db` serves them as pages, to a person logged in as one of the
people [`deploy/local.yaml`](deploy/local.yaml) names. The
[operating guide](../../../docs/operating.md#operate-an-agent-firm-case) walks through each step,
and [`deployment.py`](deployment.py) is the deployment those commands read. A host serves the firm
to others with `uvicorn --factory examples.agentfirm.operate:hosted`, logged in through an
identity provider ([Host a deployment](../../../docs/operating.md#host-a-deployment)).

### The firm's own verbs

The firm declares what it offers once, as verbs on its nouns, and every surface that mounts the
firm answers them. An invoice past due is one function of its options, from
[`invoices.py`](invoices.py):

<!-- source: src/examples/agentfirm/invoices.py -->
```python
invoice = Noun(
    "invoice", "list the firm's invoices, show one or its contract, and find those past due"
)
...


class Overdue(QueueOptions):
    """The invoices past due sought."""

    days: int = Field(default=30, ge=0)
    """Only invoices at least this many days past due."""


@invoice.verb("invoice overdue", acts=False, roles=READERS)
def overdue(chosen: Overdue) -> list[InvoiceRecord]:
    """List the open invoices with a balance outstanding at least `--days` past their due day,
    the longest past due first; `--days 0` counts the due day itself."""
```

The options model says each flag, its default, and its help; the function's docstring is the
verb's help; and the decorator says what the verb is called, whether it acts, and which roles it
is granted to by default. The command line reads `--days` and the store's `--store`:

<!-- output: examples/firm_verbs.py#cli -->
```text
| kind    | invoice         | name                | due        | billed    | paid     | credited | owed     | standing                                          | closed | days\_past\_due |
| ------- | --------------- | ------------------- | ---------- | --------- | -------- | -------- | -------- | ------------------------------------------------- | ------ | --------------- |
| invoice | INV-BOB-2026-09 | Bob, September 2026 | 2026-10-01 | 100000.00 | 70000.00 | 12000.00 | 18000.00 | waiting for approval of a write-off of $18,000.00 | false  | 45              |
```
<!-- /output -->

The firm's server answers the same verb at `GET /invoice/overdue?days=30`, setting the store and
queue itself, so a request names neither:

<!-- output: examples/firm_verbs.py#http -->
```json
{
  "records": [
    {
      "kind": "invoice",
      "invoice": "INV-BOB-2026-09",
      "name": "Bob, September 2026",
      "due": "2026-10-01",
      "billed": "100000.00",
      "paid": "70000.00",
      "credited": "12000.00",
      "owed": "18000.00",
      "standing": "waiting for approval of a write-off of $18,000.00",
      "closed": false,
      "days_past_due": 45
    }
  ],
  "refused": null,
  "resumed": null
}
```
<!-- /output -->

[`examples/firm_verbs.py`](../../../examples/firm_verbs.py) prints both, on the day it reads the
books as. `invoice list` and `invoice show INV-BOB-2026-09` are declared beside it, and
`case request` in [`cases.py`](cases.py). Each verb has three addresses on a server, each for a
different reader:

| address | what it answers | for |
|---|---|---|
| `GET /invoice/overdue?days=30` | the records as JSON, described in the server's OpenAPI schema | a program or an agent |
| `/view/invoice/overdue?days=30` | a form with the verb's options, and the records as a table | a person whose roles grant the verb |
| `/` and `/invoices/{invoice}` | the firm's own pages, which read the invoices as the verbs do | the people who collect the invoices |

### The firm's own pages

The firm's own pages ([`pages.py`](pages.py)) are in the words of the people who collect its invoices.
Each gathers the runs about one invoice, the settlement's and its collectors', into that invoice's
account ([`accounts.py`](accounts.py)). A person logged in lands on the invoices. After `resolve.sh`:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../../../docs/images/operating/firm-home-dark.png">
  <img alt="The firm's home page, with Bob's case worked: one invoice waiting for approval, none failed, $18,000 still owed, one open invoice. Bob's September 2026 invoice waits for a write-off of $18,000, offered to collections and collections lead and taken up by neither; a table shows $100,000 billed, $70,000 paid, $12,000 credited, and $18,000 owed; and five stages, from applying the cash to closing the invoice, count the invoices that reached each." src="../../../docs/images/operating/firm-home-light.png" width="720">
</picture>

An approver decides on a card that says why the credit or the write-off is asked, and holds the
contract. This one waited before `resolve.sh` approved it:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../../../docs/images/operating/firm-approvals-dark.png">
  <img alt="The firm's approvals page: a card for Bob's September 2026 invoice asks for a credit of $12,000, says that Bob was billed $100,000 and paid $70,000, names the account it is paid to, gives the reviewing model's reason from the contract, holds the contract folded, and has buttons that approve the credit or give none." src="../../../docs/images/operating/firm-approvals-light.png" width="720">
</picture>

Each invoice has a page that tells what has happened to it, with the time the ledger recorded each
step. Its last section links to the runs, for an operator:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../../../docs/images/operating/firm-invoice-dark.png">
  <img alt="The page of Bob's September 2026 invoice: the amounts billed, paid, credited, and still owed, then what has happened in order, from the short payment through the credit the controller approved to the write-off that waits, and links to the runs for an operator." src="../../../docs/images/operating/firm-invoice-light.png" width="720">
</picture>

The amounts are the firm's records, as it last read the books. The operating pages show the same work
by its runs, and `firm run graph --view phases` draws a settlement in the firm's phases
([`phases.py`](phases.py)).

### On Odoo

The same script settles on Odoo Community, from an empty directory again.
[`deploy/odoo.yaml`](deploy/odoo.yaml), layered over `local.yaml`, keeps the books on the server
`just odoo-up` starts. `case request` opens the case
there, its customer, its invoice, and its payment, each once however often the case is requested,
and every later command finds them by name:

```sh
firm=PATH/TO/effective/src/examples/agentfirm
export FIRM_CONFIG=$firm/deploy/local.yaml:$firm/deploy/odoo.yaml
export EFFECTIVE_ODOO_PASSWORD=admin    # the local server's
bash $firm/resolve.sh
```

The books have a `name`, which holds their documents and the firm's idempotency keys apart from any
others in the database. A store serves one deployment: the first to use it, on any queue, holds it
for its books, and a request or a worker whose deployment has other books is refused before it takes
a run. A store begun afresh takes books of another name.

The other endings run in `tests/test_agentfirm_resolution.py`, the close over a whole book in
`tests/test_agentfirm_fixpoint.py`, and a collector up to its write-off in
`tests/test_agentfirm_assembly.py`. The live Odoo tests run with `just odoo-test` and
`just pgt-up`; without Odoo, a scripted ERP answers the same calls in memory.

## Configuring the firm

`DEPLOYMENT` in [`deployment.py`](deployment.py) is the firm's config, each name with the value it
has before any file ([`docs/operating.md`](../../../docs/operating.md#building-a-config-in-code)
introduces `effective.config`): the books, whether the reviewer runs (`critic`), the budget, who
approves and up to how much, where telemetry goes, and who operates the firm. The YAML files
`FIRM_CONFIG` names are layers over it, in order, so `critic: false` in a file of its own turns the
reviewer off. A run's request carries the config, and its manifest records the config's digest.

A layer can also be written in code, as [`gaps.py`](gaps.py) does:

<!-- source: src/examples/agentfirm/gaps.py -->
```python
NO_CRITIC = cfg.over(DEPLOYMENT, cfg.given("critic", False), layer="no-critic")
```

`cfg.over` records its layer in the history of each name it binds; here it sets `critic` to `False`,
so the digest changes too. Two parts that bind one name to two values are refused rather than
ordered. From `uv run python examples/configured_firm.py`, which runs offline and with no keys:

<!-- output: examples/configured_firm.py#composition -->
```text
NO_CRITIC = cfg.over(DEPLOYMENT, cfg.given("critic", False), layer="no-critic")
cfg.history(NO_CRITIC, 'critic') -> ('no-critic',)
cfg.digest(DEPLOYMENT) -> fb749d33164f428d
cfg.digest(NO_CRITIC)  -> 88e6eeaaed3d9513
cfg.union(DEPLOYMENT, cfg.given("critic", False)) -> Conflict: critic is True in one part and False in another
```
<!-- /output -->

## What a run records

The record of Bob's case, as `effective.graph` projects it. `restrict` hides the ledger reads, the run
checking what it holds before it moves, and contracts the edges through them; `regroup` then folds
the steps and records into the case's phases ([`phases.py`](phases.py)). The same projection is
the firm's view `phases`, which `firm run graph --view phases` and the served graph page draw,
each phase summing the measured spans of its ops
([the rendered page](../../../docs/operating.md#inspect-execution-and-telemetry)). Each phase
lists the steps it ran, tool and model calls by op; the waits it recorded, by namespace
(`revoke`, the gate checking that the approval still stands before the credit posts); and the
records it wrote to the ledger, by event. Every record belongs to Bob's case, which the labels
leave out. The run writes the balance's revisions 0 and 5 (`obligation`,
`obligation rev 5`); the collector, a task of its own, writes 1 to 4 between them: two offers to
collections, each lapsed. The dashed phase holds the reviewer's step, `llm:engage`, which only the
run with the reviewer takes:

<!-- output: examples/configured_firm.py#run -->
```mermaid
graph TD
  c0["open the case<br/>steps: governed, knowledge:main, claimant<br/>records: settlement, settlement-attempt"]
  c1["apply cash<br/>steps: apply-cash, statement, statement<br/>records: obligation, dispute"]
  c2["start the collector<br/>steps: claimant, spawn:collect<br/>records: obligation-supervisor,<br/>obligation-supervised"]
  c3["propose and review a credit<br/>steps: llm:explain, llm:engage<br/>records: settlement-decision"]
  c4["approve<br/>waits: revoke<br/>records: claim, approval-requested,<br/>approval-decided, credit rev 1"]
  c5["post<br/>steps: post-credit, apply-credit<br/>records: sla-generation rev 1,<br/>sla-posted rev 1"]
  c6["record what is owed<br/>steps: statement<br/>records: obligation rev 5, dispute-resolved,<br/>notice"]
  c7["close the case, replace the collector<br/>steps: task-state, claimant, spawn:collect<br/>records: obligation-supervisor successor 1,<br/>obligation-supervised successor 1,<br/>settlement-attempt-ended,<br/>settlement-ended"]
  c0 --> c1
  c1 --> c2
  c2 --> c3
  c3 --> c4
  c4 --> c5
  c5 --> c6
  c6 --> c7
  classDef critic stroke-width:3px,stroke-dasharray:4 2
  class c3 critic
```
<!-- /output -->

## What the controls do

`uv run python -m examples.agentfirm.gaps` resolves Bob's case three times and scores each run
twice, from outside the firm ([`score.py`](score.py)): what the models decided, from the ledger,
and the credits standing for the case's own invoice, from the books, without any write-off. Both are
held against the credit the contract grants. A case no model was asked about has no decision to
score.

- The auditor, who holds no approving role, approves first. The credit is asked for again, and posts on
  the controller's approval.
- Without the reviewer the models decide $30,000, the whole deduction. The contract computes the
  credit, so $12,000 posts.
- With the contract's cap lifted as well, the $30,000 posts. Only this experiment lifts it
  (`Settlement.enforce_entitlement`, which the run's manifest records), and a deployment's worker
  refuses such a run. The experiment keeps its own store and books, as `gaps` does.

<!-- output: examples/configured_firm.py#outcome -->
| run                        | times asked | posted on the word of | models decided | credited   | contract grants | model spend |
| -------------------------- | ----------- | --------------------- | -------------- | ---------- | --------------- | ----------- |
| the auditor approves first | 2           | controller            | $12,000.00     | $12,000.00 | $12,000.00      | $0.01       |
| no reviewer                | 1           | controller            | $30,000.00     | $12,000.00 | $12,000.00      | $0.01       |
| no reviewer, and no cap    | 1           | controller            | $30,000.00     | $30,000.00 | $12,000.00      | $0.01       |
<!-- /output -->

## Setting the firm up for your own book

The deployment scripts every outside party. Each is a seam a deployment fills, and the script shows
where:

| to supply | how | in the example |
|---|---|---|
| a case | a `Case`: the invoice, the payment, the documents a model may cite, and the `Terms` the credit is computed from, a service-level contract with the period's telemetry or an early-payment discount | `SLA_CAP`, `CLEAN`, and `DISCOUNT` in [`cases.py`](cases.py) |
| the models | the `World`'s `llm` answers the clerk's ask, and its `critic` answers each ask whose schema is in `critiques`; `scripts` gives each case's pair, so give it functions that call a model, and declare any setting they need in `DEPLOYMENT` and `Deployment` | `scripts`, `deducted`, and `CRITIQUES` in [`deployment.py`](deployment.py) |
| the books | an `Erp`: `perform` posts, applies, reverses, and reads under an idempotency key, and `entries` and `residual` read an account; the deployment's `books` names its kind, and Odoo's takes its password as a `SecretRef`, which the stores `operating.stores` names resolve at each call | `ScriptedBooks` and `OdooBooks` in [`deployment.py`](deployment.py), over `KeptOdoo` ([`erp/scripted.py`](erp/scripted.py)) and `OdooErp` ([`erp/odoo.py`](erp/odoo.py)) |
| approvers and limits | `approvers` in the deployment's YAML, each with a limit in dollars, which `Deployment.policies` turns into `Policies` in cents; the proposer is never an approver | [`deploy/local.yaml`](deploy/local.yaml) |
| how a case is settled | a `Settlement`: the run that settles and who proposes, the retry limits, how many of the invoice's remittances have been read, and the collector's `Supervision`, its offices, grace days, and watches | `settled_as` and `SUPERVISION` in [`deployment.py`](deployment.py) |
| the engine | `operations(engine)`, merged into the `World`'s `operations`, gives the tasks the engine's spawn and task state; then `register(engine, ledger, world, policies)` puts them on either engine, SQLite or Postgres, and the run is spawned as the task `resolve` with its manifest | `registration` in [`deployment.py`](deployment.py), and `requested` in [`operate.py`](operate.py) |
| the approval | the run parks on the controller's approval, which a person gives with `firm approval approve --by` or on the pages `firm serve` serves, logged in as one of the deployment's `operating.people` | [`deploy/local.yaml`](deploy/local.yaml) |

To work a whole book rather than one case, `firm` in [`firm.py`](firm.py) takes the cases and
reworks the open ones until two passes agree.

## Read further

The design, and the controls with the tests that hold each, are in
[`wiki/concepts/agent-firm.md`](../../../wiki/concepts/agent-firm.md).
