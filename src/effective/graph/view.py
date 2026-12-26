"""The run graph as a projection, and the projection that folds it back into cycles.

A workflow's graph exists only as a projection of what ran. This module is that projection, as
data and as Mermaid. It is a **pure function of recorded op keys**, importing the standard
library and `effective.keys` alone: a caller hands it the key sequence a reader produced
(`effective.checkpoints.keys(read_sqlite_task(...))`) and gets nodes and edges back. One view
takes ops instead: `to_interleaving` draws several tasks' ops in an order its caller supplies,
since separate runs record no order among themselves.

**The trace is a product space, and a view is a projection that drops an axis**: a 2D
projection of a 3D space, one dimension being time. A node's name carries a program
position and up to three coordinates that say WHICH execution of it this was:

        d:1;  gather:0,1;  ask   #2
        └─┬─┘  └────┬────┘  └┬┘  └┬┘
        scope     branch    pos  occ

| keep                     | view                                                               |
|--------------------------|--------------------------------------------------------------------|
| every coordinate         | the **unrolled DAG**: what actually ran, one node per execution.   |
|                          | Acyclic by construction, because the occurrence index makes every  |
|                          | repeat a distinct name.                                            |
| none of the unrolling    | the **cycle view**: the program's own shape, recovered. A loop     |
| coordinates              | that unrolled into a chain folds back into a loop; N identical     |
|                          | gather branches fold into one edge with a count; a `descend` drill |
|                          | folds into a self-edge.                                            |

The cycle view is the exact inverse of the unrolling (a cycle in the program is a chain in the
trace), and it is what makes a long run legible: a 300-node agent trace is a 6-node cycle graph
with counts on the edges.

Which coordinates count as unrolling is decided at the MINT, by declaration: every coordinate
declares a role (`keys.marker.Role`), the lint records it beside the field, and `KeyMap.project`
reads it back off a stored key. A fold drops an `Index` and keeps a `Name`, so one term carrying
both (`govern:{gate},{run_id},pass-n={n}`) gets an answer, where a per-tag table would have two.

The record is the authority, and both views are projections of it: every edge drawn here is one
that executed.

**The projections are two relational operations**, and which one a caller wants follows from what
the view is FOR:

| function      | operation                  | its quotient           | for                       |
|---------------|----------------------------|------------------------|---------------------------|
| `fold_cycles` | π, axes DECLARED (the      | fixed by the program,  | cross-version alignment   |
|               | ROLES minted coordinates   | the same across tapes  | and equivalence: two runs |
|               | declared)                  |                        | project the same way      |
| `project`     | π, axes DISCOVERED from    | moves with the tape's  | making *this* run legible |
|               | the tape (`axes`)          | data                   |                           |
| `restrict`    | selection: ROWS, where π   | (none: it keeps or     | showing what a viewer     |
|               | chose columns              | hides whole nodes)     | asked to see              |

`project` needs no tuple and no declaration: an all-integer column that varies is a counter the
program walked, a column in BIJECTION with one is the same axis under two names, and a constant
column is excluded. It reaches coordinates a list of scope tags cannot: a lane's ident, a depth
echoed inside an event name, a ledger id. A diff between two runs needs the fixed quotient, which
is `fold_cycles`'.

`restrict` CONTRACTS edges through what it hides, and `RunGraph.hidden` lists every hidden key, so
a filter stays a projection and redacts nothing. It composes with π in either order.

Both π's share `regroup`, so a new quotient supplies only its equivalence and inherits the
arithmetic that holds whatever the quotient is.

**One node is synthesized, and marked as such**: `from_keys(..., pending=…)` appends the await a
run is suspended on *right now*. A pending await has no checkpoint on either engine, so that node
arrives through its own parameter, in state `PARKED`, outside the recorded key sequence.
"""

import re
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from functools import cache
from itertools import pairwise
from string.templatelib import Interpolation, Template
from typing import assert_never

from effective.keys import Key
from effective.keys.frame import (
    ARM_TAGS,
    FRAME_ARMS,
    GATHER_ARM,
    branch_frames,
    is_branch_frame,
    is_race_record_frame,
    past_frames,
    split_frames,
)
from effective.keys.grammar import (
    ARITY_SEPARATOR,
    FOREIGN_SIGIL,
    TAG_SEPARATOR,
    TERM_SEPARATOR,
    KeySyntaxError,
    Kind,
    ProjectedKey,
    ProjectedTerm,
    parse,
    render_terms,
    split_occurrence,
)
from effective.keys.grammar import kind_of as atom_kind
from effective.keys.marker import Index, Role
from effective.keys.registry import KeyMap

GATHER_TAG = f"{GATHER_ARM}{TAG_SEPARATOR}"
"""The branch-coordinate tag, kept for callers that ask about a gather by name. `KINDS` leaves it
out: a gather is structure, and a node inside one takes the kind of its own op."""

BRANCH = re.compile(
    rf"^{re.escape(GATHER_TAG)}(\d+){re.escape(ARITY_SEPARATOR)}(\d+){re.escape(TERM_SEPARATOR)}"
)
"""One level of gather nesting, `gather:{g},{i};`: the ordinal of the gather in its enclosing
scope, and the branch index within it. Nested gathers stack, so this matches repeatedly.

**Built from the grammar's own constants.** The pattern states four facts (the arm's tag, the tag
separator, the arity separator, the term separator), and each comes from `keys.grammar` or
`keys.frame`, so a grammar change reaches this regex with them. A full term walk gives the same
matches over the corpus and takes a dozen lines where this takes one."""

LEDGER_TAG = "ledger;"
"""`op_key(AppendLedgerRow)`'s tag. Named because `KINDS` and `ledger_collisions` both read it,
and one constant keeps both readers on one spelling."""

AWAIT_TAG = "event;"
"""`op_key(AwaitEvent)`'s tag. A branch's await carries its coordinate INSIDE this arm
(`event;gather:0,0;ev:r1`), the spelling `parked.pending_key` documents."""

KINDS: tuple[tuple[str, str], ...] = (
    (LEDGER_TAG, "ledger"),
    ("ledger-read;", "read"),
    ("artifact:", "artifact"),
    ("sleep:", "sleep"),
    (AWAIT_TAG, "await"),
    ("$awaitEvent:", "await"),
)
"""Leading tags that name a node's kind. Derived from the key grammar, so a node's kind follows
from its identity and a separate annotation has nothing to drift from. A key matching no row is a
`step`: the author's own op.

**`await` has two tags.** `event;` is `op_key(AwaitEvent)`, the substrate's name for the op, and
`$awaitEvent:` is Absurd's post-delivery checkpoint for the same await; both map to `await`, the
word the domain uses. An `exclude=()` view contains `$awaitEvent:` keys (pinned in
`test_parked_reader.py`), and without its row a delivered await would render as a plain
rectangle."""


COMMITTED = "committed"
"""A node whose op ran and checkpointed: the only state a recorded key can be in, and therefore
the default."""

PARKED = "parked"
"""The state of the one node a graph synthesizes: the await a run is suspended on right now, built
from the park reader (`effective.parked.pending_key`). Neither bookkeeper holds it, since neither
engine writes a checkpoint for an await while it is pending."""

STATE_PRIORITY: tuple[str, ...] = (COMMITTED, PARKED)
"""Which state survives when `fold_cycles` collapses several executions into one node: LAST wins.

The fold is a projection over a *class* of executions, so it has to answer what one node says
about many. An agent loop parked at its third `review` (`review, review#2, review#3(parked)`)
folds to a **parked** node in the cycle view, the default view.

Ordered by *what a reader has to act on*: a run sitting at a park is the live fact, and a sibling
execution of the same op that committed earlier leaves it live.

| state                                | rank (`_rank`) | producer                            |
|--------------------------------------|----------------|-------------------------------------|
| `COMMITTED`                          | lowest         | `Node.state`'s default              |
| `PARKED`                             | above it       | `pending_key`'s node, or `states`   |
| any other (`refused`, `not-reached`) | above both     | none yet                            |

The tuple ranks the states that have a producer, and an **unranked state outranks every ranked
one**, so a state that gains a producer surfaces through the fold from its first use. Extending
the tuple is appending a word, in increasing order of what it demands of a reader."""


def _rank(state: str) -> int:
    """A state's fold priority. An unknown state ranks above every known one, so a fold keeps a
    fact it has no vocabulary for and shows it."""
    return STATE_PRIORITY.index(state) if state in STATE_PRIORITY else len(STATE_PRIORITY)


def format_cost(usd: float) -> str:
    """A measured cost, rendered so a REAL one reads as nonzero.

    A live gpt-5-nano turn can cost under $0.00005, which `.4f` renders `$0.0000`:
    indistinguishable from free, the claim the `None`/`0.0` distinction exists to avoid making.

    One helper because every renderer of a cost spells it, and one spelling keeps them
    agreeing."""
    return f"${usd:.6f}" if 0 < usd < 0.001 else f"${usd:.4f}"


def format_duration(ns: int) -> str:
    """A measured duration in a unit chosen by its size, so a positive one never reads as zero:
    nanoseconds under a microsecond, whole microseconds under a millisecond, milliseconds to a
    tenth under ten, and whole milliseconds above. One helper for every renderer, as
    `format_cost` is."""
    if ns < 1_000:
        return f"{ns}ns"
    if ns < 1_000_000:
        return f"{ns / 1e3:.0f}µs"
    return f"{ns / 1e6:.1f}ms" if ns < 10_000_000 else f"{ns / 1e6:.0f}ms"


def kind_of(key: str) -> str:
    """A node's kind, from its key alone. FRAMES are stripped first (`bare_name`), both a
    `scoped(...)` atom and a gather coordinate, so a `ledger;` op inside a frame is kind `ledger`:
    the frame says where it lives, and the op says what it is."""
    return next((kind for tag, kind in KINDS if bare_name(key).startswith(tag)), "step")


def bare_name(key: str) -> str:
    """A key with every FRAME dropped (both `scoped(...)` atoms and gather coordinates), leaving
    the canonical name the author's op composed.

    **Peel one leading term at a time and stop at an ARM**: the walk `keys.frame.past_frames`
    makes, with the widest drop set, so every leading term is a frame until an arm says the op's
    own key has begun. `ARM_TAGS` is closed, so that boundary is decidable.

    **It stops at a foreign head, where `keys.frame.split_frames` peels the frames behind one.**
    Both callers here want this answer: `kind_of` matches `$awaitEvent:` as a node kind, and
    `ledger_collisions` meets only unwrapped keys. A caller asking about CONTAINMENT wants
    `split_frames`.

    **One term per step, to a fixed point**, because `keys.frame.unframed` LEAPS. With `KINDS`'
    tags, from `rec:0;step;llm;ledger;dup:m1` it returns `ledger;dup:m1`, reading past the `step`
    arm that `keys.frame.STEP_ARM` bars structural rules from reading past, so two runs of one
    author-named step would report as a lost ledger row. A walk that peels one term at a time
    stops at the first arm it meets, here `step`.

    Named and shared so both callers use one normalization: `kind_of` asks *what kind of node is
    this*, `ledger_collisions` asks *is this the same identity as that one*.

    **It answers a different question from `fold_cycles`:**

    | function      | asks                      | drops                      | a `sub:` pair  |
    |---------------|---------------------------|----------------------------|----------------|
    | `bare_name`   | what op is this           | every frame, `sub:` and    | one identity   |
    |               |                           | `task:` included, up to    |                |
    |               |                           | the first known OP tag     |                |
    | `fold_cycles` | what program position is  | the coordinates whose      | two positions  |
    |               | this                      | declared role is in its    |                |
    |               |                           | drop set                   |                |

    Looking past `sub:` is right for both callers here: a ledger append inside a subagent is still
    an append of that id."""
    rest = key
    while True:
        head, separator, tail = rest.partition(TERM_SEPARATOR)
        tag = head.partition(TAG_SEPARATOR)[0]
        if not separator or tag.startswith(FOREIGN_SIGIL):
            return rest
        if tag in ARM_TAGS and tag not in FRAME_ARMS:
            return rest
        rest = tail


def strip_branches(key: str) -> str:
    """Drop every `gather:{g},{i};` frame: the branch coordinate."""
    while (match := BRANCH.match(key)) is not None:
        key = key[match.end() :]
    return key


def branch_path(key: str) -> tuple[tuple[int, int], ...]:
    """The `(gather ordinal, branch index)` pairs a key sits under, outermost first."""
    path: list[tuple[int, int]] = []
    while (match := BRANCH.match(key)) is not None:
        path.append((int(match.group(1)), int(match.group(2))))
        key = key[match.end() :]
    return tuple(path)


@dataclass(frozen=True)
class Node:
    """One node of a run graph: an op that committed (or, in a folded view, a class of them)."""

    key: str
    kind: str
    occurrence: int = 1
    path: tuple[tuple[int, int], ...] = ()
    count: int = 1  # how many executions this node stands for: 1 unrolled, 1 or more folded
    state: str = COMMITTED
    cost: float | None = None
    """Dollars attributed to this node, summed over its executions when folded.

    **`None` means UNMEASURED**, where `0.0` means measured and free; a default of `0.0` would
    report a plausible number for a measurement that never happened.

    | value   | producer's case                                                |
    |---------|----------------------------------------------------------------|
    | dollars | a model call whose usage carried a price                       |
    | `0.0`   | a model call whose usage carried no price (measured and free)  |
    | `None`  | a tool node: a TOOL span has no `effective.cost.usd` at all    |

    `telemetry.measurements` folds spans and `telemetry.sidecar_measurements` folds a JSONL
    sidecar, both into the mapping this field is filled from. They can key on op keys because
    `traced` reads `layers.current_placement()`, so the domain layer sees the placed key."""

    duration_ns: int | None = None
    """Wall-clock attributed to this node, summed over its executions when folded.
    `None` means unmeasured (see `cost`)."""

    members: tuple[str, ...] = ()
    """In a folded view, the UNROLLED keys this node stands for: the drill-down.

    The fold keeps every key it groups, so a cycle projection unrolls back to any specific step
    within it. The tape is the ground truth and the view is a projection over it: a folded
    `ask x100` still knows the hundred keys it came from, and the checkpoint store answers each
    of them. In a declared-graph tool the cycle is the primitive, and the individual iterations
    may never have been recorded as distinct things at all."""

    frames: tuple[str, ...] = ()
    """The scope frames this node sits inside, outermost first: the CONTAINMENT relation.

    | field     | relation        | answers                                              |
    |-----------|-----------------|------------------------------------------------------|
    | `members` | collapses peers | *show me the hundred executions this one stands for* |
    | `frames`  | nests           | *show me what this one is inside*                    |

    A machine run's `d:1;state:draft;step;tool:apply_fix` reports `('d:1', 'state:draft')` here
    and keeps `step;tool:apply_fix` as its own identity, so a renderer draws the trajectory as a
    tree.

    Minted once, in the projector, by `frame.split_frames`: the walk `past_frames` already
    performs. Every consumer that wants the nesting reads it here rather than re-parsing the key,
    so the shaping is shared along with the readers.

    A node's identity is `frames` and `key` together, and is derived rather than stored: the
    partition reconstructs the key, so a second field would be a second spelling of one fact."""

    @property
    def steps(self) -> tuple[str, ...]:
        """The unrolled keys this node stands for: its `members`, or in an unrolled graph, whose
        nodes fold nothing, its own."""
        return self.members or (self.key,)

    order: int = 0
    """Where this node ran: its index in the tape, and under a fold the MINIMUM over `members`.

    The one field a reader cannot recompute from a key. `kind`, `occurrence`, `path` and `frames`
    are all functions of the name; position is a fact about the run, so a projection that drops it
    loses it. `effective.graph.layout.prepare` derives the same number from a node's index in
    `graph.nodes`. This field carries it to a renderer that skips the layout IR, such as the tree
    pane, which sorts each level by it.

    The minimum, so a folded node sorts where its earliest execution ran. That agrees with the
    order `regroup` emits nodes in, so the field and the node order agree on every graph."""


@dataclass(frozen=True)
class Edge:
    src: str
    dst: str
    count: int = 1


@dataclass(frozen=True)
class RunGraph:
    """A run's graph. `cyclic` records which projection this is: the unrolled DAG is acyclic by
    construction, and the folded view may contain cycles, the loops the program has."""

    run_id: str
    nodes: tuple[Node, ...] = ()
    edges: tuple[Edge, ...] = ()
    cyclic: bool = False
    dropped: tuple[str, ...] = field(default=())
    """Which axes this projection dropped: the view's own statement about itself.

    `fold_cycles` names the grammar's occurrence qualifier and then each role in `drop`, so
    `("occurrence", "index")` is exact about a graph that still carries every `Name` on every key.
    The label names what was dropped and no more: a label reading `"scope"` where a `sub:` frame
    survived would claim more than the projection did."""

    hidden: tuple[str, ...] = field(default=())
    """The nodes `restrict` stopped DRAWING: selection's counterpart to `dropped`, which records
    the fold.

    Listing them keeps filtering *a projection*. Every key here is still one the checkpoint store
    answers to, so a viewer that hid the tool calls can always ask what they were. A view that
    omitted nodes without listing them would be a second, lossy bookkeeper (the two-bookkeepers
    rule, one level out)."""

    unclaimed: tuple[str, ...] | None = field(default=None)
    """The keys whose INNERMOST term the source map could not read, which makes `dropped`
    checkable.

    | value           | the projection                                                     |
    |-----------------|--------------------------------------------------------------------|
    | `None`          | consulted no map (`project`, the unrolled graph)                   |
    | `()`            | reached every key: the ordinary case, a tape whose ops the         |
    |                 | substrate minted and whose payloads it registered                  |
    | some keys       | met a domain the map has not been told about, at these keys        |

    A projection substitutes only coordinates some registered variant claims, so a fold over keys
    the registry has never been told about drops NOTHING while still reporting the roles it was
    asked for: `dropped` states the request, and this field states the reach.

    **Innermost, because every op carries an arm and every arm binds any payload.** `op_key` puts
    `step;`/`ledger;`/`event;` on the front, each registered as a trailing splice, so "some variant
    decoded this" is true of every recorded key whatever sits behind it. `step;llm;myown:3` is the
    case this field catches: a namespace nobody registered, carrying an integer coordinate that
    declares no role, under an arm that decodes."""

    @property
    def executions(self) -> int:
        """How many op executions this graph stands for: invariant across `fold_cycles` and
        `project`, so a folded view shows fewer nodes and the same number of executions."""
        return sum(node.count for node in self.nodes)


DEPTH_TAG = "d"
"""The tag of the frame `effective.combinators.depth_frame` mints around each descent level."""


class FoldedLevel(ValueError):
    """A folded node's level frame stands for many levels, so it reads as no one level."""

    def __init__(self, key: str, frame: str) -> None:
        super().__init__(key, frame)
        self.key = key
        self.frame = frame

    def __str__(self) -> str:
        return f"{self.key!r} was folded and holds no one level ({self.frame!r}); read its members"


def levels_of(node: Node) -> tuple[int, ...]:
    """The descent levels `node` runs inside, outermost first: a `fixpoint` round is its level.

    | the node                              | levels                        |
    |---------------------------------------|-------------------------------|
    | outside any descent                   | `()`                          |
    | in one `fixpoint`, at round `k`       | `(k,)`                        |
    | an op of a loop round `k` runs        | `(k, j)`: outer, then its own |
    | folded, its levels dropped as `d:*`   | `FoldedLevel`: read `members` |

    A per-round check joins round `k` to the nodes with `levels_of(node)[0] == k`, so it reads
    the round from the frames `from_keys` already split rather than from the key's spelling."""
    levels: list[int] = []
    for frame in node.frames:
        tag, _, level = frame.partition(TAG_SEPARATOR)
        if tag != DEPTH_TAG:
            continue
        if atom_kind(level) is not Kind.INTEGER:
            raise FoldedLevel(node.key, frame)
        levels.append(int(level))
    return tuple(levels)


def from_keys(
    run_id: str,
    keys: Sequence[str],
    *,
    states: Mapping[str, str] | None = None,
    pending: Key | None = None,
    # `float | None` / `int | None`, matching this function's own `(None, None)` default,
    # `Node.cost`/`Node.duration_ns`. `telemetry.measurements` produces a `None` cost for a
    # TOOL span, which a `tuple[float, int]` would refuse.
    telemetry: Mapping[str, tuple[float | None, int | None]] | None = None,
) -> RunGraph:
    """The UNROLLED graph: one node per recorded op, edges in commit order.

    | argument  | supplies                                  | its producer                     |
    |-----------|-------------------------------------------|----------------------------------|
    | `keys`    | one node per element, in order            | a row some engine wrote, read    |
    |           |                                           | back by a reader such as         |
    |           |                                           | `effective.checkpoints.keys`     |
    | `states`  | a state for a key already in `keys`       | the caller                       |
    | `pending` | the await the run is suspended on:        | no engine row; a caller derives  |
    |           | **where the run is now**, appended after  | it from the park reader with     |
    |           | the last recorded key, with an edge from  | `effective.parked.pending_key`   |
    |           | it                                        |                                  |

    `keys` is engine-normalized, so this works identically on either engine. A pending await has
    no checkpoint on either engine; the caller hands it in as a plain `Key`, so this module stays
    a pure function of strings and never learns what a `ParkedTask` is. The *whole* difference
    between a finished run's graph and a parked run's is one trailing node.

    **`pending` is its own parameter because `states` maps only keys already in `keys`.** A
    `states` entry for any other key is ignored (pinned in `test_graphview.py`). Letting `states`
    introduce nodes would make `keys` stop meaning "what a reader returned": the same record, two
    projections, one silently assumed to be the other. The pending node's state still comes from
    `states`, defaulting to `PARKED`: pass `states={key: …}` to say something else about it.

    Commit order is the edge relation:

    | the edge joins                                    | it means                             |
    |---------------------------------------------------|--------------------------------------|
    | two ops in one branch, or two ops outside gathers | program order                        |
    | the op before a gather and its first branch op,   | program order into and out of the    |
    | or the last branch op to commit and the op after  | gather; which branch is first or     |
    | the gather                                        | last is the race (`prepare.classify` |
    |                                                   | marks these `gather` and `join`)     |
    | two *different* concurrent gather branches        | "these committed in this order in    |
    |                                                   | this run": the branches race         |
    """
    # `pending` arrives as a `Key` (an identity `pending_key` composed) and is flattened HERE,
    # once, on the way into the projection: the exit `checkpoints.keys()` is for the recorded
    # half. Everything below this line is text, because a projection does string work on names:
    # stripping branch prefixes, folding occurrence suffixes, laying out labels.
    pending_text = None if pending is None else pending.display()
    ordered = (*keys, pending_text) if pending_text is not None else tuple(keys)
    # the pending node's state defaults to PARKED; an explicit `states` entry still wins
    resolved = {**({pending_text: PARKED} if pending_text is not None else {}), **(states or {})}
    nodes = tuple(
        Node(
            key=key,
            kind=kind_of(key),
            occurrence=split_occurrence(key)[1] or 1,
            path=branch_path(key),
            frames=split_frames(key)[0],
            order=index,
            state=resolved.get(key, COMMITTED),
            # `(None, None)` for a key absent from the mapping, so it is unmeasured, and a
            # `telemetry=None` caller measures nothing at all. Both stay distinct from a measured
            # zero (see `Node.cost`).
            cost=(telemetry or {}).get(key, (None, None))[0],
            duration_ns=(telemetry or {}).get(key, (None, None))[1],
        )
        for index, key in enumerate(ordered)
    )
    edges = tuple(Edge(a, b) for a, b in pairwise(ordered))
    return RunGraph(run_id=run_id, nodes=nodes, edges=edges)


def fold_cycles(
    graph: RunGraph,
    *,
    drop: tuple[type[Role], ...] = (Index,),
    keymap: KeyMap | None = None,
) -> RunGraph:
    """Project the unrolled DAG down onto the PROGRAM's shape: drop occurrence, branch and scope.

    It is π on the key's coordinate tuple: drop the occurrence and the coordinates whose role is
    in `drop`, and group what remains. The relational sense and the geometric sense are the same
    operation here, and the implementation is the group-by that implies. The trace repeats a
    SHAPE, so folding it recognizes the same shape twice.

    The unrolling coordinates become `*` and the program position stays:

    | unrolled keys                                    | folded node             | `count` |
    |--------------------------------------------------|-------------------------|---------|
    | `ask`, `ask#2`, `ask#3`                          | `ask`                   | 3       |
    | `gather:0,0;fetch`, `gather:0,1;fetch`           | `gather:*,*;fetch`      | 2       |
    | `d:0;step;tool:judge` … `d:3;step;tool:judge`    | `d:*;step;tool:judge`   | 4       |

    Edges collapse the same way and carry how many times they were taken, so a 300-node agent
    trace becomes a handful of boxes with numbers on the arrows.

    **`drop=` is the quotient, read from what each coordinate declared at its mint.** It answers
    the case a per-tag table could not: `govern:{gate},{run_id},pass-n={n}` is one term carrying a
    name, a run and an index, so a set keyed by tag has two answers and both lose something. It
    also says what it dropped: every node's key is a `ProjectedKey`'s display, which renders a
    dropped coordinate as `*`, a spelling every store refuses.

    **`keymap=` is where a CONSUMER supplies its own tags.** `build/key-registry.json` is built
    from `src/` and `examples/`, so a fixture minting `talk:{ident}` declares `Index` at its own
    mint and hands the fold a map built from its own file (`KeyMap.including`).

    **What makes a coordinate an `Index`**: its values index repetitions of the SAME code.
    `sub:planner` and `sub:critic` run different prompts and tools, so they are two program
    positions and declare `Name`; `talk:amber` and `talk:birch` run the identical lane, so they are
    one position executed twice, however the coordinate is spelled. Index-versus-name is a tell,
    not the test, which is why `Index` takes a `str`.

    **The result may be cyclic**: a loop the trace had unrolled into a chain
    (`ask → act → ask#2 → act#2`) folds back into the loop the program contains
    (`ask → act → ask`). The trace unrolls a cycle in the program into a chain, and the fold
    rolls the chain back up.

    Self-edges are kept: a step that immediately repeats (`ask → ask#2`) folds to `ask → ask`,
    the picture of a retry loop.

    **State folds by `STATE_PRIORITY`**, so a run parked at its third `review` shows as parked in
    the cycle view; first-node-wins would show it committed."""
    resolved = keymap if keymap is not None else _source_map()
    projected = {node.key: _role_projection(node.key, drop, resolved) for node in graph.nodes}
    return regroup(
        graph,
        lambda key: projected[key].display(),
        dropped=("occurrence", *sorted(cls.role for cls in drop)),
        unclaimed=tuple(key for key, p in projected.items() if not p.claimed),
    )


@cache
def _source_map() -> KeyMap:
    """The registry `drop=` reads, loaded once. A caller with its own tags passes `keymap=`."""
    return KeyMap.load()


def _role_projection(key: str, drop: tuple[type[Role], ...], keymap: KeyMap) -> ProjectedKey:
    """A key with every coordinate whose declared ROLE is in `drop` replaced by `*`.

    The answer comes from what each coordinate declared at its mint, so one term mixing roles
    (`govern:{gate},{run_id},pass-n={n}`) gets an answer per coordinate; its tag alone would give
    one answer for all of them.

    The occurrence suffix is split off before the roles are read, because `#N` is the grammar's
    own qualifier on a whole key and no coordinate declares it.

    It returns the `ProjectedKey`, with its text inside, because `claimed` tells a caller whether
    the map reached this key at all, and the fold reports that as `RunGraph.unclaimed`."""
    return keymap.project(split_occurrence(key)[0], drop=drop)


def regroup(
    graph: RunGraph,
    position: Callable[[str], str],
    *,
    dropped: tuple[str, ...],
    unclaimed: tuple[str, ...] | None = None,
) -> RunGraph:
    """Group a graph's nodes by `position` and sum what they carried: the aggregation half of
    **every** projection here, extracted so a new quotient supplies only its own equivalence.

    `position` IS the quotient: keys mapping to the same string are one node. The rest is the
    arithmetic that holds whatever the quotient is:

    | field                          | folds by                                              |
    |--------------------------------|-------------------------------------------------------|
    | `count`                        | sum                                                   |
    | `cost`, `duration_ns`          | sum of the measured values; `None` when no member was |
    |                                | measured                                              |
    | `members`                      | concatenation of each node's `members`, or its key    |
    | `state`                        | the highest `_rank`                                   |
    | `order`                        | minimum                                               |
    | `occurrence`, `path`, `frames` | recomputed from the folded key                        |
    | `kind`                         | the first node's                                      |
    | an edge                        | one per folded `(src, dst)` pair, its count the sum   |
    |                                | of the counts of the input edges that map onto it     |
    """
    folded = {node.key: position(node.key) for node in graph.nodes}
    executions: Counter[str] = Counter()
    # Folded telemetry sums only what was MEASURED, and stays `None` when nothing under the fold
    # was: a `Counter` would turn "no member was measured" into `0`, the measured zero
    # `Node.cost` keeps apart from `None` at the leaf.
    cost: dict[str, float] = {}
    duration: dict[str, int] = {}
    for node in graph.nodes:
        executions[folded[node.key]] += node.count
        if node.cost is not None:
            cost[folded[node.key]] = cost.get(folded[node.key], 0.0) + node.cost
        if node.duration_ns is not None:
            duration[folded[node.key]] = duration.get(folded[node.key], 0) + node.duration_ns
    members: dict[str, list[str]] = {}
    state: dict[str, str] = {}
    # `order` folds as the MINIMUM, so a folded node sorts where its earliest execution ran. Every
    # other field here sums, ranks or accumulates; `order` takes the minimum over the whole group,
    # which the group's representative alone does not carry.
    order: dict[str, int] = {}
    for node in graph.nodes:
        members.setdefault(folded[node.key], []).extend(node.steps)
        name = folded[node.key]
        if name not in state or _rank(node.state) > _rank(state[name]):
            state[name] = node.state
        order[name] = min(order.get(name, node.order), node.order)
    seen: dict[str, Node] = {}
    for node in graph.nodes:
        name = folded[node.key]
        if name not in seen:
            # EVERY field of `Node`, spelled out: a field left to its default would answer about
            # a coordinate the projection never computed. Check the call against
            # `dataclasses.fields(Node)` when the type grows.
            #
            # `occurrence` and `path` are recomputed from the FOLDED key, because the quotient
            # may have dropped exactly those coordinates (`fold_cycles` declares that it does).
            # Reading them off the folded name keeps the node agreeing with its own key whatever
            # the quotient removed.
            seen[name] = Node(
                key=name,
                kind=node.kind,
                occurrence=split_occurrence(name)[1] or 1,
                path=branch_path(name),
                frames=split_frames(name)[0],
                order=order[name],
                count=executions[name],
                state=state[name],
                cost=cost.get(name),
                duration_ns=duration.get(name),
                members=tuple(members[name]),
            )
    # Summed by `count`, so a graph already folded (several runs' graphs, regrouped by key)
    # keeps what each of its edges stood for.
    edge_counts: Counter[tuple[str, str]] = Counter()
    for edge in graph.edges:
        if edge.src in folded and edge.dst in folded:
            edge_counts[folded[edge.src], folded[edge.dst]] += edge.count
    edges = tuple(Edge(src, dst, count) for (src, dst), count in edge_counts.items())
    return RunGraph(
        run_id=graph.run_id,
        nodes=tuple(seen.values()),
        edges=edges,
        cyclic=has_cycle(seen, edges),
        dropped=dropped,
        hidden=graph.hidden,  # a filter's left-out nodes, whose keys the fold leaves as they were
        unclaimed=unclaimed,
    )


def phased(graph: RunGraph, of: Callable[[str], str]) -> RunGraph:
    """A run's graph in the phases a person names: each op under the phase `of` names for its key,
    the ledger reads hidden, and the edges through them contracted.

    | in the result            | is                                                             |
    |--------------------------|----------------------------------------------------------------|
    | a node                   | one phase, of kind `phase`, since it holds ops of every kind   |
    | its `members`            | the steps, waits, and rows it ran, their cost and time summed  |
    | its `count`              | 1: the run reached the phase, however many ops it ran there    |
    | an edge                  | the run went from one phase to the other, counted once         |

    `of` is asked about every key left to draw, the engine's own among them: `governed`, which a
    run under a policy records first, and on Postgres the `$awaitEvent:` record of an await once
    it is answered.

    An edge between two ops of one phase is left to the order of its members. Drawn over several
    runs, where counts sum, a phase's count is how many of them reached it."""
    grouped = regroup(restrict(graph, lambda node: node.kind != "read"), of, dropped=())
    nodes = tuple(replace(node, kind="phase", count=1) for node in grouped.nodes)
    edges = tuple(replace(edge, count=1) for edge in grouped.edges if edge.src != edge.dst)
    return replace(
        grouped,
        nodes=nodes,
        edges=edges,
        cyclic=has_cycle((node.key for node in nodes), edges),
    )


# --- π, with the axes DISCOVERED rather than declared -----------------------------------------

type Column = tuple[int, str, int]
"""One coordinate position in the tape's space: `(term index, tag, coordinate index)`.

A key is a POINT (one value per column) and the tape is a set of points, so *a view is a choice
of which coordinates to keep*. The columns are more than `(position, occurrence, branch)`: a
lane's `talk:{ident}`, the `depth=` inside a grant's event name, a ledger `event_id` and a cart's
`item:{sku}` are columns too. The space is as wide as the grammar, so the columns are read off the
parse."""


def _point(key: str) -> tuple[tuple[str, ...], dict[Column, str]] | None:
    """A key as its tag sequence and one value per coordinate column, or `None` for a key outside
    the language. The occurrence suffix comes off first: it is an axis by definition."""
    try:
        terms = parse(split_occurrence(key)[0]).terms
    except KeySyntaxError:
        return None
    point: dict[Column, str] = {}
    for t, term in enumerate(terms):
        for c, coordinate in enumerate(term.coordinates):
            point[(t, term.tag, c)] = coordinate.path
    return tuple(term.tag for term in terms), point


def _determines(rows: Sequence[Mapping[Column, str]], a: Column, b: Column) -> bool:
    """`a -> b`: every row carries both columns, and rows that agree on `a` agree on `b`. A
    functional dependency, read off the tape where `fold_cycles` reads a declaration."""
    seen: dict[str, str] = {}
    for row in rows:
        if a not in row or b not in row:
            return False
        if seen.setdefault(row[a], row[b]) != row[b]:
            return False
    return True


def axes(graph: RunGraph) -> dict[tuple[str, ...], frozenset[Column]]:
    """The unrolling columns this tape has: the quotient, DISCOVERED, per tag sequence.

    The moves read structure alone, and no tag name appears in any of them:

    | move                        | drops                                                     |
    |-----------------------------|-----------------------------------------------------------|
    | **seed**                    | a column that varies and whose atoms are all              |
    |                             | `Kind.INTEGER`: a counter the program walked, the `Index` |
    |                             | role read structurally                                    |
    | **closure under bijection** | a column that DETERMINES and IS DETERMINED BY one already |
    |                             | dropped, repeated to a fixed point                        |
    | (kept)                      | a column merely *determined by* a dropped one; a constant |
    |                             | column                                                    |

    Two mutually determining columns are one axis under two names, and collapsing one while
    keeping the other reduces nothing; a lane's ident is in bijection with its gather branch, so
    the closure drops it with the branch. A column merely *determined by* a dropped one is kept,
    so `rubric:systems;step;llm:score` and `rubric:story;step;llm:score` stay two nodes: the
    branch determines the rubric, and a rubric leaves the branch open. A constant column is kept
    because nothing unrolls along it, and two constant columns are trivially mutually
    determining, so without the seed's `varies` test every column would collapse whenever a tape
    has one row.

    The closure is confluent, so the quotient is the same whatever order the columns are visited
    in.

    **This is a projection of the TAPE, so it is data-dependent by construction**: one program
    folds differently across runs, because a cart with one line has no axis to fold. That suits
    a view whose job is to make *this* run legible; cross-version alignment needs the fixed
    quotient, and `fold_cycles` keeps that job."""
    grouped: dict[tuple[str, ...], list[dict[Column, str]]] = {}
    for node in graph.nodes:
        if (point := _point(node.key)) is not None:
            grouped.setdefault(point[0], []).append(point[1])
    found: dict[tuple[str, ...], frozenset[Column]] = {}
    for tags, rows in grouped.items():
        columns = sorted({column for row in rows for column in row})
        varies = {c: len({row[c] for row in rows if c in row}) > 1 for c in columns}
        dropped = {
            c
            for c in columns
            if varies[c] and all(atom_kind(row[c]) is Kind.INTEGER for row in rows if c in row)
        }
        while True:
            more = {
                c
                for c in columns
                if c not in dropped
                # No `varies[c]` guard here: every dropped column varies (the seed requires it,
                # and the closure adds only by bijection with one that does), so a column in
                # bijection with one of them varies too, and the guard could never fail. A
                # mutation check confirmed it.
                and any(_determines(rows, c, d) and _determines(rows, d, c) for d in dropped)
            }
            if not more:
                break
            dropped |= more
        found[tags] = frozenset(dropped)
    return found


def _projected(key: str, found: Mapping[tuple[str, ...], frozenset[Column]]) -> str:
    """`key` with its unrolling coordinates elided: the label of the position it stands for.

    **Coordinates go, and every term stays.** A term that loses every coordinate keeps its bare
    tag, which the grammar already reads as a qualifier. The label is more verbose than
    `fold_cycles`' output, and the rule needs no special case: eliding `item:oat-milk` to `item`
    needs no rule about which terms are frames and which carry the identity, and the surviving
    tag says the node sits inside a collapsed scope."""
    try:
        terms = parse(split_occurrence(key)[0]).terms
    except KeySyntaxError:
        return key
    drop = found.get(tuple(term.tag for term in terms), frozenset())
    rendered = []
    for t, term in enumerate(terms):
        # `Coordinate.render` keeps a coordinate's NAME, which is part of its identity (`depth=1`
        # and `1` differ); rendering from `.path` alone would let an optional coordinate alias a
        # bare one in the label. The dependency arithmetic above compares paths: `depth=1` and
        # `depth=2` differ in the value, which is the axis.
        kept = tuple(
            coordinate
            for c, coordinate in enumerate(term.coordinates)
            if (t, term.tag, c) not in drop
        )
        # Rebuild the TERM and let the grammar render it. A foreign term that wraps our key joins
        # its payload with `:` (the bytes the engine wrote), and a hand-rolled `;` join emits
        # `$awaitEvent;review:m1`, which parses as a DIFFERENT valid key, so nothing downstream
        # can notice.
        rendered.append(
            ProjectedTerm(term.tag, kept, foreign=term.foreign, wraps_payload=term.wraps_payload)
        )
    return render_terms(tuple(rendered))


def project(graph: RunGraph) -> RunGraph:
    """π over the tape's own coordinate space: `fold_cycles`' sibling, with nothing declared.

    `fold_cycles` reads a role DECLARED at the mint, which is nominal typing: a coordinate is an
    axis because its producer said so. A coordinate nobody declared (a depth echoed inside an
    event name, a ledger id minted by a domain) is out of its reach, so this asks the tape.

    | function      | its axes            | so                              | for            |
    |---------------|---------------------|---------------------------------|----------------|
    | `fold_cycles` | declared            | stable across runs              | alignment and  |
    |               |                     |                                 | equivalence    |
    | `project`     | discovered (`axes`) | sharper, moving with its data   | a dashboard    |
    """
    found = axes(graph)  # once per graph: the quotient is a property of the whole tape
    return regroup(graph, lambda key: _projected(key, found), dropped=("discovered-axes",))


# --- SELECTION: choose the ROWS, where π chose the columns ----------------------------------


def restrict(graph: RunGraph, where: Callable[[Node], bool]) -> RunGraph:
    """Selection over the graph's nodes: keep what a viewer asked to see, and CONTRACT the rest.

    The relational sibling of `project`, and the two are orthogonal: π collapses coordinate
    *columns*, selection chooses *rows*. As selection it composes with the fold, and either order
    is meaningful (`restrict(project(g), …)` filters the program's shape, `project(restrict(g, …))`
    folds what survived).

    **Edges contract.** Hiding the tool calls between two ledger rows still draws the edge between
    them; deleting it would break the view into disconnected islands, worse than the unfiltered
    one. So a kept node reaches out through the hidden region and lands on whatever kept nodes it
    can reach.

    A contracted edge carries the **flow along its path**: the minimum edge count on the way,
    summed over the distinct paths that arrive.

    | the hidden region is                           | the count is                             |
    |------------------------------------------------|------------------------------------------|
    | a chain (a sequence of steps)                  | exact                                    |
    | a fan (a branch)                               | exact                                    |
    | a diamond                                      | approximate: the same traffic can be     |
    |                                                | counted along both routes                |

    A run produces chains and fans. The diamond row is stated so a reader can reproduce every
    count this draws.

    `where` is a predicate the CALLER brings, so `Node` carries no `salient` field: a parked
    await is the interesting node when you are answering it and noise when you are auditing the
    record."""
    kept = {node.key: node for node in graph.nodes if where(node)}
    if len(kept) == len(graph.nodes):
        return graph
    outgoing: dict[str, list[Edge]] = {}
    for edge in graph.edges:
        outgoing.setdefault(edge.src, []).append(edge)

    flow: Counter[tuple[str, str]] = Counter()
    for source in kept:
        # Walk out through the HIDDEN region only; a kept node ends the walk as its destination,
        # so `a -> b -> c` with all three kept stays two edges, `a -> b` and `b -> c`.
        stack: list[tuple[str, int]] = [(source, 0)]
        seen: set[str] = {source}
        while stack:
            at, carried = stack.pop()
            for edge in outgoing.get(at, ()):
                reaching = edge.count if carried == 0 else min(carried, edge.count)
                if edge.dst in kept:
                    flow[(source, edge.dst)] += reaching
                elif edge.dst not in seen:
                    seen.add(edge.dst)
                    stack.append((edge.dst, reaching))
    edges = tuple(Edge(src, dst, count) for (src, dst), count in flow.items())
    return RunGraph(
        run_id=graph.run_id,
        nodes=tuple(kept.values()),
        edges=edges,
        cyclic=has_cycle(kept, edges),
        dropped=graph.dropped,
        hidden=tuple(
            dict.fromkeys((*graph.hidden, *(n.key for n in graph.nodes if n.key not in kept)))
        ),
        unclaimed=graph.unclaimed,  # selection chooses rows; it consults no map of its own
    )


def has_cycle(nodes: Iterable[str], edges: Iterable[Edge]) -> bool:
    """Whether a directed graph contains a cycle: Kahn's algorithm, peeling the sources.

    A self-edge check finds only one-node loops; peeling also finds `ask -> act -> ask`, a
    two-node loop with no self edge. The unrolled graph always answers False here, since the
    occurrence index makes every repeat a distinct node; the folded one answers True exactly when
    the program loops."""
    remaining = {node: 0 for node in nodes}
    outgoing: dict[str, list[str]] = {node: [] for node in remaining}
    for edge in edges:
        if edge.src not in remaining or edge.dst not in remaining:
            continue
        outgoing[edge.src].append(edge.dst)
        remaining[edge.dst] += 1
    ready = [node for node, degree in remaining.items() if degree == 0]
    peeled = 0
    while ready:
        node = ready.pop()
        peeled += 1
        for successor in outgoing[node]:
            remaining[successor] -= 1
            if remaining[successor] == 0:
                ready.append(successor)
    return peeled < len(remaining)


_SHAPES: Mapping[str, tuple[str, str]] = {
    "step": ("[", "]"),
    "ledger": ("[(", ")]"),  # a cylinder: it writes to the canonical record
    "read": ("([", "])"),  # a stadium: it reads the canonical record
    "artifact": ("[/", "/]"),
    "await": ("{{", "}}"),  # a hexagon: the run can stop here
    "sleep": ("(", ")"),
}


def _ident(index: int) -> str:
    return f"n{index}"


def _label(text: str) -> str:
    """Escape a node label for Mermaid.

    Keys carry author text in their TERMINAL position, so a quote or a newline in an event id
    reaches the renderer. Unescaped, both break the diagram silently: `["he said "hi""]` is a
    parse error.

    Mermaid's flowchart documentation supports HTML character names as entity codes, so `#quot;`
    is doc-supported. `to_mermaid` also wraps every label in quotes (`n0["…"]`), the docs'
    recommended handling, and a raw `"` would terminate that wrapper.

    The render itself is unverified: it would need mermaid.js in-tree, a pinned and sandboxed npm
    toolchain (`infra/elkjs` is the precedent). `test_a_label_carrying_author_text_...` pins the
    property that would break the parse: every `"` inside the wrapper is emitted as `#quot;`."""
    return text.replace('"', "#quot;").replace("\n", "<br/>").replace("\r", "")


@dataclass(frozen=True)
class Collision:
    """One `event_id` written by more than one placed writer in a single run: a **placed-writer
    collision**.

    `writers` are the unrolled op keys that wrote it, so the report names the culprits along with
    the symptom, as a folded node's `members` is the fold's drill-down."""

    event_id: str
    writers: tuple[str, ...]

    @property
    def count(self) -> int:
        return len(self.writers)


def ledger_collisions(graph: RunGraph) -> tuple[Collision, ...]:
    """Where the two bookkeepers disagree: ledger appends the tape separates and the canonical
    record cannot.

    **A collision IS a fold, so this is a group-by over the view.** The defect is *one `event_id`,
    two placed writers*, and what makes a writer placed is exactly the coordinates a projection
    drops: occurrence, branch, and the enclosing frames. So two ledger keys sharing a `bare_name`
    is the definition of the defect, where any other test would be a heuristic for it.

    **It groups by `bare_name`, where `fold_cycles` would keep the `sub:` frame** (the table in
    `bare_name` sets the two side by side). The fold answers *what program position is this*, so
    two subagents are two positions. This asks *is this the same identity*, and two subagents
    appending one `event_id` is exactly the defect: the canonical record has no `sub:` coordinate
    to separate them with, so one of the rows is lost. `bare_name` looks past every frame down to
    the op tag, so it reports the pair; the two normalizations answer different questions and
    disagree on this pair by design.

    The scopes line up: a tape is per TASK, and the store-side refusal's predicate is per task. So
    the cross-generation idempotency this substrate documents as a FEATURE
    (`DurableHandler._respawn`: one row for a message triaged in generation 0 and again in 3)
    lives across tasks and is outside every tape this reads, and this detector reports none of it.

    | the run's ledger is on                       | the loss                                   |
    |----------------------------------------------|--------------------------------------------|
    | every store in the tree (`engines.sqlite`,   | refused at the append                      |
    | `ledger.PostgresLedger`,                     |                                            |
    | `handlers.recording`), which call            |                                            |
    | `ops.refuse_placed_writer_collision`         |                                            |
    | a `LedgerWriter` that ignores `writer`,      | lands, and a dashboard reading only the    |
    | which the protocol allows                    | checkpoint bookkeeper draws the run as     |
    |                                              | correct                                    |

    This is the read-path half (no schema change, both engines) that lets a surface say *the
    record disagrees with the tape* where it would otherwise render a confident wrong picture. It
    is a DETECTOR: it reports after the fact, and the store-side refusal is what prevents the loss.

    Takes the UNFOLDED graph (`from_keys(...)`); a folded one has already discarded the members
    this reports as culprits."""
    writers: dict[str, list[str]] = {}
    for node in graph.nodes:
        if node.kind == "ledger" and node.state == COMMITTED:
            writers.setdefault(bare_name(split_occurrence(node.key)[0]), []).append(node.key)
    return tuple(
        Collision(event_id=name.removeprefix(LEDGER_TAG), writers=tuple(keys))
        for name, keys in writers.items()
        if len(keys) > 1
    )


def to_mermaid(
    graph: RunGraph,
    *,
    direction: str = "TD",
    title: str | None = None,
    label: Callable[[Node], str] | None = None,
    group: Callable[[Node], str] | None = None,
) -> str:
    """Render a graph as a Mermaid flowchart: the portable target.

    Mermaid because it is TEXT: an agent reading a projection gets the same artifact a human looks
    at, and it survives into a report or a commit message unchanged.

    **Markdown on GitHub is what renders it.** `cards/render_html.py` ships a Vega bootstrap and
    the cards IR has no `Diagram` cell, so serving this to a browser needs a mermaid.js bootstrap.

    A node is labeled by its key, or by `label(node)` when the caller gives one; either label is
    escaped and carries the node's count, state and measurements, and node ids and edges stay
    tied to keys. Node labels carry the count when a folded node stands for more than one
    execution, and edge labels carry the traversal count when an edge was taken more than once.

    **`group=` draws each node inside a subgraph named by `group(node)`**, the groups in the order
    their first nodes appear, each laid out top to bottom while the groups run in `direction`.
    Mermaid keeps a subgraph's own direction only while none of its nodes links outside it, so an
    edge between two groups is drawn once between the groups, carrying the count of the edges it
    stands for."""
    ids = {node.key: _ident(i) for i, node in enumerate(graph.nodes)}
    lines = [f"graph {direction}"]
    if title:
        lines.insert(0, f"---\ntitle: {title}\n---")
    drawn: dict[str, str] = {}
    for node in graph.nodes:
        open_, close = _SHAPES.get(node.kind, ("[", "]"))
        name = node.key if label is None else label(node)
        text = _label(name if node.count == 1 else f"{name} x{node.count}")
        if node.state != COMMITTED:
            text = f"{text}<br/>({node.state})"
        # Each half is rendered only when MEASURED, as `effective.graph.layout.svg._detail` does:
        # an unmeasured node (`None`) renders no badge, where `$0.0000` would claim a measurement
        # nobody took (see `Node.cost`).
        #
        # `is not None`: a measured-and-free call is `0.0`
        # (`Usage.as_attributes()` always emits `effective.cost.usd`, so an unpriced model
        # produces exactly that), and a truthiness test would render it identically to `None`,
        # collapsing "this cost nothing" into "nobody measured this". Pinned by
        # `tests/test_graphview.py::test_a_measured_zero_renders_distinguishably_from_unmeasured`.
        badge = []
        if node.cost is not None:
            badge.append(format_cost(node.cost))
        if node.duration_ns is not None:
            badge.append(format_duration(node.duration_ns))
        if badge:
            text = f"{text}<br/>{' · '.join(badge)}"
        drawn[node.key] = f'  {ids[node.key]}{open_}"{text}"{close}'
    edges = [edge for edge in graph.edges if edge.src in ids and edge.dst in ids]
    if group is None:
        lines.extend(drawn.values())
        lines.extend(_edge(ids[edge.src], ids[edge.dst], edge.count) for edge in edges)
        return "\n".join(lines)
    lines.extend(_grouped(graph, edges, ids, drawn, group))
    return "\n".join(lines)


def _grouped(
    graph: RunGraph,
    edges: list[Edge],
    ids: dict[str, str],
    drawn: dict[str, str],
    group: Callable[[Node], str],
) -> list[str]:
    """`to_mermaid(group=...)`'s subgraphs, each with its nodes and the edges inside it, then one
    edge between two groups for the edges that cross between them."""
    of = {node.key: group(node) for node in graph.nodes}
    named = {name: _flow(t"g{index}") for index, name in enumerate(dict.fromkeys(of.values()))}
    lines: list[str] = []
    for name, ident in named.items():
        lines.append(_flow(t'  subgraph {ident}["{name}"]'))
        lines.append("  direction TB")
        lines.extend(line for key, line in drawn.items() if of[key] == name)
        lines.extend(
            _edge(ids[edge.src], ids[edge.dst], edge.count)
            for edge in edges
            if of[edge.src] == of[edge.dst] == name
        )
        lines.append("  end")
    across: Counter[tuple[str, str]] = Counter()
    for edge in edges:
        if of[edge.src] != of[edge.dst]:
            across[named[of[edge.src]], named[of[edge.dst]]] += edge.count
    lines.extend(_edge(src, dst, count) for (src, dst), count in across.items())
    return lines


def _edge(src: str, dst: str, count: int) -> str:
    """One edge's Mermaid statement, labeled with its traversal count when it was taken more than
    once."""
    arrow = f' -->|"x{count}"| ' if count > 1 else " --> "
    return f"  {src}{arrow}{dst}"


_SEQUENCE_TEXT = str.maketrans(
    {";": "#59;", "#": "#35;", "<": "#60;", ">": "#62;", "\n": " ", "\r": ""}
)
"""Mermaid ends a sequence statement at `;`, reads `#` as an entity's start and `<` as markup,
and a key can carry each, so each renders as its entity."""


def to_sequence(graph: RunGraph) -> str:
    """Render a run as a Mermaid sequence diagram: each branch's ops, in the order they committed.

    The participants are the workflow's main line, one per gather or race branch, and the world
    the ops reach. Each node is drawn on the branch it ran in, labeled with its key past the
    gather and race frames (`past_frames`):

    | node                        | drawn as                                                     |
    |-----------------------------|--------------------------------------------------------------|
    | an op                       | a message from the branch to the world                       |
    | an await                    | a note on the branch, then the world's reply if it committed |
    | a race's choice or endings  | a note on the branch that ran the race                       |

    Within a branch the messages are program order. Across branches commit order is one run's
    interleaving (`from_keys`), so the participants are ordered by coordinate, and by name where
    coordinates tie."""
    nodes = sorted(graph.nodes, key=lambda node: node.order)
    drawn = frozenset(branch_frames(node.key) for node in nodes)
    branches = sorted(
        {_branch(node.key, drawn) for node in nodes} - {()},
        key=lambda frames: (_coordinates(frames), frames),
    )
    lanes = {(): "run"} | {frames: "b" + str(i) for i, frames in enumerate(branches, 1)}
    lines = [_statement(t"sequenceDiagram"), _statement(t"  participant run as workflow")]
    for frames in branches:
        lane, name = lanes[frames], " / ".join(frames)
        lines.append(_statement(t"  participant {lane} as {name}"))
    lines.append(_statement(t"  participant world"))
    for node in nodes:
        branch = _branch(node.key, drawn)
        inner = split_frames(node.key)[0][len(branch_frames(node.key)) :]
        lane, label = lanes[branch], past_frames(node.key)
        if node.kind == "await":
            lines.append(_statement(t"  Note over {lane}: awaits {label}"))
            if node.state == COMMITTED:
                lines.append(_statement(t"  world-->>{lane}: {label}"))
        elif inner and is_race_record_frame(race := inner[-1]):
            lines.append(_statement(t"  Note over {lane}: {race} {label}"))
        else:
            lines.append(_statement(t"  {lane}->>world: {label}"))
    return "\n".join(lines)


@dataclass(frozen=True)
class Interleaved:
    """One op of an interleaving: the task that ran it, what it asked, and what the world answered,
    when the drawing shows an answer."""

    task: str
    label: str
    answer: str | None = None


def to_interleaving(ops: Sequence[Interleaved]) -> str:
    """Render task operations in the order the caller supplies. Tasks appear in first-use order,
    each as its own participant named by its task; each supplied answer follows its operation."""
    tasks = list(dict.fromkeys(op.task for op in ops))
    lanes = {task: _statement(t"t{i}") for i, task in enumerate(tasks, 1)}
    lines = [_statement(t"sequenceDiagram")]
    lines += [_statement(t"  participant {lanes[task]} as {task}") for task in tasks]
    lines.append(_statement(t"  participant world"))
    for op in ops:
        lane = lanes[op.task]
        lines.append(_statement(t"  {lane}->>world: {op.label}"))
        if op.answer is not None:
            lines.append(_statement(t"  world-->>{lane}: {op.answer}"))
    return "\n".join(lines)


@dataclass(frozen=True)
class Link:
    """One revision of a chain: its title, and the facts it records, in order."""

    title: str
    facts: tuple[tuple[str, str], ...] = ()


def to_chain(links: Sequence[Link], *, direction: str = "LR") -> str:
    """Render a chain of revisions as a Mermaid flowchart: one node per link in the order given,
    titled and listing its facts, each followed by the next. A label shows its text as written:
    the characters Mermaid would read as markup or as an entity are written as entities."""
    lines = [_flow(t"graph {direction}")]
    for i, link in enumerate(links):
        label = (t"{link.title}", *(t"{name}: {value}" for name, value in link.facts))
        lines.append(_flow(t'  c{i}["{label}"]'))
    lines += [_flow(t"  c{i - 1} --> c{i}") for i in range(1, len(links))]
    return "\n".join(lines)


_FLOW_TEXT = str.maketrans(
    {"#": "#35;", '"': "#quot;", "<": "#lt;", ">": "#gt;", "&": "#amp;", "\n": "<br/>", "\r": ""}
)
"""A flowchart label's text as Mermaid entities: `#` first among them, since it opens one."""


def _flow(template: Template) -> str:
    """One statement of a flowchart: the static text as written, and each hole's text as
    entities (`_FLOW_TEXT`). A tuple of templates in a hole is a label's lines, each rendered
    the same way, one to a line."""
    parts = []
    for item in template:
        match item:
            case str() as text:
                parts.append(text)
            case Interpolation(value=tuple() as lines):
                parts.append("<br/>".join(_flow(line) for line in lines))
            case Interpolation(value=value):
                parts.append(str(value).translate(_FLOW_TEXT))
            case unreachable:
                assert_never(unreachable)
    return "".join(parts)


def _branch(key: str, drawn: frozenset[tuple[str, ...]] = frozenset()) -> tuple[str, ...]:
    """The branch frames `key` ran under. A branch's await carries them at the head of its
    address, inside the await arm; an authored name can spell a branch frame too, so frames
    found deeper in the address count only when another node ran under them (`drawn`). The
    address alone cannot tell a scoped branch's await from an authored name that spells the same
    frames, so either can land on the wrong line."""
    if frames := branch_frames(key):
        return frames
    if not key.startswith(AWAIT_TAG):
        return ()
    frames = branch_frames(key.removeprefix(AWAIT_TAG))
    return frames if frames and (is_branch_frame(frames[0]) or frames in drawn) else ()


def _statement(template: Template) -> str:
    """One statement of a sequence diagram: the static text as written, and each hole as text with
    `;`, `#`, `<`, `>` and line breaks rendered as entities."""
    parts = []
    for item in template:
        match item:
            case str() as text:
                parts.append(text)
            case Interpolation(value=value):
                parts.append(str(value).translate(_SEQUENCE_TEXT))
            case unreachable:
                assert_never(unreachable)
    return "".join(parts)


def _coordinates(frames: tuple[str, ...]) -> tuple[tuple[str, tuple[int, ...]], ...]:
    """Branch frames as `(tag, integers)` pairs, so `gather:0,10` sorts after `gather:0,2`."""
    placed = []
    for frame in frames:
        tag, _, coordinates = frame.partition(TAG_SEPARATOR)
        numbers = coordinates.split(ARITY_SEPARATOR)
        placed.append((tag, tuple(int(n) for n in numbers if n.isdigit())))
    return tuple(placed)


def identity(node: Node) -> str:
    """A node's key with its frames peeled: what a tree draws at the leaf.

    Derived, because the key already determines it: a stored third field would be a second
    spelling of one fact and could disagree with `key` and `frames`.

    It reads the partition `split_frames` computes. A wrapping foreign term rides with the
    identity while the frames behind it are peeled, so the frames can sit behind the head of the
    key, and stripping them as a literal prefix would miss and return the whole key as the leaf.

    The `#N` stays on. It rides with the identity because frames carry none, and it tells three
    executions of one step apart in the unrolled view, the one view that shows them separately."""
    return split_frames(node.key)[1]


def _badge(node: Node) -> str:
    """The suffix of a tree label: the count when folded, the measured cost and duration, and the
    state when it is other than `committed`.

    Same rule as `to_mermaid`, the `Node.cost` distinction at the last step before a human reads
    it: `is not None`, so a measured-and-free `0.0` renders as `$0.0000` and an unmeasured node
    renders no cost."""
    parts = []
    if node.count > 1:
        parts.append(f"x{node.count}")
    if node.cost is not None:
        parts.append(format_cost(node.cost))
    if node.duration_ns is not None:
        parts.append(format_duration(node.duration_ns))
    if node.state != COMMITTED:
        parts.append(node.state)
    return f"  ({' · '.join(parts)})" if parts else ""


def to_text(graph: RunGraph, *, title: str | None = None) -> str:
    """Render a run as an indented Unicode tree: CONTAINMENT, where `to_mermaid` draws sequence.

    A projection of the same value that a terminal shows with no layout engine: `Node.frames` is
    a path, so the tape's scope frames nest exactly as the run did. A machine run draws its own
    trajectory (`d:N` around `state:NAME` around the steps), and a flat tape draws a flat list,
    the picture of a ReAct loop.

    **Hand-rendered, with no dependency.** `rich` has a `Tree`, and it arrives only with the
    `tui` extra, outside the lean-deps half of the public seam. `to_mermaid` is the precedent: a
    projection writes its own text. The box-drawing characters assume a Unicode terminal.

    **Each level sorts by `order`**, the field's reason to exist. A tree groups by containment,
    so sorted any other way the frameless postamble of a machine run hoists to the top of its
    level and the picture claims an order the run did not have. A folded node sorts by the
    minimum over its members, so it sits where it FIRST ran.

    A tree shows containment and drops interleaving: grouping by frame is what a tree IS, so two
    gather branches that alternated on the tape draw as two contiguous blocks. `graph.nodes`
    stays in run order for a pane that wants to show the interleaving. Whether branches interleave
    is a property of the CTX: a ctx advertising `concurrent_safe` races them (a SQLite ctx built
    with a write lock, or `ConcurrentAbsurdCtx`, which both engines hand a handler), and any other
    ctx (`SdkCtx`, or one of your own) runs them in index order.
    """
    lines = [title if title is not None else graph.run_id]
    _draw(list(graph.nodes), depth=0, prefix="", lines=lines)
    return "\n".join(lines)


def _draw(nodes: list[Node], *, depth: int, prefix: str, lines: list[str]) -> None:
    """One level of the tree: the nodes whose frame path ends here, and the groups that go deeper.

    Leaves and groups are sorted TOGETHER by run position (a group's position is the earliest node
    under it), so a frame that opened before a sibling leaf ran draws above it. Sorting them
    separately would put every leaf before every group and silently reorder the run.
    """
    groups: dict[str, list[Node]] = {}
    entries: list[tuple[int, str, Node | None]] = []
    for node in nodes:
        if len(node.frames) == depth:
            entries.append((node.order, identity(node) + _badge(node), node))
        else:
            groups.setdefault(node.frames[depth], []).append(node)
    for frame, members in groups.items():
        entries.append((min(member.order for member in members), frame, None))
    entries.sort(key=lambda entry: (entry[0], entry[1]))

    for index, (_, label, node) in enumerate(entries):
        last = index == len(entries) - 1
        lines.append(f"{prefix}{'└─ ' if last else '├─ '}{label}")
        if node is None:
            _draw(
                groups[label],
                depth=depth + 1,
                prefix=prefix + ("   " if last else "│  "),
                lines=lines,
            )


def summarize(graphs: Iterable[RunGraph]) -> str:
    """A one-line size report per graph: what the legibility experiment measures."""
    return "\n".join(
        f"{g.run_id}: {len(g.nodes)} nodes, {len(g.edges)} edges, "
        f"{g.executions} executions{' (cyclic)' if g.cyclic else ''}"
        for g in graphs
    )


__all__ = [
    "COMMITTED",
    "DEPTH_TAG",
    "LEDGER_TAG",
    "PARKED",
    "STATE_PRIORITY",
    "Collision",
    "Edge",
    "FoldedLevel",
    "Interleaved",
    "Link",
    "Node",
    "RunGraph",
    "axes",
    "bare_name",
    "branch_path",
    "fold_cycles",
    "from_keys",
    "has_cycle",
    "kind_of",
    "ledger_collisions",
    "levels_of",
    "phased",
    "project",
    "regroup",
    "restrict",
    "summarize",
    "to_chain",
    "to_interleaving",
    "to_mermaid",
    "to_text",
]
