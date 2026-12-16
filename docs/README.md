# `docs/` and `wiki/`

**A document in `docs/` or `wiki/` is current. If it disagrees with source, that is a bug.**

The two directories split by kind, and both are held to that contract.

| directory | holds | shape |
|---|---|---|
| `docs/` | deliverables a reader works through: the first workflow, the concepts tour, the design note, the repertoire axis | long documents with numbered sections |
| `docs/CHANGELOG.md` | what a caller must change, release by release | one section per release, newest first; its subject is the change, so it is the one dated document |
| `docs/adr/` | the architecture decision records: one decision each, its context, the alternatives, and what is built | cited by number, indexed in `wiki/index.md` |
| `wiki/` | the arguments behind the design, one concept a page, interlinked by relative markdown links | short pages, rewritten in place when the truth changes |

`wiki/index.md` catalogs both. A filename carries no date, because a document here describes the
tree as it is; what changed and why goes in the commit message.

## What a reader opens first

The reading order, which the top README's "Learn more" follows. Each page uses only the concepts
the pages before it explain.

```
run something first? ─────────────► first-workflow.md        (one command: run, resume, guardrail)
                                       │
new to Effective? ────────────────► intro.md                 (the model in ten minutes)
                                       │
the concepts in depth? ───────────► effective-101.md         (the authoring API, in order)
                                       │
building a system people operate? ► operating.md             (verbs, deployment, pages, hosting)
                                       │                       then the examples' READMEs:
                                       │                       src/examples/agentfirm, deep_research
                                       │
building with a coding agent? ────► co-development.md        (a first workflow to deployment)
                                       │
need the semantics? ──────────────► effective-design.md      (ops, small-step rules, keys)
                                       │
looking for WHERE something is? ──► wiki/concepts/architecture.md
                                       │
looking for WHY it is that way? ──► wiki/index.md            (the concept pages, the ADR index)
```

## The gates

Two gates guard citations. `just docs-check` grades the paths `README.md`, `AGENTS.md`, `docs/`
and `wiki/` cite, a backticked path from the repository root and a markdown link from the page that
holds it: a path that names no file fails.
`just wiki-lint` grades the links between wiki pages and finds orphan pages. Both run inside
`just check`.
