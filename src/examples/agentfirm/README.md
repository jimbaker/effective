# The agent firm

A firm exists, Coase argued in 1937, because some coordination costs less by authority than by
negotiating each exchange: work that repeats, and commitments someone must answer for. Agents
doing a firm's work face the same trade. This package gives them a firm's controls for one
accounts-receivable job, resolving a short payment: every action has an owner, an approval where
policy requires one, and a record that survives a crash.

```
uv run python -m examples.agentfirm sla-cap                 # offline, with no keys
uv run python -m examples.agentfirm sla-cap --no-critic     # without the reviewer
uv run python -m examples.agentfirm config show sla-cap    # the config, and run nothing
uv run python -m examples.agentfirm sla-cap --odoo          # on Odoo, after `just odoo-up`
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
| AR clerk | a model that proposes a credit, citing the case's documents | `models.proposer`; the proposer `ar-clerk` |
| reviewer | a second model that checks the clerk's proposal against the contract | `critic`, `models.critic`; [`engage.py`](engage.py) |
| contract | computes the credit; neither model sets the amount | [`sla/contract.py`](sla/contract.py), [`sla/claim.py`](sla/claim.py) |
| controller | approves the credit within an approval limit, and is never its proposer | `approvers`; a ruler and its mandate (`effective.permission.mandate`), held by `effective.govern` |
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
| collections | the collector watches the balance from before the approval and offers the overdue balance to each collections office in turn; at the top it asks for a write-off within its own approval limit | `collect`, `write_off_mandate` |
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

`uv run python -m examples.agentfirm sla-cap` resolves Bob's case through posting and starts its
collector, in a temporary database the command deletes as it returns (`settle(config,
kept_in=...)` keeps it for a worker). It scripts both models and the controller's approval, so it
needs no keys; `--odoo` runs it against Odoo Community after `just odoo-up`.

The other endings run in `tests/test_agentfirm_resolution.py`, the close over a whole book in
`tests/test_agentfirm_fixpoint.py`, and a collector up to its write-off in
`tests/test_agentfirm_assembly.py`. The live Odoo tests run with `just odoo-test` and
`just pgt-up`; without Odoo, a scripted ERP answers the same calls in memory.

## Configuring the firm

The firm is stood up by a config, `FIRM` (the main [README](../../../README.md#configuring-a-run)
introduces `effective.config`). It sets the case, whether the reviewer runs (`critic`), the ERP,
the model behind each role (`models.proposer` for the clerk, `models.critic` for the reviewer),
the approvers, the budget, and the Odoo password by reference. The run records the config's digest
in its manifest. From [`__main__.py`](__main__.py):

<!-- source: src/examples/agentfirm/__main__.py -->
```python
FIRM = cfg.union(
    cfg.given("case", "sla-cap"),
    cfg.given("critic", True),
    cfg.given("erp", "scripted"),
    cfg.given("models.proposer", "scripted"),
    cfg.given("models.critic", "scripted"),
    cfg.given("approvers", [str(CONTROLLER)]),
    cfg.given("budget", None, cfg.optional(cfg.FLOAT)),
    cfg.given("odoo.url", "http://127.0.0.1:18069"),
    cfg.given("odoo.db", "spike"),
    cfg.given("odoo.user", "admin"),
    cfg.given("odoo.password", ODOO_PASSWORD),
)
...
NO_CRITIC = cfg.over(FIRM, cfg.given("critic", False), layer="no-critic")
```

The command line is a layer over `FIRM` (`effective.cli`): the case is its positional argument,
each name is a flag, and `--odoo` sets `erp` to `"odoo"`.

`uv run python examples/configured_firm.py` runs the firm twice, with the reviewer and without
it, offline and with no keys, and prints what follows. First, the command and what the run did.
`asked:` is what the controller is asked to approve, amounts in cents: `amount` is the credit the
contract computes, `decided` the models' figure. `approved:` names the record the approval binds,
the credit for Bob's API service in September, by its key and digest; the example fixes the run's
id and abbreviates the digest for reading. `calls:` counts the run's calls to each tool and model:

<!-- output: examples/configured_firm.py#command -->
```text
$ python -m examples.agentfirm sla-cap
asked:     1. [approve-sla-credit] approve this service credit? {'plan': 'sha256-…', 'cites': 'MSA-BOB', 'dated': '2026-09-28', 'amount': '1200000', 'period': 'sep-2026', 'decided': '1200000', 'invoice': 'INV-BOB-2026-09', 'proposer': 'ar-clerk', 'revision': '1', 'recipient': 'acct:bob-operating'}
approved:  govern:firm,with-critic;ledger;credit:bob,api,sep-2026,rev=1 sha256-… by controller
result:    settled credited 12000.00 owed 18000.00 held by accounts-receivable
entry:     invoice 100000.00
entry:     payment 70000.00
entry:     credit-memo 12000.00
owed:      18000.00 on INV-BOB-2026-09
calls:     {'knowledge': 1, 'claimant': 3, 'erp': 6, 'spawn': 2, 'llm': 1, 'critic': 1, 'task-state': 1}
```
<!-- /output -->

`NO_CRITIC` turns the reviewer off. `cfg.over` records its layer in the history of each name it
binds; here it sets `critic` to `False`, so the digest changes too. Two parts that bind one name
to two values are refused rather than ordered:

<!-- output: examples/configured_firm.py#composition -->
```text
NO_CRITIC = cfg.over(FIRM, cfg.given("critic", False), layer="no-critic")
cfg.history(NO_CRITIC, 'critic') -> ('no-critic',)
cfg.digest(FIRM)      -> deeae4e0214511b1
cfg.digest(NO_CRITIC) -> f57cb647a6f27035
cfg.union(FIRM, cfg.given("critic", False)) -> Conflict: critic is True in one part and False in another
```
<!-- /output -->

`config show` before a command line prints each name's value and the layers that set it, and runs
nothing; the password shows as its reference:

<!-- output: examples/configured_firm.py#show -->
$ python -m examples.agentfirm config show sla-cap --no-critic

| name              | value                                                 | layers |
| ----------------- | ----------------------------------------------------- | ------ |
| `approvers`       | `["controller"]`                                      | base   |
| `budget`          | `null`                                                | base   |
| `case`            | `"sla-cap"`                                           | cli    |
| `critic`          | `false`                                               | cli    |
| `erp`             | `"scripted"`                                          | base   |
| `models.critic`   | `"scripted"`                                          | base   |
| `models.proposer` | `"scripted"`                                          | base   |
| `odoo.db`         | `"spike"`                                             | base   |
| `odoo.password`   | `{"scope": "firm", "name": "odoo", "purpose": "erp"}` | base   |
| `odoo.url`        | `"http://127.0.0.1:18069"`                            | base   |
| `odoo.user`       | `"admin"`                                             | base   |

digest `f57cb647a6f27035`
<!-- /output -->

## What a run records

The run's record, as `effective.graph` projects it. `restrict` hides the ledger reads, the run
checking what it holds before it moves, and contracts the edges through them; `regroup` then folds
the steps and records into the case's phases. Each phase lists the steps it ran, tool and model
calls by op; the waits it recorded, by namespace (`revoke`, the gate checking that the approval
still stands before the credit posts); and the records it wrote to the ledger, by event. Every
record belongs to Bob's case,
which the labels leave out. The run writes the balance's revisions 0 and 5 (`obligation`,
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
  c4["approve<br/>waits: revoke<br/>records: claim, approval-asked,<br/>approval-ruled, credit rev 1"]
  c5["post<br/>steps: post-credit, apply-credit<br/>records: sla-generation rev 1,<br/>sla-posted rev 1"]
  c6["record what is owed<br/>steps: statement<br/>records: obligation rev 5, dispute-resolved,<br/>notice"]
  c7["replace the collector and end the settlement<br/>steps: task-state, claimant, spawn:collect<br/>records: obligation-supervisor successor 1,<br/>obligation-supervised successor 1,<br/>settlement-attempt-ended,<br/>settlement-ended"]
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

Both runs credit $12,000, since the contract computes the credit. The reviewer changes what the
controller is shown: with it, the models' figure is $12,000, the contract's; without it, the
clerk's $30,000, the whole deduction.

<!-- output: examples/configured_firm.py#outcome -->
| run | credit memo | still owed |
|---|---|---|
| with the reviewer | 12000.00 | 18000.00 |
| without the reviewer | 12000.00 | 18000.00 |
<!-- /output -->

## Setting the firm up for your own book

The command scripts every outside party. Each is a seam a deployment fills, and the script shows
where:

| to supply | how | in this script |
|---|---|---|
| a case | a `Case`: the invoice, the payment, the documents a model may cite, and the `Terms` the credit is computed from, a service-level contract with the period's telemetry or an early-payment discount | `SLA_CAP`, `CLEAN` and `DISCOUNT` in [`cases.py`](cases.py) |
| the models | the `World`'s `llm` answers the clerk's ask, and its `critic` answers each ask whose schema is in `critiques`; give each a function that calls a model, and widen `Models` in `FirmConfig` to name it | `deducted` and `CRITIQUES` in [`__main__.py`](__main__.py) |
| the books | an `Erp`: `perform` posts, applies, reverses and reads under an idempotency key, and `entries` and `residual` read an account; Odoo's adapter is one, and its password is a `SecretRef` that a `Credentials` provider resolves at each call | `books`; the scripted ERP in [`world.py`](world.py), `OdooErp` over `XmlRpc` |
| approvers and limits | `Policies`: each approver's limit in cents, for a credit and for a write-off; the proposer is never a ruler | `LIMIT` and `APPROVERS` |
| how a case is settled | a `Settlement`: the run that settles and who proposes, the retry limits, how many of the invoice's remittances have been read, and the collector's `Supervision`, its offices, grace days and watches | `settled_as`, `SUPERVISION` |
| the engine | `operations(engine)`, merged into the `World`'s `operations`, gives the tasks the engine's spawn and task state; then `register(engine, ledger, world, policies)` puts them on either engine, SQLite or Postgres, and the run is spawned as the task `resolve` with its manifest | `run` |
| the approval | the run parks on the controller's approval, and `effective.parked.answer` answers the park as that person | `run`, which answers as `CONTROLLER` |

To work a whole book rather than one case, `firm` in [`firm.py`](firm.py) takes the cases and
reworks the open ones until two passes agree.

## Read further

The design, and the controls with the tests that hold each, are in
[`wiki/concepts/agent-firm.md`](../../../wiki/concepts/agent-firm.md).
