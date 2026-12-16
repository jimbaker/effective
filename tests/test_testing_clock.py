"""A deadline tested through the operating commands, inside the scope a test holds the clock in."""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest
from _scripted import Scripted

from effective import engines, operating, runread
from effective.api import await_until
from effective.handlers.durable import DurableHandler
from effective.ops import Arrived, Expired
from effective.refusals import CompositionRefused
from effective.testing import BeforeTheEpoch, HeldClock, MovedBack

pytestmark = pytest.mark.spine


def replied(params: dict[str, Any]):
    outcome = yield from await_until("reply", str, deadline=datetime.fromisoformat(params["due"]))
    match outcome:
        case Arrived(payload=said):
            return said
        case Expired():
            return "no reply"


def register(engine: Any) -> None:
    @engine.register_task("replied")
    def run(params: dict[str, Any], ctx: Any) -> str:
        return DurableHandler(ctx, Scripted([])).run(lambda: replied(params))


def answered(store: str, task_id: UUID) -> object:
    with runread.opened(store) as reads:
        return reads.results([task_id])[task_id]


@pytest.mark.parametrize(
    "held_at",
    [lambda: datetime.now(UTC) + timedelta(weeks=2), lambda: datetime(2000, 1, 1, tzinfo=UTC)],
    ids=["ahead of real time", "behind real time"],
)
@pytest.mark.parametrize(
    ("reply_at", "answer"),
    [(timedelta(days=13), "yes"), (timedelta(days=14), "no reply")],
    ids=["before the deadline", "at the deadline"],
)
def test_every_command_in_the_scope_reads_the_held_clock(tmp_path, held_at, reply_at, answer):
    """A command reading the wall clock would disagree with the worker: ahead of real time, `send`
    would take a reply at the deadline as in time; behind it, `start` would make the run ready
    only once the held clock reached the real time it was started."""
    store = str(tmp_path / "runs.db")
    with HeldClock(held_at()) as clock:
        due = clock.at + timedelta(days=14)
        started = operating.start(store, register, "replied", {"due": due})
        operating.work(store, register, until_empty=True)
        assert [found.state for found in operating.runs(store)] == ["waiting"]
        clock.advance(reply_at)
        operating.send(store, "reply", "yes")
        operating.work(store, register, until_empty=True)
    assert answered(store, started.task_id) == answer


NOWHERE = "postgresql://effective@nowhere.invalid/none"


@pytest.mark.parametrize(
    "opening",
    [
        lambda: operating.work(NOWHERE, register, until_empty=True),
        lambda: operating.runs(NOWHERE),
        lambda: operating.store_init(NOWHERE),
    ],
    ids=["work", "runs", "store init"],
)
def test_a_postgres_store_refuses_the_held_clock_before_it_connects(opening):
    with HeldClock(), pytest.raises(ValueError, match="server's clock"):
        opening()


def test_overlapping_scopes_of_one_clock_each_leave_their_own():
    """Two tasks enter one clock; the first leaves while the second is inside."""
    clock = HeldClock()

    async def inside(entered: asyncio.Event, leave: asyncio.Event) -> bool:
        with clock:
            entered.set()
            await leave.wait()
        return engines.clock_in_force() is engines.wall_clock

    async def overlapping() -> list[bool]:
        first_in, second_in, first_out, second_out = (asyncio.Event() for _ in range(4))
        first = asyncio.create_task(inside(first_in, first_out))
        await first_in.wait()
        second = asyncio.create_task(inside(second_in, second_out))
        await second_in.wait()
        first_out.set()
        left_first = await first
        second_out.set()
        return [left_first, await second]

    assert asyncio.run(overlapping()) == [True, True]


class Unset:
    """A clock whose truth value is false, which the scope must still hold."""

    def __bool__(self) -> bool:
        return False

    def __call__(self) -> float:
        return 0.0


def test_the_scope_holds_a_clock_whatever_its_truth_value():
    clock = Unset()
    with engines.holding(clock):
        assert engines.clock_in_force() is clock


def test_a_held_clock_moves_forward_across_a_repeated_local_hour():
    """1:30 in Denver comes twice on 2026-11-01; the second is an hour later than the first."""
    second = datetime(2026, 11, 1, 1, 30, fold=1, tzinfo=ZoneInfo("America/Denver"))
    clock = HeldClock(second)
    read = clock()
    clock.advance(timedelta(minutes=1))
    assert clock() == read + 60
    with pytest.raises(MovedBack):
        clock.advance_to(second.replace(fold=0))


@pytest.mark.parametrize(
    ("held", "refused"),
    [
        (lambda: HeldClock(datetime(2026, 12, 1)), CompositionRefused),
        (lambda: HeldClock().advance_to(datetime(2000, 1, 1, tzinfo=UTC)), MovedBack),
        (lambda: HeldClock(datetime(1970, 1, 1, tzinfo=UTC)), BeforeTheEpoch),
    ],
    ids=["no time zone", "earlier", "at the epoch"],
)
def test_a_held_clock_refuses_an_instant_it_cannot_hold(held, refused):
    with pytest.raises(refused):
        held()
