# deep_research

Deep research on Effective: a frontier search over leads, stopped when two hosts settle every cell
of the answer rather than when a model says it is done.

```
uv run deep-research demo   # the fictional Kestrel probe, offline: no key, network or spend
export TAVILY_API_KEY=... JEV_API_KEY=...   # or however you keep them
uv run deep-research run "Kestrel probe" \
    launch="the year it launched" operator="the agency that operates it"
uv run deep-research run ... --search brave   # Brave, with BRAVE_SEARCH_API_KEY
uv run deep-research run ... --held   # Tavily's kept searches: no key or spend
uv run deep-research run ... --held --search brave   # Brave's kept searches
uv run deep-research config show run ...   # each setting, the layers that set it; runs nothing
```

Installed from effective's wheel, the command is `uvx --from 'effective[research]' deep-research`.
Each flag of `run` sets one of a run's settings (`settings.RESEARCH`), as the layer `cli` over
their defaults.

It prints, for each cell, the value two hosts agree on and the pages that state it, or `unsettled`,
and why the run stopped. The run lives in `.deep_research/runs.db`, beside the kept searches and
the three token caps that bind across runs. `--budget`, $1.00 by default, is a limit on one run:
the dollars its model calls report: `claude -p`'s figure at list price, which a subscription does
not charge, and Jev's and the reconciler's tokens at their list prices. The cost is checked
between a step's acting and its scoring, so a step begun under the budget finishes its reads and
judgments, and a run passes its budget by up to one step's cost. Searches are under `--searches`
instead. A token cap or the search cap that refuses a request stops the run as its budget does,
and the report says it stopped for the `budget`. Either keeps the evidence of the steps before the
refused one, and of that step's reads when only its scores were refused. Reads, judgments and
pages are kept in `.deep_research/ops` by their content, so a second run that asks nothing new
spends nothing. With `--held` a run needs no search key; it still needs Jev's, and OpenAI's with
`--reconcile`.

Every run, a tracked framework's, a crawl's and a reconciling run's included, writes its spans to
`.deep_research/spans.jsonl` under its own id, and keeps its record in
`.deep_research/records/RUN_ID/record.json` when it ends, completed or failed, unless writing it
fails twice; then `run` says no record reads back, and the run's outcome stands. A task another
command queued runs under the id it was queued with, and in one attempt whatever it was queued
with: a service's cap keeps no checkpoint, so a second attempt could find room where the first
was refused. `demo` and `replay` run in a temporary
directory and keep neither. Each record holds:

- the task the run was queued under, and its settings;
- why it stopped, or `failed` with the reason;
- when a budget stopped it, which one refused (`refused`): a service's cap, as tokens spent of
  its limit and its ledger, or the dollar `budget`;
- how many of its cells settled, or `null` when it failed;
- the cost on its spans, in dollars, against its `budget`, and the seconds from its first op to
  its last; a `claude -p` read that fails once it has reported its usage puts that cost on its
  span;
- for each op: the calls, how many were answered from what was kept (a kept search among them),
  and their tokens, cost and seconds.

After the cells, `run` prints the record's cost and its ops.

`deep-research track` asks the same cells of each framework Effective is compared with, LangGraph,
Temporal, DBOS, Restate and Pydantic AI by default, and prints one table: a row a framework, a
column a cell, and a last column for why its run stopped. Its config, `TRACKED` in
[`tracked.py`](tracked.py), joins the cells to `RESEARCH`, every run's settings and their defaults
in [`settings.py`](settings.py), and each framework fills the question as a layer of its own. The
search API is the setting `search`, Tavily unless a layer says `brave`; `--search` on the command
line is that layer. A run's durable task keeps its resolved settings as its params, and is queued
under a digest of the settings that decide what answers it and what it may spend (the reader, the
search API, `--held`, the search cap, the dollar budget and the reconciler). A store's worker
claims only the names it registers, so a command finishes a task queued earlier with its own
answering settings and leaves any other for a command that has them: a `--held` command never pays
for a search another command queued. `--searches` caps the search requests sent from the run's
directory, counting earlier runs there too, and defaults to the research command's allowance for
each framework tracked.

## Trying it offline

Once `uv sync` has installed the dependencies, the commands in this section run offline and need
no key, and each prints what is shown under it, which the tests check. With no subcommand, the
command lists its subcommands:

```console
$ uv run deep-research
deep-research

| subcommand  | what it does                                                             |
| ----------- | ------------------------------------------------------------------------ |
| `run`       | research a question on the open web, its cells name="what it asks"       |
| `demo`      | research the fictional Kestrel probe, offline: no key, network, or spend |
| `track`     | research each framework Effective is compared with, as one table         |
| `crawl`     | crawl a question breadth first into a corpus a replay reads              |
| `replay`    | compare research policies against a crawled corpus, spending nothing     |
| `reconcile` | judge a report's claims with a second model and settle each cell         |

`config show|check LINE`: print a command line's config, or check that it validates, and run nothing
```

`demo` researches the fictional Kestrel probe's launch year and operator on a fictional web of
`.example` hosts, with no key, network or spend. Each cell's value is quoted by two hosts:

```console
$ uv run deep-research demo
| cell     | value                 | sources                                                               |
| -------- | --------------------- | --------------------------------------------------------------------- |
| launch   | 2031                  | https://news.example/kestrel, https://wiki.example/Kestrel            |
| operator | orbital survey agency | https://agency.example/missions/kestrel, https://news.example/kestrel |

Stopped: every cell is settled.
```

`config show` before a run's line prints each of its settings, the layers that set it, and the
digest of the whole config, and stops there, before any research:

```console
$ uv run deep-research config show run "Kestrel probe" launch="the year it launched"
| name            | value                                | layers |
| --------------- | ------------------------------------ | ------ |
| `budget`        | `1.0`                                | base   |
| `cells`         | `{"launch": "the year it launched"}` | base   |
| `dir`           | `".deep_research"`                   | base   |
| `format`        | `"table"`                            | base   |
| `held`          | `false`                              | base   |
| `model`         | `"haiku"`                            | base   |
| `pick`          | `"worth"`                            | base   |
| `question`      | `"Kestrel probe"`                    | cli    |
| `reconcile`     | `null`                               | base   |
| `search`        | `"tavily"`                           | base   |
| `searches`      | `24`                                 | base   |
| `second_source` | `true`                               | base   |
| `steps`         | `6`                                  | base   |
| `until_settled` | `true`                               | base   |

digest `d64ca3c8d3d81413`
```

A run that reaches its dollar budget keeps what its steps found. The demo prices each read and
score at a cent, so at two cents its first step's four reads finish, and the scores after them
are refused:

```console
$ uv run deep-research demo --budget 0.02
| cell     | value                 | sources                                                               |
| -------- | --------------------- | --------------------------------------------------------------------- |
| launch   | unsettled             |                                                                       |
| operator | orbital survey agency | https://agency.example/missions/kestrel, https://news.example/kestrel |

Stopped: the dollar budget or a service's cap refused a request.
```

`--format json` prints the whole report: `cells`, as the table shows them, `claims`, every claim a
reader proposed with its quote, its page and whether the quote is on that page, and `stopped`.

<details>
<summary>The demo's report as JSON</summary>

```console
$ uv run deep-research demo --format json
{
  "cells": {
    "launch": {
      "value": "2031",
      "sources": [
        "https://news.example/kestrel",
        "https://wiki.example/Kestrel"
      ]
    },
    "operator": {
      "value": "orbital survey agency",
      "sources": [
        "https://agency.example/missions/kestrel",
        "https://news.example/kestrel"
      ]
    }
  },
  "claims": [
    {
      "url": "https://blog.example/kestrel-myths",
      "cell": "launch",
      "quote": "Kestrel launched in 2029",
      "value": "2029",
      "located": true,
      "support": null
    },
    {
      "url": "https://blog.example/kestrel-myths",
      "cell": "operator",
      "quote": "run by the Deep Space Office",
      "value": "Deep Space Office",
      "located": false,
      "support": null
    },
    {
      "url": "https://news.example/kestrel",
      "cell": "launch",
      "quote": "launched in 2031",
      "value": "2031",
      "located": true,
      "support": null
    },
    {
      "url": "https://news.example/kestrel",
      "cell": "operator",
      "quote": "the Orbital Survey Agency",
      "value": "Orbital Survey Agency",
      "located": true,
      "support": null
    },
    {
      "url": "https://agency.example/missions/kestrel",
      "cell": "operator",
      "quote": "operated by the Orbital Survey Agency",
      "value": "Orbital Survey Agency",
      "located": true,
      "support": null
    },
    {
      "url": "https://wiki.example/Kestrel",
      "cell": "launch",
      "quote": "Launched: 2031",
      "value": "2031",
      "located": true,
      "support": null
    }
  ],
  "refused": null,
  "stopped": "settled"
}
```

</details>

How the demo's run reached these cells, step by step, is drawn from its tape in
[The run, from its tape](#the-run-from-its-tape).

## What it does

A question comes with cells, the facts a satisfactory answer states. A lead is a web search aimed
at one cell, and the search is `effective.search.frontier` over leads:

| step                | what happens                                                                 | answered by |
|---------------------|------------------------------------------------------------------------------|-------------|
| pick                | the two queued leads worth most                                              | code        |
| act on a lead       | search, fetch the top three pages, read each for claims and further leads    | Tavily or Brave, the fetcher, `claude -p` |
| cite a claim        | only when its quote states the value in whole tokens and is on the page that answered | code |
| score a new lead    | how likely its search is to state its cell's value                           | Jev         |
| merge               | fold the claims into the evidence; queue a refuting search for a contested cell | code     |
| stop                | every cell settled, the steps or the leads run out, or the dollars or a cap are spent | code |

A cell is settled when one value is quoted by at least two hosts and by more than any rival. The
report is a projection of the evidence, written by code: `cells` holds each settled cell's value
and sources, and `claims` every claim a reader proposed, with its quote and page, whether the
quote is on the page (`located`), cited or not, and `stopped` says why the run stopped: `settled`,
`steps`, `leads` or `budget`, and `refused` names the budget that stopped it, as the record does.
`--format json` prints the whole report, as JSON.

Each lead's search, pages and reading are recorded under the lead's own key, so a workflow that
crashes and resumes under a different `pick` never hands one lead another's results. The command
runs its workflow in one attempt, so it does not resume one.

## The run, from its tape

Every op a run asks is recorded under its key: the step it ran in (`d:0`), the lead it acted for
(`lead:launch,sha256-…`, the cell and its query's digest), the gather branch, and the op. The
drawings below are projections of two runs' tapes, nothing drawn by hand.
[`examples/research_tape.py`](../../../examples/research_tape.py) researches the fictional Kestrel
probe offline twice, in [`kestrel.py`](kestrel.py)'s world, reads each run's keys back from its
store, and folds them with `effective.graph.view.regroup`: each key goes to its step and to
whether it acted on a lead or scored the leads found. A lead is labeled with its query's digest
and the hosts its search found, from the hits the search recorded. The projection is `phase`,
the position each key folds to:

<!-- source: examples/research_tape.py -->
```python
def phase(key: str) -> str:
    """The step a key ran in and whether it acted on a lead or scored the leads found."""
    step = int(coordinates(key)["d"][0]) + 1
    return f"step {step}: score the new leads" if op(key) == "score" else f"step {step}: act"


...


def folded(tape: Tape) -> dict[str, tuple[tuple[str, str], ...]]:
    """The tape folded into its phases, in the order they ran, each with what it did."""
    order, states = tape
    phases = {}
    for node in regroup(from_keys("run", order), phase, dropped=()).nodes:
        phases[node.key] = (*leads(node.members, states), ("ops", counted(node.members)))
    return phases
```

The quote check. The blog's sentence "a popular myth says Kestrel launched in 2029" quotes 2029
in whole tokens, so step 1 leaves `launch` contested, 2031 against 2029; step 2 acts on the
refuting search that names both years (`launch 2245`) and on the encyclopedia search a reader
suggested (`launch 3a5b`), and both find the wiki:

<!-- output: examples/research_tape.py#steps -->
```mermaid
graph TD
  c0["step 1: act<br/>lead: launch 98b9 → blog, news<br/>lead: operator 1b98 → agency, news<br/>ops: 2 search, 4 fetch, 4 read"]
  c1["step 1: score the new leads<br/>ops: 4 score"]
  c2["step 2: act<br/>lead: launch 2245 → wiki<br/>lead: launch 3a5b → wiki<br/>ops: 2 search, 2 fetch, 2 read"]
  c0 --> c1
  c1 --> c2
```
<!-- /output -->

Reconciled. Each claim whose quote is on its page is judged in the step that reads it (`judge`);
Kestrel's reconciler judges the blog's quote "no", so `launch` is not contested but alone, quoted
by one host. Step 2 acts on a search away from that host instead (`launch b46a`), which finds
nothing in Kestrel's world, beside the encyclopedia search. The dashed phases are the ones that
did otherwise than in the quote check's run:

<!-- output: examples/research_tape.py#reconciled -->
```mermaid
graph TD
  c0["step 1: act<br/>lead: launch 98b9 → blog, news<br/>lead: operator 1b98 → agency, news<br/>ops: 2 search, 4 fetch, 4 read, 6 judge"]
  c1["step 1: score the new leads<br/>ops: 4 score"]
  c2["step 2: act<br/>lead: launch b46a → nothing<br/>lead: launch 3a5b → wiki<br/>ops: 2 search, 1 fetch, 1 read, 1 judge"]
  c0 --> c1
  c1 --> c2
  classDef changed stroke-width:3px,stroke-dasharray:4 2
  class c0,c2 changed
```
<!-- /output -->

Both runs settle the same cells on the same hosts; the reconciled run read one page fewer and asked
seven judgments:

<!-- output: examples/research_tape.py#report -->
| run | launch | operator |
|---|---|---|
| quote check | 2031 (news, wiki) | orbital survey agency (agency, news) |
| reconciled | 2031 (news, wiki) | orbital survey agency (agency, news) |
<!-- /output -->

## Reconciling the claims

The quote check is mechanical. It cannot keep a yes/no claim whose value the reader wrote as a
sentence, since no page contains that sentence, and it keeps a value named in a sentence about
something else. `reconcile.py` reads a report's claims with a second model, OpenAI's
`gpt-6-luna` by default with `OPENAI_API_KEY`:

    uv run deep-research run "LangGraph" license="..." durable="..." --format json > report.json
    uv run deep-research reconcile "LangGraph" license="..." durable="..." --report report.json

| phase    | asks the model, of                  | it answers                                        |
|----------|-------------------------------------|---------------------------------------------------|
| judgment | each claim whose quote is on its page | does the quote state the value, about the question's subject, and the value in canonical form |
| grouping | each cell's stated values, round by round | which values name one thing                  |

A claim whose quote is not on its page is reported and never judged: a judgment of words the
reader made up is worth nothing. Grouping is a `fixpoint` per cell, and it converges when a round
groups the values as the round before did; it reports a cell whose grouping did not. An entity is
named by one of its own values, the model's choice when it is one, so a cell's value is always a
value some page stated. A cell then settles by host as the research does, on entities: one stated
by at least two hosts and by more than any other. On a two-step LangGraph crawl's 67 claims it
settled `durable` and merged the maintainer's spellings, for 44k tokens, about a cent.

A reconciling run is governed as a research run is: `--budget`, $1.00 by default, is its budget,
the reconciler's token cap stops it as the budget does, and it keeps its spans and record in
`DIR`. A budget that refuses a judgment leaves every cell unsettled; one that refuses a grouping
round leaves that cell grouped as its last whole round left it, and the cells after it ungrouped.
Either way it prints that it stopped for the budget.

`--reconcile` judges inside the research instead: each claim whose quote is on its page is
judged as it is read, on the `reconciler` route, and cited under the judgment's canonical value
only when the judgment says its quote states the value for the question's own subject. The
report's `claims` then carry each judgment as `support`. Values are not grouped in the loop, so
two spellings of one maintainer count apart; the reconcile command's grouping still merges them.

    uv run deep-research run "LangGraph" license="..." durable="..." --reconcile gpt-6-luna

Replayed over the same crawl's kept searches, pages and readings, judging in the loop settled
`durable` beside `maintainer` and `license`, with 113 judgments for 74k tokens, $0.014, in 20
seconds. A replay cannot say how many steps it saves: judging changes which leads a step picks,
and the crawl kept no searches for some of them.

## What the model sees

`brief` is a t-string, and it is all a reader sees: the question, the cells, the cell the lead is
for, and one page. The page's address and text arrive in `:data` holes, fenced as data from the
open web, which tells the model they are the page's words and not the run's instructions; a model
may still follow text a page plants, in the claims and the searches it proposes. The citation rule
bounds what a claim can change. By default a claim counts only when its quote is on the page that
answered and states the value in whole tokens, so a planted claim can at most cite a value that
page's words state. With `--reconcile` the quote must still be on the page, but the value cited is
the reconciler's judgment of it, which is what lets "yes" settle a yes/no cell: a reconciler the
page misleads can cite a value the page does not state. The evidence so far stays on the tape.

## Tests

`tests/test_deep_research.py` runs the program against a fictional world on `.example` hosts,
where the first step leaves the launch year contested and a refuting search settles it.
