"""A delegation's chain: it is issued, used and revoked by revisions on the ledger, each use within
its holder, its limit and its days, and a use and a revocation from one revision land one. Every
schedule of a use racing a revocation, within two switches, keeps the use ordered before the
revocation or refuses it."""

import threading
from collections.abc import Callable, Generator
from datetime import date
from typing import Any

import pytest
from _turns import Turns, schedules

from effective.api import Effect
from effective.engines.sqlite import SqliteApp, SqliteLedger
from effective.handlers.durable import DurableHandler
from effective.layers import op_layer
from effective.ops import WorkflowOp
from examples.agent_firm.sla.delegation import (
    ContendedDelegation,
    Delegation,
    Lapse,
    Lapsed,
    StaleDelegation,
    Standing,
    drawn,
    head,
    issued,
    revoke,
    written,
)

AGENT, ALICE, SALE = "claims-agent", "alice", "PAY-ERIN-20"
EXPIRES, ON, DRAWS = date(2026, 10, 1), date(2026, 9, 1), 4
ID = "claims-refunds"


class Untouched:
    """A world these tasks must not reach."""

    def run(self, op: Any) -> Any:
        raise AssertionError("the delegation reached the world", op)


@pytest.fixture
def engine(sqlite_app) -> Callable[..., SqliteApp]:
    """Engines whose tasks run programs by name, reaching no world, each closed when the test
    ends."""

    def build(**programs: Callable[[dict[str, Any]], Effect[Any]]) -> SqliteApp:
        app = sqlite_app(":memory:")
        for name, program in programs.items():

            def task(params: dict[str, Any], ctx: Any, program: Any = program) -> Any:
                ledger = SqliteLedger(app.conn, str(ctx.task_id), app.write_lock)
                handler = DurableHandler(ctx, Untouched(), ledger=ledger)
                return handler.run(lambda: program(params))

            app.register_task(name)(task)
        return app

    return build


def ran(app: SqliteApp, name: str) -> Any:
    done = app.run_until_result(app.spawn(name, {}))
    assert done is not None
    assert done.state == "completed", done
    return done.result


def issue(limit: int = 2000, expires: date = EXPIRES) -> Effect[Delegation | StaleDelegation]:
    return issued(ID, AGENT, ALICE, limit, expires, "consumer refunds up to $20")


def test_each_use_is_the_chains_next_revision(engine):
    def program(params: dict[str, Any]) -> Effect[list[Any]]:
        yield from issue()
        first = yield from drawn(ID, AGENT, SALE, 2000, ON, draws=DRAWS)
        second = yield from drawn(ID, AGENT, "PAY-FRANK-5", 500, ON, draws=DRAWS)
        return [first, second, (yield from head(ID))]

    first, second, latest = (Delegation.model_validate(x) for x in ran(engine(p=program), "p"))
    assert (first.revision, first.used_for, first.used_amount) == (1, SALE, 2000)
    assert (second.revision, second.used_for, second.used_amount) == (2, "PAY-FRANK-5", 500)
    assert latest == second


LAPSES = {
    "at-the-limit": (2000, AGENT, ON, False, None),
    "a-cent-above-the-limit": (2001, AGENT, ON, False, Lapse.ABOVE_THE_LIMIT),
    "by-another-holder": (2000, "mallory", ON, False, Lapse.NOT_THE_HOLDER),
    "the-day-before-it-expires": (2000, AGENT, date(2026, 9, 30), False, None),
    "the-day-it-expires": (2000, AGENT, EXPIRES, False, Lapse.EXPIRED),
    "after-it-is-revoked": (2000, AGENT, ON, True, Lapse.REVOKED),
}
"""A use's amount, who draws it, on which day, whether the grantor revoked first, and why it
lapses, if it does."""


@pytest.mark.parametrize("case", LAPSES)
def test_a_use_lands_only_within_the_delegations_holder_limit_and_days(case, engine):
    amount, by, on, revoked, why = LAPSES[case]

    def program(params: dict[str, Any]) -> Effect[Any]:
        yield from issue()
        if revoked:
            yield from revoke(ID, ALICE, "revoked", draws=DRAWS)
        return (yield from drawn(ID, by, SALE, amount, on, draws=DRAWS))

    found = ran(engine(p=program), "p")
    assert found.get("why") == why
    assert (found.get("used_amount"), found.get("revision")) == (
        (None, None) if why else (amount, 1)
    )


def test_a_delegation_never_issued_lapses(engine):
    def program(params: dict[str, Any]) -> Effect[Any]:
        return (yield from drawn("nothing", AGENT, SALE, 100, ON, draws=DRAWS))

    assert Lapsed.model_validate(ran(engine(p=program), "p")).why is Lapse.MISSING


def test_only_the_grantor_revokes_and_only_once(engine):
    def program(params: dict[str, Any]) -> Effect[list[Any]]:
        yield from issue()
        by_holder = yield from revoke(ID, AGENT, "revoked", draws=DRAWS)
        by_grantor = yield from revoke(ID, ALICE, "revoked", draws=DRAWS)
        again = yield from revoke(ID, ALICE, "revoked", draws=DRAWS)
        return [by_holder, by_grantor, again]

    by_holder, by_grantor, again = ran(engine(p=program), "p")
    assert Lapsed.model_validate(by_holder).why is Lapse.NOT_THE_GRANTOR
    assert Delegation.model_validate(by_grantor).state is Standing.REVOKED
    assert Lapsed.model_validate(again).why is Lapse.REVOKED


def test_a_second_issue_of_one_id_keeps_the_first_terms(engine):
    def program(params: dict[str, Any]) -> Effect[list[Any]]:
        return [(yield from issue()), (yield from issue(limit=50_000))]

    first, second = ran(engine(p=program), "p")
    stale = StaleDelegation.model_validate(second)
    assert stale.held == Delegation.model_validate(first)
    assert stale.held.limit == 2000


def test_a_use_and_a_revocation_from_one_revision_land_one(engine):
    """The revocation claims the revision first; the use proposed from the same revision is stale,
    and drawn again it finds the delegation revoked."""

    def raced(params: dict[str, Any]) -> Effect[list[str]]:
        grant = yield from issue()
        assert isinstance(grant, Delegation)
        use, revocation = grant.used(AGENT, SALE, 2000, ON), grant.revoked(ALICE, "revoked")
        assert isinstance(use, Delegation)
        assert isinstance(revocation, Delegation)
        landed = [(yield from written(revocation)), (yield from written(use))]
        again = yield from drawn(ID, AGENT, SALE, 2000, ON, draws=DRAWS)
        return [type(x).__name__ for x in (*landed, again)]

    assert ran(engine(raced=raced), "raced") == [
        Delegation.__name__,
        StaleDelegation.__name__,
        Lapsed.__name__,
    ]


def crowded(delegation: Delegation) -> Effect[Delegation | StaleDelegation]:
    """Before `delegation`'s first use is written, another use claims its revision."""
    if delegation.revision == 1:
        rival = delegation.model_copy(update={"used_for": "PAY-FRANK-5", "used_amount": 500})
        yield from written(rival)
    return (yield from written(delegation))


@pytest.mark.parametrize(("draws", "landed"), [(1, False), (2, True)])
def test_a_use_that_loses_its_last_draw_is_contended(draws, landed, engine):
    def program(params: dict[str, Any]) -> Effect[Any]:
        yield from issue()
        return (yield from drawn(ID, AGENT, SALE, 2000, ON, draws=draws, write=crowded))

    found = ran(engine(p=program), "p")
    if landed:
        assert (found["revision"], found["used_for"]) == (2, SALE)
    else:
        assert ContendedDelegation.model_validate(found).attempts == 1


def turned(turns: Turns, name: str) -> Any:
    """An op layer under which each op of `name`'s task takes a turn before it runs."""

    @op_layer
    def take_turn(op: WorkflowOp) -> Generator[WorkflowOp, Any, Any]:
        turns.wait(name)
        return (yield op)

    return take_turn


RACERS: dict[str, Callable[[], Effect[Any]]] = {
    "a": lambda: drawn(ID, AGENT, SALE, 2000, ON, draws=DRAWS),
    "b": lambda: revoke(ID, ALICE, "revoked", draws=DRAWS),
}
"""The holder's use and the grantor's revocation."""


def raced(sqlite_app: Callable[..., Any], turns: Turns) -> dict[str, Any]:
    """The use and the revocation of one issued delegation as two tasks on two worker threads,
    each op taking its turn."""
    app = sqlite_app(":memory:")

    def task(params: dict[str, Any], ctx: Any) -> Any:
        name = params["name"]
        ledger = SqliteLedger(app.conn, str(ctx.task_id), app.write_lock)
        layers = () if name == "issue" else (turned(turns, name),)
        handler = DurableHandler(ctx, Untouched(), ledger=ledger, op_layers=layers)
        if name == "issue":
            return handler.run(issue)
        turns.wait(name)
        try:
            return handler.run(RACERS[name])
        finally:
            turns.end(name)

    app.register_task("delegation")(task)
    assert app.run_until_result(app.spawn("delegation", {"name": "issue"})) is not None
    spawned = {name: app.spawn("delegation", {"name": name}) for name in RACERS}
    workers = [threading.Thread(target=app.work_batch) for _ in spawned]
    for worker in workers:
        worker.start()
    for worker in workers:
        worker.join(30)
    ended = {name: app.fetch_task_result(task) for name, task in spawned.items()}
    assert all(e is not None and e.state == "completed" for e in ended.values()), ended
    return {name: e.result for name, e in ended.items() if e is not None}


def test_every_schedule_orders_a_use_before_the_revocation_or_refuses_it(sqlite_app):
    outcomes = set()
    for turns in schedules(tuple(RACERS), switches=2):
        found = raced(sqlite_app, turns)
        turns.settle()
        revocation = Delegation.model_validate(found["b"])
        assert revocation.state is Standing.REVOKED
        match found["a"]:
            case {"why": why}:
                assert (why, revocation.revision) == (Lapse.REVOKED, 1)
                outcomes.add("refused")
            case use:
                assert (Delegation.model_validate(use).revision, revocation.revision) == (1, 2)
                outcomes.add("ordered before")
    assert outcomes == {"refused", "ordered before"}
