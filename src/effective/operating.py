"""The operating verbs: what a person or a route does to a store's runs, as functions over the
store, and the `effective` command line that renders each.

A verb is a function of a store's location (`effective.runread.Location`: a SQLite file's path, or
a URL as `effective.engines.open` takes it) that returns records. The command line and a webhook's
route call these functions directly. A workflow calls one only through a checkpointed tool: called
directly, a live read would answer again at each replay with whatever the store holds then. Each
record is a pydantic model, and its `kind` field identifies it in a mixed stream. Each verb is
declared once, as a `Verb` in the registry, `effective.nouns.verbs`, which every surface that
offers the verbs reads: the command line's groups are built from it (`entries`). This table is
theirs, and `told` is `effective.storyread`'s:

| command                           | function          | reads from `-`   | records           |
|-----------------------------------|-------------------|------------------|-------------------|
| `run list [--state] [--workflow]` | `runs`            |                  | `run`             |
| `run show TASK`                   | `run`             |                  | `run`             |
| `run history TASK`                | `history`         |                  | `checkpoint`      |
| `run graph TASK|- [--view]...`    | `run_graph`       | `run`            | `graph`, `node`,  |
|                                   |                   |                  | `edge`,           |
|                                   |                   |                  | `diagnostic`      |
| `run story TASK [--view]`         | `told`            |                  | `story`,          |
|                                   |                   |                  | `story-step`      |
| `run compare [-] [--config]...`   | `compare`         | `run`            | `compared`,       |
|                                   |                   |                  | `diagnostic`      |
| `run cancel TASK`                 | `cancel`          |                  | `run`             |
| `run start WORKFLOW|-`            | `start_runs`      | `run-request`    | `run`             |
| `approval list [--policy]`        | `approvals`       |                  | `approval`        |
| `approval approve - --by`         | `decide`          | `approval`       | `decision`        |
| `approval reject - --by`          | `decide`          | `approval`       | `decision`        |
| `approval revoke - --by --reason` | `revoke`          | `approval`       | `revocation`      |
| `event send NAME [--payload]`     | `send`            |                  | `event`           |
| `ledger show RUN [--kind]`        | `ledger_rows`     |                  | `ledger-row`      |
| `policy list`, `policy show NAME` | `policies`        |                  | `policy`          |
| `policy history`                  | `policy_history`  |                  | `policy-revision` |
| `policy set FILE --by`            | `set_policy`      | governance JSON  | `policy-revision` |
| `budget show`                     | `budget_requests` |                  | `budget-request`  |
| `budget grant - --by --add-...`   | `grant`           | `budget-request` | `grant`           |
| `queue show`                      | `queues`          |                  | `queue`           |
| `store init`                      | `store_init`      |                  | `store`           |
| `workflow list`                   | `workflows`       |                  | `workflow`        |
| `workflow show NAME`              | `workflows`       |                  | `workflow`        |
| `worker start [--until-empty]`    | `work`            |                  | `worker`          |

`run start`, `run story`, `workflow list|show`, and `worker start` act on a system's workflows, so
`effective` has none of them: a system's command line mounts `effective.nouns.commands(register)`,
where `register` registers its workflows on an engine, and gains them.

The command line speaks the operator's words where the code keeps its own: a run the engine calls
parked is `waiting`, the root's governance is the store's `policy`, and a run's tape is its
`history`. Every command but `workflow list` and `workflow show`, which read the system's
registration, takes `--store` and `--queue`, a queue being one part of a store's runs on either
engine. Each writes its records as `effective.command.run` chooses by the stream, or as `--format`
names. The approval commands read approval records from standard input (`-`), as `approval list`
writes them, or name one run by its task id or by the system's key for it, its run id. So
`effective approval list | jq -c ... | effective approval approve - --by controller` decides the
approvals a filter keeps. A system that mounts the verbs may describe its requests and its runs in
its own terms (`describe`), and each approval's and each run's record carries that summary.
Each decision's record says whether it took effect: when two approvers read one approval at once,
the decision delivered first stands. A decision, a grant, or an event makes a waiting run ready,
and the run moves on when a worker next claims it. A cancel changes the run's state at once; an
attempt that is running finds it cancelled at its next checkpoint."""

import signal
import sys
import threading
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime
from functools import partial
from pathlib import Path
from types import FunctionType, MappingProxyType
from typing import Annotated, Any, Literal, LiteralString, Self, assert_never
from uuid import UUID

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    TypeAdapter,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError, to_jsonable_python

from effective import config as cfg
from effective import engines, runread
from effective.budget import BUDGET_GRANT, CHAIN_GRANT, DEPTH_GRANT, ROUND_GRANT, Grant
from effective.cli import (
    COMMAND_NAME,
    CommandDeclaredTwice,
    Entry,
    command,
    group,
)
from effective.command import Format, Refusal, Said
from effective.counterfactual import fork_unscoped
from effective.decision import decision_schema, load_answer
from effective.engines import absurd_install
from effective.engines.absurd import AbsurdEngine
from effective.engines.absurd_install import (
    StoreNotSetUp,
)
from effective.engines.sqlite import SqliteApp, UnqueuedStore
from effective.govern import NoGatePark
from effective.graph.view import (
    PARKED,
    Edge,
    Node,
    RunGraph,
    fold_cycles,
    from_keys,
    project,
    regroup,
)
from effective.keys import AuthorityTag, Index, Key, Run, Segment
from effective.keys.frame import split_frames
from effective.keys.grammar import KeySyntaxError
from effective.ledgerread import StoredRow
from effective.markdown import plain
from effective.ops import CONFIG_PARAM, ROOT_PARAM, SUBSTRATE_PARAMS
from effective.parked import ParkedTask, answer, pending_key, revoke_at
from effective.permission import (
    REQUESTED,
    UNPINNED,
    Governance,
    Governing,
    Place,
    PolicyConfig,
    RootRevision,
    Unpinned,
    Unregistered,
    forked_by,
    park_place,
    request_place,
    rooted,
)
from effective.postgres import redacted
from effective.runread import Location, StoreNotFound, UnreadableLocation
from effective.runs import RunState, RunStatus
from effective.tape import unmeasured_steps
from effective.telemetry import NotASpanFile, SpanSource, SpansUnread, span_measurements

type State = Literal["ready", "running", "waiting", "completed", "failed", "cancelled"]
"""A run's state in the operator's words: a run the engine calls parked is waiting."""

_STATES: dict[RunState, State] = {
    RunState.READY: "ready",
    RunState.RUNNING: "running",
    RunState.PARKED: "waiting",
    RunState.COMPLETED: "completed",
    RunState.FAILED: "failed",
    RunState.CANCELLED: "cancelled",
}

UNFINISHED: frozenset[State] = frozenset(said for state, said in _STATES.items() if state.live)
"""The states of a run with more to come."""


type Axis = Literal["dollars", "depth", "generations", "rounds"]
"""A budget's axis: the measured dollars, or a structural ceiling."""


class RunRecord(BaseModel):
    """One run: its workflow, its state, what it waits on or failed of, and what it was admitted
    under."""

    kind: Literal["run"] = "run"
    task_id: UUID
    queue: str
    """The queue the run is on, which a verb acting on the record must name."""
    workflow: str
    summary: str | None = None
    """What the run is about, in the words of the system that runs the workflow, when it describes
    its runs: plain text derived from the run's params when the runs are listed, and kept nowhere
    in the store."""
    state: State
    waiting_on: str | None = None
    failure: str | None = None
    run_id: str
    """The ledger's id for the run, which is the task id unless its params name one."""
    config: str | None = None
    """The digest of the config the run was spawned with, if it carries one."""
    policy_revision: int | None = None
    """The revision of the queue's policies in force when the run was admitted, if any."""


class CheckpointRecord(BaseModel):
    """One committed checkpoint of a run's history, in order."""

    kind: Literal["checkpoint"] = "checkpoint"
    task_id: UUID
    key: str
    state: Any


class GraphRecord(BaseModel):
    """A graph of runs' own fields (`effective.graph.view.RunGraph`): its id, whether it has
    cycles, and what its view dropped or hid. Its nodes and edges follow as records of their own,
    so the graph this record holds has none."""

    kind: Literal["graph"] = "graph"
    task_ids: tuple[UUID, ...]
    graph: RunGraph


class Member(BaseModel):
    """One execution a node stands for: the run's task id and its key there, as `run history`
    names a checkpoint, or the await a parked run waits on."""

    task_id: UUID
    key: str


class NodeRecord(BaseModel):
    """One node of a graph of runs (`effective.graph.view.Node`): an op the runs recorded, or the
    await one is parked on, or under a folded view the ops one node stands for. `task_ids` names
    the runs the graph was drawn from, one for a single run's graph, and `members` each execution
    the node stands for with the run it ran in."""

    kind: Literal["node"] = "node"
    task_ids: tuple[UUID, ...]
    node: Node
    members: tuple[Member, ...]


class EdgeRecord(BaseModel):
    """One edge of a run's graph (`effective.graph.view.Edge`): the order two nodes committed in,
    which between concurrent branches records the race rather than a dependency, and, last, the
    edge into the await a parked run waits on."""

    kind: Literal["edge"] = "edge"
    task_ids: tuple[UUID, ...]
    edge: Edge


class DiagnosticRecord(BaseModel):
    """What joining a run's tape with its spans left apart.

    | finding      | `where`             | means                                                 |
    |--------------|---------------------|-------------------------------------------------------|
    | `unmeasured` | a step's key        | a model or tool call ran with no span: unmetered, or  |
    |              |                     | its span carries another key                          |
    | `unplaced`   | a span's key        | a span of this run names a step the tape does not     |
    |              |                     | hold                                                  |
    | `unread`     | the span source     | the run's spans could not be read, so each of its     |
    |              |                     | nodes is unmeasured; a deployment's source is named   |
    |              |                     | by its kind, and its failure by the error's type      |
    """

    kind: Literal["diagnostic"] = "diagnostic"
    task_ids: tuple[UUID, ...]
    """The task ids of every run the finding is about."""
    finding: Literal["unmeasured", "unplaced", "unread"]
    where: str
    why: str


class PhaseRecord(BaseModel):
    """The task ids of the runs that reached one phase, of those waiting in it now, and of those
    that failed after the last op they recorded in it."""

    reached: tuple[UUID, ...] = ()
    waiting: tuple[UUID, ...] = ()
    failed: tuple[UUID, ...] = ()


class PhaseCounts(BaseModel):
    """Several runs in the phases of one view (`phase_counts`), by the phase's name."""

    phases: dict[str, PhaseRecord]
    outside: dict[UUID, str]
    """Each run the view could not draw, with its reason: it is counted in no phase."""


type GraphView = Literal["unrolled", "cycles", "projected"]
"""How a run's graph is drawn: each recorded op and the await a parked run waits on
(`unrolled`), the program's loops folded into one node each (`cycles`, by the roles the keys
declare), or folded by the tape's own coordinates (`projected`)."""

type View = Callable[[RunGraph], RunGraph]
"""A system's view of a run's graph: a function of the run's unrolled graph, such as the phases a
person names, built from `restrict` and `regroup`. A system names its views when it mounts the
operating verbs (`System(views=)`), and `run graph --view NAME` draws a
run in one. A view names a node for what it holds, such as a phase, so that a step the run records
later joins a node or opens one: a link to a phase names it (`effective.graph.selection`)."""


def _unrolled(graph: RunGraph) -> RunGraph:
    return graph


VIEWS: Mapping[GraphView, View] = MappingProxyType(
    {"unrolled": _unrolled, "cycles": fold_cycles, "projected": project}
)
"""Effective's views by name, which it draws for every system."""


class OutsideView(ValueError):
    """A run a system's view cannot describe, such as a run of another workflow than the one its
    phases name. The view raises it with the reason, and `run graph` refuses the run with that
    reason in place of drawing it wrongly."""

    def __init__(self, why: str) -> None:
        super().__init__(why)
        self.why = why

    def __str__(self) -> str:
        return self.why


class ViewNamedTwice(ValueError):
    """A system named a view of its own as one of effective's: the name would draw one of the two
    and hide the other."""

    def __init__(self, names: tuple[str, ...]) -> None:
        super().__init__(names)
        self.names = names

    def __str__(self) -> str:
        return f"effective draws {', '.join(self.names)}: name the system's view another way"


def all_views(views: Mapping[str, View]) -> Mapping[str, View]:
    """The views table: effective's views and a system's `views`, by name; `ViewNamedTwice` when
    the system names a view as one of effective's."""
    if taken := tuple(name for name in views if name in VIEWS):
        raise ViewNamedTwice(taken)
    return MappingProxyType({**VIEWS, **views})


class ApprovalRecord(BaseModel):
    """A run waiting on a person's decision: the request, each policy's terms, and the effect each
    policy's decision binds."""

    kind: Literal["approval"] = "approval"
    task_id: UUID
    queue: str
    """The queue the waiting run is on, which a verb acting on the record must name."""
    workflow: str
    summary: str | None = None
    """What is asked, in the words of the system that runs the workflow, when it describes its
    requests: plain text derived from the recorded approval when the approvals are listed, and kept
    nowhere in the store."""
    run_id: str | None
    """The ledger run that holds the request, or `None` for a ledger that names no run; a fork
    waiting on a request it inherited names its base's run."""
    event: str
    """The park's wake event, which a decision answers."""
    request: str
    detail: list[dict[str, Any]]
    binds: dict[str, str]
    """The digest of the effect each policy's recorded request binds, which a decision on it
    approves. An older record may lack a policy whose request bound nothing."""
    since: datetime | None = None
    """When the run began to wait; `None` on a SQLite store, which records no such time."""

    @property
    def asks(self) -> str:
        """The request with its task, since a fork shares its base's run."""
        return plain(t"{self.request}, task {self.task_id}")


type Describe = Callable[[ApprovalRecord | RunStatus], str | None]
"""How a system says, in its own terms, what an approval asks for, from its request's terms, and
what a run is about, from its workflow and its params; `None` for one it has no words for. It is
called for every run listed, one an earlier release started among them, so it answers `None` for
params it does not know."""


class LedgerRecord(BaseModel):
    """One canonical ledger row of a run, as stored."""

    kind: Literal["ledger-row"] = "ledger-row"
    run_id: str
    row: dict[str, Any]


class PolicyRecord(BaseModel):
    """One policy the store holds over every run it admits to the queue, at the revision in force.
    Its `name` is the one a run's request binds under (`root:approve-write-off`), apart from a
    run's own policy of that name; its `config` is the policy as set."""

    kind: Literal["policy"] = "policy"
    name: str
    gate: str
    revision: int
    config: PolicyConfig


class PolicyRevisionRecord(RootRevision):
    """One revision of a queue's policies, whole: who set it, when, and every policy it holds."""

    kind: Literal["policy-revision"] = "policy-revision"


def _record(status: RunStatus, queue: str, describe: Describe | None = None) -> RunRecord:
    params = status.params or {}
    match params.get(CONFIG_PARAM):
        case {"digest": str(digest)}:
            pass
        case _:  # none carried, or params written by hand that name this key for something else
            digest = None
    root = params.get(ROOT_PARAM) or {}
    return RunRecord(
        task_id=status.task_id,
        queue=queue,
        workflow=status.task_name,
        summary=None if describe is None else describe(status),
        state=_STATES[status.state],
        waiting_on=status.waiting_on,
        failure=status.failure,
        run_id=status.run_id,
        config=digest,
        policy_revision=root.get("revision"),
    )


def runs(
    store: Location,
    *,
    queue: str = "default",
    state: State | None = None,
    workflow: str | None = None,
    config: str | None = None,
    describe: Describe | None = None,
) -> list[RunRecord]:
    """Every run in the store, newest first, narrowed to one state, one workflow, or the runs
    spawned under one config, by its digest; each of those summarized by `describe` when a
    system gives one."""
    return [
        record if describe is None else record.model_copy(update={"summary": describe(status)})
        for status in runread.runs(store, queue=queue)
        for record in (_record(status, queue),)
        if (state is None or record.state == state)
        and (workflow is None or record.workflow == workflow)
        and (config is None or record.config == config)
    ]


def run(
    store: Location, task_id: UUID, *, queue: str = "default", describe: Describe | None = None
) -> RunRecord | None:
    """One run, summarized by `describe` when a system gives one, or `None` for a task id the store
    does not hold."""
    status = runread.status(store, task_id, queue=queue)
    return None if status is None else _record(status, queue, describe)


def history(store: Location, task_id: UUID, *, queue: str = "default") -> list[CheckpointRecord]:
    """A run's committed checkpoints, in order, the engine's own included."""
    return [
        CheckpointRecord(task_id=task_id, key=checkpoint.key.display(), state=checkpoint.state)
        for checkpoint in runread.tape(store, task_id, queue=queue)
    ]


class OpensNoFiles(PermissionError):
    """A file named on a surface that opens none, as a server opens none of its own."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name

    def __str__(self) -> str:
        return (
            f"this surface opens no files, so it cannot read {self.name!r}; send its text instead"
        )


def _no_files(name: str) -> str:
    raise OpensNoFiles(name)


class RunsNotHeld(LookupError):
    """Task ids a graph was asked of that the store holds no run for."""

    def __init__(self, task_ids: tuple[UUID, ...]) -> None:
        super().__init__(task_ids)
        self.task_ids = task_ids

    def __str__(self) -> str:
        return f"the store holds no run {', '.join(map(str, self.task_ids))}"


class MixedWorkflows(ValueError):
    """Runs of several workflows asked for one graph: a key names a place in one workflow, so the
    same key in another is a different step."""

    def __init__(self, workflows: tuple[str, ...]) -> None:
        super().__init__(workflows)
        self.workflows = workflows

    def __str__(self) -> str:
        return f"the runs are of {', '.join(self.workflows)}: draw one workflow's runs at a time"


class OfAnotherQueue(ValueError):
    """Records of runs on queues other than the one a verb acts on: a task id names a run on its
    own queue, so a verb on another queue would find no such run, or another's policy."""

    def __init__(self, queues: tuple[str, ...], acting: str) -> None:
        super().__init__(queues, acting)
        self.queues = queues
        self.acting = acting

    def __str__(self) -> str:
        return (
            f"the records are of runs on {', '.join(self.queues)}, and this command acts on "
            f"{self.acting}: name the records' queue with --queue"
        )


def on_queue[R: (RunRecord, ApprovalRecord, BudgetRequest)](
    records: Sequence[R], queue: str
) -> list[R]:
    """`records`, each of a run on `queue`; a record of a run on another queue raises
    `OfAnotherQueue`."""
    if others := sorted({record.queue for record in records} - {queue}):
        raise OfAnotherQueue(tuple(others), queue)
    return list(records)


def run_graph(
    store: Location,
    task_ids: Sequence[UUID],
    *,
    queue: str = "default",
    view: GraphView | View = "unrolled",
    spans: SpanSource | None = None,
) -> list[GraphRecord | NodeRecord | EdgeRecord | DiagnosticRecord]:
    """The graph of the runs `task_ids` names, all of one workflow, as a graph record and its
    node and edge records:
    each run's recorded ops and the await it is parked on, in `view`, measured by its own spans,
    and then, for several runs, one graph whose nodes and edges sum theirs by key. The store is
    read once, so every run is drawn from one snapshot of its rows, less a wait whose deadline
    passes while they are read. The diagnostics of joining each
    run with the spans `spans` reads by its task id follow: a file its workers wrote, or a
    deployment's telemetry. Without `spans` no span is read and every node is
    unmeasured.

    Raises `RunsNotHeld` for a task id the store holds no run for, and `MixedWorkflows` for runs
    of more than one workflow."""
    task_ids = tuple(task_ids)
    with runread.opened(store, queue=queue) as reads:
        held = {status.task_id: status.task_name for status in reads.runs(task_ids)}
        if missing := tuple(task_id for task_id in task_ids if task_id not in held):
            raise RunsNotHeld(missing)
        if len(workflows := set(held.values())) > 1:
            raise MixedWorkflows(tuple(sorted(workflows)))
        stood = _stood_at(reads, task_ids)
    found = list[DiagnosticRecord]()
    drawing = view if callable(view) else VIEWS[view]
    drawn = [
        (task_id, drawing(_unrolled_of(task_id, *stood[task_id], spans, found)))
        for task_id in task_ids
    ]
    members: dict[str, list[Member]] = {}
    for task_id, graph in drawn:
        for node in graph.nodes:
            members.setdefault(node.key, []).extend(
                Member(task_id=task_id, key=key) for key in node.steps
            )
    shown = {*members, *(member.key for held in members.values() for member in held)}  # drawn
    joined = (
        drawn[0][1]
        if len(drawn) == 1
        else regroup(
            RunGraph(
                run_id="runs",  # a label the records do not carry: each names its `task_ids`
                nodes=tuple(node for _task_id, graph in drawn for node in graph.nodes),
                edges=tuple(edge for _task_id, graph in drawn for edge in graph.edges),
                hidden=tuple(
                    dict.fromkeys(key for _t, g in drawn for key in g.hidden if key not in shown)
                ),
            ),
            lambda key: key,
            dropped=(*(drawn[0][1].dropped if drawn else ()), "run"),
            unclaimed=_unclaimed(graph for _task_id, graph in drawn),
        )
    )
    return [
        GraphRecord(task_ids=task_ids, graph=replace(joined, nodes=(), edges=())),
        *(
            NodeRecord(task_ids=task_ids, node=node, members=tuple(members[node.key]))
            for node in joined.nodes
        ),
        *(EdgeRecord(task_ids=task_ids, edge=edge) for edge in joined.edges),
        *_merged(found),
    ]


def phase_counts(
    states: Mapping[UUID, RunState],
    keys: Mapping[UUID, Sequence[Key]],
    parks: Iterable[ParkedTask],
    *,
    view: View,
) -> PhaseCounts:
    """How the runs `states` gives stand in the phases `view` draws, such as a view made with
    `effective.graph.view.phased`: each phase's runs, and the runs the view refuses
    (`OutsideView`), each with its reason. `keys` and `parks` are the store's, as one
    `runread.opened` reads them, and may hold other runs. The phases come in the order they are
    met, which is not the order of the work, since a run may pass over one: a system that draws
    them gives its own order.

    | a run counts as | in the phase of                                                           |
    |-----------------|---------------------------------------------------------------------------|
    | reached         | each op on its tape, and the await it is parked on                        |
    | waiting         | the await it is parked on; in none when the view hides it, or when its    |
    |                 | deadline has passed and no worker has taken the run yet                   |
    | failed          | the last op on its tape that the view shows, since the op that failed is  |
    |                 | on no tape                                                                |

    A plain await leaves no op on a SQLite tape once it is answered, so a phase that holds nothing
    else is no longer reached there; an approval records its request and its decision on both
    engines."""
    pending = {park.task_id: pending_key(park) for park in parks}
    reached: dict[str, list[UUID]] = {}
    waiting: dict[str, list[UUID]] = defaultdict(list)
    failed: dict[str, list[UUID]] = defaultdict(list)
    outside: dict[UUID, str] = {}
    for task_id, state in states.items():
        tape = [key.display() for key in keys.get(task_id, ())]
        try:
            drawn = view(from_keys(str(task_id), tape, pending=pending.get(task_id)))
        except OutsideView as refused:
            outside[task_id] = str(refused)
            continue
        for node in drawn.nodes:
            reached.setdefault(node.key, []).append(task_id)
            if node.state == PARKED:
                waiting[node.key].append(task_id)
        if state == RunState.FAILED:
            shown = {key: node.key for node in drawn.nodes for key in node.steps}
            last = next((shown[key] for key in reversed(tape) if key in shown), None)
            if last is not None:
                failed[last].append(task_id)
    return PhaseCounts(
        phases={
            phase: PhaseRecord(
                reached=tuple(runs), waiting=tuple(waiting[phase]), failed=tuple(failed[phase])
            )
            for phase, runs in reached.items()
        },
        outside=outside,
    )


def _merged(found: list[DiagnosticRecord]) -> list[DiagnosticRecord]:
    """`found`, with the findings that say one thing of several runs (a span source every run's
    read failed on alike) said once, naming them all."""
    said: dict[tuple[str, str, str], DiagnosticRecord] = {}
    for finding in found:
        if (at := (finding.finding, finding.where, finding.why)) in said:
            first = said[at]
            said[at] = first.model_copy(update={"task_ids": (*first.task_ids, *finding.task_ids)})
        else:
            said[at] = finding
    return list(said.values())


def _unclaimed(graphs: Iterable[RunGraph]) -> tuple[str, ...] | None:
    """The keys the key map could not read in any of `graphs`, or `None` when none consulted it."""
    consulted = [graph.unclaimed for graph in graphs if graph.unclaimed is not None]
    if not consulted:
        return None
    return tuple(dict.fromkeys(key for keys in consulted for key in keys))


def _unread(
    task_id: UUID, spans: SpanSource, unread: SpansUnread | NotASpanFile
) -> DiagnosticRecord:
    """The diagnostic of spans `spans` could not read, or that are no span file, worded as the
    source discloses: a read's failure as the source words it, and spans that are no span file
    quoted only from a source that allows it."""
    match unread:
        case SpansUnread():
            why = str(unread)
        case NotASpanFile() if spans.quotes:
            why = str(unread)
        case NotASpanFile():
            why = type(unread).__name__
        case unreachable:
            assert_never(unreachable)
    return DiagnosticRecord(task_ids=(task_id,), finding="unread", where=spans.where, why=why)


type Stood = tuple[tuple[Key, ...], Key | None]
"""A run at one moment: the keys of its tape, and the key of the await it is parked on."""


def _stood_at(reads: runread.Reads, task_ids: Iterable[UUID]) -> dict[UUID, Stood]:
    """Each run `task_ids` names, as `reads` holds it."""
    asked = set(task_ids)
    pending = {park.task_id: pending_key(park) for park in reads.parks() if park.task_id in asked}
    return {
        task_id: (
            tuple(checkpoint.key for checkpoint in reads.tape(task_id)),
            pending.get(task_id),
        )
        for task_id in asked
    }


def _unrolled_of(
    task_id: UUID,
    tape: Sequence[Key],
    pending: Key | None,
    spans: SpanSource | None,
    found: list[DiagnosticRecord],
) -> RunGraph:
    """One run's unrolled graph, from its `tape` and the await `pending` names, measured by the
    spans `spans` reads of it; what the join leaves apart is added to `found`. A source that cannot
    be read, or holds no span file, leaves the run unmeasured and says so; one that read some of
    its places measures the run by them, and says what it could not read."""
    shown = {key.stored(): key.display() for key in tape}
    telemetry = None
    text = None
    if spans is not None:
        try:
            text = spans.read(str(task_id))
        except SpansUnread as unread:
            found.append(_unread(task_id, spans, unread))
            text = unread.partial or None  # what the source did read still measures the run
    if spans is not None and text is not None:
        try:
            measured = span_measurements(text, session_id=str(task_id), source=spans.where)
        except NotASpanFile as unread:
            found.append(_unread(task_id, spans, unread))
        else:
            telemetry = {shown.get(key, key): kept for key, kept in measured.items()}
            unmeasured = unmeasured_steps(shown.values(), telemetry)
            found += [
                DiagnosticRecord(
                    task_ids=(task_id,), finding="unmeasured", where=missed.where, why=missed.why
                )
                for missed in unmeasured.violations
            ]
            found += [
                DiagnosticRecord(
                    task_ids=(task_id,),
                    finding="unplaced",
                    where=key,
                    why="a span of this run names a step the tape does not hold",
                )
                for key in measured
                if key not in shown
            ]
    return from_keys(str(task_id), [*shown.values()], pending=pending, telemetry=telemetry)


class GroupMeasure(BaseModel):
    """One group's runs at one node of a workflow's graph: how many of them hold it, and the mean
    of what they spent there, over the runs whose spans measure each step the node stands for."""

    config: str
    """The digest of the config the group's runs were spawned under."""
    runs: int
    """How many of the group's runs hold the node."""
    of: int
    """How many runs the group holds."""
    cost: float | None
    """The mean dollars a run spent at the node, over the runs whose spans price it; `None`
    when none does."""
    duration_ns: float | None
    """The mean wall time a run spent at the node, over the runs whose spans time it; `None`
    when none does."""
    unmeasured: int
    """How many of the runs holding the node have a step there that no span times: a run whose
    spans time only some of the node's steps would enter the means at part of what it spent."""


class ComparedRecord(BaseModel):
    """One node of a workflow's graph, compared across groups of runs, each the runs of one
    config. A group whose runs never reach the node holds it in none of them."""

    kind: Literal["compared"] = "compared"
    workflow: str
    key: str
    groups: list[GroupMeasure]


class TooFewGroups(ValueError):
    """A comparison asked of fewer than two configs."""

    def __init__(self, configs: tuple[str, ...]) -> None:
        super().__init__(configs)
        self.configs = configs

    def __str__(self) -> str:
        return f"a comparison is of two configs or more, and {len(self.configs)} was named"


class RunsWithoutConfig(ValueError):
    """Runs named for a comparison by their configs that carry none."""

    def __init__(self, task_ids: tuple[UUID, ...]) -> None:
        super().__init__(task_ids)
        self.task_ids = task_ids

    def __str__(self) -> str:
        return f"runs {', '.join(map(str, self.task_ids))} carry no config to compare by"


class NoRunsOfConfig(LookupError):
    """A config named for a comparison that no run on the queue was spawned under."""

    def __init__(self, configs: tuple[str, ...]) -> None:
        super().__init__(configs)
        self.configs = configs

    def __str__(self) -> str:
        return f"no run on the queue was spawned under {', '.join(self.configs)}"


def compare(
    store: Location,
    configs: Sequence[str],
    *,
    queue: str = "default",
    spans: SpanSource | None = None,
    task_ids: Sequence[UUID] | None = None,
) -> list[ComparedRecord | DiagnosticRecord]:
    """The graph of one workflow's runs, node by node, compared across the runs of each config in
    `configs`: how many of each group's runs reach the node, and the mean cost and duration of
    those its spans `spans` measure. The runs are those on `queue`, or the runs `task_ids` names,
    each once; with `task_ids` and no `configs`, the configs are those the store records for
    those runs. Each run's graph has its loops folded and its run's own ids dropped (the `Index`
    and `Run` roles), so a step matches across runs; a step about another subject, such as another
    invoice, is another node. The diagnostics of joining each run with its spans follow, so a run
    left unmeasured is named, never read as free.

    The comparison reads one store, and describes the cost and structure of the runs it holds; it
    does not judge which config's outcomes are better. Runs that share state through the store,
    such as one ledger's books, ran under that shared state: a trial of each config on its own
    needs a store of its own, which this comparison does not read.

    Raises `TooFewGroups` for fewer than two configs, `RunsNotHeld` for a task id the store holds
    no run for, `RunsWithoutConfig` for a run named with no config to group it by,
    `NoRunsOfConfig` for a config with no run, and `MixedWorkflows` for runs of more than one
    workflow."""
    with runread.opened(store, queue=queue) as reads:
        held = {status.task_id: _record(status, queue) for status in reads.runs()}
        if task_ids is not None:
            if missing := tuple(task_id for task_id in task_ids if task_id not in held):
                raise RunsNotHeld(missing)
            held = {task_id: held[task_id] for task_id in task_ids}  # a task id named twice is one
            if not configs and (bare := tuple(i for i, one in held.items() if one.config is None)):
                raise RunsWithoutConfig(bare)
        named = tuple(
            dict.fromkeys(configs or (one.config for one in held.values() if one.config))
        )
        if len(named) < 2:
            raise TooFewGroups(named)
        grouped = {
            config: [one for one in held.values() if one.config == config] for config in named
        }
        if empty := tuple(config for config, group in grouped.items() if not group):
            raise NoRunsOfConfig(empty)
        if len(workflows := {one.workflow for each in grouped.values() for one in each}) > 1:
            raise MixedWorkflows(tuple(sorted(workflows)))
        (workflow,) = workflows
        stood = _stood_at(reads, [one.task_id for each in grouped.values() for one in each])
    found = list[DiagnosticRecord]()
    nodes: dict[str, dict[str, list[Node]]] = {}
    for config, each in grouped.items():
        for one in each:
            unrolled = _unrolled_of(one.task_id, *stood[one.task_id], spans, found)
            measured = {node.key for node in unrolled.nodes if node.duration_ns is not None}
            for node in fold_cycles(unrolled, drop=(Index, Run)).nodes:
                whole = all(key in measured for key in node.steps)
                counted = node if whole else replace(node, cost=None, duration_ns=None)
                nodes.setdefault(node.key, {}).setdefault(config, []).append(counted)
    return [
        *(
            ComparedRecord(
                workflow=workflow,
                key=key,
                groups=[
                    _measured(config, held_at.get(config, []), grouped[config]) for config in named
                ],
            )
            for key, held_at in nodes.items()
        ),
        *_merged(found),
    ]


def _measured(config: str, held: list[Node], group: list[RunRecord]) -> GroupMeasure:
    """One group's runs at a node: `held`, a node for each of its runs that reaches it, measured
    only when the run's spans measured every step the node stands for."""
    costs = [node.cost for node in held if node.cost is not None]
    durations = [node.duration_ns for node in held if node.duration_ns is not None]
    return GroupMeasure(
        config=config,
        runs=len(held),
        of=len(group),
        cost=sum(costs) / len(costs) if costs else None,
        duration_ns=sum(durations) / len(durations) if durations else None,
        unmeasured=len(held) - len(durations),
    )


def _request_in_lineage(requests: Sequence[StoredRow], wake_event: str) -> StoredRow | None:
    """Of the requests at one park's place, the latest the park's run can see: every canonical
    request, then a fork's own hypothetical requests, never another fork's. A fork's row is known
    by its event id, which the fork scopes to its child run (`counterfactual.fork_scoped`),
    whatever ledger run id it was written under."""
    forks = forked_by(wake_event)

    def own(entry: StoredRow) -> bool:
        event_id = entry.row["event_id"]
        return any(fork_unscoped(event_id, child) != event_id for child in forks)

    return next(
        reversed([entry for entry in requests if not entry.hypothetical or own(entry)]), None
    )


def _requested(reads: runread.Reads) -> Mapping[Place, list[StoredRow]]:
    """The approval requests on record, by the place of the park each asks at."""
    by_place: dict[Place, list[StoredRow]] = defaultdict(list)
    for entry in reads.of_kind(REQUESTED):
        by_place[request_place(entry.row)].append(entry)
    return by_place


def approvals(
    store: Location,
    *,
    queue: str = "default",
    policy: str | None = None,
    describe: Describe | None = None,
) -> list[ApprovalRecord]:
    """The runs waiting on an approval a gate announced in the ledger, with each request, narrowed
    to one policy (as the request names it: a store's policy is `root:<name>`), each summarized by
    `describe` when a system gives one.

    A gate writes a request row (`REQUESTED`) before its run parks, so whoever answers reads the
    terms; a grant of budget, depth, or generations, and an author's await, write none and are not
    listed. A park's request is found by its place, whatever ledger run id its run writes under: a
    run sees the canonical requests, and a fork sees those and then its own, so a fork's request
    never replaces its base's. The store is read once for its runs, its parks, and its request
    rows (`approvals_read`)."""
    with runread.opened(store, queue=queue) as reads:
        return approvals_read(reads, reads.runs(), policy=policy, describe=describe)


def approvals_read(
    reads: runread.Reads,
    runs: Iterable[RunStatus],
    *,
    policy: str | None = None,
    describe: Describe | None = None,
) -> list[ApprovalRecord]:
    """`approvals`, from a reading of the store already open on its queue and the runs it read,
    so a reader that reads more of the store reads its requests from the same snapshot. The
    requests are indexed by place once."""
    workflows = {status.task_id: status.task_name for status in runs}
    parks, by_place = reads.parks(), _requested(reads)
    found = []
    for park in parks:
        asked = _request_in_lineage(by_place.get(park_place(park.wake_event), ()), park.wake_event)
        if asked is None or (policy is not None and policy not in asked.row["binds"]):
            continue
        found.append(
            ApprovalRecord(
                task_id=park.task_id,
                queue=reads.queue,
                workflow=workflows.get(park.task_id, park.task_name),
                run_id=asked.run_id,
                event=park.wake_event,
                request=asked.row["request"],
                detail=asked.row["detail"],
                binds={name: str(digest) for name, digest in asked.row["binds"].items()},
                since=park.parked_since,
            )
        )
    if describe is None:
        return found
    return [asked.model_copy(update={"summary": describe(asked)}) for asked in found]


def ledger_rows(
    store: Location, run_id: str, *, queue: str = "default", kind: str | None = None
) -> list[LedgerRecord]:
    """A run's canonical ledger rows in append order, narrowed to one kind of row."""
    return [
        LedgerRecord(run_id=run_id, row=row)
        for row in runread.ledger(store, run_id, queue=queue)
        if kind is None or row.get("kind") == kind
    ]


def policies(store: Location, *, queue: str = "default") -> list[PolicyRecord]:
    """The policies in force over every run the store admits to `queue`: the queue's newest
    revision's, each named in the store's scope as a run's request names it."""
    match runread.root_history(store, queue=queue):
        case (*_, newest):
            return [
                PolicyRecord(
                    name=scoped.policy,
                    gate=newest.governance.gate,
                    revision=newest.revision,
                    config=config,
                )
                for config, scoped in zip(
                    newest.governance.policies, rooted(newest.governance), strict=True
                )
            ]
        case _:
            return []


def policy_history(store: Location, *, queue: str = "default") -> list[PolicyRevisionRecord]:
    """Every revision of the queue's policies, whole, oldest first; the newest is in force."""
    return [
        PolicyRevisionRecord.model_validate(revision.model_dump())
        for revision in runread.root_history(store, queue=queue)
    ]


# ── the acting verbs ─────────────────────────────────────────────────────────


type Answer = Literal["approve", "reject"]
"""What a decision says of a request, as the store records it."""


class DecisionRecord(BaseModel):
    """A decision submitted on one approval: by whom, on which of its policies, and whether the
    decision the approval holds matches its approver and answer. The first decision delivered under
    the approval's name stands, and a later one is discarded."""

    kind: Literal["decision"] = "decision"
    task_id: UUID
    event: str
    """The wake event the decision was submitted to."""
    decision: Answer
    by: str
    policies: list[str]
    took_effect: bool
    """Whether the decision the approval holds has this submission's approver and answer, read back
    after delivery; two identical submissions by one approver both say so."""
    reason: str | None = None
    """Why the approver decided so, when they said: kept with each policy's answer, and so in the
    ledger's record of the decision."""


class RevocationRecord(BaseModel):
    """A revocation of the approval given, or still to be given, at one park."""

    kind: Literal["revocation"] = "revocation"
    task_id: UUID
    event: str
    """The revocation's own event, which the gate reads before its op runs."""
    by: str
    reason: str


class EventRecord(BaseModel):
    """An event submitted to every run on the queue that waits on its name, now or later. The first
    payload delivered under a name stands, so one submitted after another's is discarded."""

    kind: Literal["event"] = "event"
    name: str
    payload: Any


class NotWaiting(LookupError):
    """A wait no run holds now: an approval decided already, a run that moved on, or a wait the
    run has not reached."""

    def __init__(self, event: str) -> None:
        super().__init__(event)
        self.event = event

    def __str__(self) -> str:
        return f"no run waits on {self.event!r} now"


class SeveralWaiting(LookupError):
    """A run id that several parked tasks carry, a run and its children among them."""

    def __init__(self, run: str, tasks: int) -> None:
        super().__init__(run)
        self.run, self.tasks = run, tasks

    def __str__(self) -> str:
        return f"{self.run!r} names {self.tasks} waiting tasks; name one by its task id"


class PartlyDecided(RuntimeError):
    """A batch whose later decision was refused. `given` holds the earlier submissions, each saying
    whether it took effect, and `refused` the refusal."""

    def __init__(
        self, given: Sequence[DecisionRecord] | Sequence[GrantRecord], refused: Unregistered
    ) -> None:
        super().__init__(given, refused)
        self.given, self.refused = list(given), refused

    def __str__(self) -> str:
        decided = ", ".join(str(decision.task_id) for decision in self.given)
        return f"{self.refused}; decisions were submitted for {decided} before the refusal"


class NotRequested(LookupError):
    """A decision on an approval none of whose requests, under the policies selected, binds an
    effect. `policy` is the one `decide` was given, or `None` when it selected them all."""

    def __init__(self, policy: str | None, event: str) -> None:
        super().__init__(policy, event)
        self.policy, self.event = policy, event

    def __str__(self) -> str:
        match self.policy:
            case None:
                return f"{self.event!r} has no request that binds an effect"
            case policy:
                return f"{self.event!r} has no request under {policy!r} that binds an effect"


@contextmanager
def opened(
    store: Location,
    queue: str = "default",
    *,
    create: bool = False,
) -> Iterator[SqliteApp | AbsurdEngine]:
    """The writable engine at `store`, closed when the `with` exits, deciding about time by the
    clock in force (`engines.clock_in_force`). A missing SQLite file raises `StoreNotFound` unless
    `create` is true; a Postgres store that lacks a part of this release, or the queue, raises
    `StoreNotSetUp`, and inside a held clock's scope raises `ValueError` before it connects."""
    match runread.located(store):
        case Path() as path if not path.is_file() and not create:
            raise StoreNotFound(path)
        case Path() as path:
            engine: SqliteApp | AbsurdEngine = SqliteApp(str(path), queue=queue)
        case str() as dsn:
            engines.refuse_a_held_clock(engines.clock_in_force())
            if (lacking := absurd_install.missing(dsn, queue)) is not None:
                raise StoreNotSetUp(dsn, queue, lacking)
            engine = engines.open(dsn, queue=queue)
        case unreachable:
            assert_never(unreachable)
    try:
        yield engine
    finally:
        engine.close()


def _waiting(
    engine: SqliteApp | AbsurdEngine, asked: Sequence[ApprovalRecord | BudgetRequest]
) -> list[ParkedTask]:
    """The park each request names, in order; `NotWaiting` for the first that none matches."""
    parks = {park.wake_event: park for park in engine.parked()}
    missing = next((a.event for a in asked if a.event not in parks), None)
    if missing is not None:
        raise NotWaiting(missing)
    return [parks[a.event] for a in asked]


_ANSWER: TypeAdapter[str] = TypeAdapter(Answer)
"""The two answers to an approval request."""


def decide(
    store: Location,
    asked: Sequence[ApprovalRecord],
    decision: Answer,
    *,
    by: str,
    queue: str = "default",
    policy: str | None = None,
    reason: str | None = None,
) -> list[DecisionRecord]:
    """Approve or reject each approval, on every policy it asks under or on `policy` alone, as
    `by`, with `reason` inside each policy's answer when one is given. Each decision binds the
    effect its request named, so a decision on a request whose terms changed approves nothing.

    Every approval is checked before any is decided: one of a run on another queue than `queue`
    raises `OfAnotherQueue`, one whose run no longer waits raises `NotWaiting`, and one with no
    request that binds an effect, under `policy` when one is named, raises `NotRequested`; a word
    that is neither answer raises `ValidationError`. Each decision is then submitted on its own and
    read back, so its record says whether it took effect. An approver the store's policies do not
    register is refused at the first decision, before any is given; when the policies are revised
    during the batch so that a later decision is refused, `permission.Unregistered` comes as
    `PartlyDecided`, with the decisions submitted before it."""
    _ANSWER.validate_python(decision)
    asked = on_queue(asked, queue)
    approver = Segment(by)
    for approval in asked:
        if not approval.binds or (policy is not None and policy not in approval.binds):
            raise NotRequested(policy, approval.event)
    decided: list[DecisionRecord] = []
    with opened(store, queue) as engine:
        for approval, park in zip(asked, _waiting(engine, asked), strict=True):
            named = [policy] if policy is not None else list(approval.binds)
            said = {"reason": reason} if reason else {}
            answers = {
                name: {"decision": decision, "effect": approval.binds[name]} | said
                for name in named
            }
            try:
                name = answer(engine, park, {"answers": answers}, by=approver)
            except Unregistered as refused:
                if not decided:
                    raise
                raise PartlyDecided(decided, refused) from refused
            decided.append(
                DecisionRecord(
                    task_id=approval.task_id,
                    event=approval.event,
                    decision=decision,
                    by=by,
                    policies=named,
                    took_effect=_stood(store, queue, name, {"answers": answers}, approver),
                    reason=reason or None,
                )
            )
    return decided


GRANT_AXES: tuple[tuple[AuthorityTag, Axis, str], ...] = (
    (BUDGET_GRANT, "dollars", "add_dollars"),
    (DEPTH_GRANT, "depth", "add_depth"),
    (CHAIN_GRANT, "generations", "add_generations"),
    (ROUND_GRANT, "rounds", "add_rounds"),
)
"""Each grant's namespace, the axis of the budget a grant under it refills, and the field of
`budget.Grant` that refills it."""


class NotGranted(ValueError):
    """A grant that adds nothing on the axis a request needs, and does not stop the run: delivered,
    it would end the run as a stop does."""

    def __init__(self, asked: Sequence[tuple[str, Axis]]) -> None:
        super().__init__(asked)
        self.asked = tuple(asked)

    def __str__(self) -> str:
        needs = "; ".join(f"{event} needs {axis}" for event, axis in self.asked)
        return f"the grant adds nothing that these runs need, and does not stop them: {needs}"


class NotABudgetRequest(ValueError):
    """A budget-request record whose park asks no grant of the axis the record names."""

    def __init__(self, event: str, axis: Axis) -> None:
        super().__init__(event, axis)
        self.event, self.axis = event, axis

    def __str__(self) -> str:
        return f"{self.event!r} asks no grant of {self.axis}"


def _grant_requested(name: str) -> tuple[Axis, str] | None:
    """The axis a park's name asks a grant of, and the run the grant names: from the name's grant
    term, wherever frames enclosing it put it; `None` for a name that asks no grant."""
    try:
        terms = Key.parse(name).terms()
    except KeySyntaxError:
        return None
    for term in terms:
        for tag, axis, _ in GRANT_AXES:
            if term.tag == tag:
                return axis, term.coordinates[0].path
    return None


class BudgetRequest(BaseModel):
    """A run waiting on a grant of more budget: the park it asks on, the run the grant names, and
    the axis whose ceiling it reached."""

    kind: Literal["budget-request"] = "budget-request"
    task_id: UUID
    queue: str
    """The queue the waiting run is on, which a verb acting on the record must name."""
    workflow: str
    run_id: str
    event: str
    axis: Axis
    since: datetime | None = None
    """When the run began to wait; `None` on a SQLite store, which records no such time."""

    @property
    def asks(self) -> str:
        """The budget asked for, with the run and its task."""
        return plain(t"more {self.axis} for {self.workflow} {self.run_id}, task {self.task_id}")


class GrantRecord(BaseModel):
    """A grant of budget submitted to a waiting run, and whether it took effect: the grant
    delivered first under the park's name stands."""

    kind: Literal["grant"] = "grant"
    task_id: UUID
    event: str
    by: str
    grant: Grant
    took_effect: bool


def budget_requests(store: Location, *, queue: str = "default") -> list[BudgetRequest]:
    """The runs waiting on a grant of dollars, depth, generations, or rounds."""
    with runread.opened(store, queue=queue) as reads:
        workflows = {status.task_id: status.task_name for status in reads.runs()}
        parks = reads.parks()
    found = []
    for park in parks:
        match _grant_requested(park.wake_event):
            case None:
                continue
            case (axis, run_id):
                found.append(
                    BudgetRequest(
                        task_id=park.task_id,
                        queue=queue,
                        workflow=workflows.get(park.task_id, park.task_name),
                        run_id=run_id,
                        event=park.wake_event,
                        axis=axis,
                        since=park.parked_since,
                    )
                )
    return found


def grant(
    store: Location,
    asked: Sequence[BudgetRequest],
    granted: Grant,
    *,
    by: str,
    queue: str = "default",
) -> list[GrantRecord]:
    """Grant `granted` to each run that asks, as `by`. Every request is checked before any grant is
    given: a request of a run on another queue than `queue` raises `OfAnotherQueue`, a request
    whose run no longer waits raises `NotWaiting`, one whose park asks no grant of the axis it
    names raises `NotABudgetRequest`, and a grant that adds nothing on a request's axis, and does
    not stop its run, raises `NotGranted`. Each grant is then submitted and read back, so its
    record says whether it took effect. A giver the store's policies do not register is refused at
    the first grant; when the policies are revised during the batch so that a later grant is
    refused, `permission.Unregistered` comes as `PartlyDecided`, with the grants submitted before
    it."""
    asked = on_queue(asked, queue)
    fields = {axis: field for _, axis, field in GRANT_AXES}
    giver, payload = Segment(by), granted.model_dump()
    given: list[GrantRecord] = []
    with opened(store, queue) as engine:
        parks = _waiting(engine, asked)
        for request, park in zip(asked, parks, strict=True):
            match _grant_requested(park.wake_event):
                case (axis, _) if axis == request.axis:
                    pass
                case _:
                    raise NotABudgetRequest(request.event, request.axis)
        if not granted.stop and (
            unmet := [(a.event, a.axis) for a in asked if getattr(granted, fields[a.axis]) <= 0]
        ):
            raise NotGranted(unmet)
        for request, park in zip(asked, parks, strict=True):
            try:
                name = answer(engine, park, payload, by=giver)
            except Unregistered as refused:
                if not given:
                    raise
                raise PartlyDecided(given, refused) from refused
            given.append(
                GrantRecord(
                    task_id=request.task_id,
                    event=request.event,
                    by=by,
                    grant=granted,
                    took_effect=_stood(store, queue, name, payload, giver),
                )
            )
    return given


def _stood(store: Location, queue: str, name: str, answered: Any, by: Segment) -> bool:
    """Whether the decision delivered under `name` is `by`'s, answering `answered`."""
    raw = runread.delivered(store, name, queue=queue)
    stood = load_answer(name, decision_schema(Any), raw, lambda _, answer: answer)
    return (stood.by, stood.answer) == (by, to_jsonable_python(answered))


def revoke(
    store: Location,
    asked: Sequence[ApprovalRecord],
    *,
    by: str,
    reason: str,
    queue: str = "default",
) -> list[RevocationRecord]:
    """Revoke the approval given, or still to be given, on each approval, as `by`. Its run's op is
    refused if the revocation is on record when the gate checks; an op already run is not reached.
    A revocation stands: approving again takes a new request. An approval of a run on another queue
    than `queue` raises `OfAnotherQueue`, and an event the task's tape asked no approval at raises
    `NoGatePark`, before any is revoked."""
    asked = on_queue(asked, queue)
    with runread.opened(store, queue=queue) as reads:
        by_place, tapes = _requested(reads), reads.keys()
    for approval in asked:
        try:
            place = park_place(approval.event)
            made = _request_in_lineage(by_place.get(place, ()), approval.event)
        except KeySyntaxError:
            made = None
        tape = [key.stored() for key in tapes.get(approval.task_id, ())]
        # A read of the row is recorded too, as `ledger-read;`.
        if made is None or not any(
            name.endswith(plain(t"ledger;{made.row['event_id']}")) for name in tape
        ):
            raise NoGatePark(approval.event)
    with opened(store, queue) as engine:
        return [
            RevocationRecord(
                task_id=approval.task_id,
                event=revoke_at(engine, approval.event, by=Segment(by), reason=reason).stored(),
                by=by,
                reason=reason,
            )
            for approval in asked
        ]


def send(
    store: Location, name: str, payload: Any, *, queue: str = "default", run: str | None = None
) -> EventRecord:
    """Deliver `payload` under `name` to every run on `queue` that waits on the name, now or later.
    The first delivery under a name stands: sending again changes nothing.

    The handler parks a wait inside a `gather` branch or a fork under frames its workflow never
    wrote (`gather:0,1;review:m1`), so a send of the bare name misses it. Given `run`, a task id or
    a run id, `name` is the one the run's workflow awaited, and the payload is sent under the
    name that run is parked on, frames included. Delivery is still by name: every run parked
    under that name wakes, and one that parks under it later finds the payload, so a workflow
    scopes the names it awaits on the run's subject. A run not parked on `name` now is
    `NotWaiting`: a later branch of a `gather` parks once the branches before it are answered.
    A run id that several parked tasks carry is `SeveralWaiting`; name one by its task id."""
    with opened(store, queue) as engine:
        sent = Key.parse(name) if run is None else _awaited(engine, run, Key.parse(name))
        engine.emit_event(sent, payload)
    return EventRecord(name=sent.stored(), payload=payload)


def _awaited(engine: SqliteApp | AbsurdEngine, run: str, name: Key) -> Key:
    """The name `run` is parked on for `name`, the name its workflow awaited, with the frames the
    handler placed the wait in."""
    awaited = name.stored()
    parked = {
        park.task_id: park.wake_event
        for park in engine.parked()
        if run in (str(park.task_id), park.params.get("run_id"))
        and split_frames(park.wake_event)[1] == awaited
    }
    match list(parked.values()):
        case []:
            raise NotWaiting(awaited)
        case [wake]:
            return Key.parse(wake)
        case _:
            raise SeveralWaiting(run, len(parked))


def cancel(store: Location, task_id: UUID, *, queue: str = "default") -> RunRecord | None:
    """Cancel a run that has not finished, and return it as it then stands; `None` for a task id
    the store does not hold. A finished run is left as it is."""
    if run(store, task_id, queue=queue) is None:
        return None
    with opened(store, queue) as engine:
        engine.cancel(task_id)
    return run(store, task_id, queue=queue)


def set_policy(
    store: Location, governance: Governance, *, by: str, queue: str = "default"
) -> PolicyRevisionRecord:
    """Put `governance` in force over every run the store admits to `queue` from now on, as the
    queue's next revision, set by `by`. A run already admitted keeps the policy it was admitted
    under."""
    with opened(store, queue) as engine:
        root = engine.set_root(governance, by=by)
    (set_here,) = (r for r in policy_history(store, queue=queue) if r.revision == root.revision)
    return set_here


# ── a system's workflows ─────────────────────────────────────────────────────

type Registration = Callable[[Any], object]
"""A system's registration of its workflows: called with an engine, either engine, it registers
each workflow's task on it, as `engine.register_task(name)(body)` does."""

POLL_SECONDS = 0.25
"""How long a worker with nothing ready waits before it claims again: Absurd's own worker's poll
interval (`absurd_sdk.Absurd.start_worker`)."""


class WorkflowRecord(BaseModel):
    """A workflow a system registers, by the name its runs are started under."""

    kind: Literal["workflow"] = "workflow"
    name: str
    max_attempts: int | None = None
    """The attempts a run of it has unless its start names others; `None` for the engine's."""
    governance: Governance | None = None
    """The governance each run of it is spawned under, when its registration declares a value."""
    pinned_by: Literal["value", "params"] | None = None
    """How a spawn fixes its runs' governance: to the registration's value (`None` for none), or to
    what a function of each run's params gives; `None` when a spawn fixes nothing, leaving it to
    the worker that claims the run."""


class Stop:
    """A worker's stop. `request` marks it at once, with no lock, so a signal handler may call it
    even while the worker waits on the lock its wake-up takes; the worker then claims nothing more.
    A thread of its own wakes a worker that waits for ready runs."""

    def __init__(self) -> None:
        self.requested = False
        self._woken = threading.Event()

    def request(self) -> None:
        self.requested = True
        threading.Thread(target=self._woken.set).start()

    def wait(self, seconds: float) -> None:
        """Wait `seconds`, or until a request wakes the worker."""
        self._woken.wait(seconds)


class WorkerRecord(BaseModel):
    """What a worker did before it stopped."""

    kind: Literal["worker"] = "worker"
    batches: int
    """How many times it claimed ready runs and ran them."""


class QueueRecord(BaseModel):
    """How many of a queue's runs are in each state."""

    kind: Literal["queue"] = "queue"
    queue: str
    runs: dict[State, int]


class StoreRecord(BaseModel):
    """A store set up for this release, and the queue made ready on it."""

    kind: Literal["store"] = "store"
    store: str
    """Where the store is: a SQLite file's path, or a Postgres URL without its password."""
    queue: str
    absurd: str | None = None
    """The Absurd release a Postgres store's schema is at."""


def store_init(store: Location, *, queue: str = "default") -> StoreRecord:
    """Set up the store at `store` for this release, ready for runs on `queue`. A SQLite store's
    file is created, or brought from an earlier release's schema to this one's, as opening it
    does. A Postgres store gets Absurd's schema at the pinned release, installed or migrated, the
    queue, and Effective's tables (`absurd_install.set_up`). Running it again changes nothing."""
    match runread.located(store):
        case Path() as path:
            SqliteApp(str(path), queue=queue).close()
            return StoreRecord(store=str(path), queue=queue)
        case str() as dsn:
            engines.refuse_a_held_clock(engines.clock_in_force())
            release = absurd_install.set_up(dsn, queue)
            return StoreRecord(store=redacted(dsn), queue=queue, absurd=release)
        case unreachable:
            assert_never(unreachable)


class NotRegistered(LookupError):
    """An unknown workflow name, and the names that are registered."""

    def __init__(self, workflow: str, registered: Sequence[str]) -> None:
        super().__init__(workflow, registered)
        self.workflow, self.registered = workflow, tuple(registered)

    def __str__(self) -> str:
        unknown = f"no workflow {self.workflow!r} is registered"
        return f"{unknown}: one of {', '.join(self.registered)}" if self.registered else unknown

    def told_to(self, surface: Surface) -> Refusal:
        """The refusal a person reads, which includes the registered names when the person may
        list workflows."""
        told = self if surface.granted("workflow list") else NotRegistered(self.workflow, ())
        return Refusal(t"{told}")


class ReservedParams(ValueError):
    """A run asked with params only the substrate writes (`effective.ops.SUBSTRATE_PARAMS`), as a
    spawn a workflow yields may not carry them: a caller cannot start a run under a governance,
    format, root, or budget carry it chose."""

    def __init__(self, workflow: str, names: Sequence[str]) -> None:
        super().__init__(workflow, names)
        self.workflow, self.names = workflow, tuple(names)

    def __str__(self) -> str:
        named = ", ".join(self.names)
        return f"a run of {self.workflow!r} cannot be asked with {named}: the engine sets them"


class _Registrar:
    """An engine for a registration to register on that records each workflow and runs nothing."""

    def __init__(self) -> None:
        self.found: dict[str, WorkflowRecord] = {}

    def register_task(
        self,
        name: str,
        *,
        default_max_attempts: int | None = None,
        governance: Governing | Unpinned = UNPINNED,
    ) -> Callable[[Any], Any]:
        declared = WorkflowRecord(name=name, max_attempts=default_max_attempts)
        if governance is not UNPINNED:
            pinned_by = "params" if callable(governance) else "value"
            fixed = None if callable(governance) else governance
            declared = declared.model_copy(update={"governance": fixed, "pinned_by": pinned_by})
        self.found[name] = declared
        return lambda body: body


def workflows(register: Registration) -> tuple[WorkflowRecord, ...]:
    """The workflows `register` registers, in its order."""
    registrar = _Registrar()
    register(registrar)
    return tuple(registrar.found.values())


class RunRequestRecord(BaseModel):
    """A run requested: its workflow, its params, and the key that makes the start happen once."""

    kind: Literal["run-request"] = "run-request"
    workflow: str
    params: dict[str, Any] = {}
    key: str | None = None
    """A second start under the key returns the run the first started; `None` starts anew."""


class PartlyStarted(RuntimeError):
    """A batch of run requests whose later enqueue failed. `task_ids` names the runs the earlier
    requests started, `started` holds their records when the store could still be read after the
    failure, and `failed` is the failure. The failed request's own run may or may not have been
    enqueued, so a keyed request can be sent again."""

    def __init__(
        self, task_ids: Sequence[UUID], started: Sequence[RunRecord], failed: Exception
    ) -> None:
        super().__init__(task_ids, started, failed)
        self.task_ids, self.started, self.failed = list(task_ids), list(started), failed

    def __str__(self) -> str:
        begun = ", ".join(str(task_id) for task_id in self.task_ids)
        return f"{self.failed}; runs {begun} were started before the failure"


def start_runs(
    store: Location,
    register: Registration,
    wanted: Sequence[RunRequestRecord],
    *,
    queue: str = "default",
) -> list[RunRecord]:
    """Enqueue a run for each request `wanted` in `store`, in order, and return each run's record
    as it stands, `ready` until a worker claims it. Every request's workflow is checked before any
    run is enqueued, and one whose params name one only the substrate writes is refused
    (`ReservedParams`); each request is then enqueued in turn, and a failure after the first raises
    `PartlyStarted`, naming the runs the earlier ones started, with their records when the store
    can still be read. A second request under one key returns
    the run the first started. A SQLite store is made if need be."""
    names = [found.name for found in workflows(register)]
    for one in wanted:
        if one.workflow not in names:
            raise NotRegistered(one.workflow, names)
        if marks := sorted(name for name in one.params if name in SUBSTRATE_PARAMS):
            raise ReservedParams(one.workflow, marks)
    task_ids: list[UUID] = []
    try:
        with opened(store, queue, create=True) as engine:
            register(engine)
            for one in wanted:
                task_ids.append(engine.spawn(one.workflow, one.params, idempotency_key=one.key))
    except Exception as failed:
        if not task_ids:
            raise
        try:
            started = _runs_of(store, task_ids, queue)
        except Exception:  # the store may still be down: the ids alone name the runs
            started = []
        raise PartlyStarted(task_ids, started, failed) from failed
    return _runs_of(store, task_ids, queue)


def _runs_of(store: Location, task_ids: Sequence[UUID], queue: str) -> list[RunRecord]:
    """The runs just started under `task_ids`, as they stand, read in one query and returned in
    the order of `task_ids`."""
    with runread.opened(store, queue=queue) as reads:
        found = {status.task_id: status for status in reads.runs(task_ids)}
    assert set(task_ids) <= set(found), "a run just started is in its store"
    return [_record(found[task_id], queue) for task_id in task_ids]


def start(
    store: Location,
    register: Registration,
    workflow: str,
    params: dict[str, Any],
    *,
    key: str | None = None,
    queue: str = "default",
) -> RunRecord:
    """Enqueue one run of `workflow` with `params` in `store`, as `start_runs` does."""
    wanted = RunRequestRecord(workflow=workflow, params=params, key=key)
    (started,) = start_runs(store, register, [wanted], queue=queue)
    return started


def work(
    store: Location,
    register: Registration,
    *,
    queue: str = "default",
    until_empty: bool = False,
    stop: Stop | None = None,
) -> WorkerRecord:
    """Claim and run `store`'s ready runs of the workflows `register` registers, until `stop` is
    requested, or, `until_empty`, until none is ready. With none ready, it claims again after
    `POLL_SECONDS`. A barrier that gives up on its branches ends the process, as
    `engines.exit_on_incomplete_join` says. On SQLite, the worker claims runs, wakes sleeps, and
    expires waits on the clock in force, which a test holds with `effective.testing.HeldClock`."""
    stop = stop or Stop()
    batches = 0
    with opened(store, queue) as engine:
        register(engine)
        while not stop.requested:
            if engines.exit_on_incomplete_join(engine.work_batch):
                batches += 1
            elif until_empty:
                break
            else:
                stop.wait(POLL_SECONDS)
    return WorkerRecord(batches=batches)


def queue_counts(store: Location, *, queue: str = "default") -> QueueRecord:
    """How many of `store`'s runs on `queue` are in each state."""
    counted = Counter(found.state for found in runs(store, queue=queue))
    return QueueRecord(queue=queue, runs=dict(sorted(counted.items())))


def queues(store: Location, *, queue: str | None = None) -> list[QueueRecord]:
    """The runs on `queue` counted by state, or on each queue the store holds when `queue` is
    `None`."""
    named = runread.queues(store) if queue is None else (queue,)
    return [queue_counts(store, queue=one) for one in named]


# ── the command line ─────────────────────────────────────────────────────────


class Options(BaseModel):
    """How to write the records a verb answers with: the options every verb takes."""

    model_config = ConfigDict(use_attribute_docstrings=True)
    format: Format | None = None
    """Write the records as md, json, or jsonl, in place of what the stream needs."""


class StoreOptions(Options):
    """A store's location: the options of a verb over a store."""

    store: Annotated[str, Field(min_length=1)]
    """A SQLite file's path, a `sqlite:///path` URL, or a `postgresql://` URL."""


class QueueOptions(StoreOptions):
    """A store's queue: the options of a verb over one queue's runs."""

    queue: str = "default"
    """The queue of the store's runs to act on: each queue keeps its own runs, policy, and
    events, on SQLite as on Postgres."""


class QueuesShown(StoreOptions):
    """A store's queues, or one of them, each with its runs counted by state."""

    queue: str | None = None
    """The one queue to count; every queue the store holds when none is named."""


class RunsListed(QueueOptions):
    """List the store's runs, newest first."""

    state: State | None = None
    """Only runs in this state."""
    workflow: str | None = None
    """Only runs of this workflow."""
    config: str | None = None
    """Only runs spawned under the config of this digest."""


class OneRun(QueueOptions):
    """One run of the store, by its task id."""

    task: str
    """The run's task id."""

    @field_validator("task")
    @classmethod
    def _an_id(cls, text: str) -> str:
        """A task id, checked and kept as the command line gave it, since a config's value is
        what the model holds."""
        return _task_id(text, TASK_ID)


TASK_ID: LiteralString = "a run's task id is a UUID, as run list gives it"
"""What a task id option takes."""

TASK_OR_STREAM: LiteralString = (
    "a run's task id is a UUID, as run list gives it, or - for a stream"
)
"""What a task id option that also reads a stream takes."""


def _task_id(text: str, takes: LiteralString) -> str:
    """`text`, a task id; refused with what the option `takes`, a reason meant for the reader."""
    try:
        UUID(text)
    except ValueError:
        raise PydanticCustomError("task_id", takes) from None
    return text


class Measured(QueueOptions):
    """A verb that measures runs by their spans."""

    spans: str | None = None
    """A span file the runs' workers wrote, such as a deployment's `otlp-jsonl` sink, read as the
    surface opens files: a command line opens it. Without one, the spans are read where the
    surface's deployment keeps them, if it names a place; a server names its own and takes no
    file."""


class GraphShown(Measured):
    """The graph of one run, or of the runs a stream of run records names (`-`), in a view, with
    the spans of a span file when one is named."""

    task: str
    """A run's task id, or `-` for the runs of the run records the stream holds."""

    view: str = "unrolled"
    """One of effective's views (`GraphView`) or one the system names."""

    @field_validator("task")
    @classmethod
    def _an_id_or_a_stream(cls, text: str) -> str:
        """A task id or `-`, kept as the command line gave it."""
        return text if text == "-" else _task_id(text, TASK_OR_STREAM)


class RunsCompared(Measured):
    """One workflow's runs compared node by node across the configs they were spawned under: the
    runs on the queue of each config named, or the runs a stream of run records names (`-`),
    grouped by their configs. The runs are those of one store, so runs that share its state (one
    ledger's books) are compared under that shared state."""

    runs: str = ""
    """`-` for the runs of the run records the stream holds, or nothing for the queue's runs."""
    config: list[str] = []
    """The digests of the configs to compare. With `-` and none given, the configs the store
    records for the runs the records name."""

    @field_validator("runs")
    @classmethod
    def _the_queue_or_a_stream(cls, text: str) -> str:
        """Nothing, or `-`."""
        if text not in ("", "-"):
            raise PydanticCustomError(
                "runs", "name the runs with - for a stream of run records, or not at all"
            )
        return text


class ApprovalsListed(QueueOptions):
    """List the runs waiting on a person's decision, with each request."""

    policy: str | None = None
    """Only requests under this policy."""


class LedgerShown(QueueOptions):
    """Show a run's canonical ledger rows, in the order they were appended."""

    run: str = ""
    """The ledger's id for the run (a run record's `run_id`)."""
    kind: str | None = None
    """Only rows of this kind, such as `approval_decided`."""


class PolicyShown(QueueOptions):
    """Show one policy in force over the runs the store admits to the queue."""

    name: str = ""
    """The policy's name."""


class Acting(QueueOptions):
    """A change to the store, made as a person who names themselves."""

    by: str = ""
    """Who acts: an approver the store's policy registers, for a decision."""


class ApprovalsNamed(Acting):
    """An act on approvals: those read from standard input as records (`-`), or those of the one
    waiting run a task id or a run id names."""

    approvals: str = ""
    """`-` to read approval records, one JSON object a line, or a task id or run id that names one
    waiting run; a name that matches more than one is refused, so pipe the records meant."""


class Deciding(ApprovalsNamed):
    """Decide approvals."""

    policy: str | None = None
    """Decide under this policy alone, rather than every policy each approval asks under."""
    reason: str | None = None
    """Why, kept with the decision."""


class Revoking(ApprovalsNamed):
    """Revoke approvals given, or still to be given."""

    reason: str = ""
    """Why the approval is revoked, kept with the revocation."""


class Granting(Grant, Acting):
    """Grant more budget to runs that ask: those read from standard input as records (`-`), or
    the one waiting run a task id or a run id names. What is granted is a `Grant`'s."""

    requests: str = ""
    """`-` to read budget-request records, one JSON object a line, or a task id or run id that
    names one waiting run; a name that matches more than one is refused, so pipe the records
    meant."""

    @property
    def given(self) -> Grant:
        """What is granted, apart from who grants it and to which runs."""
        return Grant.model_validate(self.model_dump(include=set(Grant.model_fields)))

    @model_validator(mode="after")
    def _grants_or_stops(self) -> Self:
        if self.given == Grant():
            raise PydanticCustomError(
                "nothing_granted", "give an amount to add, such as add dollars, or say to stop"
            )
        return self


class EventSent(QueueOptions):
    """Deliver an event to every run on the queue that waits on its name."""

    name: str = ""
    """The event's name, a key such as `review:m1`."""
    payload: str = "{}"
    """The event's payload, as JSON."""
    run: str = ""
    """A task id or a run id, to look up the event's full name. Give `name` without the prefixes
    that a `gather` or a fork adds. The id and the name must match exactly one waiting task.
    Every run waiting on the full name receives the event."""


type FileName = str
"""An option that names a file the command line opens, or `-` for its stream. A surface that opens
no files, such as HTTP, takes the file's text as its input instead."""


class PolicySet(Acting):
    """Put a policy in force over every run the store admits to the queue from now on."""

    file: FileName = ""
    """A JSON file holding the governance to put in force, or `-` to read it."""


class RunStarted(QueueOptions):
    """Start a run of a workflow the system registers, or a run for each run request read from
    standard input (`-`)."""

    workflow: str = ""
    """The workflow to start, or `-` to read run requests, one JSON object a line, each with
    its key."""
    params: str = "{}"
    """The run's params, as a JSON object."""
    key: str = ""
    """A key that makes the start happen once: a second start under it returns the first run."""


class WorkerStarted(QueueOptions):
    """Claim and run the store's ready runs."""

    until_empty: bool = False
    """Stop when no run is ready, in place of waiting for one."""


@contextmanager
def _unstopped() -> Iterator[Stop]:
    yield Stop()


def records_in[R: BaseModel](model: type[R], lines: Iterable[str]) -> list[R] | Refusal:
    """The records of `model` in `lines`, one JSON object a line, blank lines skipped, or the
    refusal of a line that holds none, naming the record's kind, or the model where it declares
    none."""
    try:
        return [model.model_validate_json(line) for line in lines if line.strip()]
    except ValidationError as refused:
        default = getattr(model.model_fields.get("kind"), "default", None)
        kind = default if isinstance(default, str) and default else model.__name__
        return Refusal(t"the stream holds a record that is no {kind}: {refused}")


@dataclass(frozen=True)
class Surface:
    """What a command line or a server gives a verb it offers.

    | member     | gives                                                                      |
    |------------|----------------------------------------------------------------------------|
    | `stream`   | the text a verb reads its records from when its input is named `-`:        |
    |            | standard input, or a request's body                                        |
    | `stopping` | a stop, held for as long as a verb that runs until stopped runs: the       |
    |            | surface that owns the process decides what stops it, and no verb takes its |
    |            | signals                                                                    |
    | `opened`   | a file a verb's input names, on the user's own machine only                |
    | `spans`    | the source of a run's spans where the deployment keeps them, for a verb    |
    |            | that measures a run and whose input names no span file                     |
    | `views`    | the views `run graph` draws, by name                                       |
    | `granted`  | whether the person asking may use a verb, so that a refusal tells them     |
    |            | nothing only that verb shows; no one may, unless the surface says so       |
    """

    stream: Callable[[], str]
    stopping: Callable[[], AbstractContextManager[Stop]] = _unstopped
    opened: Callable[[str], str] = _no_files
    spans: Callable[[], SpanSource | None] = lambda: None
    views: Mapping[str, View] = field(default_factory=lambda: all_views({}))
    granted: Callable[[str], bool] = lambda _verb: False

    def records[R: BaseModel](self, model: type[R]) -> list[R] | Refusal:
        """The records of `model` in the stream, as `records_in` reads them. Lines are split at
        newlines alone: a record's own JSON may hold a Unicode line separator."""
        return records_in(model, self.stream().split("\n"))

    def text(self, name: str) -> str:
        """The text of the file `name`, as the surface opens it, or of the stream for `-`."""
        return self.stream() if name == "-" else self.opened(name)

    def measured_by(self, name: str | None) -> SpanSource | None:
        """The spans a verb measures a run by: the span file `name`, read once for every run it
        measures, or the deployment's where it names none. A file that cannot be read is named
        as the person named it."""
        if name is None:
            return self.spans()
        read: list[str | SpansUnread] = []

        def once(_task_id: str) -> str:
            if not read:
                try:
                    read.append(self.opened(name))
                except (OSError, UnicodeDecodeError) as unread:
                    read.append(SpansUnread(str(unread)))
            match read[0]:
                case SpansUnread() as unread:
                    raise SpansUnread(unread.why)
                case str() as text:
                    return text
                case unreachable:
                    assert_never(unreachable)

        return SpanSource(where=name, read=once)


type Does[M] = Callable[[M, Surface], Said]
"""What a verb does with its parameters, on the surface that offers it."""


def store_found[M: StoreOptions](verb: Does[M]) -> Does[M]:
    """`verb`, with a store location it cannot read refused: a store that is missing, unreadable,
    holds no such queue, or is not set up for this release. Each verb over a store takes this
    guard."""

    def guarded(chosen: M, surface: Surface) -> Said:
        try:
            return verb(chosen, surface)
        except (StoreNotFound, UnreadableLocation, UnqueuedStore, StoreNotSetUp) as refused:
            return Refusal(t"{refused}")

    return guarded


class WorkflowShown(Options):
    """One workflow the system registers."""

    name: str = ""
    """The workflow."""


def verb_words(name: str) -> tuple[str, str]:
    """The noun and the verb of a verb's name, `run list`, each a command name.

    Raises `NotAVerbName` for a name of other words."""
    match name.split(" "):
        case [noun, verb] if COMMAND_NAME.fullmatch(noun) and COMMAND_NAME.fullmatch(verb):
            return noun, verb
        case _:
            raise NotAVerbName(name)


class NotAVerbName(ValueError):
    """A verb named other than by a noun and a verb, as `run list` is."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name

    def __str__(self) -> str:
        return f"{self.name!r} names no verb: name it by a noun and a verb, such as 'run list'"


@dataclass(frozen=True)
class Verb[M: BaseModel]:
    """One operating verb, named by its noun and its verb (`run list`), as every surface that
    offers it reads it: a command line, a route, or an agent's tool. `help` says what it does, its
    first line a sentence a listing words as `about`. `calls` is the function over the store that
    the verb renders. `does` receives the parameters `config` resolves to as `model`, and the
    surface that offers the verb; an input named `-` is read from the surface's stream as records
    of `reads`. `writes` holds the records the verb can answer with, `acts` says whether it
    changes the store, `resumes` whether an act can leave a run for a worker to take up, and
    `confirms` whether a page asks a person before it acts, which a deployment can override."""

    name: str
    help: str
    config: cfg.Config
    model: type[M]
    calls: FunctionType
    does: Does[M]
    writes: tuple[type[BaseModel], ...]
    reads: type[BaseModel] | None = None
    positional: tuple[str, ...] = ()
    acts: bool = False
    resumes: bool = True
    confirms: bool = False

    def __post_init__(self) -> None:
        verb_words(self.name)

    @property
    def about(self) -> str:
        """The help's first line as a listing words it: `List runs, newest first.` is listed as
        `list runs, newest first`."""
        line = self.help.partition("\n")[0]
        return line[:1].lower() + line[1:].removesuffix(".")

    @property
    def noun(self) -> str:
        """The noun of the verb's name, which a command line groups its verbs by."""
        return self.name.split()[0]

    @property
    def verb(self) -> str:
        """The verb of the verb's name, which follows its noun."""
        return self.name.split()[1]


_STOPS = (signal.SIGINT, signal.SIGTERM)
"""The signals that stop a command line's verb that runs until stopped, once the batch it is
running ends."""


@contextmanager
def _on_signals() -> Iterator[Stop]:
    """A stop that `_STOPS` request, for as long as a command line's verb runs."""
    stop = Stop()
    before = {sig: signal.signal(sig, lambda signum, frame: stop.request()) for sig in _STOPS}
    try:
        yield stop
    finally:
        for sig, handler in before.items():
            signal.signal(sig, handler)


_COMMAND_LINE = Surface(
    lambda: sys.stdin.read(),
    _on_signals,
    lambda name: Path(name).read_text(),
    granted=lambda _verb: True,
)
"""The command line: a verb reads `-` from standard input, a signal stops it, and the person may
use every verb."""


def entries(
    offered: Iterable[Verb[Any]],
    about: Mapping[str, str],
    *,
    spans: Callable[[], SpanSource | None] = lambda: None,
    views: Mapping[str, View] = MappingProxyType({}),
) -> dict[str, Entry]:
    """`offered` as a command line's groups, one for each noun in the order it first appears,
    each holding its verbs, which read `-` from standard input and stop on a signal. `about` says
    what each noun holds; a system that offers verbs of its own names their nouns in it. A verb
    whose input names no span file reads a run's spans from `spans()`, the deployment's, read when
    the verb runs. `run graph` draws a run in effective's views and the system's `views` as well.

    Raises `ViewNamedTwice` for a view of the system's named as one of effective's."""
    table = all_views(views)
    grouped: dict[str, dict[str, Entry]] = {}
    for verb in offered:
        held = grouped.setdefault(verb.noun, {})
        if verb.verb in held:
            raise CommandDeclaredTwice(verb.name)
        held[verb.verb] = Entry(
            verb.about,
            command(
                verb.config,
                verb.model,
                partial(_on_command_line, verb.does, spans, table),
                name=verb.name,
                positional=verb.positional,
                help=verb.help,
            ),
        )
    return {noun: Entry(about[noun], group(noun, **held)) for noun, held in grouped.items()}


def _on_command_line[M](
    does: Does[M],
    spans: Callable[[], SpanSource | None],
    views: Mapping[str, View],
    chosen: M,
) -> Said:
    return does(chosen, replace(_COMMAND_LINE, spans=spans, views=views))


__all__ = [
    "GRANT_AXES",
    "POLL_SECONDS",
    "VIEWS",
    "ApprovalRecord",
    "ApprovalsNamed",
    "Axis",
    "BudgetRequest",
    "CheckpointRecord",
    "Describe",
    "DiagnosticRecord",
    "EdgeRecord",
    "FileName",
    "GrantRecord",
    "GraphRecord",
    "GraphShown",
    "GraphView",
    "LedgerRecord",
    "Measured",
    "Member",
    "MixedWorkflows",
    "NodeRecord",
    "NotABudgetRequest",
    "NotAVerbName",
    "NotGranted",
    "NotRegistered",
    "OpensNoFiles",
    "Options",
    "OutsideView",
    "PartlyStarted",
    "PhaseCounts",
    "PhaseRecord",
    "PolicyRecord",
    "PolicyRevisionRecord",
    "QueueOptions",
    "QueueRecord",
    "Registration",
    "RunRecord",
    "RunRequestRecord",
    "RunsNotHeld",
    "State",
    "Stop",
    "StoreOptions",
    "Surface",
    "Verb",
    "View",
    "ViewNamedTwice",
    "WorkerRecord",
    "WorkflowRecord",
    "all_views",
    "approvals",
    "approvals_read",
    "budget_requests",
    "entries",
    "grant",
    "history",
    "ledger_rows",
    "opened",
    "phase_counts",
    "policies",
    "policy_history",
    "queue_counts",
    "records_in",
    "run",
    "runs",
    "start",
    "start_runs",
    "store_found",
    "verb_words",
    "work",
    "workflows",
]
