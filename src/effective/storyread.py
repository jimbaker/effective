"""A run read back as a story, from its store's records and the workflow that ran it.

The tape holds what each op answered, and what the workflow made of the answers is a function of
them. So a reading runs the workflow again over the record (`reading`): the body its system
registered, with a context that holds the store's records and reaches no engine."""

from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from itertools import accumulate, groupby, takewhile
from typing import Any, Literal, assert_never
from uuid import UUID

from pydantic import BaseModel, PrivateAttr

from effective.checkpoints import is_engine_internal
from effective.handlers.durable import GOVERNED
from effective.keys import Key
from effective.markdown import plain
from effective.operating import Describe, NotRegistered, OneRun, Registration, approvals_read
from effective.ops import DONE_EVENT_PARAM
from effective.permission import DECIDED, records_a_decision
from effective.runread import Location, Reads, opened
from effective.runs import RunState, RunStatus
from effective.spawning import answer_step
from effective.story import Loop, LoopKind, Standing, StoryStep, collecting
from effective.telemetry import NotASpanFile, SpanCall, SpanSource, SpansUnread, span_calls
from effective.viewing import (
    OutranTheTape,
    ReachedThePark,
    StoredCtx,
    Viewed,
    ViewingCtx,
    ViewingEngine,
    viewing_body,
)


@dataclass(frozen=True)
class Returned:
    """The workflow returned, as the run did."""

    result: Any


@dataclass(frozen=True)
class Raised:
    """The workflow raised, by its own account of the record."""

    error: BaseException


@dataclass(frozen=True)
class Waiting:
    """The run is waiting here."""

    on: str
    """The name it waits on, as its park holds it."""


@dataclass(frozen=True)
class RecordEnds:
    """The record ends here: the run is still working, or stopped before this was recorded."""

    before: str
    """The recorded step that would have come next."""
    key: Key | None = field(default=None, compare=False)


@dataclass(frozen=True)
class Changed:
    """The workflow is not the one that made this record: it asked or waited for what the finished
    run never recorded, or left recorded steps unread."""

    unread: tuple[str, ...]


@dataclass(frozen=True)
class Unreadable:
    """The body stopped before its workflow began, so nothing was read."""

    reason: str


type Ends = Returned | Raised | Waiting | RecordEnds | Changed | Unreadable
"""Where a reading ended."""


@dataclass(frozen=True)
class Reading:
    """A run read back: where the reading ended, the recorded steps it read, in order, and its
    story."""

    ends: Ends
    read: tuple[Key, ...] = ()
    parts: tuple[StoryStep | Key, ...] = ()
    """What the workflow did, in order: the steps it declares (`effective.story`), and the recorded
    steps that are in none."""
    tape: Mapping[Key, Any] = field(default_factory=dict)
    """What each recorded step holds, in the order they were recorded."""
    attempts: Mapping[Key, int] = field(default_factory=dict)
    """Which attempt of the run recorded each step, for those the store says."""


def reading(reads: Reads, register: Any, task_id: UUID) -> Reading:
    """The run `task_id` read back through the body `register` registers for it.

    The body runs as a resumed run's would, up to the end of its workflow and no further. Its
    context answers from `reads` alone, its ledger and its spans go nowhere, and an op the record
    does not hold ends the reading before anything is asked."""
    run = next(iter(reads.runs([task_id])), None)
    if run is None:
        return Reading(Unreadable(plain(t"the store holds no run {str(task_id)}")))
    engine = ViewingEngine()
    register(engine)
    if (body := engine.bodies.get(run.task_name)) is None:
        return Reading(Unreadable(str(NotRegistered(run.task_name, ()))))
    recorded = reads.tape(task_id)
    tape = {checkpoint.key: checkpoint.state for checkpoint in recorded}
    attempts = {one.key: one.attempt for one in recorded if one.attempt is not None}
    params = dict(run.params or {})
    cancelled = run.state is RunState.CANCELLED
    last_wait = reads.last_wait(task_id) if cancelled else None
    stored = StoredCtx(
        task_id, params, tape, reads.delivery, cancelled=cancelled, last_wait=last_wait
    )
    viewer = ViewingCtx(stored, tape)
    with viewing_body(), collecting() as parts:
        ends: Ends
        try:
            body(params, viewer)
            ends = Unreadable("its body ran no workflow")
        except Viewed as viewed:
            ends = _ends(viewed, run, stored)
        except Exception as raised:
            ends = Unreadable(plain(t"{type(raised).__name__}: {str(raised)}"))
    return Reading(ends, viewer.reached, tuple(parts), tape, attempts)


def _ends(viewed: Viewed, run: RunStatus, stored: StoredCtx) -> Ends:
    """Where the workflow's walk ended, by the first of these that holds:

    | the walk                                              | the run       | it ended     |
    |-------------------------------------------------------|---------------|--------------|
    | left recorded steps unread, asked for more than the   | completed     | `Changed`    |
    | record holds, or waits                                |               |              |
    | raised, and neither asked for more nor waits          | any           | `Raised`     |
    | left recorded steps unread                            | any other     | `Changed`    |
    | asked for more than the record holds                  | any other     | `RecordEnds` |
    | waits                                                 | any other     | `Waiting`    |
    | returned                                              | any           | `Returned`   |"""
    limits = viewed.limits
    beyond = next((limit for limit in limits if isinstance(limit, OutranTheTape)), None)
    parked = next((limit for limit in limits if isinstance(limit, ReachedThePark)), None)
    unread = _unread(run, stored)
    if run.state is RunState.COMPLETED and (unread or beyond or parked):
        return Changed(unread)
    if viewed.error is not None and beyond is None and parked is None:
        return Raised(viewed.error)
    if unread:
        return Changed(unread)
    if beyond is not None:
        return RecordEnds(beyond.key.display(), beyond.key)
    if parked is not None:
        return Waiting(parked.name.stored())
    return Returned(viewed.result)


def _unread(run: RunStatus, stored: StoredCtx) -> tuple[str, ...]:
    """The recorded steps no op of the workflow asked for. A child's answer to its parent is
    recorded once its workflow has ended, so it is none of them."""
    done = (run.params or {}).get(DONE_EVENT_PARAM)
    answered = None if done is None else answer_step(Key.parse(str(done))).stored()
    return tuple(name for name in stored.unread if name != answered)


# ── a story as records ──────────────────────────────────────────────────────

type StoryView = Literal["story", "happy-path", "issues"]
"""Which steps of a story are told.

| view         | tells                                                                        |
|--------------|------------------------------------------------------------------------------|
| `story`      | every step, in order                                                         |
| `happy-path` | every step but those that were refused, raised, or failed, or that repair    |
|              | another, and what is inside them                                             |
| `issues`     | the steps that hold the tries of the run's issues (`StoryIssue.tries`)       |"""


class StoryShown(OneRun):
    """The story of one run of the store, by its task id."""

    view: StoryView = "story"
    """Every step (`story`), those without an issue that repair nothing (`happy-path`), or those
    the run's `issues` showed in."""


type StoryEnds = Literal[
    "completed", "failed", "cancelled", "waiting", "unfinished", "changed", "unread"
]
"""Where a story ends, by the first of these that holds:

| the reading                               | the run                | the story ends          |
|-------------------------------------------|------------------------|-------------------------|
| reached a wait that has no answer         | has not ended          | `waiting`               |
| found the workflow is not the one it ran  | any                    | `changed`               |
| could not run the workflow's body here    | any                    | `unread`                |
| any other                                 | completed, failed, or  | as the run did          |
|                                           | was cancelled          |                         |
| any other                                 | has not ended          | `unfinished`            |"""


class Next(BaseModel):
    """The step that resolved an issue, or, for one nothing resolved, the step that came next."""

    number: str
    step: str


ESCALATE = 3
"""How many tries in a row an issue takes before it is escalated: as many as a call is given in all
by the AWS SDKs' `standard` retry mode, so an issue escalates once a usual number of tries has
not resolved it (https://docs.aws.amazon.com/sdkref/latest/guide/feature-retry-behavior.html)."""


class LoopRecord(BaseModel):
    """One loop a run ran (`effective.story.Loop`)."""

    kind: LoopKind | None
    budget: int
    passes: int
    ended: Literal["open", "converged", "levels", "governed"]


class StoryIssue(BaseModel):
    """One problem in a run, its tries in a row told together."""

    step: str
    tries: tuple[str, ...]
    """The numbers of the steps it showed in, in order."""
    resolved: (
        Literal["tried again", "put right", "rejected", "taken up again", "called again"] | None
    )
    """What resolved it, or `None` while nothing has, even where the run went on.

    | resolved by      | what happened                                             |
    |------------------|-----------------------------------------------------------|
    | `tried again`    | the step was done again, and went as it should            |
    | `put right`      | a step that `resolves` undid or repaired it               |
    | `rejected`       | a person was asked, and said no                           |
    | `taken up again` | the run stopped, and was taken up again where it was      |
    | `called again`   | a call was made again for the answer it had not given     |
    | `None`           | none of these, or another try or a repair has not ended   |"""
    then: Next | None = None
    without: Next | None = None
    """The nearest step around it that ended as it should, where nothing resolved it, such as a
    search that went on without a page it could not read."""
    ran_out: tuple[LoopRecord, ...] = ()
    """The loops it was in, or that its step ran, whose budgets ran out before they settled."""
    escalated: bool = False
    """Whether it took `ESCALATE` tries or more, a call of it failed that often, or its loop ran
    out (`_failed_tries` says what counts as a try). It stays so once the issue is resolved. It
    says that a person should look, and tells no one."""


class StoryRecord(BaseModel):
    """One run's story: where it ends, its issues, and what its view leaves out. Its steps
    follow."""

    kind: Literal["story"] = "story"
    task_id: UUID
    workflow: str
    ends: StoryEnds
    why: str | None = None
    """What the run waits on, as its request says it, or why the run failed or its story cannot be
    told."""
    outcomes: bool = True
    """Whether what came of each step is told, which a person may read who may approve a request or
    read what a run recorded."""
    left_out: tuple[str, ...] = ()
    """The numbers of the steps the happy path leaves out, each with what is inside it."""
    issues: tuple[StoryIssue, ...] = ()
    """The run's issues, in the order they began, in every view."""
    from_spans: bool = False
    """Whether its steps are those the run's spans name, since the workflow has changed and cannot
    tell them: each once, however many times it was done, and with nothing of what came of it."""
    unmeasured: str | None = None
    """Why some of the run's spans could not be read, so a call made again, an answer from the
    cache, or a wait the run was taken up after may be missing."""


class Decision(BaseModel):
    """What a person decided of a step that waited on them, under one policy."""

    by: str | None
    answer: str
    policy: str


class Resumed(BaseModel):
    """The run taken up again: its workflow ran from the start, and read back what it had recorded
    without doing it again."""

    after: Literal["a stop", "a wait"]
    """`a stop` when the attempt before it ended with the work undone: its worker died, or a call
    raised."""
    read_back: int
    """How many recorded steps it read back."""


class StoryStepRecord(BaseModel):
    """One step of a run's story (`effective.story.step`)."""

    kind: Literal["story-step"] = "story-step"
    task_id: UUID
    number: str
    """Its place: `2.1` is the first step inside the second."""
    step: str
    reason: str
    ended: Literal["done", "raised", "waiting", "failed", "open", "untold"]
    """How it ended, or that the run waits or failed inside it, or that the record ends there, or
    `untold` when only the run's spans name it."""
    standing: Standing | None = None
    outcome: str | None = None
    holds: dict[str, str] = {}
    """What each party's records say once it has ended."""
    decided: tuple[Decision, ...] = ()
    error: str | None = None
    """What it raised, or what kept its outcome from being told."""
    resolves: bool = False
    keys: tuple[str, ...] = ()
    """The recorded steps of its own, as `run history` names them."""
    resumed: tuple[Resumed, ...] = ()
    """The times the run was taken up again in it."""
    called_again: int = 0
    """How many of its calls were made for a recorded step that had made one already, since that
    one failed or its answer was lost."""
    from_cache: int = 0
    """How many of its recorded steps were answered from a store of answers."""
    loops: tuple[LoopRecord, ...] = ()
    """The loops it ran itself, in no step inside it."""
    _told: StoryStep | None = PrivateAttr(None)
    """The step it tells, whose inputs and branches `issues` reads."""
    _failures: int = PrivateAttr(0)
    """The most times one of its calls failed or lost its answer."""

    @property
    def has_issue(self) -> bool:
        """Whether it was refused, raised, or failed."""
        return self.standing == "refused" or self.ended in ("raised", "failed")

    @property
    def stopped(self) -> bool:
        """Whether the run stopped in it and was taken up again."""
        return any(one.after == "a stop" for one in self.resumed)

    def holds_step(self, other: StoryStepRecord) -> bool:
        """Whether `other` is inside this step."""
        within, inside = other.number[: len(self.number)], other.number[len(self.number) :]
        return within == self.number and inside.startswith(".")

    @property
    def around(self) -> str:
        """The number of the step it is inside, or nothing at the top."""
        return self.number.rpartition(".")[0]

    @property
    def numbers_around(self) -> tuple[str, ...]:
        """The numbers of the steps it is inside, the nearest first."""
        parts = self.number.split(".")
        return tuple(".".join(parts[:end]) for end in range(len(parts) - 1, 0, -1))


def told(
    store: Location,
    register: Registration,
    task_id: UUID,
    *,
    queue: str = "default",
    view: StoryView = "story",
    describe: Describe | None = None,
    spans: SpanSource | None = None,
) -> list[StoryRecord | StoryStepRecord] | None:
    """The run `task_id`'s story in `view`, or `None` when the store holds no such run. The spans
    `spans` reads say which calls were made again, which answers came from the cache, and where the
    run was taken up again after a wait; where it was taken up after a stop, the store says."""
    with opened(store, queue=queue) as reads:
        if (run := next(iter(reads.runs([task_id])), None)) is None:
            return None
        read = reading(reads, register, task_id)
        awaited = _awaited(reads, run, describe) if isinstance(read.ends, Waiting) else None
    ending = _ending(read.ends, run, awaited)
    calls, unmeasured = _calls(spans, task_id)
    about = StoryRecord(task_id=task_id, workflow=run.task_name, unmeasured=unmeasured, **ending)
    if about.ends in ("changed", "unread"):
        named = tuple(_from_spans(calls, read, task_id)) if view == "story" else ()
        return [about.model_copy(update={"from_spans": bool(named)}), *named]
    steps = tuple(_records(read, about.ends, task_id, _happened(read, calls)))
    about.issues = tuple(issues(steps))
    match view:
        case "story":
            return [about, *steps]
        case "happy-path":
            path, left_out = happy_path(steps)
            return [about.model_copy(update={"left_out": left_out}), *path]
        case "issues":
            shown = {number for issue in about.issues for number in issue.tries}
            return [about, *(step for step in steps if step.number in shown)]
        case unreachable:
            assert_never(unreachable)


OUTCOMES = ("approval approve", "run history")
"""The verbs either of which lets a person read what came of a story's steps: to decide a request,
or to read what a run recorded, is to read what its steps came to."""


def without_outcomes(
    records: Sequence[StoryRecord | StoryStepRecord],
) -> list[StoryRecord | StoryStepRecord]:
    """What a person reads of a story who may see which steps a run took, not what they recorded:
    where it ends, and each step with its reason, its recorded steps' names, how it ended, and its
    marks. What came of a step, who decided, and what failed are left out."""
    kept: list[StoryRecord | StoryStepRecord] = []
    for record in records:
        match record:
            case StoryRecord(ends="changed"):
                kept.append(record.model_copy(update={"outcomes": False}))
            case StoryRecord(ends="unread"):  # what its body raised can quote the run's data
                why = "its workflow could not be run again here"
                kept.append(record.model_copy(update={"outcomes": False, "why": why}))
            case StoryRecord():
                kept.append(
                    record.model_copy(update={"outcomes": False, "why": None, "issues": ()})
                )
            case StoryStepRecord():
                kept.append(
                    StoryStepRecord(
                        task_id=record.task_id,
                        number=record.number,
                        step=record.step,
                        reason=record.reason,
                        ended=record.ended,
                        resolves=record.resolves,
                        keys=record.keys,
                        resumed=record.resumed,
                        called_again=record.called_again,
                        from_cache=record.from_cache,
                    )
                )
            case unreachable:
                assert_never(unreachable)
    return kept


def _awaited(reads: Reads, run: RunStatus, describe: Describe | None) -> str | None:
    """What the run waits on: its request as the system says it, or as the policy asks it."""
    asked = approvals_read(reads, [run], describe=describe)
    own = (one.summary or one.request for one in asked if one.task_id == run.task_id)
    return next(own, run.waiting_on)


def _ending(ends: Ends, run: RunStatus, awaited: str | None) -> dict[str, Any]:
    match ends:
        case Waiting(on=on) if run.state not in _STATES:
            return {"ends": "waiting", "why": awaited or on}
        case Changed():
            why = "the workflow has changed since this run"
            return {"ends": "changed", "why": why}
        case Unreadable(reason=reason):
            return {"ends": "unread", "why": reason}
        case Returned() | Raised() | RecordEnds() | Waiting():
            return {"ends": _STATES.get(run.state, "unfinished"), "why": run.failure}
        case unreachable:
            assert_never(unreachable)


_STATES: Mapping[RunState, StoryEnds] = {
    RunState.COMPLETED: "completed",
    RunState.FAILED: "failed",
    RunState.CANCELLED: "cancelled",
}


def _calls(spans: SpanSource | None, task_id: UUID) -> tuple[tuple[SpanCall, ...], str | None]:
    """The calls the run's spans tell, and why some could not be read, if any could not."""
    if spans is None:
        return (), None
    unread = None
    try:
        text = spans.read(str(task_id))
    except SpansUnread as missing:
        text, unread = missing.partial, str(missing)
    try:
        return span_calls(text, session_id=str(task_id), source=spans.where), unread
    except NotASpanFile as refused:
        return (), str(refused) if spans.quotes else type(refused).__name__


@dataclass
class _Happened:
    """What happened to a run's recorded steps, by the step it happened at."""

    resumed: dict[Key, list[Resumed]] = field(default_factory=dict)
    called_again: Counter[Key] = field(default_factory=Counter)
    from_cache: set[Key] = field(default_factory=set)
    unanswered: int = 0
    """How many calls were made for the step the record ends before, none of them answered."""


def _happened(read: Reading, calls: Sequence[SpanCall]) -> _Happened:
    """What happened to the run at each recorded step, beside what the step did:

    | the store or the spans show                         | what it marks                      |
    |-----------------------------------------------------|------------------------------------|
    | a step recorded by a later attempt than any before  | taken up there after a stop        |
    | several calls for one recorded step                 | called again, each after the first |
    | calls for the step the record ends before           | unanswered, each                   |
    | a call answered from the cache                      | from the cache                     |

    A claim after the first is one more way to see that the run was taken up. Its first call for a
    recorded step marks it by the first of these that holds:

    | the claim                                           | what it marks                      |
    |-----------------------------------------------------|------------------------------------|
    | crossed a stop, among the last to: as many claims   | nothing more than the stop         |
    | as attempts ended there                             |                                    |
    | crossed a wait                                      | taken up at the last it crossed,   |
    |                                                     | after a wait                       |
    | called for a step whose attempt the store says      | taken up there, after a wait       |
    | is any other                                        | nothing                            |"""
    held = set(_keys(read.parts))
    order = [key for key in read.tape if key in held]
    place = {key: at for at, key in enumerate(order)}
    done = [0, *accumulate(not _kept_by_the_engine(key) for key in order)]
    named = {key.stored(): key for key in order}
    made = [(named[call.key], call) for call in calls if call.key in named]
    claims = list(_claims(made, place))
    happened = _Happened()

    def taken_up(at: int, after: Literal["a stop", "a wait"]) -> None:
        resumed = Resumed(after=after, read_back=done[at])
        happened.resumed.setdefault(order[at], []).append(resumed)

    # The store says which claims took up a run that had stopped: the last to cross each stop.
    stops = list(_stops(order, read.attempts))
    for at, times in stops:
        crossing = [one for one in claims if one[1] <= at <= place[one[0]]]
        for one in crossing[-times:]:
            claims.remove(one)
    for key, reached in claims:
        waits = [at for at in range(reached, place[key]) if _waited(order[at])]
        if waits or key in read.attempts:
            taken_up(max(waits, default=place[key]), "a wait")
    for at, _times in stops:
        taken_up(at, "a stop")
    happened.called_again.update({key: n - 1 for key, n in Counter(k for k, _ in made).items()})
    happened.from_cache.update(key for key, call in made if call.reused)
    match read.ends:
        case RecordEnds(key=Key() as key):
            happened.unanswered = sum(call.key == key.stored() for call in calls)
        case _:
            pass
    return happened


def _stops(order: Sequence[Key], attempts: Mapping[Key, int]) -> Iterator[tuple[int, int]]:
    """The place of the first step each later attempt recorded, and how many attempts had ended
    since the one before it."""
    latest = 1
    for at, key in enumerate(order):
        if (attempt := attempts.get(key, latest)) > latest:
            yield at, attempt - latest
            latest = attempt


def _keys(parts: Sequence[StoryStep | Key]) -> Iterator[Key]:
    """Every recorded step the reading read, a sleep's among them, in or out of a step."""
    for part in parts:
        match part:
            case Key():
                yield part
            case StoryStep():
                yield from _keys(part.parts)
            case unreachable:
                assert_never(unreachable)


def _claims(
    made: Sequence[tuple[Key, SpanCall]], place: Mapping[Key, int]
) -> Iterator[tuple[Key, int]]:
    """The first recorded step each claim after the first made a call for, and the place of the
    furthest one the claims before it had."""
    seen: set[str] = set()
    reached = 0
    for key, call in made:
        if call.execution is not None and call.execution not in seen:
            if seen:
                yield key, reached
            seen.add(call.execution)
        reached = max(reached, place[key])


def _waited(key: Key) -> bool:
    """Whether a recorded step is how a wait ended: a person's answer, or a time that came."""
    return records_a_decision(key) or is_engine_internal(key.stored())


def _kept_by_the_engine(key: Key) -> bool:
    """Whether a recorded step is none of the workflow's own: how its wait ended, or the policies
    the run was admitted under."""
    return key == GOVERNED or is_engine_internal(key.stored())


def _from_spans(
    calls: Sequence[SpanCall], read: Reading, task_id: UUID
) -> Iterator[StoryStepRecord]:
    """The steps a run's spans name, each once, before the steps inside it."""
    shown = {key.stored(): key.display() for key in read.tape}
    paths = dict.fromkeys(
        call.story[:depth] for call in calls for depth in range(1, len(call.story) + 1)
    )
    keys = {
        path: tuple(
            dict.fromkeys(shown.get(call.key, call.key) for call in calls if call.story == path)
        )
        for path in paths
    }

    def within(around: tuple[tuple[str, str], ...], at: str) -> Iterator[StoryStepRecord]:
        inside = (path for path in paths if path[:-1] == around)
        for place, path in enumerate(inside, start=1):
            (does, reason), number = path[-1], plain(t"{at}{place}")
            yield StoryStepRecord(
                task_id=task_id,
                number=number,
                step=does,
                reason=reason,
                ended="untold",
                keys=keys[path],
            )
            yield from within(path, plain(t"{number}."))

    yield from within((), "")


def _records(
    read: Reading, ends: StoryEnds, task_id: UUID, happened: _Happened
) -> Iterator[StoryStepRecord]:
    """Every step of the story, each before the steps inside it."""
    homes = _homes(read.parts)
    stopped_in = _last_open(read.parts)

    def within(parts: Sequence[StoryStep | Key], around: str) -> Iterator[StoryStepRecord]:
        for place, step in enumerate(_steps(parts), start=1):
            number = plain(t"{around}{place}")
            own = homes[id(step)]
            again = [happened.called_again[key] for key in own]
            unanswered = happened.unanswered if step is stopped_in else 0
            told = _record(step, number, read.tape, ends, task_id)
            told.resumed = tuple(r for key in own for r in happened.resumed.get(key, ()))
            told.called_again = sum(again) + max(unanswered - 1, 0)
            told.from_cache = sum(key in happened.from_cache for key in own)
            told._failures = max([*again, unanswered])
            yield told
            yield from within(step.parts, plain(t"{number}."))

    yield from within(read.parts, "")


def _steps(parts: Sequence[StoryStep | Key]) -> list[StoryStep]:
    return [part for part in parts if isinstance(part, StoryStep)]


def _last_open(parts: Sequence[StoryStep | Key]) -> StoryStep | None:
    """The innermost step the record ends in."""
    inside = [step for step in _steps(parts) if step.ended == "open"]
    return (_last_open(inside[-1].parts) or inside[-1]) if inside else None


def _homes(parts: Sequence[StoryStep | Key]) -> Mapping[int, Sequence[Key]]:
    """Each step by its `id`, with the recorded steps whose marks it tells: its own, and those
    recorded in no step just before it began, or, after the last step, just before that."""
    homes: dict[int, list[Key]] = {}
    apart: list[Key] = []

    def within(parts: Sequence[StoryStep | Key], around: list[Key]) -> None:
        for part in parts:
            match part:
                case Key():
                    around.append(part)
                case StoryStep():
                    own = homes[id(part)] = [*apart]
                    apart.clear()
                    within(part.parts, own)
                case unreachable:
                    assert_never(unreachable)

    within(parts, apart)
    if apart and homes:
        homes[next(reversed(homes))].extend(apart)
    return homes


def _record(
    step: StoryStep, number: str, tape: Mapping[Key, Any], ends: StoryEnds, task_id: UUID
) -> StoryStepRecord:
    own = [part for part in step.parts if isinstance(part, Key)]
    said = step.outcome
    told = StoryStepRecord(
        task_id=task_id,
        number=number,
        step=step.does,
        reason=step.reason,
        ended=_ended(step, ends),
        standing=None if said is None else said.standing,
        outcome=None if said is None else said.text,
        holds={} if said is None else dict(said.holds),
        decided=tuple(
            one for key in own if records_a_decision(key) for one in _decisions(tape[key])
        ),
        error=None if step.error is None else str(step.error),
        resolves=step.resolves,
        keys=tuple(key.display() for key in own),
        loops=tuple(map(_loop, step.loops)),
    )
    told._told = step
    return told


def _ended(
    step: StoryStep, ends: StoryEnds
) -> Literal["done", "raised", "waiting", "failed", "open"]:
    match step.ended:
        case "done" | "raised" as ended:
            return ended
        case "open":
            return ends if ends in ("waiting", "failed") else "open"
        case unreachable:
            assert_never(unreachable)


def _decisions(state: Any) -> Iterator[Decision]:
    """The decisions in a recorded step that holds a person's answer to a request."""
    match state:
        case {"kind": kind, "answer": {"answers": dict() as answers}} if kind == DECIDED:
            for policy, given in answers.items():
                match given:
                    case {"decision": str(answer)}:
                        yield Decision(by=state.get("approver"), answer=answer, policy=policy)
                    case _:
                        continue
        case _:
            return


# ── two readings of a story ─────────────────────────────────────────────────


def happy_path(
    steps: Sequence[StoryStepRecord],
) -> tuple[tuple[StoryStepRecord, ...], tuple[str, ...]]:
    """The steps without an issue that repair nothing, those not yet ended among them, and the
    numbers of those left out."""
    left_out: list[StoryStepRecord] = []
    kept: list[StoryStepRecord] = []
    for step in steps:
        if any(one.holds_step(step) for one in left_out):
            continue
        if step.has_issue or step.resolves:
            left_out.append(step)
        else:
            waits = tuple(one for one in step.resumed if one.after == "a wait")
            kept.append(step.model_copy(update={"resumed": waits, "called_again": 0}))
    return tuple(kept), tuple(step.number for step in left_out)


def _loop(loop: Loop) -> LoopRecord:
    return LoopRecord(kind=loop.kind, budget=loop.budget, passes=loop.passes, ended=loop.ended)


def issues(steps: Sequence[StoryStepRecord]) -> list[StoryIssue]:
    """The issues of a story of `steps`, in the order they began. A loop that ran out before it
    settled is one: the issue of its last pass, or of the step it ran in."""
    found = list(_issues(steps))
    place = {step.number: at for at, step in enumerate(steps)}
    for loop, shown in _ran_out(steps):
        told = _loop(loop)
        of = next((at for at, one in enumerate(found) if one.tries[-1] in shown), None)
        if of is not None:
            ran_out = (*found[of].ran_out, told)
            found[of] = found[of].model_copy(update={"ran_out": ran_out, "escalated": True})
            continue
        step = steps[place[shown[-1]]]
        after = next((one for one in steps[place[step.number] :] if _later(step, one)), None)
        found.append(
            StoryIssue(
                step=step.step,
                tries=(step.number,),
                resolved=None,
                then=None if after is None else _named(after),
                ran_out=(told,),
                escalated=True,
            )
        )
    return sorted(found, key=lambda one: place[one.tries[0]])


def _later(step: StoryStepRecord, other: StoryStepRecord) -> bool:
    return other.number != step.number and not step.holds_step(other)


def _ran_out(steps: Sequence[StoryStepRecord]) -> Iterator[tuple[Loop, tuple[str, ...]]]:
    """Each loop whose budget ran out before it settled, with the steps that can show it: those of
    its last pass, and then the step it ran in. A loop that says no kind, in no step and with none
    in its last pass, is in no story."""
    ran = {id(step._told): step for step in steps if step._told is not None}
    loops: dict[Loop, list[str]] = {}
    for step in ran.values():
        assert step._told is not None
        if (turn := step._told.turn) is not None and turn[1] == turn[0].passes:
            loops.setdefault(turn[0], []).append(step.number)
    for step in ran.values():
        assert step._told is not None
        for loop in step._told.loops:
            loops.setdefault(loop, []).append(step.number)
    for loop, shown in loops.items():
        if loop.ended in ("levels", "governed"):
            yield loop, tuple(shown)


def _issues(steps: Sequence[StoryStepRecord]) -> Iterator[StoryIssue]:
    """What was refused, raised, failed, undone, or done again, in order. A step with an issue and
    one inside it have one issue or two, by the first of these that holds:

    | the issue of the one inside                        | the issues                         |
    |----------------------------------------------------|------------------------------------|
    | was resolved inside the step                       | one each                           |
    | is what the step was refused, raised, or failed of | one, told by the one inside        |
    | (`_accounts_for`)                                  |                                    |
    | is any other                                       | one each                           |"""
    nexts = {step.number: _next(at, steps) for at, step in enumerate(steps) if step.has_issue}
    answers = {then.number for how, then in nexts.values() if how and then}
    held = {step.number: step for step in steps}
    told: set[str] = set()

    def told_inside(step: StoryStepRecord) -> bool:
        inside = (held[number] for number in nexts if step.holds_step(held[number]))
        return any(not resolved_in(step, one) and _accounts_for(one, step) for one in inside)

    def resolved_in(step: StoryStepRecord, one: StoryStepRecord) -> bool:
        how, then = nexts[one.number]
        return how is not None and then is not None and step.holds_step(held[then.number])

    for step in steps:
        if step.number in told:
            continue
        if step.has_issue and not told_inside(step):
            tries = [step]
            resolved, then = nexts[step.number]
            while resolved == "tried again" and then is not None and then.number in nexts:
                tries.append(held[then.number])
                resolved, then = nexts[then.number]
            told.update(one.number for one in tries)
            if any(one.answer == "reject" for one in tries[-1].decided):
                resolved = "rejected"
            yield StoryIssue(
                step=step.step,
                tries=tuple(one.number for one in tries),
                resolved=resolved,
                then=then,
                without=_without(tries[-1], steps) if resolved is None else None,
                escalated=_failed_tries(tries) >= ESCALATE
                or any(one._failures >= ESCALATE for one in tries),
            )
        elif not step.has_issue and (step.stopped or step.called_again):
            yield StoryIssue(
                step=step.step,
                tries=(step.number,),
                resolved="taken up again" if step.stopped else "called again",
                escalated=step._failures >= ESCALATE,
            )
        elif step.resolves and _went_well(step) and step.number not in answers:
            yield StoryIssue(step=step.step, tries=(step.number,), resolved="put right")


def folded(steps: Sequence[StoryStepRecord]) -> frozenset[str]:
    """The numbers of the steps whose inside can be folded away: those that hold steps, and went as
    they should with none inside them waiting, failed, or left open. A step inside one of these may
    have been refused or have raised, since the step around it went on to do its work."""
    holding: set[str] = set()
    unsettled: set[str] = set()
    for step in steps:
        holding.update(step.numbers_around)
        if step.ended not in ("done", "raised"):
            unsettled.update(step.numbers_around)
    return frozenset(
        step.number for step in steps if step.number in holding - unsettled and _quiet(step)
    )


def issues_inside(
    step: StoryStepRecord, steps: Sequence[StoryStepRecord]
) -> tuple[StoryStepRecord, ...]:
    """Those of `steps` inside `step` that were refused, raised, or failed, each told once: not by
    those around it."""
    found = [one for one in steps if one.has_issue and step.holds_step(one)]
    return tuple(one for one in found if not any(map(one.holds_step, found)))


MANY = 3
"""How many times in a row a step is done before its times are folded together."""


def repeated(
    beside: Sequence[StoryStepRecord], within: Mapping[str, Sequence[StoryStepRecord]]
) -> Iterator[tuple[StoryStepRecord, ...]]:
    """The steps `beside` one another in order, given the steps `within` each by its number: one
    done `MANY` times or more in a row together, unless a step among them or inside them needs a
    look, and each other step alone."""
    for _, stretch in groupby(beside, key=lambda step: step.step):
        times = tuple(stretch)
        held = (one for step in times for one in within.get(step.number, ()))
        if len(times) >= MANY and all(map(_quiet, (*times, *held))):
            yield times
        else:
            yield from ((step,) for step in times)


def _quiet(step: StoryStepRecord) -> bool:
    """Whether a step went as it should, so that a reader may pass over it."""
    return step.ended == "done" and not (step.has_issue or step.stopped)


def _next(
    at: int, steps: Sequence[StoryStepRecord]
) -> tuple[Literal["tried again", "put right"] | None, Next | None]:
    """What resolved the issue of the step `at` its place in the story, and the step that did, by
    the first of these that holds.

    | found                                                    | told         | the step         |
    |----------------------------------------------------------|--------------|------------------|
    | inside it, a step that `resolves` and went as it should  | put right    | that one         |
    | after it, another try, and the first has ended           | tried again  | the first try    |
    | after it, another try, and the first has not ended       | unresolved   | the first try    |
    | after it and beside it, a step that `resolves` and went  | put right    | that one         |
    | as it should                                             |              |                  |
    | none of these                                            | unresolved   | the next, if any |

    Another try is the same step done again: beside it, or anywhere with the same inputs. A try
    that was itself refused, raised, or failed goes on to the next one. No step of another branch
    of the same parallel work resolves it."""
    step, rest = steps[at], steps[at + 1 :]
    inside = tuple(takewhile(step.holds_step, rest))
    after = rest[len(inside) :]

    def beside(one: StoryStepRecord) -> bool:
        return one.around == step.around

    def tries_again(one: StoryStepRecord) -> bool:
        same = one.step == step.step and (beside(one) or _same_inputs(step, one))
        return same and not _at_once(step, one)

    if put := next((one for one in inside if one.resolves and _went_well(one)), None):
        return "put right", _named(put)
    if again := next(filter(tries_again, after), None):
        ended = _went_well(again) or again.has_issue
        return "tried again" if ended else None, _named(again)
    repairs = (one for one in after if one.resolves and beside(one) and _went_well(one))
    if put := next((one for one in repairs if not _at_once(step, one)), None):
        return "put right", _named(put)
    return None, _named(after[0]) if after else None


def _went_well(step: StoryStepRecord) -> bool:
    """Whether a step ended as it should, whatever happened on the way."""
    return step.ended == "done" and not step.has_issue


def _accounts_for(inner: StoryStepRecord, step: StoryStepRecord) -> bool:
    """Whether the issue of `inner`, inside `step`, is the issue of `step` too."""
    match step.ended:
        case "raised":
            return inner.ended == "raised" and _caused_by(step, inner)
        case "failed":
            return inner.ended == "failed"
        case "done" | "waiting" | "open" | "untold":
            return True
        case unreachable:
            assert_never(unreachable)


def _caused_by(step: StoryStepRecord, inner: StoryStepRecord) -> bool:
    """Whether what `step` raised is what `inner` did, raised again, wrapped, or in a group."""
    if step._told is None or inner._told is None:
        return step.error == inner.error
    cause, seen = inner._told.error, set[int]()
    pending: list[BaseException | None] = [step._told.error]
    while pending:
        if (error := pending.pop()) is None or id(error) in seen:
            continue
        if error is cause:
            return True
        seen.add(id(error))
        pending += [error.__cause__, error.__context__]
        if isinstance(error, BaseExceptionGroup):
            pending += error.exceptions
    return False


def _failed_tries(tries: Sequence[StoryStepRecord]) -> int:
    """How many of an issue's `tries` were made because the one before had failed. A loop that
    reconciles or watches makes its passes anyway, so there only the tries of one pass count."""

    def counted_in(step: StoryStepRecord) -> tuple[int, int] | None:
        turn = None if step._told is None else step._told.turn
        if turn is None or turn[0].kind in (None, "retry"):
            return None
        return id(turn[0]), turn[1]

    return max(Counter(map(counted_in, tries)).values())


def _without(step: StoryStepRecord, steps: Sequence[StoryStepRecord]) -> Next | None:
    """The nearest step around `step` that ended as it should."""
    around = (one for one in reversed(steps) if one.holds_step(step) and _went_well(one))
    return next(map(_named, around), None)


def _same_inputs(one: StoryStepRecord, other: StoryStepRecord) -> bool:
    if one._told is None or other._told is None:
        return False
    try:
        return bool(one._told.inputs().arguments == other._told.inputs().arguments)
    except Exception:  # an input that cannot be compared, such as an array
        return False


def _named(step: StoryStepRecord) -> Next:
    return Next(number=step.number, step=step.step)


def _at_once(one: StoryStepRecord, other: StoryStepRecord) -> bool:
    """Whether two steps ran in different branches of the same parallel work, so that neither is
    another try of the other."""
    if one._told is None or other._told is None:
        return False
    pairs = zip(one._told.branch, other._told.branch, strict=False)
    differing = next(((a, b) for a, b in pairs if a is not b), None)
    return differing is not None and differing[0].work is differing[1].work
