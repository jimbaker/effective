"""A held clock answers every reader it holds with one instant, moves only forward, and wakes a
wait bounded by a timeout when it reaches the instant the timeout names."""

import asyncio
import datetime as dt
import threading
from collections.abc import Callable
from typing import Any

import psycopg
import pytest
from _clock import HeldClock
from _durable import DSN, absurd, pg_ready

from effective.handlers import base

AN_HOUR = dt.timedelta(hours=1)


def test_a_held_clock_moves_forward_and_refuses_to_step_back(monkeypatch):
    start = dt.datetime(2026, 9, 21, 12, 0, tzinfo=dt.UTC)
    clock = HeldClock(start).on_races(monkeypatch)
    assert base.race_time() == start.timestamp()

    clock.advance(AN_HOUR)
    clock.advance_to(start + AN_HOUR)
    assert (clock.at, base.race_time()) == (start + AN_HOUR, (start + AN_HOUR).timestamp())
    with pytest.raises(AssertionError, match="moves forward"):
        clock.advance_to(start)
    with pytest.raises(AssertionError, match="moves forward"):
        clock.advance(-AN_HOUR)
    assert clock.at == start + AN_HOUR


START = dt.datetime(2026, 9, 21, 12, 0, tzinfo=dt.UTC)


def _on_loop(loop: asyncio.AbstractEventLoop, read: Callable[[], Any]) -> Any:
    """`read()`, run on `loop` after every callback already queued there."""
    answered: list[Any] = []
    ran = threading.Event()

    def call() -> None:
        answered.append(read())
        ran.set()

    loop.call_soon_threadsafe(call)
    assert ran.wait(10)
    return answered[0]


def test_a_bounded_wait_ends_when_the_held_clock_reaches_its_bound_and_not_before(monkeypatch):
    clock = HeldClock(START).on_races(monkeypatch)
    seen: list[bool] = []

    async def bounded() -> tuple[set, set, asyncio.Future[None]]:
        loop = asyncio.get_running_loop()
        never: asyncio.Future[None] = loop.create_future()

        def mover() -> None:
            assert clock.bounded()
            clock.advance(AN_HOUR - dt.timedelta(seconds=1))
            seen.append(_on_loop(loop, lambda: clock._bounded[0][2].done()))
            clock.advance(dt.timedelta(seconds=1))

        moving = threading.Thread(target=mover)
        moving.start()
        clock()  # the race reads the clock, then bounds its wait from that read
        done, pending = await asyncio.wait({never}, timeout=AN_HOUR.total_seconds())
        moving.join()
        never.cancel()
        return done, pending, never

    done, pending, never = asyncio.run(bounded())
    assert (done, pending, seen) == (set(), {never}, [False])


def test_a_bound_is_counted_from_the_read_that_computed_it(monkeypatch):
    """A clock that moves between the race's read and its wait must not move the bound with it."""
    clock = HeldClock(START).on_races(monkeypatch)

    async def bounded() -> set:
        never = asyncio.get_running_loop().create_future()
        deadline = START + AN_HOUR
        left = deadline.timestamp() - clock()
        clock.advance(AN_HOUR / 2)
        waiting = asyncio.create_task(asyncio.wait({never}, timeout=left))
        await asyncio.sleep(0)
        clock.advance_to(deadline)
        done, _ = await asyncio.wait_for(waiting, 10)
        never.cancel()
        return done

    assert asyncio.run(bounded()) == set()


def test_a_wait_whose_bound_has_passed_returns_each_task_as_it_stands(monkeypatch):
    clock = HeldClock(START).on_races(monkeypatch)

    async def bounded() -> tuple[set, set, asyncio.Future[int], asyncio.Future[int]]:
        loop = asyncio.get_running_loop()
        ended, running = loop.create_future(), loop.create_future()
        ended.set_result(1)
        clock()
        done, pending = await asyncio.wait({ended, running}, timeout=0)
        running.cancel()
        return done, pending, ended, running

    done, pending, ended, running = asyncio.run(bounded())
    assert (done, pending) == ({ended}, {running})


def _fake_now(session) -> str:
    return session.execute("SELECT current_setting('absurd.fake_now', true)").fetchone()[0]


@pytest.mark.skipif(not pg_ready(), reason="needs Postgres/Absurd (just pgt-up)")
def test_a_held_absurd_clock_moves_the_sdk_and_every_held_session_together():
    import absurd_sdk

    engine, start = absurd(), dt.datetime.now(dt.UTC) + AN_HOUR
    with psycopg.connect(DSN, autocommit=True) as own:
        with HeldClock(start).on_absurd(engine) as clock:
            clock.hold(own)
            later = start + AN_HOUR
            clock.advance_to(later)
            assert absurd_sdk._get_current_time() == later
            for session in (engine.app._conn, own):
                [(server,)] = session.execute("SELECT absurd.current_time()").fetchall()
                assert server == later
        assert {_fake_now(engine.app._conn), _fake_now(own)} == {""}
        assert abs(absurd_sdk._get_current_time() - dt.datetime.now(dt.UTC)) < AN_HOUR


@pytest.mark.skipif(not pg_ready(), reason="needs Postgres/Absurd (just pgt-up)")
def test_a_held_absurd_clock_starts_at_or_after_real_time():
    engine = absurd()
    early = HeldClock(dt.datetime.now(dt.UTC) - AN_HOUR)
    with pytest.raises(AssertionError, match="at or after real time"), early.on_absurd(engine):
        pass


@pytest.mark.skipif(not pg_ready(), reason="needs Postgres/Absurd (just pgt-up)")
def test_a_held_absurd_clock_that_fails_to_hold_leaves_the_sdk_on_real_time():
    import absurd_sdk

    engine = absurd()
    engine.app._conn.close()
    with (
        pytest.raises(psycopg.OperationalError),
        HeldClock(dt.datetime.now(dt.UTC) + AN_HOUR * 24 * 365).on_absurd(engine),
    ):
        pass
    assert abs(absurd_sdk._get_current_time() - dt.datetime.now(dt.UTC)) < AN_HOUR


@pytest.mark.skipif(not pg_ready(), reason="needs Postgres/Absurd (just pgt-up)")
def test_a_held_session_closed_inside_the_hold_lets_the_tests_own_error_through():
    engine, own = absurd(), psycopg.connect(DSN, autocommit=True)

    def fails_holding() -> None:
        with HeldClock(dt.datetime.now(dt.UTC) + AN_HOUR).on_absurd(engine) as clock:
            clock.hold(own)
            own.close()
            raise KeyError("the test's own failure")

    with pytest.raises(KeyError, match="the test's own"):
        fails_holding()


@pytest.mark.skipif(not pg_ready(), reason="needs Postgres/Absurd (just pgt-up)")
def test_an_inner_hold_releases_only_its_own_engine():
    outer, inner = absurd(), absurd()
    with HeldClock(dt.datetime.now(dt.UTC) + AN_HOUR).on_absurd(outer) as clock:
        with clock.on_absurd(inner):
            pass
        clock.advance(AN_HOUR)
        [(server,)] = outer.app._conn.execute("SELECT absurd.current_time()").fetchall()
        assert server == clock.at
    assert _fake_now(inner.app._conn) == _fake_now(outer.app._conn) == ""


@pytest.mark.skipif(not pg_ready(), reason="needs Postgres/Absurd (just pgt-up)")
def test_a_held_session_autocommits_so_no_rollback_drops_its_clock():
    with psycopg.connect(DSN) as session, pytest.raises(AssertionError, match="autocommits"):
        HeldClock(dt.datetime.now(dt.UTC) + AN_HOUR).hold(session)
