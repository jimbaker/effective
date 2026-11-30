"""The Quint model of the shared cap (`formal/quint/sla_cap.qnt`) and `sla.claim` meet by example,
through forced schedules.

| run                                      | the guard | expected                                 |
|------------------------------------------|-----------|------------------------------------------|
| the checker's counterexample, scheduled  | removed   | the code posts what the model posts      |
| the same schedule                        | in place  | one entitlement                          |
| every schedule within two switches       | in place  | at most one entitlement for every pair   |
| the same exploration                     | removed   | some schedule posts above it             |

The model's claimants `a` and `b` are two tasks on two worker threads. A model unit is $1,000, so
its entitlement of 12 is the paper's $12,000. The guard is the claim of a credit's revision;
removing it appends the row instead, passed to `admitted` as its `commit`."""

import json
import threading
from collections.abc import Callable, Generator, Iterator, Sequence
from functools import partial
from itertools import pairwise, product
from pathlib import Path
from typing import Any

import _itf as itf
import pytest
from _paper import ENTITLED, PAPER
from _replay import State, Step, replay_scheduled, steps
from _schedules import Turnstile
from _turns import Turns, schedules

from effective.api import Effect, append_ledger
from effective.checkpoints import read_sqlite_conn
from effective.engines.sqlite import SqliteLedger
from effective.graph.view import Interleaved, to_interleaving
from effective.handlers.durable import GOVERNED, DurableHandler
from effective.keys import Key, compose_key
from effective.layers import op_layer
from effective.ops import AppendLedgerRow, ReadLedgerRow, WorkflowOp
from examples.agentfirm.sla.claim import (
    CREDIT,
    Claim,
    Credit,
    admitted,
    committed,
    credit_of,
    entitlement_of,
)

UNIT = 100_000
"""Cents per unit of the Quint model."""
TRACE = itf.registered("sla_cap_unguarded")
"""The unguarded `sla_cap_paper` counterexample in ITF, written by `just formal-traces`."""
AMOUNTS = (5, 12, 30)
"""The model's claims at the paper's figures, in units: below, at and above the entitlement."""


class Untouched:
    """A world these tasks must not reach."""

    def run(self, op: Any) -> Any:
        raise AssertionError("the claim chain reached the world", op)


def claim(channel: str, units: int) -> Claim:
    return Claim(
        customer=PAPER.customer,
        service=PAPER.service,
        period="sep-2026",
        invoice="INV-BOB-2026-09",
        channel=channel,
        claimed=units * UNIT,
    )


def appended(credit: Credit) -> Effect[Credit]:
    """The guard removed: the credit's row is appended, and the credit taken as landed."""
    yield from append_ledger(credit.row())
    return credit


class Recorder:
    """Each task's reads of the credit chain and its commits, in the order they ended, each commit
    with its own answer: the view of the race the code ran, retries included."""

    def __init__(self) -> None:
        self.log: list[Interleaved] = []
        self._lock = threading.Lock()

    def layer(self, name: str) -> Any:
        @op_layer
        def record(op: WorkflowOp) -> Generator[WorkflowOp, Any, Any]:
            result = yield op
            match op:
                case ReadLedgerRow(event_id=key) if key.stored().startswith("credit:") and (
                    key.stored().endswith("rev=1")
                ):
                    with self._lock:
                        self.log.append(Interleaved(name, "read the credit chain"))
                case _:
                    pass
            return result

        return record

    def commit(self, inner: Callable[[Credit], Effect[Any]]) -> Callable[[Credit], Effect[Any]]:
        def recorded(credit: Credit) -> Effect[Any]:
            result = yield from inner(credit)
            answer = "posted" if isinstance(result, Credit) else "held"
            with self._lock:
                self.log.append(Interleaved(credit.claimant, "commit its credit", answer))
            return result

        return recorded


def two_claims(
    sqlite_app: Callable[..., Any],
    units: tuple[int, int],
    layer: Callable[[str], Any],
    commit: Callable[[Credit], Effect[Any]] = committed,
    recorder: Recorder | None = None,
    start: Callable[[str], None] = lambda name: None,
    end: Callable[[str], None] = lambda name: None,
    tapes: dict[str, list[tuple[str, Any]]] | None = None,
) -> list[int]:
    """Each claim's posted credit, in cents: claims `a` and `b` as two tasks worked by two threads,
    each under `layer(name)`. `start` and `end` bracket each task's run. Given `tapes`, each
    claim's tape is left in it once the run ends, its checkpoints by name in the order written,
    without the rows the engine writes for its own suspension."""
    app = sqlite_app(":memory:")
    for name, held in zip("ab", units, strict=True):

        def task(params: dict[str, Any], ctx: Any, name: str = name, held: int = held) -> Any:
            ledger = SqliteLedger(app.conn, str(ctx.task_id), app.write_lock)
            layers = (layer(name),) if recorder is None else (layer(name), recorder.layer(name))
            handler = DurableHandler(ctx, Untouched(), ledger=ledger, op_layers=layers)
            mine = claim(name, held)
            start(name)
            try:
                return handler.run(
                    lambda: admitted(
                        mine,
                        ENTITLED,
                        "acct:bob-operating",
                        "agent",
                        name,
                        attempts=4,
                        commit=commit if recorder is None else recorder.commit(commit),
                    )
                )
            finally:
                end(name)

        app.register_task(name)(task)
    tasks = [app.spawn(name, {}) for name in "ab"]
    workers = [threading.Thread(target=app.work_batch) for _ in tasks]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(30)
    ended = [app.fetch_task_result(task) for task in tasks]
    assert all(e is not None and e.state == "completed" for e in ended), ended
    if tapes is not None:
        for name, task in zip("ab", tasks, strict=True):
            tapes[name] = [(c.key.stored(), c.state) for c in read_sqlite_conn(app.conn, task)]
    return [int(e.result.get("amount", 0)) for e in ended if e is not None]


def checker_trace(
    path: Path = TRACE,
) -> tuple[list[tuple[str, str]], dict[str, int], dict[str, int]]:
    """The counterexample's actions, its claims, and what it posted; a step the model records as
    `stutter` takes no action."""
    run = itf.states(path)
    taken = steps(run)
    return [t.action for t in taken], run[0]["claimed"], taken[-1].state["posted"]


RUNNING = threading.local()
"""The claim the current thread's task runs, set as its run starts."""


def running(name: str) -> None:
    RUNNING.name = name


def scheduled(actions: list[tuple[str, str]]) -> tuple[list[str], Callable[[WorkflowOp], Any]]:
    """The trace as a turnstile's order, and the label naming each task's first read of the credit
    chain and its commit; a later read passes unordered."""
    order = [" ".join(pair) for pair in actions]
    labeled: set[str] = set()
    guard = threading.Lock()

    def label(op: WorkflowOp) -> str | None:
        match op:
            case ReadLedgerRow(event_id=key) if key.stored().startswith("credit:"):
                named = " ".join(("read", RUNNING.name))
            case AppendLedgerRow(row=row) if row.kind == CREDIT:
                named = " ".join(("commit", RUNNING.name))
            case _:
                return None
        with guard:
            if named in labeled:
                return None
            labeled.add(named)
        return named

    return order, label


def replayed(
    sqlite_app: Callable[..., Any],
    actions: list[tuple[str, str]],
    units: tuple[int, int],
    commit: Callable[[Credit], Effect[Any]],
    tapes: dict[str, list[tuple[str, Any]]] | None = None,
) -> tuple[list[int], Recorder]:
    """The two claims of `units` under the trace's schedule, recorded."""
    order, label = scheduled(actions)
    turnstile, recorder = Turnstile(order, label), Recorder()
    credited = two_claims(
        sqlite_app,
        units,
        lambda name: turnstile.layer(),
        commit,
        recorder,
        start=running,
        tapes=tapes,
    )
    assert turnstile.kept_its_schedule(), (turnstile.ended, order)
    return credited, recorder


def test_a_stutter_in_the_trace_takes_no_action(tmp_path):
    doc = json.loads(TRACE.read_text())
    stutter = {
        name: {"#tup": ["stutter", ""]} if name.endswith("::last") else value
        for name, value in doc["states"][1].items()
    }
    doc["states"].insert(2, stutter)
    stuttered = tmp_path / "stuttered.itf.json"
    stuttered.write_text(json.dumps(doc))
    assert checker_trace(stuttered) == checker_trace()


LABELS = {"read the credit chain": "read", "commit its credit": "commit"}
"""The recorder's label for each of the model's actions."""


def ledger_name(key: Key, read: bool = False) -> str:
    """The checkpoint name of a claim's append of the row under `key`, or of its read of it."""
    if read:
        return compose_key(t"ledger-read;{key:domain=address}").stored()  # lint: terminal-hole
    return compose_key(t"ledger;{key:domain=address}").stored()  # lint: terminal-hole


def credit_name(revision: int, read: bool = False) -> str:
    return ledger_name(credit_of(PAPER.customer, PAPER.service, "sep-2026", revision), read)


ENTITLEMENT = ledger_name(entitlement_of(PAPER.customer, PAPER.service, "sep-2026"))
"""The checkpoint of a claim's record of the entitlement, which every claim appends before it
reads the credit chain."""


def units(row: Any) -> float | None:
    """A ledger row as the model holds it: a credit's amount or the entitlement, in units."""
    return None if row is None else row.get("amount", row.get("cents")) / UNIT


def taken_apart(tape: Sequence[tuple[str, Any]]) -> list[dict[str, Any]]:
    """A claim's tape split where each op the schedule orders begins: its first read of the
    credit chain and its first commit of a credit. The rows before them come first, and each
    part runs to the next."""
    commits = {credit_name(r) for r in range(1, len(tape) + 1)}
    first_read = next((i for i, (n, _) in enumerate(tape) if n == credit_name(1, read=True)), None)
    first_commit = next((i for i, (n, _) in enumerate(tape) if n in commits), None)
    bounds = [0, *sorted(i for i in (first_read, first_commit) if i is not None), len(tape)]
    return [{n: units(v) for n, v in tape[i:j]} for i, j in pairwise(bounds)]


class UnguardedClaims:
    """The adapter for `sla_cap.qnt` with the guard removed: its two claims as two tasks under the
    run's schedule, the guard removed from the code too.

    Each claim's tape is read once the run has ended and split where each op the schedule orders
    begins, its claimant's next step taking the next part. The rows before the first read are the
    claim's admission, the start's. The turnstile orders only a scan's first read of the chain,
    and the model's read is the snapshot the scan's last read completes, so the split is sound
    only while each scan is one read, of an absent revision 1, and each claim commits once: then
    the turnstile ordered every row of each step, and a task's tape is in the order it wrote.
    `tapes` refuses a run where a read part holds more. A read appends the chain's absent
    revision; a commit, the row the ledger keeps at its revision, the holder's. Off the tape,
    each step is observed as the recorder saw the code end it: the action, its claimant, and a
    commit's answer, `posted` when the model's claimant is credited and `held` when it must read
    again. The tape cannot show that answer: an unguarded commit at a held revision leaves the
    holder's row, and what the claimant takes as landed is its task's result."""

    MODEL = "sla_cap_paper"
    OBSERVATIONS = ("reachedBothDone",)
    """The model's observations a replayed run reaches through this adapter; `reachedStale` needs
    the guard this design removes."""

    def __init__(self, sqlite_app: Callable[..., Any], units: tuple[int, int]) -> None:
        self.sqlite_app, self.units = sqlite_app, units
        self.credited: list[int] = []
        self._tapes: dict[str, list[tuple[str, Any]]] = {}
        self._taken: Sequence[Step] = ()

    def run(self, taken: Sequence[Step]) -> list[tuple[str, str, str | None]]:
        actions = [t.action for t in taken]
        self.credited, recorder = replayed(
            self.sqlite_app, actions, self.units, appended, self._tapes
        )
        self._taken = taken
        return [(LABELS[op.label], op.task, op.answer) for op in recorder.log]

    def tapes(self) -> list[dict[tuple[str, str], Any]]:
        parts = {who: taken_apart(tape) for who, tape in self._tapes.items()}
        for who, split in parts.items():
            scan = list(split[1]) if len(split) > 1 else []
            assert scan == [credit_name(1, read=True)], (
                "a scan the split cannot order",
                who,
                scan,
            )
        tape = {(who, n): v for who, split in parts.items() for n, v in split[0].items()}
        tapes, took = [dict(tape)], dict.fromkeys(parts, 0)
        for step in self._taken:
            _, who = step.action
            took[who] += 1
            if took[who] < len(parts[who]):
                tape |= {(who, n): v for n, v in parts[who][took[who]].items()}
            tapes.append(dict(tape))
        return tapes

    def segment(self, step: Step) -> dict[tuple[str, str], Any]:
        match step.action:
            case ("start",):
                admission = {GOVERNED.stored(): None, ENTITLEMENT: ENTITLED.cents / UNIT}
                return {(c, n): v for c in "ab" for n, v in admission.items()}
            case ("read", who):
                absent = max(step.state["chain"], default=0) + 1
                return {(who, credit_name(absent, read=True)): None}
            case ("commit", who):
                revision = step.state["revision"][who]
                return {(who, credit_name(revision)): step.state["chain"][revision]}
        raise AssertionError(step)

    def expect(self, state: State) -> tuple[str, str, str | None]:
        kind, who = state["last"]
        if kind == "read":
            return (kind, who, None)
        return (kind, who, "posted" if state["pc"][who] == "credited" else "held")


@pytest.mark.parametrize(
    "trace",
    itf.replays(
        "tests/test_agentfirm_cap_schedules.py::"
        "test_the_checkers_counterexample_replays_against_the_code_without_its_guard"
    ),
    ids=lambda trace: trace.name,
)
def test_the_checkers_counterexample_replays_against_the_code_without_its_guard(trace, sqlite_app):
    """Each step ends in the code as in the model, and each claimant posts what the model's
    claimant posts, over the entitlement."""
    _, claimed, posted = checker_trace(trace.file)
    assert ENTITLED.cents == 12 * UNIT
    assert sum(posted.values()) > 12, "the trace is a counterexample to the cap"
    claims = UnguardedClaims(sqlite_app, (claimed["a"], claimed["b"]))
    replay_scheduled(itf.states(trace.file), claims)
    assert claims.credited == [posted["a"] * UNIT, posted["b"] * UNIT]


def test_the_checkers_counterexample_keeps_the_cap_with_the_guard_in_place(sqlite_app):
    """The code with its guard, under the schedule that breaks the cap without it: each task takes
    its first steps in the schedule's order, and the two post at most the entitlement."""
    actions, claimed, _ = checker_trace()
    credited, recorder = replayed(sqlite_app, actions, (claimed["a"], claimed["b"]), committed)
    assert [op.task for op in recorder.log[: len(actions)]] == [who for _, who in actions]
    assert to_interleaving(recorder.log).count("participant t") == 2
    assert sum(credited) <= ENTITLED.cents


def test_the_racing_view_draws_a_held_commit_and_its_retry(sqlite_app):
    """Claims of 5 and 12 under the guard, both reading before either commits: a's commit posts
    5, b's first commit finds its revision held, and b reads again and posts the 7 left. The view
    shows each commit's own answer, not its task's final one."""
    actions = [("read", "a"), ("read", "b"), ("commit", "a"), ("commit", "b")]
    credited, recorder = replayed(sqlite_app, actions, (5, 12), committed)
    assert credited == [5 * UNIT, 7 * UNIT]
    assert [(op.task, op.label, op.answer) for op in recorder.log] == [
        ("a", "read the credit chain", None),
        ("b", "read the credit chain", None),
        ("a", "commit its credit", "posted"),
        ("b", "commit its credit", "held"),
        ("b", "read the credit chain", None),
        ("b", "commit its credit", "posted"),
    ]


def turned(turns: Turns, name: str) -> Any:
    """An op layer under which each op of `name`'s task takes a turn before it runs."""

    @op_layer
    def take_turn(op: WorkflowOp) -> Generator[WorkflowOp, Any, Any]:
        turns.wait(name)
        return (yield op)

    return take_turn


def explored(
    sqlite_app: Callable[..., Any],
    units: tuple[int, int],
    commit: Callable[[Credit], Effect[Any]] = committed,
) -> Iterator[tuple[tuple[str, ...], list[int]]]:
    for turns in schedules(("a", "b"), switches=2):
        credited = two_claims(
            sqlite_app, units, partial(turned, turns), commit, start=turns.wait, end=turns.end
        )
        turns.settle()
        yield tuple(chosen for _, chosen, _ in turns.choices), credited


def test_every_schedule_of_two_claims_keeps_the_cap(sqlite_app):
    runs = 0
    for a, b in product(AMOUNTS, repeat=2):
        units, firsts = (a, b), set()
        for _, credited in explored(sqlite_app, units):
            runs += 1
            assert sum(credited) <= ENTITLED.cents, (units, credited)
            firsts.add(tuple(c > 0 for c in credited))
        assert len(firsts) > 1 or units[0] + units[1] <= 12, (units, firsts)
    assert runs > len(AMOUNTS) ** 2


def test_some_schedule_breaks_the_cap_without_the_guard(sqlite_app):
    broken = [
        choices
        for a, b in product(AMOUNTS, repeat=2)
        for choices, credited in explored(sqlite_app, (a, b), appended)
        if sum(credited) > ENTITLED.cents
    ]
    assert broken
