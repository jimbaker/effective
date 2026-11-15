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

import os
import re
import threading
from collections.abc import Callable, Generator, Iterator
from functools import partial
from itertools import product
from pathlib import Path
from typing import Any

import pytest
from _paper import ENTITLED, PAPER
from _schedules import Turnstile
from _turns import Turns, schedules

from effective.api import Effect, append_ledger
from effective.engines.sqlite import SqliteLedger
from effective.graph.view import Interleaved, to_interleaving
from effective.handlers.durable import DurableHandler
from effective.layers import op_layer
from effective.ops import AppendLedgerRow, ReadLedgerRow, WorkflowOp
from examples.agent_firm.sla.claim import CREDIT, Claim, Credit, admitted, committed

UNIT = 100_000
"""Cents per unit of the Quint model."""
TRACE = Path(
    os.environ.get("SLA_CAP_TRACE")
    or Path(__file__).resolve().parents[1] / "formal" / "quint" / "sla_cap_unguarded.trace.txt"
)
"""The checker's counterexample with the guard removed, `sla_cap_paper`'s: a fresh one, or the
committed exemplar."""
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
) -> list[int]:
    """Each claim's posted credit, in cents: claims `a` and `b` as two tasks worked by two threads,
    each under `layer(name)`. `start` and `end` bracket each task's run."""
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
    return [int(e.result.get("amount", 0)) for e in ended if e is not None]


def checker_trace() -> tuple[list[tuple[str, str]], dict[str, int], dict[str, int]]:
    """The counterexample's actions, its claims, and what it posted, read off the checker."""
    text = TRACE.read_text()
    actions = re.findall(r'last = <<"(read|commit)", "([ab])">>', text)
    (claimed, *_) = re.findall(r"claimed = \[a \|-> (\d+), b \|-> (\d+)\]", text)
    (*_, posted) = re.findall(r"posted = \[a \|-> (\d+), b \|-> (\d+)\]", text)
    return (
        actions,
        dict(zip("ab", map(int, claimed), strict=True)),
        dict(zip("ab", map(int, posted), strict=True)),
    )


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
) -> tuple[list[int], Recorder]:
    """The two claims of `units` under the trace's schedule, recorded."""
    order, label = scheduled(actions)
    turnstile, recorder = Turnstile(order, label), Recorder()
    credited = two_claims(
        sqlite_app, units, lambda name: turnstile.layer(), commit, recorder, start=running
    )
    assert turnstile.kept_its_schedule(), (turnstile.ended, order)
    return credited, recorder


@pytest.mark.parametrize("guard", ["removed", "in-place"])
def test_the_checkers_counterexample_replays_against_the_code(guard, sqlite_app):
    actions, claimed, posted = checker_trace()
    assert ENTITLED.cents == 12 * UNIT
    assert sum(posted.values()) > 12, "the trace is a counterexample to the cap"
    credited, recorder = replayed(
        sqlite_app,
        actions,
        (claimed["a"], claimed["b"]),
        appended if guard == "removed" else committed,
    )
    assert [op.task for op in recorder.log[: len(actions)]] == [who for _, who in actions]
    assert to_interleaving(recorder.log).count("participant t") == 2
    if guard == "removed":
        assert credited == [posted["a"] * UNIT, posted["b"] * UNIT]
        assert sum(credited) > ENTITLED.cents
        assert [op.answer for op in recorder.log if op.answer] == ["posted", "posted"]
    else:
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
