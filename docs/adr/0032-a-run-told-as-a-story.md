# ADR-0032: A run told as a story

- **Date:** 2026-12-26.
- **Status:** Accepted; built.
- **Relates to:** [ADR-0020](0020-key-composition-one-grammar.md) (a step's key, which a story leaves
  as it is), [ADR-0021](0021-dynamic-graphs-as-projections.md) (a run's graph, the other projection
  of its record), and [ADR-0030](0030-pages-as-programs-over-read-verbs.md) (the page that shows it).

## The decision

A workflow's functions declare what they are for (`effective.story.step`). A story is rebuilt when
someone asks for it, by running the workflow again over its record (`effective.storyread`). The
record holds none of the story. Where a deployment keeps spans, each holds the steps its call was made
in, with their reasons, and nothing of what came of them.

| the story says | from |
|---|---|
| what a part of the work was, and why it was done | the declaration, in words that are literals of the program |
| what came of it | the declared `outcome`, called with the function's result and its inputs |
| what it was part of, and what came before it | the calls between functions, as the replay makes them |
| who decided, and what a run waits on | the recorded answers and requests |
| where the run was taken up after a stop | the attempt that recorded each step |
| which calls were made again, and which answers came from a cache | the run's spans |
| where the run is now | the run's state, and where the replay ends |

The happy path and the issues are views of the same story, and no step declares which of them it
is in. One thing cannot be seen in a result: that a step undoes or repairs another. Such a step says
`resolves=True`.

## Why a replay

A run records what its calls returned. It does not record what the workflow worked out from
them: that a review was refused and why, or that a contract allows a smaller credit. The workflow is
deterministic, so running it again over the same answers works these out again.

| the other way | what it lacks |
|---|---|
| read the stored keys | a function that leaves no recorded step, such as a rule applied in plain code, has no key |
| give a system one function that tells its runs | the words sit apart from the work, and must find each result by its key |
| record the story as the run goes | a run made before the declaration has none, and a reworded reason does not reach an old run |
| read it from spans | a deployment may keep none, and a span must not hold what an outcome says |

## When an issue is escalated

A second try is ordinary, and three in a row are worth a person's look. Whether another pass of a
loop is a failed try depends on the loop, so a `fixpoint` may say its `kind`:

| another pass runs because | `kind` | counts as a failed try |
|---|---|---|
| the last try failed | `retry` | yes |
| the last pass changed something | `reconcile` | no |
| the awaited event is still to come | `watch` | no |
| of anything else | none given | yes |

Tries inside one pass count as they do outside a loop. A loop of any kind that runs out of passes is escalated. Escalating marks the story, and changes
nothing the run does. How many passes to allow is decided outside the loop, by whoever reads the
telemetry of many runs: a loop that raised its own limit would hide what the limit is there to show.

## What this costs

| cost | what is done about it |
|---|---|
| a finished run is replayed with today's workflow | where the two part, the story says that the workflow has changed, and names the steps its spans hold |
| what a registered body does before its workflow begins, in a `finally` around it, or on leaving a context manager, happens again for each reader | the body's ledger refuses writes, and an op the record lacks ends the reading; a call that the body makes itself is not stopped |
| a mistake in an `outcome` | only a reading calls it, so it cannot fail a run; the step says what kept its outcome from being told |
| an outcome can hold a customer's data | it is told only to a person granted `run history` or `approval approve`, and it goes on no span |
| each reading replays the whole run | the reading asks no model and no tool, so its time grows with the steps recorded, and nothing it works out is kept |
| the same step done later with the same inputs is taken for another try, as is the same step done later in the same place | parallel branches are told apart; two unlike calls of one step can still read as tries of one |

## Left for later

| left out | taken up when |
|---|---|
| lanes for each party, and what each party's records said after each step | a reader must follow who did what across several runs |
| a loop drawn as its named states | a loop's states matter more to its reader than its passes |
| how a loop ended, on its spans | someone counts, across runs, the loops that ran out |
| keeping a finished run's story | a page waits on one |
