# ADR-0030: Pages as programs over read verbs

- **Date:** 2026-12-23.
- **Status:** Accepted; built for a run's page and for navigation.
- **Relates to:** [ADR-0024](0024-the-walk-one-mint-many-interpreters.md) (the workflow's ops, which
  a page's program resembles and stays apart from).

## The decision

A page is a program of delegated generators that says what it reads, and whoever serves it answers
each read with a verb the person is granted (`effective.screens`). What a person chooses on a page is
a set of a run's executions, which any view of the run can show (`effective.graph.selection`).
Where they can go next is computed from the verbs they are granted (`effective.navigation`).

| question | answered by |
|---|---|
| what a page may show | the read verbs its program names, each checked where it is answered |
| what a page's parts agree on | an observation asked twice is answered once for a page |
| what a choice is | the gestures a link holds, resolved to executions when the page is read |
| how a choice in one view shows in another | each node is marked by how many of its own executions are chosen |
| how a page is reached | from Admin, a list's row, or a link beside a page about the same thing |
| what a client other than a browser needs | the same programs, places, and choices, which hold no HTML |

## Why a language of its own

A workflow's ops are durable: each is recorded, and a run resumes from the record. A page's reads
are answered and forgotten. Sharing one set of ops would give a page the means to write, or a
workflow a read that no replay could repeat. The two languages share the way they compose, which is
`yield from`.

A plain function that reads the store could draw the same page. It would check its grants in one
place and read in another, and the two could part. Here a read is named by its verb, and the grant is
the verb's.

## What holds, and where it stops

| statement | holds for | stops at |
|---|---|---|
| choosing a node chooses its executions, and every view marks itself whole, partial, or empty | every view, since a node carries the keys it stands for | a view that leaves executions out: the page lists the chosen ones it does not draw |
| a link to a group takes in what the run adds to it | a loop, and a phase, which keep their names | a merged group of like steps, which a later step can split; a link to one names its steps, up to `MOST_NAMED` |
| groups do not overlap | the built-in views, and a system's own, which partition a run | a view that puts one execution in two groups |
| an arrow says one step was recorded after another | the steps on the tape | the last arrow of a parked run, which leads to what it waits on; and what a step depended on, which the tape does not record |
| the views of a run on one page agree | one observation, which reads one snapshot | two observations, between which a run can move on |

## Left for later

| left out | taken up when |
|---|---|
| answering a page's reads at the same time | a page reads two slow sources that share no connection |
| refreshing one region of a page, or sending changes to it | reading a whole page again is measurably slow, or disturbs its reader |
| searching the pages | a list and its filters no longer lead to a run quickly |
