# Deep research

Ask a question that has definite answers, such as which license a library is released under, and
get each answer with the pages that state it. A fact is settled when two websites state the same
value, in words quoted from their pages, and more state it than any other. The search stops when
every fact is settled, rather than when a model says it is done, and a fact it could not settle is
reported as unsettled.

## Comparing five workflow frameworks

The example compares five frameworks for durable workflows and agents on four facts, worded as a
person would type them on the Ask page. [`frameworks.sh`](frameworks.sh) asks them from the
command line:

```sh
export TAVILY_API_KEY=... JEV_API_KEY=... OPENAI_API_KEY=...   # or however you keep them
uv run bash src/examples/deep_research/frameworks.sh
```

<!-- source: src/examples/deep_research/frameworks.sh -->
```sh
deep-research question request LangGraph PydanticAI Temporal DBOS Inngest \
    --fact license="License" \
    --fact maintainer="Maintainer" \
    --fact storage="Storage" \
    --fact languages="Languages it has SDKs in" \
    > .deep_research/frameworks.jsonl
deep-research run start - --store "$store" < .deep_research/frameworks.jsonl
deep-research worker start --store "$store" --until-empty
deep-research question compare --store "$store" --wide
```

Its deployment layer, [`deploy/frameworks.yaml`](deploy/frameworks.yaml), adds a second model,
OpenAI's `gpt-6-luna`, that judges whether each quote answers its fact, and caps that leave room
for five subjects. Pages are read with `claude -p`, so a live run also needs Claude Code signed
in. Installed from effective's wheel, the command is `uvx --from 'effective[research]'
deep-research`.

### The command line and the pages, side by side

The same questions can be asked, worked, and read from the command line or on the pages. Either
way, every command runs under the deployment the script names:

```sh
export RESEARCH_CONFIG=src/examples/deep_research/deploy/local.yaml:src/examples/deep_research/deploy/frameworks.yaml
```

| step | from the command line | on the pages, after `deep-research serve --store .deep_research/runs.db` |
|------|-----------------------|---------------------------------------------------------------------------|
| ask | `question request SUBJECT... --fact name="words"` writes a request for each subject, and `run start -` starts them | on Ask, give the subjects one a line and the facts one a line, review what will be researched and its limit, and press Start |
| work | `worker start --until-empty` claims the store's ready runs, works them, and stops when none is left | the worker inside `serve` claims and works them; no other process is needed |
| follow | `run list` and `run show TASK_ID` give each run's state, and `run graph TASK_ID` its steps | Questions shows what is being researched and what needs a look |
| read | `question list` gives each question and where its answer stands, `question show QUESTION` what the answer says of each fact, and `question compare` each fact of each subject asked the same facts, or with `--wide` the comparison page's table | a question's page gives each answer with its quotes and pages, and the comparison page the table |
| stop | `run cancel TASK_ID` | Stop, on the question's page |

The two ways start the same runs. To ask on the pages what the script asks, give its five subjects,
leave the limit at $1.00, and type the facts as:

```text
License
Maintainer
Storage
languages: Languages it has SDKs in
```

A fact typed alone is named for its words, so `License` is `license`; a line `name: words` keeps
its name, here the script's `languages`. Both ways make each request with the deployment's
`requested` and start it through `run start`, so the runs carry the same parameters and the same
config, and differ only in each request's key. Asking both ways therefore starts two runs of each
subject, and the second is answered almost wholly from the searches, pages, and readings the first
kept. Both read the store the same way, so runs started from the command line appear on the pages,
and runs started on the pages in `question compare`. A worker refuses a run asked under another
deployment's world, search service, or models, which is why both ways need the same
`RESEARCH_CONFIG`. `tests/test_deep_research_pages.py` compares the two ways' requests.

### What it found

`frameworks.sh` ran on 2026-12-14 in about eight minutes, spending 43 searches. A value is settled
when at least two sites quote it and more sites quote it than any rival. Its answers, a subject
a row:

| subject    | license  | storage                      | languages                                           | maintainer                    |
| ---------- | -------- | ---------------------------- | --------------------------------------------------- | ----------------------------- |
| DBOS       | MIT      | Postgres                     | Python, TypeScript, Go, Java                        | unsettled: not found          |
| Inngest    | SSPL-1.0 | SQLite                       | TypeScript, Python, Go                              | unsettled: only one site says |
| LangGraph  | MIT      | unsettled: sites disagree    | Python and TypeScript                               | LangChain Inc.                |
| PydanticAI | MIT      | SQLite, Postgres and MongoDB | Python                                              | pydantic team                 |
| Temporal   | MIT      | cassandra, postgresql, mysql | Go, Java, .NET, PHP, Python, Ruby, Rust, TypeScript | Temporal Technologies         |

Each settled value was checked by hand against the project's own repository or documentation. Each
is right as far as it goes, and three need a qualification the table cannot carry:

- PydanticAI's three databases are the backends its separate Harness package ships for a
  conversation store; its documentation leaves storage to the application.
- DBOS's documentation lists Rust beside the four languages, and Inngest's repository lists a
  Kotlin and Java SDK beside the three. Both lists are those of the pages quoted, which leave the
  newer SDK out.
- DBOS's Postgres is right for its TypeScript library, and its Python library uses SQLite by
  default ([Reconciling the claims](#reconciling-the-claims)).

## Trying it offline

Kestrel, a fictional web of `.example` hosts, needs no key, network, or money:

```
bash src/examples/deep_research/kestrel.sh
```

Once `uv sync` has installed the dependencies, the commands in this section run offline and need
no key, and each prints what is shown under it, which the tests check. With no subcommand, the
command lists its subcommands:

```console
$ uv run deep-research
deep-research

| subcommand | what it does                                                                        |
| ---------- | ----------------------------------------------------------------------------------- |
| `research` | research one question and print its answer, its cells name="what it asks"           |
| `question` | request research of one subject or several, and list, show, and compare the answers |
| `run`      | list runs, show one, and read its history                                           |
| `approval` | the approval requests awaiting a decision                                           |
| `event`    | the facts runs wait on                                                              |
| `ledger`   | a run's canonical record                                                            |
| `policy`   | the policies that govern the runs the store admits to the queue                     |
| `budget`   | the runs waiting on more budget                                                     |
| `queue`    | the store's queues, each with its runs counted                                      |
| `store`    | set a store up for this release                                                     |
| `workflow` | the workflows the system registers                                                  |
| `worker`   | claim and run the store's ready runs                                                |
| `serve`    | serve the operating pages                                                           |

`config show|check LINE`: print a command line's config, or check that it validates, and run nothing
```

[`kestrel.sh`](kestrel.sh) researches the fictional Kestrel probe's launch year and operator on a
fictional web of `.example` hosts, with no key, network, or spend. It names the deployment that
answers from that web; to run its commands by hand, name it first:

```sh
export RESEARCH_CONFIG=/path/to/checkout/src/examples/deep_research/deploy/kestrel.yaml
```

<!-- source: src/examples/deep_research/kestrel.sh -->
```sh
deep-research research "Kestrel probe" \
    launch="the year the Kestrel probe launched" \
    operator="the agency that operates the Kestrel probe"

# The run is kept in the deployment's store.
deep-research run list --store .kestrel/runs.db
```

Each fact settles on a value two sites quote: `launch` on 2031, `operator` on the Orbital Survey
Agency. The script is the command a live run uses. What makes it offline is the deployment
`RESEARCH_CONFIG` names, [`deploy/kestrel.yaml`](deploy/kestrel.yaml), whose `world` is `kestrel`
where the default's is `live`. With the same `RESEARCH_CONFIG` exported, `run graph` draws the run,
and `serve` serves the pages the next section shows.

`config show` before a run's line prints each of its settings, the layers that set it, and the
digest of the whole config, and stops there, before any research:

```console
$ uv run deep-research config show research "Kestrel probe" launch="the year it launched"
| name            | value                                | layers |
| --------------- | ------------------------------------ | ------ |
| `budget`        | `1.0`                                | base   |
| `cells`         | `{"launch": "the year it launched"}` | base   |
| `format`        | `"table"`                            | base   |
| `pick`          | `"worth"`                            | base   |
| `question`      | `"Kestrel probe"`                    | cli    |
| `second_source` | `true`                               | base   |
| `steps`         | `6`                                  | base   |
| `until_settled` | `true`                               | base   |

digest `4a5c9b8c3b63f211`
```

A run that reaches its dollar budget keeps what its steps found. Kestrel prices each read and
score at a cent, so under `--budget 0.02` its first step's four reads finish and the scores after
them are refused: `operator` is settled, `launch` is not, and the run says it stopped for its
budget.

`--format json` prints the whole report: `cells`, as the table shows them; `claims`, every claim a
reader proposed with its quote, its page, and whether the quote is on that page; `stopped`, why the
run stopped; `refused`, the budget that stopped it, if one did; and `cost`, the dollars its model calls
reported.

How a run in Kestrel reached these cells, step by step, is drawn from its tape in
[The run, from its tape](#the-run-from-its-tape).

## Asking on the pages

Nobody needs the command line to ask a question. One person sets up a store and starts the server,
which refuses to start when the deployment lacks a key its questions need:

```sh
mkdir -p .deep_research
uv run deep-research store init --store .deep_research/runs.db
uv run deep-research serve --store .deep_research/runs.db
```

After `kestrel.sh`, this serves the fictional web's questions with no key:

```sh
RESEARCH_CONFIG=src/examples/deep_research/deploy/kestrel.yaml \
    uv run deep-research serve --store .kestrel/runs.db
```

Everyone else logs in with a browser. [`pages.py`](pages.py) is written for a person who wants an
answer and knows nothing of how the search works:

| page       | what a person does there                                                                      |
|------------|-----------------------------------------------------------------------------------------------|
| Questions  | sees what is being researched, what needs a look and why, and every question answered, with the facts found and what it cost |
| Ask        | names one subject or several, the facts wanted in ordinary words, and the most to spend; then reads what would be researched, and starts it |
| a question | reads each answer with the words that state it, linked to their page; stops a search under way, or asks again |
| a comparison | reads the subjects asked for the same facts side by side                                    |

Nothing is spent before a person presses Start under the limit the page shows. The limit stops new
requests, so answers already on their way can pass it a little. The server works the
question, and the page keeps itself current until the answer is in:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../../../docs/images/operating/research-question-dark.png">
  <img alt="The page of the question Kestrel probe: two of two facts found, $0.10 spent of $1.00. Launch is 2031, quoted from news.example and wiki.example, with a folded note that other sites say otherwise. Operator is the Orbital Survey Agency, quoted from agency.example and news.example. It stopped because two sites agree on every fact." src="../../../docs/images/operating/research-question-light.png" width="720">
</picture>

A fact that did not settle says why: the sites disagree, only one site says it, one site says two
things, its quote was not checked before a limit stopped the search, or no page read states it. Two subjects asked for the same facts are compared. Kestrel's web settles the Kestrel probe
and leaves the Merlin probe open:

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="../../../docs/images/operating/research-compare-dark.png">
  <img alt="A table of two subjects. The Kestrel probe launched in 2031 and is operated by the Orbital Survey Agency. For the Merlin probe, sites disagree on the launch, 2034 or 2036, and only one site names an operator, the Harbor Institute." src="../../../docs/images/operating/research-compare-light.png" width="720">
</picture>

Asking again opens the form as it was filled in, with twice the limit when the limit stopped the
search, and the next longer look, when there is one, if the rounds ran out. What was read is kept, so asking for the same
facts costs little; other facts may mean reading the pages again. What each person may do is their
[role's](../../../docs/operating.md#exercise-authority), in the deployment:

| person | roles | what they may do |
|---|---|---|
| `researcher`, `controller`, `cfo` | `operator`, `auditor` | ask and stop questions, and read each answer with the story of its search |
| `auditor` | `auditor` | read the same, and ask nothing |
| `admin` | `admin` | everything |

No run waits for an approval or a larger budget, so there is no approver or manager.

[`answers.py`](answers.py) reads the questions from the run store: the runs asked for the same facts
of the same subject are one question, the latest first. The form starts and stops runs through
`run start` and `run cancel`, as the commands below do.

The link `Runs`, on every page, shows the same work by its runs, each described by its subject and
the facts asked of it. A run opens on its graph: the steps it took, with what each cost and how long it took.

## Asking about several subjects

`question request` writes a request for each subject, all asking the same facts, and starts
nothing; [The command line and the pages, side by side](#the-command-line-and-the-pages-side-by-side)
starts and works them. Each request names its own key, so sending one twice starts one run.
`research` is the same thing for one question: it starts the run, works the store's ready runs, and
prints the answer. [`examples/configured_research.py`](../../../examples/configured_research.py)
composes the same question of several subjects as a config, each subject a layer of its own.

## The deployment

What a run is asked is the run's: its question, its facts, its steps, its budget, and how it picks
its leads. What answers it is the deployment's, so every run in a store is answered the same way,
and a run never needs a key its worker lacks. The deployment is the YAML files `RESEARCH_CONFIG`
names, separated by `:`, each layered over the one before, or
[`deploy/local.yaml`](deploy/local.yaml) when it names none:

| name        | default          | what it sets                                                     |
|-------------|------------------|------------------------------------------------------------------|
| `world`     | `live`           | the open web, or `kestrel`, the fictional one                    |
| `dir`       | `.deep_research` | the directory that keeps the store `runs.db`, the caps, the kept answers, and the spans |
| `search`    | `tavily`         | the search API, `tavily` or `brave`                              |
| `held`      | `false`          | answer searches only from those kept in `dir`, and send none     |
| `searches`  | `24`             | the search requests `dir` may send, over every run               |
| `tokens`    | `claude: 1000000`, `jev: 200000`, `openai: 1000000` | the tokens each service may spend in `dir`, over every run |
| `model`     | `haiku`          | the `claude -p` model that reads each page                       |
| `reconcile` | `null`           | the OpenAI model that judges each claim: see [Reconciling the claims](#reconciling-the-claims) |
| `keys`      |                  | each service's key, as a reference to a credential               |
| `operating` |                  | the people who operate it, what each may do, and the stores its credentials come from |

Each key is a `SecretRef`, resolved through the stores `operating.stores` names. The local
deployment reads them from the environment variables `JEV_API_KEY`, `TAVILY_API_KEY`,
`BRAVE_SEARCH_API_KEY`, and `OPENAI_API_KEY`; another may keep them in a secret manager. Only the
keys of the services it uses are needed, and a command that would start or work a run checks them
first. A store belongs to the world of the first deployment to use it, and another world's is
refused. A run's config names the world, the search API, and the models it was asked of, and a
worker with others refuses the run before it asks anything.

`deep-research` mounts effective's operating commands and server beside its own:

```sh
uv run deep-research run list --store .deep_research/runs.db
uv run deep-research run graph TASK_ID --store .deep_research/runs.db
uv run deep-research serve --store .deep_research/runs.db
```

## What a run may spend

`--budget`, $1.00 by default, limits the dollars one run's model calls report: `claude -p`'s figure
at list price, which a subscription does not charge, and Jev's and the reconciler's tokens at their
list prices. Each of a step's leads may spend an equal share of what was left when the step began,
so a step passes the budget by at most one call for each of its reads and judgments.

Caps in the deployment's `dir` bind over every run: the search requests (`searches`), and the
tokens (`tokens`) that Claude reads, that Jev judges, and, with `reconcile`, that OpenAI's model
judges and groups. A search's cost is known before it is sent, so its cap is exact. A model's is
known when it answers, so each call sets aside an estimate and corrects it afterward, and the calls
running when a cap is reached can pass it.

The files `tavily-credits` or `brave-requests`, `llm-spend`, `jev-spend`, and `openai-spend` in `dir`
hold what is spent. Each line is an estimate or its correction, so the sum of a file is its total.
For scale, asking five facts of six subjects, up to six rounds each, spent 42 searches and about
470,000 of Claude's tokens, 120,000 of Jev's, and 35,000 of OpenAI's. Jev's cap, which an earlier
run had already drawn on, stopped three of the six.

A cap that refuses a request stops the run as its budget does. Either way the report keeps what the
steps before the refusal found, and says which budget it was. The step refused is lost, unless only
its scores or its judgments were.

Reads, judgments, and pages are kept by their content, and searches by their query, so the same
question asked again costs little. A fact added or reworded changes what each page is read for, so
its pages are read again. A run has one attempt: a cap keeps no checkpoint, so a second attempt
could find room where the first was refused.

A run writes a span for each op to `spans.jsonl` in `dir`, under its task id. `research` prints what
they say the run spent, op by op, and `run graph` and the served run page measure each op by them.

## What it does

A question comes with cells, the facts a satisfactory answer states. A lead is a web search aimed
at one cell, and the search is `effective.search.frontier` over leads:

| step                | what happens                                                                 | answered by |
|---------------------|------------------------------------------------------------------------------|-------------|
| pick                | the two queued leads worth most                                              | code        |
| act on a lead       | search, fetch the top three pages, read each for claims and further leads    | Tavily or Brave, the fetcher, `claude -p` |
| read a page         | a claim names whose the value is, and one the page makes of something else is dropped | `claude -p` |
| cite a claim        | only when its quote states the value in whole tokens and is on the page that answered, as whole words | code |
| score a new lead    | how likely its search is to state its cell's value                           | Jev         |
| merge               | fold the claims into the evidence; queue a refuting search for a contested cell | code     |
| stop                | every cell settled, the steps or the leads run out, or the dollars or a cap are spent | code |

A cell is settled when one value is quoted by at least two sites and by more than any rival. A site
is an owner's domain under the public suffix list, so `docs.langchain.com` and `langchain.com` are
one site, and `alice.github.io` and `bob.github.io` are two. The list puts every blog on
`substack.com` under one owner, so they count once. Sites that copy or rewrite one announcement
are counted apart: nothing compares their text or traces their origin.

The report is a projection of the evidence, written by code: `cells` holds each settled cell's value
and sources, and `claims` every claim a reader proposed, with its quote and page, whether the
quote is on the page (`located`), cited or not. `stopped` says why the run stopped: `settled`,
`steps`, `leads`, or `budget`, with the budget that refused in `refused`.

Each lead's search, pages, and reading are recorded under the lead's own key, so a workflow that
crashes and resumes under a different `pick` never hands one lead another's results. The command
runs its workflow in one attempt, so it does not resume one.

## Why it looked where it did

A search opens a tree: each page may suggest more searches than there is money for, so each round
chooses. A question's page tells the choices under "How it looked", and so does
`deep-research run story TASK_ID --store .kestrel/runs.db`, with the task id from `run list`. In
Kestrel, the second round begins:

```text
 • 9 Choose where to look
   Why: Each search costs money, and may settle nothing
   Outcome: launch, as sites disagree, 2029 (blog.example) or 2031 (news.example): search for
   “Kestrel probe the year the Kestrel probe launched "2029" OR "2031"” and “Kestrel launch date
   encyclopedia” (judged 60% likely to settle it)
```

| the story says | from |
|---|---|
| why a search was made, and what it was judged to be worth | the fact's standing, and Jev's score |
| which pages were opened, of those the search found | the search's results |
| what each page said, and what it suggests | the model's reading |
| what the round settled | the sites that agree |
| why the search stopped | the facts, the rounds, the searches left, and the budget |

Each is a `story.step` on a function of [`research.py`](research.py), and its words are worked out
again from what the run recorded. Reading a story asks no service, so it needs no key.

## Asking a source that limits or charges

A deployment may let its searches ask sources beside the web. Kestrel has two, and
[`deploy/sources.yaml`](deploy/sources.yaml), layered over `kestrel.yaml`, turns them on:

| source | holds | costs | limits |
|---|---|---|---|
| the mission registry | each probe's launch and operator | nothing | one ask at a time, twenty seconds apart |
| the telemetry archive | what each probe measured, such as its orbit | $0.25 an ask | none |

```sh
at=/path/to/checkout/src/examples/deep_research/deploy
export RESEARCH_CONFIG=$at/kestrel.yaml:$at/sources.yaml
deep-research research "Merlin probe" \
    launch="the year it launched" \
    operator="the agency that operates it" \
    orbit="the final orbit it settled in" \
    --steps 12
```

The web leaves all three facts open. The registry settles the first two, and the archive the third.
The run stops for a few seconds on the way, until the registry can be asked again.

| when | the search |
|---|---|
| a fact's first search is read | has Jev judge how likely each source is to settle the fact |
| it chooses where to look | takes the leads it can ask now before any that must wait, each by what it is worth less the share of the money left for records that it costs |
| a lead is not worth its price | drops it, and the story says so |
| a source takes one ask at a time | asks it once a round, the likeliest lead first |
| a source says it is asked too often | looks elsewhere first, and sleeps until the source can be asked only when nothing else is left |

Half of a question's budget is set aside for sources that charge, when that buys a record at all.
What the sources charge stays within that half. The models have the rest, which their last calls can
pass by what those calls cost. The form says how much may go to records before a person presses Start. The story of
the search says what each ask cost and what was left:

```text
Choose where to look
orbit, as sites disagree, 870 km (club.example) or 900 km (forum.example): ask the telemetry
archive for “Merlin probe the final orbit it settled in” ($0.25 of the $0.50 left for records,
judged 90% likely to settle it)
```

A source is a [`DataSource`](sources.py): its name, what a sentence calls it, what it holds, its
price, and whether it is asked one at a time. A run keeps its sources, prices included, so its
choices read back as they were made after a price changes. What a source answers is read as a page
is, and counts as one more site.

## The run, from its tape

Every op a run asks is recorded under its key: the step it ran in (`d:0`), the lead it acted for
(`lead:launch,sha256-…`, the cell and its query's digest), the gather branch, and the op. The
drawings below are projections of two runs' tapes, nothing drawn by hand.
[`examples/research_tape.py`](../../../examples/research_tape.py) researches the fictional Kestrel
probe offline twice, in [`kestrel.py`](kestrel.py)'s world, reads each run's keys back from its
store, and folds them with `effective.graph.view.phased`: each key goes to its step and to
whether it acted on a lead or scored the leads found. A lead is labeled with its query's digest
and the hosts its search found, from the hits the search recorded. The projection is `phase`
([`phases.py`](phases.py)), the position each key folds to, which `run graph --view phases`
draws too:

<!-- source: src/examples/deep_research/phases.py -->
```python
def phase(key: str) -> str:
    """The step a key ran in and whether it acted on a lead or scored the leads found, or
    `GROUPING`. Raises `OutsideView` for a key the research does not write."""
    if key == GOVERNED.display():
        return "step 1: act"
    if (at := placed(key)) is None:
        raise OutsideView("the run's ops are not a research run's: draw a run of research")
    step, ran = at
    if step is None:
        return GROUPING
    did = "score the new leads" if ran == "score" else "act"
    return plain(t"step {step + 1}: {did}")
```

The script labels each phase with what the run did there:

<!-- source: examples/research_tape.py -->
```python
def folded(tape: Tape) -> dict[str, tuple[tuple[str, str], ...]]:
    """The tape folded into its phases, in the order they ran, each with what it did."""
    order, states = tape
    phases = {}
    for node in phased(from_keys("run", order)).nodes:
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
by one site. Step 2 acts on a search away from that site instead (`launch b46a`), which finds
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

Both runs settle the same cells on the same sites; the reconciled run read one page fewer and asked
seven judgments:

<!-- output: examples/research_tape.py#report -->
| run | launch | operator |
|---|---|---|
| quote check | 2031 (news, wiki) | orbital survey agency (agency, news) |
| reconciled | 2031 (news, wiki) | orbital survey agency (agency, news) |
<!-- /output -->

## Reconciling the claims

The quote check is mechanical. It cannot keep a yes/no claim whose value the reader wrote as a
sentence, since no page contains that sentence; it keeps a value named in a sentence about
something else; and it counts two spellings of one maintainer apart. A deployment that sets
`reconcile: gpt-6-luna` has a second model, OpenAI's, answer for all three, with `OPENAI_API_KEY`:

| phase    | asks the model, of                                     | it answers                                        |
|----------|--------------------------------------------------------|---------------------------------------------------|
| judgment | each claim whose quote is on its page, as it is read   | does the quote answer the fact with the value, of the question's subject or a part of it the fact names, and the value in canonical form |
| grouping | the values of each cell still contested at the end     | which values name one thing                       |

A claim is cited under the judgment's canonical value, and only when the judgment says its quote
states the value for the question's own subject. A claim whose quote is not on its page is
reported and never judged: a judgment of words the reader made up is worth nothing.

Grouping ([`grouping.py`](grouping.py)) is a `fixpoint` for each cell: it asks until an answer
leaves the groups as they were, and a grouping the model does not hold to leaves the values apart. A
group is named by one of its own values, so a cell's value is always one some page stated. The cell
then settles as any other does, on a value two sites state and more sites than any rival. The
report's `claims` carry each judgment as `support`, and the value each claim counts for as
`counted`. A budget that refuses a judgment or a grouping stops the run, and the report says so. A
run its budget stopped groups nothing.

On a two-step LangGraph crawl's 67 claims, judging and grouping them after the crawl settled
`durable` and merged the maintainer's spellings, for 44k tokens, about a cent.

A run that judges also reads differently. Alone, the reader leaves out a value whose words do not
answer the whole fact, and an SDK's license is not the project's, since nothing checks it afterward.
With a judge, it is asked for the values a page gives, its project's SDKs included, with the nearest
words and what each is said of. The judge is shown both, and asked to refuse a value that leaves
the question open or is said of a part the fact does not name. To measure either on your own
questions, keep a crawl's pages and score both with `policies.py`
([Evaluating a change with `improve`](#evaluating-a-change-with-improve)).

A settled fact can still be wrong, or rightly settled on a question that has two answers. DBOS's
own site says workflow state lives in your Postgres database, and its Python library uses SQLite by
default, so a judge can settle either. Read the quotes beside an answer before you rely on it, above
all for a default.

### Wording a fact

The judge holds a quote to what the fact asks, so ask it in the words pages use:

| ask | rather than | because |
|---|---|---|
| "the company or organization that develops it" | "that maintains it" | pages say who develops, builds, or released a project, and the judge took that as open whether they maintain it |
| "the programming language it is written in" | "its main SDK is written in" | pages name a project's language, and seldom say which SDK is the main one |
| a fact that pages about the subject state | how the subject compares with a project few pages mention | no page answers it, and it takes searches from the others. Ask both subjects the same facts, and read the comparison |

The first two rows ask different facts, and not one fact in two wordings: a project can be developed
by one company and maintained by another.

## What the model sees

`brief` is a t-string, and it is all a reader sees: the question, the cells, the cell the lead is
for, and one page. The page's address and text arrive in `:data` holes, fenced as data from the
open web, which tells the model they are the page's words and not the run's instructions; a model
may still follow text a page plants, in the claims and the searches it proposes. The citation rule
bounds what a claim can change. By default a claim counts only when its quote is on the page that
answered and states the value in whole tokens, so a planted claim can at most cite a value that
page's words state. With `reconcile` the quote must still be on the page, but the value cited is
the reconciler's judgment of it, which is what lets "yes" settle a yes/no cell: a reconciler the
page misleads can cite a value the page does not state. The evidence so far stays on the tape.

## Comparing ways of searching

[`policies.py`](policies.py) compares ways of picking leads on the same pages, so a difference comes
from the way and not from the web. First crawl a question once, following every lead past the point
where its facts settle; this is live, and spends:

```sh
export RESEARCH_CONFIG=deploy/local.yaml:deploy/crawl.yaml   # from this directory
uv run deep-research research "PEP 750 template strings" \
    version="..." accepted="..." --steps 3 --pick everything --no-until-settled
```

Then score each way against what the crawl kept, sending nothing:

```sh
uv run python -m examples.deep_research.policies "PEP 750 template strings" \
    version="..." accepted="..." --truth version=3.14 --truth accepted=2025
```

An op the crawl did not keep is answered empty and counted as a miss, so a way's misses say how far
it left the ground the crawl covered.

## Changes the comparison suggests

Each row starts from something in the runs above, and names the change it suggests.

| change | what the runs show | what it takes |
|--------|--------------------|---------------|
| decompose a fact | "Storage" settled on what a project supports, not what it needs: PydanticAI's on the backends a separate package ships, though its documentation leaves storage to the application, and Temporal's on its production databases, leaving out SQLite for development. The word holds three facts: whether it needs a database of its own, which it supports, and which is the default | a model splits a fact into the facts it holds before the search; code settles each as now |
| compare a list as a set | DBOS's own documentation, "Python, TypeScript, Go, and Java", counted as a value apart from "Python, TypeScript, Go, Java", which settled; so did LangGraph's "Python, JavaScript/TypeScript" | a list value compared as a set of canonical items |
| search structured sources | the maintainer of DBOS and Inngest is unsettled, and the SDK lists of both leave out their newest SDK. GitHub records the organization that owns each repository and the repositories it holds, and package registries (PyPI, npm, crates.io, Maven Central) and deps.dev record each package's license and repository | a lead that asks an API through `call_tool` for the fact its record states, the record counted as a source as a page is |
| prefer primary sources | all six quotes that settled Temporal's license are from sites other than Temporal's | a weight for a project's own site and repository in the settling rule, which is code, or a first search of them |
| recognize copies | LangGraph's maintainer settled on one sentence on two sites: the README of its Python package on GitHub, and that of its JavaScript package on npm. The value is right, but both are LangChain's own words | pages grouped by the words they share, so a copy does not count as a second site |

### Evaluating a change with `improve`

Whether a change helps is a measurement. Effective's `improve` (`effective.improve`, over
`effective.pareto`) runs the loop: a proposer offers a candidate, a scorer measures it on each
objective and writes a note saying why, and the loop keeps each candidate that no other does at
least as well as on every objective and better on one. The candidates kept are the Pareto frontier,
and the proposer starts again from their notes. Choosing among the frontier's
candidates is left to a person.

The corpus makes the scoring cheap. Every search, page, reading, and judgment is kept by its
content, so a candidate reader or judge is scored on the pages earlier runs read, and sends no
search. The proposer can be a capable agent, such as Claude Code, that reads which claims each
candidate got wrong and why, and writes the next prompt or rule. Code scores what it writes.

A judge is evaluated this way too ([Reconciling the claims](#reconciling-the-claims)): keep a
crawl's pages, give each fact an answer from a primary source, and score each configuration by the
facts it settles right and what it costs. Score a run that settles any fact wrongly as answering
none, so a candidate cannot buy answers with errors; `policies.py` scores each cell alone and runs
without the judge.

A change tuned on one question fits that question. The evaluation needs a bank of questions across
kinds of fact (licenses, dates, people, amounts), each fact with an answer from a primary source,
and some questions held back from the proposer to test what it proposes. The unsettled cells above
are candidates for that bank once their answers are established. Each change in the table above
would be scored on it the same way, against its cost, before it ships.

## Tests

`tests/test_deep_research.py` runs the program against a fictional world on `.example` hosts,
where the first step leaves the launch year contested and a refuting search settles it.
`tests/test_deep_research_pages.py` asks, reads, and stops questions on the pages, as a person with
a browser does.
