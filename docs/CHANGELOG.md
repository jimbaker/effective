# Changelog

What a caller of Effective must change, release by release, each headed by the date it was
published and the commit it follows. Each entry names the change, then what to do: a caller's
agent reads the section it is upgrading across and adapts its code. Runs recorded under an earlier
release replay as they were written (the recorded format is additive), unless an entry says
otherwise.

## 2026-12-26, since `b332fb2`

### The story of a run

- **A workflow can say what each part of its work is for.** Put `effective.story.step` on the function
  that does the part. Give it the step and, if you like, a `reason`, each as a string literal, and an
  `outcome`, a function that tells what came of it. No recorded key changes, so a run recorded
  before you declare its steps has a story too.
  [Tell a run as a story](operating.md#tell-a-run-as-a-story) shows how.
- **`run story TASK_ID --store STORE`, on the command line of a system that registers its workflows, and a run's
  Story page tell a run by those steps.** `--view happy-path` leaves out each step that was refused,
  raised, or failed, or that repairs another, with the steps inside it. `--view issues` tells what
  went wrong and what resolved it. On a terminal, or with `--format md`, the command writes an
  outline, and through a pipe, its records. A verb of your own can do the same: return
  `effective.command.Records(found, outline=...)`.
- **Who may read a story depends on their role.** `run story` gives the steps and their reasons. To be
  told what came of each step, to use the other two views, or to see a story on a system's own page
  (`Visit.story`), a role also needs `run history` or `approval approve`. Every default role holds
  `run story`, and each but `operator` holds one of the other two.
- **What a registered body does before its workflow begins now happens for a reader too.** Telling a
  story runs the body as far as the end of its workflow, with a ledger and steps that refuse to
  write. If a body calls a service first, make that call in a handler, for an op that the workflow
  yields. A `finally` around the workflow, and the exit of a context manager, happen for a reader as
  well, so keep them safe to repeat. What the body does once its workflow has returned does not.
- **A `fixpoint` takes a `kind`**: `retry`, `reconcile`, or `watch`. It changes nothing the loop
  does. It decides when the story shows the loop's issues as escalated, and it goes on spans.
  [The table](effective-101.md#5-the-combinator-algebra) says which to give.
- **A span names the step it was made in.** `effective.story` and `effective.story.reasons` hold the
  story's steps, `effective.execution` the claim that made a call, `effective.attempt` how many times
  that claim had made it before, and `effective.loop.kind`, `effective.loop.pass`, and
  `effective.loop.budget` the loop. A span sent without content keeps them, since the program names
  them. If a collector accepts only listed attributes, add these.
- **A SQLite store keeps which attempt recorded each step.** The first worker or command that writes
  to an older store adds the column `attempt` to `checkpoints`. Steps recorded before then have
  none, so a story does not say where such a run was taken up after a stop.

### Pages and login

- **A browser logs in at `/login` and out at `/logout`**, in place of `/signin` and `/signout`. A
  host that mounts the login routes of `effective.signin` passes `signin="login", logout="logout"`
  to `effective.operating_api.api`. The redirect address registered with an identity provider is
  still `/signin/callback`, and the setting is still `operating.signin`. An application serves its
  own pages at addresses whose first segment is neither `login` nor `logout`.
- **People who log in through an identity provider must log in once more after the upgrade.** A
  session is now valid only in the visit its login began in, so a login that a logout overtakes
  ends with it.
- **A deployment's default roles include `admin`, which holds every verb**, a system's own among
  them. Give it to a person as `roles: [admin]`. Before you upgrade, look for a role `admin` that
  people already hold: one your system declares, or, under `roles_by: claim`, one that your identity
  provider sends, which was ignored and now grants everything. Rename it, or list the verbs it may
  use under `operating.roles.admin`.
- **The view of `examples/operated_workflow.py` is now `phases`, in place of `stages`.** Ask for
  `run graph TASK_ID --store STORE --view phases`, and change a saved link from `view=stages` to `view=phases`. A
  system that copied the example keeps the name it gave its own view.
- **The refusal of a workflow that is not registered names the registered ones only to a person
  granted `workflow list`.** The command line still names them.
- **Each example page asks for the verbs that answer what it tells.** The default roles hold them. To
  let a role of your own open a page, grant it the verbs in that page's list, and no others:

  | the page | the list of verbs |
  |---|---|
  | the firm's invoices, or one invoice | `HOME` in `examples.agentfirm.pages` |
  | the firm's approvals, which can approve and reject | `DECIDES` in `examples.agentfirm.pages` |
  | the questions, or one question | `READS` in `examples.deep_research.pages` |
  | a comparison of answers | `COMPARES` in `examples.deep_research.pages` |
  | the form that asks a question, and starts its run | `ASKS` in `examples.deep_research.pages` |

  A question's page shows how the search has gone to a role granted `run history`, so
  `deploy/local.yaml` gives a person who asks questions `auditor` as well as `operator`.
- **A page of your own can update itself while something it shows is under way**: put
  `effective.page_parts.read_again` near its top. It also gives the page a button that pauses it.
- **`Theme("My application", compact=True)` sets the operating pages closer together and smaller**, with no text under
  11 pixels unless the theme's own `style` sets it.
- **A surface of your own says which verbs the person may use**: pass `granted=` to
  `effective.operating.Surface`. Without it no verb is granted, and a refusal leaves out what only
  another verb would show, such as the names of the workflows.
- **Every page has a Display link, to settings kept in the browser**: the drawing of a run's graph or
  its table first, automatic updates or updates when asked, spacing, and light or dark. A page's shell
  takes them as `Shell(display=)`, from `effective.display.display_of(request.cookies)`. A person
  who chose light or dark overrides a theme's `color-scheme`; a color the theme gives without
  `light-dark()` stays as it is.
- **Each page is sent with `Cache-Control: private, no-cache`**, so that a shared cache keeps no one's
  page.
- **Several systems can share a server and a login** (`effective.together`), each under a path of its
  own with its own store. Give each deployment the same `operating.signin`, with its secrets in the
  same stores, and list each person and their roles there in `operating.people`. An identity
  provider's login needs `roles_by: people`. `src/examples/together` serves the agent firm and deep
  research. A system served alone is as it was.
- **The `controller` and the `cfo` may now ask questions** in deep research's `deploy/local.yaml` and
  `deploy/kestrel.yaml`.
- **A system's own page may give its title**: `show` returns `Titled(title, body)` for a page that shows
  one of many, so that a browser's tabs tell them apart.
- **A page asks a person to confirm before it approves, rejects, or revokes, or grants budget.** The
  first `POST` to `/view/approval/approve`, `/view/approval/reject`, `/view/approval/revoke`, or
  `/view/budget/grant` answers with what will be decided, and records nothing. The form in that answer
  decides. A script that posts to these pages uses the JSON routes instead, such as
  `/approval/approve`, which act at once as before. They take options in the query, and records in the
  body as JSON, one to a line. An application's page that a decision was made from then says, above
  its body, that it is recorded. To turn the question off, or on for another act, name the act in the
  deployment: `operating.confirm: {ask: [run cancel], skip: [approval reject]}`. A host that builds on
  `api` passes `confirm={"run cancel": True, "approval reject": False}`.
- **A page's title in the browser says where the page is**: the operating page of approvals is
  `Approvals, Admin, Agent firm`. It ends with the app's name, or the theme's for a system served
  alone. The heading on the page is as it was. A test or a script that reads `<title>` finds the
  longer one.
- **`operating.people` refuses a name listed twice**, where the last entry's roles used to replace the
  others'. List each person once, with every role they have.
- **A run's graph follows the page's `color-scheme`, light or dark.** `GRAPH_CSS` gives each color as
  `light-dark()`, in place of a `prefers-color-scheme` query. A page that carries it and should turn
  dark sets `color-scheme: light dark`; an SVG file still follows the reader's browser.
- **A graph drawn for a page is sized in `rem`**, so it grows with the page's text. It is
  never smaller than its size in pixels. `to_svg` with
  `inline_css=True` still gives a file sized in pixels. Code that reads the `width` of a drawing made
  for a page reads `rem`.
- **`effective.graph.connections.connected` gives a run graph's lines as data**, with loops and the
  branches that only ran side by side told apart.
- **The examples' records hold more.** `question list` gives what a question asks and may spend,
  and what its answer found, cost, and stopped at. `question show` and `question compare` give what
  each page `stated`, `invoice show` the reviewing model's reason, and `invoice contract` the
  contract an invoice is billed under, and any other its later cases hold. A credit's request carries
  the reviewing model's reason as `reviewed`; one from a run started under an earlier release may
  lack it.

### Runs

- **A span sent without content keeps the marks of a reused answer**: `effective.reused`, and what the
  answer cost when it was first asked, in `effective.reused.cost`, `effective.reused.prompt_tokens`, and
  `effective.reused.completion_tokens`. Do not add these to what the run spent.

### HTTP

- **Effective makes its own HTTP requests with `httpx2`, and no longer depends on `httpx`.** The two
  packages share no classes. Where you gave `http=` an `httpx.Client`, give an `httpx2.Client`. A
  function you give to `retrieve`, `BraveSearch`, or `TavilySearch` returns an `httpx2.Response`.
  Catch `httpx2.HTTPError`. If your own code imports `httpx`, declare it among your dependencies.
- **HTTPS now trusts the operating system's certificate authorities by default**, where `httpx`
  trusted those in the `certifi` package. A container image must have them: on Debian, install
  `ca-certificates`, and rebuild the image to drop an authority that is withdrawn. Without them,
  Effective's own HTTPS requests fail: a login through an identity provider, a secret from Google
  Secret Manager, a web page, and a web search. `SSL_CERT_FILE`, or else `SSL_CERT_DIR`, still names
  a list to use instead.
- **Write an internationalized name in `NO_PROXY` with a scheme**, as `all://xn--bcher-kva.example`,
  which is that host over HTTP and HTTPS. Without one, `httpx2` 2.13 refuses the name, and no
  request can be made. The entry does not cover the host's subdomains: list each you need.
- **A redirect to an invalid host name is an ordinary failure**: the `outcome` of what
  `retrieve` returns is `Unreached`, and a secret read from Google raises `Unread`. The error from reading the name used to end the run.
- **`effective.lint` refuses an import of `httpx2` in a workflow**, as it does `httpx`.

### Installing packages

- **`python -m effective.gates` has a new gate, `package-sweep`**, which checks a tree's locks,
  settings, install commands, and environments, and refuses litellm at any version. The gates do
  not run until `[tool.effective.lint.gates]` names it: add `"package-sweep" = []`. In each project
  that has a `uv.lock`, under `[tool.uv]`, set `exclude-newer = "7 days ago"`, or more days, and add
  `"litellm<0"` to `constraint-dependencies`; then run `uv lock` and `uv sync`. If you install
  packages from a tree beside yours, name it in `package_siblings` under `[tool.effective.lint]`, such
  as `["../effective"]`. The docstring of `effective.sweeps.packages` lists what the gate accepts. It
  asks no server: run `uv audit` as well, for the vulnerabilities published since a lock was made.
- **`python -m effective.gates` has a new gate, `story-words`.** The step and the reason given to
  `story.step` must be string literals, since they go on spans that carry no content. Add
  `"story-words"` to `[tool.effective.lint.gates]` with the folders of your workflows, such as
  `["src"]`.
- **The image `effective-code-agent:pin` installs pytest's dependencies by hash.** Rebuild it with
  `podman build -t effective-code-agent:pin -f infra/code-agent/Dockerfile infra/code-agent`.

## 2026-12-21, since `1c8d496`

### Templates

- **`effective.judgment.battery` is now `judgment`, and its result `Battery` is `Judgment`.**
  Import the new names from `effective.judgment`. The old ones still work there for this release;
  `effective.api`, which imported `battery` for its own use, no longer has it.
- **A template can hold a list or tuple of templates.** In a prompt,
  `{[t"- {item:data}\n" for item in items]}` fences each item's data. Without `:data`, `markdown`
  escapes each item's values and `plain` shows them as text. `bind` takes a list of SQL parts under
  `:q` and binds their parameters in order. `judgment` reads each template as if you had written it
  out, so each question and each state field needs a name of its own.
- **An empty list or tuple now adds no text to a prompt, `markdown`, or `plain`**, where it showed
  `[]` or `()`. To show the brackets, write `{str(items)}`. In a prompt, `{items:data}` still
  fences `[]` as data, and a judgment still keeps an empty list as a state field.
- **`bind` builds a query from parts:** `{part:q}` places a template, `{row:*}` a list of values as
  parameters, and `{names:i*}` a list of quoted names. `effective.templates.joined(t", ", parts)`
  puts a separator between parts. In SQLite, `IN ({ids:*})` matches no row when `ids` is empty; an
  empty `{names:i*}` is refused.
- **`bind` removes the common indentation of a multiline query, and its blank first and last
  lines**, so `Query.sql` can differ from the template's text. Text in single or double quotes is
  kept.
- **A value that would become part of the structure is refused.** Pass t-strings to `bind` and
  `joined`, which raise `NotATemplate` for a string; in a `:q` hole, a string raises
  `SqlTemplateError`. Keep templates in a flat list of only templates: one inside a dict, a set, a
  nested list, or a list with other values raises `StrayTemplate`. Use a list comprehension, not a
  generator, in a hole of a prompt, a judgment, or Markdown, and under `:q`: a generator there
  raises `OneShotIterator`. `joined` accepts one.
- **`SqlTemplateError` takes a `Misuse` and the expression that caused it**, in place of a message.
  To tell errors apart, match on its `misuse` rather than its text. It also has `spec`,
  `conversion`, `kind`, and `region`.

### Workflows

- **`gather(a, b)` returns a tuple, in the order of its branches.** For up to five branches, a type
  checker knows each result's type. `gather([a, b])` still returns a list, and existing calls need
  no change. Both record their branches under the same keys.

### Judgments and model calls

- **A model call can record the provider and model that answered it.** `Jev`, `GeminiDecisions`,
  `ClaudePrint`, and `CodexExec` have an `identity`, an `effective.domain.Identity` that reads as
  `typesafe/jev-latest` and may include the server's address. For any other caller, pass
  `effective.cost.answerer(identity, call)` to `MeteredInterpreter` as `llm`, `judge`, or a route
  in `models`. The identity is recorded as `by` in the call's checkpoint, kept with a cached
  answer, and put on the call's span as `gen_ai.provider.name` and `gen_ai.request.model`. Calls
  recorded before this release have no `by`.
- **`ChoiceAnswer`, `NoulAnswer`, and `ScoreAnswer` give the model's identity as `answer.by`.** A
  rule written for one model can check it, even on replay. It is `None` when the model is unknown.
- **A caller with an `identity` attribute of another type is refused** by `MeteredInterpreter` with
  a `TypeError`. Rename the attribute, or wrap the caller with `answerer`.
- **`effective.interpreters.gemini.GeminiDecisions` answers judgments through Gemini's Decisions
  API.** It reserves an estimated number of tokens on a `TokenBudget`, then charges the input
  tokens Gemini reports, which can be more. You give the price per million input tokens. A 429
  raises `RateLimited`, which `retry_domain` retries when given a `backoff`; a server error or a
  lost connection raises `TransientError`. `httpx2` is now a direct dependency.
- **`NoulAnswer.p` must be a number from 0 to 1**, where any float was accepted. NaN, a boolean,
  and a string are refused. Correct any judge or test fixture that answers outside the range, and
  finish under `1c8d496` any run that recorded such an answer, since replaying it raises
  `RecordedValueRejected`. If Jev returns an invalid probability, `Jev` raises `Billed` with the
  call's usage, and the validation error as its cause.

### Approvals

- **An approval policy now includes the approver's reason in `Refused.reason`**, as a permission
  policy already did. `Refused.refusals` names the policy and the approver. If the rejection ends
  the run, the reason appears in the run's failure. With no reason, or an empty one, it still reads
  "not approved".

### Runs

- **`event send NAME --run ID` looks up the event's full name.** Inside a `gather` or a fork,
  Effective adds prefixes to the name a workflow waits on: `review:m1` becomes
  `gather:0,1;review:m1`, and an event sent as `review:m1` misses that wait. With `--run`, a task
  id or a run id, you give the name without its prefixes. In Python, call
  `operating.send(store, name, payload, run=ID)`. The ID and the name must match exactly one
  waiting task: otherwise `NotWaiting` or `SeveralWaiting` is raised. As before, every run waiting
  on the full name receives the event.
- **A start request may not set the names in `effective.ops.SUBSTRATE_PARAMS`**, which Effective
  sets itself: a caller could use one to turn off a required approval. Remove them from your
  requests. `operating.start_runs` raises `ReservedParams` before it starts any run, and the
  command line and HTTP report the refusal. A request may still carry a run's config.
- **`runread.status` and `runread.view` look up a run's state by its task id.** An unrecognized
  state on another run in the queue no longer prevents the lookup. `operating.start_runs` reads the
  runs it started in one query.

### Config

- **The `dotenv` store reads a UTF-8 file with or without a byte order mark.** It used to take the
  mark as part of the first variable's name.

### Web pages

- **`effective.interpreters.web.text_of` takes `limit=`**, the number of characters of a page's
  text to keep. The default is unchanged.

## 2026-12-15, since `328e0dd`

Where an entry says to finish runs before upgrading, finish them under `328e0dd`.

### Storage

- **The ledger's and the root scope's tables are migrated by `effective.migrate`, from SQL files the
  package ships**, in place of Alembic. Effective no longer depends on Alembic, SQLModel, or
  SQLAlchemy, and `effective.ledger` no longer exports `LedgerEntry` or `to_sqlalchemy_url`. Run
  `python -m effective.migrate --database <url>` (or with `DATABASE_URL` set), or call
  `migrate.migrate(dsn)`; each migration is recorded in `effective_migrations`. Read the ledger
  with psycopg, as `effective.ledgerread` does, in place of `select(LedgerEntry)`.

  A database Alembic migrated holds the same schema, and records its revision in
  `alembic_version`. Record it as migrated before the first run, keeping the rows through its
  revision (`0004` holds all four), then run the migrations for the rest:

  ```sql
  CREATE TABLE effective_migrations (
      version INTEGER PRIMARY KEY,
      name VARCHAR NOT NULL,
      applied_at TIMESTAMPTZ NOT NULL DEFAULT now()
  );
  INSERT INTO effective_migrations (version, name) VALUES
      (1, 'ledger'), (2, 'ledger_hypothetical'), (3, 'ledger_writer'), (4, 'root_scope');
  DROP TABLE alembic_version;
  ```

- **A SQLite store keeps its runs, events, and policy revisions by queue.** A store written under
  `328e0dd` has no `queue` column, and the read-only readers (`effective run list`, the pages) refuse
  it until it is upgraded. Run `effective store init --store runs.db` once with the store's path;
  opening the store with the SQLite engine upgrades it too. Its tasks, events, and root revisions
  join the queue `default`, where a worker continues them.
- **`effective.runread`'s readers take `store=`, a path or a store's URL, in place of `db_path=`**:
  `runs`, `tape`, `graph`, `parks`, `status`, `ledger`, and `view`. A positional call is unchanged.
  Import `read_sqlite_task` from `effective.checkpoints`, `read_sqlite_parked` from
  `effective.parked`, and `read_sqlite_runs` from `effective.runs`, which `runread` no longer
  imports.

### Command lines

- **`config show` and `config check` replace the `--show` flag.** A program wraps its command line
  in `effective.cli.configurable`, and `PROGRAM config show LINE` prints the config `LINE` composes
  to, each name's value and the layers that set it, then its digest. `config check LINE` composes
  it and validates it against the command's model; the checks a command makes as it runs, such as
  whether a database is named, are made only when it runs. Neither runs the command, and a command
  that does not stop at its config is refused before it runs; a wrapper that hands its line to a
  configured command marks itself with `shows_config`. `command` and `configured` no longer add
  `--show`, so a declared name or an alias may be called `show`. `deep-research run ... --show` is
  now `deep-research config show research ...`. `cli.SHOW_HELP` is now `cli.CONFIG_HELP`.

### Approvals

- **One word for each part of an approval.** What waits is a request, who may decide is an approver,
  the answer is a decision, to approve or to reject, and the rule is an approval policy. Rename what
  you import:

  | was | is |
  |---|---|
  | `effective.Ask` and `govern.Ask`, `Park.asks` | `ApprovalRequest`, `Park.requests` |
  | `permission.ASKED` | `REQUESTED` |
  | `Feature.PENDING_ASKS` | `Feature.PENDING_REQUESTS` |
  | `asks` in the agent firm's `Factors` | `requests` |
  | `effective.ruling`, `ruling.RULING` | `effective.decision`, `decision.DECISION` |
  | `AuthorityRuling`, `UnruledAnswer` | `ApprovalDecision`, `UndecidedAnswer` |
  | `ruled_answer`, `ruling_schema`, `split_ruling`, `dump_ruling` | `decided_answer`, `decision_schema`, `split_decision`, `dump_decision` |
  | `permission.mandate`, `MandateConfig`, `kind: mandate` | `approval_policy`, `ApprovalPolicy`, `kind: approval` |
  | `unasked`, the largest measure that proceeds | `threshold`, the smallest that needs approval |
  | `rulers`, in a policy and in `GateState` | `approvers` |
  | `permission.ruled`, `RULED`, `govern(ruled=)` | `decided`, `DECIDED`, `govern(decided=)` |
  | `ruler_of`, `rulers_for`, `run_rulers_for` | `approver_of`, `approvers_for`, `run_approvers_for` |
  | `GateState.run_rulers`, `Governance.rulers()` | `GateState.run_approvers`, `Governance.approvers()` |
  | `NotARulerTable`, `refuse_an_unregistered_ruler`, `refuse_an_unbound_ruling` | `NotAnApproverTable`, `refuse_an_unregistered_approver`, `refuse_an_unbound_decision`, which takes the effect's digest as its third argument: `(op, parked, effect, resolution, by)` |
  | `BEYOND_EVERY_MANDATE`, `PROPOSERS_RULING`, `UNNAMED_RULING`, `BEYOND_THE_RULERS` | `BEYOND_EVERY_LIMIT`, `PROPOSERS_DECISION`, `UNNAMED_DECISION`, `BEYOND_THE_APPROVERS` |
  | `permission.effect_digest`, `permission.effect_of` | `effective.handlers.base.effect_digest`, `effect_of` |
  | the agent firm's `Factors.rulers`, `settle.Denied.ruler`, and `ruler` in a write-off breach | `Factors.approvers`, `settle.Denied.approver`, and `approver` |
  | the launch example's `Ruling` and `Launch.ruling` | `Decision` and `Launch.decision` |
  | the lint gate `ruling-mint`, `lint.check_ruling_mint_file`, and its finding `ruling-minted-outside-the-answer` | `decision-mint`, `check_decision_mint_file`, and `decision-minted-outside-the-answer` |

- **A policy states the amount that needs approval.** Under `threshold: 100.00`, a row under $100.00
  that satisfies `within` proceeds. Any other is asked of an approver whose limit covers it, and
  refused when none does. `unasked`, a whole number, named the largest measure that proceeded, and
  a threshold may be a decimal. The default is `0`, under which a row measuring zero needs approval
  too; `unasked` defaulted to `0`, and let that row through.
- **The stored names of approval requests, decisions, policies, and run features change.** Finish outstanding runs before upgrading, or rewrite
  these stored names, since a run recorded under the old ones does not replay. A pinned `unasked`
  becomes `threshold` one above it: a policy that measured cents with `unasked: 9999` let amounts
  through $99.99 proceed, and `threshold: 10000` asks from $100.00; `unasked: 0` becomes
  `threshold: 1`. Rewrite a store whose finished runs
  you still read, too: a reader that selects `approval_decided` rows passes over the old ones.
  A store's own policy is read at every spawn: before admitting new runs, install a root policy of
  `kind: approval` on each affected queue with `engine.set_root(governance, by=...)`. Earlier
  revisions still hold the old policy, which this release cannot read. Keep the old store and read
  its history under `328e0dd`, or copy the history and approval rows into a new store, converting
  the names and thresholds in the table below as you copy them.

  | where | was | is |
  |---|---|---|
  | a request's ledger row | kind `approval_asked`, field `ask`, id `approval-asked:` | kind `approval_requested`, field `request`, id `approval-requested:` |
  | a decision's ledger row | kind `approval_ruled`, field `ruler`, id `approval-ruled:` | kind `approval_decided`, field `approver`, id `approval-decided:` |
  | a delivered decision | `__ruling__` | `__decision__` |
  | a request parked again | `ruler` in its detail | `approver` |
  | a pinned policy | `kind: mandate`, `rulers`, `unasked` | `kind: approval`, `approvers`, `threshold` |
  | a run's features, whether or not it asks for approval | `governance.pending_asks` | `governance.pending_requests` |

- **An answer to a `permission.as_policy` request names the effect it approves.** The request now
  binds its op's effect, as an `approval_policy`'s does. Pass `announce=permission.announced` to
  `govern`, and `effective approval list` lists the request, with the digest in each
  `ApprovalRecord`'s `binds` by policy name, and `approval approve` and `approval reject` settle
  it. A caller that answers the park itself, through `parked.answer`, sends each policy's answer under the
  policy's name, `permission` unless `as_policy` was given another, and names who decided in `by`:

  ```python
  effect = approval.binds["permission"]  # approval: an ApprovalRecord from operating.approvals
  answers = {"permission": {"decision": "approve", "effect": effect}}
  answer(engine, park, {"answers": answers}, by=approver)
  ```

  An answer that names no effect, or another, is refused as `govern.Unbound`. A rejection's words go
  under `reason`, not `rationale`, and without one the refusal says `not approved`. Finish
  every run that has made an `as_policy` request under the release that recorded it. On replay the
  gate checks even an answer the run has read, and rewriting the stored names gives the request no
  binding and the answer no effect.
- **The gate binds every approval request to the effect of the op it holds.** `ApprovalRequest` has
  no `binds`: drop the argument. An answer to a request names that effect's digest under `effect`,
  or is refused as `govern.Unbound`; `effective approval` sends it. A policy whose one answer
  covers later ops still reads `run_answers_for`, and its answer names the op it was asked at. An
  `announce` of your own takes the digest as a third argument, `(park, state, effect)`. Finish
  every run that has made a request that bound nothing under the release that recorded it: on
  replay the gate checks even an answer the run has read.
- **A ledger row with a field named `keys` can be approved.** Showing its effect raised `TypeError`.
- **An approval holds when its run resumes.** A tool's result, or a ledger row, reaches the run
  that records it as a replay reads it: `-0.0` as `0.0`, `1e16` as an integer, and an object's
  keys in the store's order, shorter first, so a list made of its keys is the same on every attempt.
  A run begun under `328e0dd` can build a different list of keys on replay, and its approval then
  names a different digest. Under `328e0dd`, replay could change the digest of an op that used a
  list of those keys or held a set in a dataclass, and the gate then refused the recorded approval
  as `govern.Unbound`. Finish every run that asked for approval of such an op
  under the release that recorded it: a replay checks the approval even after the op has run.
- **An approval of a wait covers its event, addressing, deadline, and schema.** The request showed
  none of them, so an approval of one wait held for another. A sleep's end is shown in UTC, as a
  wait's deadline is. Finish every run that asked for approval of a wait, or of a sleep whose end is
  given in another zone, under the release that recorded it: its approval names no effect of this
  one.
- **A `Key` that no schema types is written as its stored text**, as in a bare `dict` or a field
  typed `Any`. It was written as its internals, which no reader could parse back. A digest or a
  stored value that held one changes, and with it the id of an artifact. Finish every run that
  stored such an artifact under the release that began it: resumed under this one, it stores the
  artifact again under another id.
- **A tool call or an artifact holding an iterator is refused where it is made**, as
  `CompositionRefused`, which says where the iterator is and what to pass. Showing a call to an
  approver used the iterator up, and so did a first try, so the tool ran on nothing and reported
  success. Pass `list(...)` of it, or an open file's path
  ([Effective 101, §3.1](effective-101.md#31-pass-a-tool-what-can-be-read-more-than-once)). A gate
  that asks for approval refuses any other op holding one, as `UnshowableEffect`.
- **`effective.human` and `permission.human` are gone**, with `approval_name`, `names_an_approval`, `APPROVE`, and
  `HUMAN_SCOPE`. It asked a person "approve?" and named no effect, so its answer bound nothing. Put
  the cascade in a gate, `govern(permission.as_policy(tiers), announce=permission.announced, ...)`:
  a tier that escalates asks with the op's effect, and the announcement records the request, which
  `effective approval list` and `approve` read. A gate over ledger rows takes `approval_policy`
  instead. A scope may now open with `approve`. Finish a run waiting on the old request under the
  release that recorded it.
- **`effective.dashboard` and the terminal viewer show a run and no longer answer it.** Their forms
  sent the JSON an operator typed. Answer an approval with `effective approval approve` or the
  operating pages, which send the digest of the effect the request names, and a budget request with `effective budget
  grant`; deliver a plain event with `effective event send`. `DASHBOARD` and `DEFAULT_PAYLOAD` are
  gone.

### Operating a system

- **`effective` operates the runs in a store, from the command line, over HTTP, and on pages.** Its
  nouns are `run`, `approval`, `event`, `ledger`, `policy`, `budget`, `queue`, and `store`, each
  with its verbs (`effective --help`). A command prints its records as Markdown on a terminal and
  as JSON on a pipe, so
  `effective approval list --store runs.db | effective approval approve - --store runs.db --by controller`
  submits an approval from `controller` for each request it lists. Each decision record reports in
  `took_effect` whether the answer on file is that submission: a request answered meanwhile keeps
  its first answer. A system is declared once, as an `effective.operating_api.System` of nouns,
  verbs, views, and pages: `SYSTEM.commands(register)` mounts it on a program's command line, and
  the `serve` command `effective.serving.serving(..., system=SYSTEM)` builds answers the same verbs
  over HTTP and on pages, for the people a deployment's roles admit. [Operating](operating.md) is
  the guide; the agent firm's `firm` and deep research's `deep-research` are systems built on it.

### Testing

- **A test holds the clock with `effective.testing.HeldClock`.** Inside `with HeldClock() as
  clock:`, every SQLite store the operating commands open (start, send, work, and the park readers)
  decides about time by `clock`, and `clock.advance(timedelta(...))` moves it. Enter the scope
  before opening the store, and advance the clock to a deadline in place of waiting for it, or of
  setting `engine.clock` by hand; [time and other nondeterminism](../wiki/concepts/testing.md#time-sleeps-and-other-nondeterminism)
  gives each source and how a test supplies it. Inside the scope, the operating commands refuse a
  Postgres store, which reads its server's clock.

### Examples

- **The examples run as scripts over the shared commands.** `firm case request CASE --store firm.db`
  writes a case as a run request, and `firm run start - --store firm.db` starts it; a saved request
  sent twice starts one run, and [`resolve.sh`](../src/examples/agentfirm/resolve.sh) is the
  walkthrough. For the offline demonstration, replace `deep-research demo` with
  [`kestrel.sh`](../src/examples/deep_research/kestrel.sh), or set
  `RESEARCH_CONFIG` to `deploy/kestrel.yaml`, whose `world: kestrel` answers offline.
- **The agent firm settles a case one way.** `python -m examples.agentfirm` is gone, and so is the
  round-based `resolve.resolve` with `admitted`, `approved`, `Denied`, `Stopped`, and `Stage`:

  | was | is |
  |---|---|
  | `python -m examples.agentfirm sla-cap` | `resolve.sh` |
  | `python -m examples.agentfirm CASE` | `firm case request CASE --store firm.db \| firm run start - --store firm.db`, then `firm worker start --store firm.db --until-empty` |
  | `--odoo` | the layer `deploy/odoo.yaml`: `books: {kind: odoo, ...}` in the deployment |
  | `--no-critic`, `--budget` | `critic` and `budget` in the deployment's YAML, the files `FIRM_CONFIG` names in order |
  | `--approvers controller`, each with a limit of 5,000,000 cents | `approvers: [{name: controller, limit: 50000}]`, each limit in dollars |
  | `resolve.resolve_cash` | `resolve.resolve` |
  | `Manifest.round`, `Factors.round` | `books`, whose knowledge of the firm the run pins, `main` in a deployment |
  | `Manifest.settlement`, optional, and `Manifest.settled()` | `settlement`, required |
  | `erp.odoo.seed`, `XmlRpc.from_env`, `environ_credentials` | `OdooErp.open(case)`, and the deployment's `books` and `operating.stores` |

  An idempotency key now belongs to the Odoo books it was used in, when they have a name. Finish
  the runs on named books before upgrading: an unfinished one would post again what it had posted.
- **The agent firm's decision is scored apart from its books**: `score.decided` beside
  `score.scored`. The books' score counts the credits standing for the case's own invoice, without
  another invoice's credit or a write-off, and a case no model was asked about has no decision to
  score. A credit memo posted by an earlier release names no invoice in the books, so it is not
  counted: score a run begun and finished under one release. A run whose `Settlement.enforce_entitlement` is off credits what the models
  decided, for an experiment; the approval and the amount deducted still bound it. Only tasks
  registered with `experiment=True` run one.
- **The agent firm refuses a filing whose claim disagrees with its own records**: another customer,
  service, period, or invoice than its contract, its telemetry, and its billing name, more than was
  deducted, or a payee the contract does not list. A case whose contract is with another customer
  than its invoice bills is refused too. A filing recorded with such a claim is refused
  when its run is read again.
- **The agent firm records the unapplied part of a credit or a discount**, as it recorded unapplied
  cash, as `unapplied` in a posted credit's row, a discount's answer, and `Settled`, and shows it on the
  invoice's page. A row recorded earlier reads as leaving nothing over, whatever it left. An approved
  credit whose invoice was paid in full while it waited now stands whole on the customer's account, as
  does an early payment discount whose customer paid the full amount; before, the credit's memo was
  posted and reversed at every attempt, and the discount's was reversed and the discount refused.
- **The agent firm's store belongs to one set of books.** The first to use it holds it for its books, and
  `case request`, `run start`, and a worker, a server's included, are refused under a deployment
  with other books. Give each deployment a store of its own.
- **Deep research runs one way.** The deployment supplies the credentials and selects the services:
  the world, the search API, the reader, and the reconciler. A run records the ones it was given,
  so a worker can refuse a run asked of others. `research` starts every run on the queue
  `default`; the pages use the queue `serve` was given, `default` unless `--queue` names another:

  | was | is |
  |---|---|
  | `--model`, `--search`, `--searches`, `--held`, `--reconcile`, `--dir` | `model`, `search`, `searches`, `held`, `reconcile`, and `dir` in the YAML `RESEARCH_CONFIG` names |
  | a task named `research:` and the digest of its answering settings | a task named `research` on the queue `default` |
  | `records/RUN_ID/record.json` | the run in the store, and its spans in `spans.jsonl`; the report names the budget that refused it in `refused` |
  | `deep-research track NAME...`, for the framework comparison | [`frameworks.sh`](../src/examples/deep_research/frameworks.sh) |
  | `deep-research track NAME...`, for other subjects | `deep-research question request NAME... --fact name="..." \| deep-research run start - --store DIR/runs.db`, then `deep-research worker start --store DIR/runs.db --until-empty` and `deep-research question compare --store DIR/runs.db --wide` |
  | `deep-research crawl` | `deep-research research ... --steps 3 --pick everything --no-until-settled`, under the layers `deploy/local.yaml` and `deploy/crawl.yaml`, which `RESEARCH_CONFIG` names in order |
  | `deep-research replay` | `python -m examples.deep_research.policies QUESTION NAME="..." --truth NAME=VALUE`, with the crawl's question, cells, and deployment, `reconcile: null`, and one `--truth` for each cell to score |
  | `frameworks.py`, `tracked.py`, `compare.py` | `examples/configured_research.py`, and `policies.py` |

  Finish queued research and reconciliation runs under `328e0dd`: this release's worker registers
  `research`, and leaves a task under an earlier name unclaimed. Kept searches and fetched pages are
  reused. The reader's prompt and answer schema changed, so a live run reads those pages again, and
  a corpus is rebuilt before comparing policies with this release. A store answers from one world, that of the first deployment to use it after
  the upgrade, and refuses another's. A run is refused, before it asks anything, by a worker whose
  world, search API, or models are not the ones it was asked of: ask it again there.
- **Deep research holds a quote to whole words of its page.** "31" no longer quotes a page that says
  2031, nor "30" one that says -30 or 30%, so a fact settled on such a quote no longer settles. A
  run that a budget stopped asks for no grouping, and says the budget stopped it. A cell named
  twice, a question with no subject or no cell, and a run of no steps are refused.
- **Deep research counts corroborating sites by registrable domain.** Two pages on different
  subdomains of one site are one source, so a fact that rested on those two pages alone stays
  unsettled.
- **Every credential store treats an empty value as none**: an empty variable, in the environment or
  a `.env` file, an empty file, and an empty cloud secret each raise `Unresolved`, and the
  environment's names the variable.
- **Deep research groups contested values during the run.** `reconcile.py`, which judged and grouped
  the claims of a saved report, is gone: set `reconcile: gpt-6-luna` in the deployment. Each claim is judged as
  it is read, and when the search ends the spellings of each value still contested are grouped. A
  grouping the model changes at every round leaves the spellings apart, where the old command
  settled on the last one. Each claim in a report says which value it counts for, as `counted`.
- **Both examples serve a home page at `/`.** The firm's shows what waits, what failed, what is
  owed, and where each invoice stands, and it serves a page for each invoice and one where an approver
  decides; deep research's shows each question with its answers, and serves a form to ask one, a page for
  each question, and one that compares the subjects asked for the same facts. Its report gains
  `cost`, the dollars the run's model calls reported. A person needs the verbs the page reads: in a
  deployment file of your own for the firm, give one who signs in as an `operator` the role
  `auditor` too, as `deploy/local.yaml` does for `ops`.

## 2026-11-29, since `1b03450`

Most of these were found by holding the proofs and models in `formal/` to the code. Where an entry
says that an unfinished run fails on replay, finish such a run under `1b03450`. The replacement for a
run already failed by a key's refusal takes the corrected name, once the effects of the first are
reconciled.

### Keys

- **A scope may not open with `refusal` or `gated`.** A race branch stores its records under those
  tags, so a step inside such a scope could read a record as its result and never run. `Scoped` and
  `keys.frame.scope_prefix` refuse one with `RecordFrame`, a `CompositionRefused`. Rename the scope.
  An unfinished run that entered one fails on replay.
- **`scope_prefix` refuses an atom that opens with an op's arm** (`sleep`, `event`, `ledger`, and the
  others of `ARM_TAGS` but `gather` and `race`), with `ArmFrame`, a `CompositionRefused`:
  `split_frames` read such a frame as part of the op's own key. `Scoped` already refused every arm,
  so this reaches a caller of `api.qualified_event_name` whose frame is a `Key` opening with an arm,
  and one that composes frames itself.
- **A ledger op refuses an `event_id` that carries an occurrence** (`row#2`), with
  `NumberedLedgerId`, a `CompositionRefused`: the walk numbers repeated ops itself, so two reads of
  `row#2` shared one key on the recorder. Give the row a coordinate that says which one it is. An
  unfinished run that placed such an op fails on replay.

### Gather and race

- **A barrier that gives up on its branches raises `IncompleteJoin`.** When the loop collecting a
  gather's or race's branches raises, the barrier now stops every branch under it at its next op
  admission and waits up to `handlers.base.ABANDONED_JOIN_SECONDS` (30) for the ones still
  running. If one is still running then, it raises `IncompleteJoin`, a `BaseException` that
  neither engine's worker records, so the claim expires and the next attempt replays. Run each
  `work_batch` in a worker process through `engines.exit_on_incomplete_join`, which ends the
  process (status `INCOMPLETE_JOIN_EXIT`, 75), since only that stops the branch threads. A process
  that embeds a worker without it gets `IncompleteJoin` raised to it, and must keep the engine
  open while the branches it gave up on still run: a SQLite connection closed under a running branch
  can crash the process.
- **A race that raises keeps its branches' spend.** When a race's round raises after its branches have
  ended, a failed save of its choice among the causes, their meters now fold into the run's, as a
  gather's did, so a layer that catches the error and goes on cannot spend that part of the ceiling
  again. An unfinished run under `Feature.BUDGET_SHARES`, as one spawned under `1b03450` is, folds that
  spend on replay too, and can reach its ceiling earlier. A run from before that feature replays as it
  was written, and a round that ended in `IncompleteJoin` folds nothing.
- **A race fails when a saved winner does not replay to a value.** If a worker died after the choice
  was saved and before the endings were, and a winner did not reach its value on the next attempt,
  the race answered with fewer winners than its choice. It now fails with `choice.WinnerLost`, an
  `EndingLost` and so `Unretryable`. An error that a retry may clear fails the attempt first, as
  before. An unfinished run in that state fails on replay.
- **`choice.decide` takes no batch successes when the earlier ones exceed `want`.** It took some, by
  a negative slice. No race reached the case, since a race stops reading once its choice is saved;
  only a direct caller could.

### Budget and config

- **A spend that is not finite trips its ceiling, and so does any spend under a ceiling that is
  NaN.** `meter >= ceiling` is false at a NaN, so one NaN cost left a run with no ceiling.
  `MeasuredBudget`, a branch's share, and `CostBudget` now compare by `cost.under`. An unfinished run
  with such a spend, an overall `MeasuredBudget`, and a metered domain is stopped at its next model
  step, a recorded one included: it parks under `on_exhaust="park"`, and a branch, or a run under
  `"fail"`, is refused with `BudgetRefused`. A grant cannot bring a spend that is not finite under a
  ceiling.
- **A config holds text as JSON reads it back**: two surrogates become the one character they
  encode, in nested values and in a `SecretRef`'s fields as well. `union` took the two spellings for
  each other and kept the last part's, and a replay read the character where the first run held the
  two. No digest changes, since both spellings have one JSON encoding. An unfinished run whose steps
  depend on the text as Python held it, its length for one, can differ on replay.
### Examples

- **The agent firm fails a settlement whose undo the ERP rejects with `saga.UndoRejected`**, a
  `RuntimeError` that is `Unretryable`, where each retry replayed the rejection. An unfinished run that
  recorded one fails with no further retry. The posting's generation stays open for a person to close.
- **The agent firm retires a refused memo's key, and answers by what the key names.** A post that an
  expired attempt sent could otherwise land under the key after the run had ended compensated. The
  retire is a step of its own (`retire-refused-memo`) that expects the memo (`Retire.expects`):

  | the key names                     | the refused memo                                             |
  |-----------------------------------|--------------------------------------------------------------|
  | nothing                           | stays rejected                                               |
  | the memo, standing                | has landed, and the remaining legs run                       |
  | a reversed memo, or another entry | stops the run with `ar.MemoInDoubt`, which no retry follows; |
  |                                   | a discount whose memo was reversed is rejected instead       |

  An ERP adapter that answers `Retire` posts a draft of the expected memo, refuses an entry that
  reads as another, and leaves a draft of that one a draft. A draft edited between the comparison and
  its post is posted, and then refused. An unfinished run that recorded a refused memo asks the new
  step on replay, and can go on to complete.

## 2026-11-22, since `35d3091`

### Budget

- **One budget driver: `DurableHandler(budget=)`.** `budget.BudgetPolicy`, `budget.as_policy`
  and `refuse_two_drivers` are gone, with `GateState.meter`. The handler checks a
  `MeasuredBudget` before each metered model `Step` reaches its domain, after every op layer, so
  a layer cannot step around it; ops that call no model are free. To migrate, drop the
  `BudgetPolicy` from your gate and pass the same `MeasuredBudget` as `budget=`.
- **Gather and race branches share the budget.** Each branch holds an equal part of what its
  parent has left (`govern.Share`), and a refused gather's spend counts in the parent's meter.
  New runs record this as `Feature.BUDGET_SHARES`.

### Governance

- **A ruling's answers reach only the policies that asked.** An answer keyed under a policy whose
  ask was not in the park is dropped, so an approval can no longer carry an unasked grant. New
  runs record this as `Feature.ROUTED_ANSWERS`.
- **One authority form: `permission.mandate`.** Who may rule a ledger row, up to how much, with
  the ask and ruling rows it writes (`announced`, `ruled`), and `bindings`, which reads what a
  park binds from its run's rows; for a fork's park, pass its base's rows and then its own. The
  agent firm's `resolve.approval` is gone; build a `mandate` or a `MandateConfig` instead.
- **Governance as data.** `permission.Governance(gate, policies)` holds `MandateConfig` and
  `PositiveConfig` policies, each callable as the policy it describes. Pass it as
  `DurableHandler(governance=, gate_run=)` and the handler builds the gate;
  `requires={"approve-write-off": "write-off"}` refuses, as `Ungoverned`, a task whose gate, its
  own or its root's, holds no policy of that name over that kind of row.
- **A gate absorbs at most `max_passes` rulings.** A gate still parked after `max_passes` rulings
  is refused there, as `formal/quint/govern_park.qnt` refuses at `MAX_PASSES`, rather than
  parking once more and absorbing a ruling past its limit.
- **A run's gate runs after every op layer.** The gate the handler builds from `governance=`
  is no longer one of its `op_layers`: the handler runs it on each op the layers forward, once
  the op is placed. A layer can no longer answer the gate's ask or rewrite an op the gate
  passed, and what the gate yields reaches the handler directly. An op a layer injects is gated
  under its own name. If you relied on a layer seeing the gate's ask rows or awaits, read them
  from the ledger instead.
- **A retried op is asked once.** The gate counts an op's occurrence by its placement in the
  walk, so a layer that forwards the op again (`retry`) is asked under the name it was first
  asked under.
- **An await a layer yields waits on its own name.** Inside a substrate park such as a
  `depth-grant`, an await a layer injected used to wait on the park's occurrence-qualified name.
- **A spawned child is governed by its parent's gate.** The handler pins its governance in each
  child's spawn params (`ops.GOVERNANCE_PARAM`), and the child builds the same gate.
- **A run records its governance when it is admitted.** The `governed` checkpoint opens every new
  run's tape: the gate and the run its asks are filed under, or `null` for an ungoverned run. The
  run is governed by that record on resume and in a fork of it, whatever its registration says
  later. New runs record this as `Feature.RECORDED_GOVERNANCE`. If a test pins a whole tape,
  expect `governed` first; the Step-only projection (`checkpoints.is_step_checkpoint`) leaves it
  out.
- **A child is governed by its spawner's pin, however it is registered.** The handler reads
  the pin from the params the store holds, so a task body that builds its handler without
  `params=` still runs under it. A gather or race branch spawns under its parent's record.
- **A respawn's successor keeps only what the substrate wrote.** A substrate param a workflow
  puts in a `Respawn`'s params is dropped: the successor answers the parent its predecessor's
  stored params name and is pinned by its predecessor's record.
- **A store holds a root scope over every run it admits.** `set_root(governance, by=)` on
  `SqliteApp` and `AbsurdEngine` appends the next revision to the store's append-only
  `root_scope` table (an Alembic migration on Postgres: run `alembic upgrade head`), and
  `root()` reads the one in force. Each task the engine inserts carries that revision and a copy
  of its governance in `ops.ROOT_PARAM`, `null` for none, and its gate holds the root's policies
  beside its own (`permission.conjoined`). The root's policies ask, and are answered, in the
  root's scope: the root's `approve-write-off` is `root:approve-write-off`, so the root and a run
  may each hold a policy of one name under rulers of their own. A
  respawn's successor and a child take the root in force at their insert; a fork takes its
  base's. New runs record this as `Feature.ROOT_SCOPE`, and one whose params lack the stamp is
  refused as `Unrooted`, a fork task included. A task is stamped with the root in force when it
  is inserted: the read and the insert are one transaction on either engine, and on Postgres
  `set_root` waits for the admissions under way. `AbsurdEngine.spawn` takes `queue=` and
  `retry_strategy=`, and stamps a task with the root of the queue it lands on. Enqueue through
  it rather than the SDK's `Absurd.spawn`, whose tasks carry no stamp. The `governed` record
  holds the run its gate's asks are written under whenever a root or its own governance
  governs it: `RecordedGovernance.governance` is `null` for a run its root alone governs.
- **A `Governance` holds at least one policy.** `Governance(policies=())` is a validation error;
  write `null` for no governance. A policy's name is one key segment (`keys.Name`), so it holds
  no `:` or other key delimiter.
- **A store takes a ruling only from a ruler its root registers.** Where a store holds a root,
  `emit_event` on `SqliteApp` and `AbsurdEngine` (and so `parked.answer`) refuses a ruling by
  someone no ruler table of the root in force names, as `permission.Unregistered`, and the park
  stays waiting. The register is the root at the emit, so a ruler a later revision drops is
  refused on a run spawned before it. A root whose policies hold no ruler table registers no one.
  A ruling a task emits from inside a run, as a fork's hypothetical one, is not checked. On
  SQLite the read and the write are one transaction; on Postgres a revision appended between
  them applies from the next ruling.
- **An approval can be revoked until the gate checks it, before its op runs.**
  `parked.revoke(app, park, by=, reason=)` emits the revocation of a gate park you read: a ruling
  under the new reserved tag `revoke:`, with the park's own coordinates (`govern.revocation_of`),
  so on a store with a root only a ruler the root registers can revoke. Before an op the gate let
  through after parking runs, the gate waits on that event with the deadline `ops.ON_RECORD`, once
  for each park it was answered at, and refuses an op whose approval is revoked as
  `govern.Revoked`, with the revoker's reason. The wait is the engine's own bounded wait, so it is
  recorded. A gather branch answers it at once; outside a gather the engine answers it on the
  next claim, so a revocation must be on record by then. The first emit stands, so a revocation cannot
  be undone: to approve again, ask again. New runs record this as `Feature.REVOCATION`;
  `govern(revocable=True)` turns it on, which `Governance.layer` does.
- **A fork's tail answers a wait whose deadline is `ops.ON_RECORD`.** That wait asks only what is
  on record now, so its answer does not depend on when the fork runs. Any other deadline in a
  fork's tail is refused as `ForkedDeadline`, as before. A fork replays its base's record of a
  bounded wait in its prefix, and keeps its own in its tail, gather branches included.
- **An ask a ruling leaves unanswered waits for its own ruler.** A ruling on a combined park that
  answers some of its asks files those answers, and the gate parks again for the rest, each pass
  one of the gate's `max_passes`. Two rulers, as the root's and the run's, approve one op
  independently. New runs record this as `Feature.PENDING_ASKS`; in a run spawned before it, an
  unanswered ask that binds an effect is `Unbound`, as it was.

### Handler

- **A bounded wait runs inside a gather branch.** `await_until` there was refused; it now answers
  as it does in the workflow, on both engines. A branch answers from its own record, a stored
  event or a deadline already past at once; a wait its own deadline woke, or one still open, parks
  with the event and the deadline, and the barrier makes the engine's wait for it, re-arming first
  the wait whose deadline woke the claim. A round whose parked branches are all decided at the
  barrier reparks once, a quarter second ahead. Nothing to change; a gather that worked around the
  refusal can now wait in its branches.
- **An engine ctx may answer `deadline_woke()`:** the stored name of the event whose wait's
  deadline woke this claim, or `None`. Both engines' ctxs do. A ctx of your own that lacks it runs
  as before, without the barrier's ordering.
- **Absurd's raw SDK ctx reparks.** A task body that hands the SDK's ctx straight to the handler
  gets `repark` from the adapter, so a gather's wake race spends no attempt there either.
- **`DurableHandler(params=)` and `run_fork(params=)` are gone.** The handler reads what a run
  was spawned with from the params its store holds (`ctx.recorded_params()`): its spawn depth,
  its chain's carried spend, its features and its spawner's pin. A task body that forgot to pass
  its params ran with no depth limit and a chain that re-armed its ceiling; neither can happen
  now. Drop the argument. A fork runs at its own task's depth, under its base's features and pin,
  from the spend its base's chain carried. A chain generation or a fork spawned under an earlier
  release, whose task body did not pass its params, resumes with that carried spend and can be
  refused at a model call its record holds: finish such runs before upgrading.

### Contexts

- **A task ctx answers `recorded_params()`**: the params its task was spawned with, as the store
  holds them. The handler reads a run's features and its spawner's pin from them. A ctx you wrote
  adds the method: an engine's reads its task's stored params, a wrapper delegates, and an
  in-process one answers `cost.marked({})`.

### Engines

- **Absurd 0.5.1.** The vendored schema and `absurd-sdk` move to 0.5.1, whose claim no longer
  scans every historical task for cancellation policies. Migrate a database on the Absurd engine
  with `scripts/setup_absurd.sh`, which now applies the vendored migrations one release at a time,
  so a database on 0.4.0 reaches 0.5.1 too.
- **The SQLite engine reads a stored JSON value back as Absurd's `jsonb` keeps it**: a
  checkpoint, an event payload, a task's params, its result and a ledger row come back with an
  object's keys in jsonb's order (shorter first, then by their UTF-8 bytes), the zero's sign
  dropped, and a number with no fraction digits (`1e+16`, `1.5e+3`) an integer, so a replay hands
  a workflow the same value on either engine. Within the claim that wrote it, a step's value, a
  settled value after its first read and a ledger append come back as they were handed, as the
  SDK's cache and the Postgres ledger return them. `engines.sqlite.read_json` is the reader. A
  run a SQLite store holds from an earlier release can replay a value it was handed in another
  form, so finish such a run under the release that spawned it.
- **The Absurd park reader leaves out a wait whose deadline has passed**, as the SQLite reader
  does: its next claim answers `Expired` whatever is emitted, so `parked()` stops offering it to
  answer before that claim runs.
- **A failed SQLite task's text is the traceback that raised it**, as Absurd's is: the engine
  keeps the SDK's record of a failed run (`name`, `message`, `traceback`) as JSON in
  `tasks.failure`, and its claim sweep writes Absurd's `$ClaimTimeout` record. A row an earlier
  release wrote, holding the error's `repr`, reads as before. `engines.read_failure` reads the
  record on either engine; it replaces `absurd.sdk_failure`.
- **A sleep through a SQLite task context wakes at the time its first call named**, as the SDK's
  `sleep_until` does: the wake time is recorded under the sleep's name as ISO text, an aware time
  with its offset as the SDK writes it and a naive one resolved in local time, and a replay sleeps
  to it, so a wake time computed afresh on each replay no longer moves. A gather branch compares
  the time it is handed with the clock, and its barrier records the wake it parks on, on either
  engine. Viewing a run reads the recorded wake and writes nothing.
- **A SQLite ctx built outside a claim writes no checkpoint into a task that failed or was
  cancelled**, as Absurd's checkpoint write refuses both. It raises `sqlite.ClaimLost`, which now
  carries `task_id`, `attempt` (`None` for a write from outside a claim) and `name`.
- **A SQLite claim holds its task for 120 seconds, as an Absurd claim does** (30 before), so a
  long step with no checkpoint is not reclaimed sooner on SQLite. Both engines read
  `engines.CLAIM_TIMEOUT_SECONDS`, Absurd's name: `sqlite.CLAIM_LEASE_SECONDS` is now
  `sqlite.CLAIM_TIMEOUT_SECONDS`, and an override sets that name. A task whose claim expires on
  its last attempt fails with Absurd's text, `worker did not finish task within claim interval`.
- **A bounded wait whose deadline has passed parks on SQLite, as on Absurd.** It answers
  `Expired` on the next claim instead of the one that asked, so an event emitted in between finds
  it expired and wakes nobody; a revocation emitted after the gate's check is too late on both.
- **A deployed Absurd worker runs gather branches concurrently.** The handler adapts a raw SDK
  ctx to `ConcurrentAbsurdCtx`, as it adapted one to `SdkCtx` before, so a branch may await an
  event, a race's branches overlap and a hedge's second attempt starts, as on SQLite. A task body
  that wrapped the ctx in `ConcurrentAbsurdCtx` itself may stop; one that wants branches in index
  order wraps it in `SdkCtx`, which is now `ConcurrentAbsurdCtx` declining concurrency, so a
  branch under it may wait on an event too. Every adapter over one claim writes under that
  claim's lock, and `ConcurrentAbsurdCtx(ctx, write_lock=)` refuses any other lock.

### Examples

- **`examples.agent_firm` is `examples.agentfirm`.** Rename the import.

### Known limitations

- **A ruling a task emits from inside a run is not checked against the root's register.** It
  reaches any park on its queue by name. Checking it needs a fork's hypothetical ruling kept to
  its own lineage first.
- **A gate refused at its pass bound names no pending policy.** The refusal says how many
  rulings it absorbed.
- **The agent firm's denial adapters match a policy by its bare name**, so a denial by the root's
  policy of that name fails the run as `Refused` rather than being answered as a denial.
- **What the SQLite engine still does apart from Absurd:**
  - it stores JSON that Postgres refuses (`NaN`, `Infinity`, a NUL escape, a lone surrogate,
    numbers outside `numeric`'s range), so a step returning one replays on SQLite and fails on
    Absurd;
  - after a task is cancelled mid-claim, `peek_event` of a delivered event answers on SQLite,
    where Absurd raises `CancelledTask`;
  - a direct ctx call that reuses one name, for two sleeps or for a sleep and a step, shares one
    checkpoint on SQLite, where the SDK counts occurrences. The handler names each apart.
- **An artifact's content digest is taken of the value its step hands back**: the live value on
  the attempt that ran it and the store's jsonb form on a later claim. So a value jsonb reshapes
  gets a second artifact on replay, on either engine.
- **A fork re-sleeps in a part of its run that has already elapsed.** It records a fresh delay
  for a prefix sleep whose wake time moved, on either engine.
