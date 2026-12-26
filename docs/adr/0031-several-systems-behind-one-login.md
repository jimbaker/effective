# ADR-0031: Several systems behind one login

- **Date:** 2026-12-24.
- **Status:** Accepted; built.
- **Relates to:** [ADR-0030](0030-pages-as-programs-over-read-verbs.md) (the pages each system
  serves).

## The decision

One server mounts each system's own server under a path of its own, behind one login
(`effective.together`). The login supplies a name. Each system grants the roles that its own
`operating.people` gives that name.

| question | answered by |
|---|---|
| who is this? | the shared login, which every system's `operating.signin` must describe alike |
| what may they do here? | the system they are in, from its own deployment |
| which systems may they open? | the systems where they have a role, which the top row links |
| where do its runs and policies live? | in its own store, with a worker of its own |
| where do its measured times and costs come from? | the telemetry its own deployment names, if any |

## Why the systems stay apart

Merging two systems into one would give the server one store, one set of roles, and one set of views.
The examples show what would then collide: both have a home page and a view named `phases`, and both
name a role `operator` that grants different verbs. Under a path of its own, a system keeps the names it has
alone, and an act in one cannot reach another's store.

The roles stay in each deployment for the same reason. A person can start research and not start
firm cases, and whoever deploys the firm need not know what a researcher may do.

## What this costs

| cost | what is done about it |
|---|---|
| a name must mean the same person in every deployment | `docs/operating.md` says so; nothing can check it |
| a token that carries roles does not say which system they are for | `roles_by: claim` is refused |
| two deployments could name one store | two equal files or URLs are refused; two URLs that reach one database cannot be told apart |
| a change to one deployment restarts the server for all | accepted, since each system can still be served alone |

## Left for later

| left out | taken up when |
|---|---|
| roles in a token, by system | an identity provider must hold them |
| carrying what a person chose from one system to another | a person needs it, and a rule says which fields may leave a system |
| webhooks on the shared server | a system served together must receive one |
