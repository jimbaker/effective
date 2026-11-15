"""The credit chain: one entitlement per customer, service and period, credits drawn from it once
however a claim is filed or refiled, and the gate's `positive-amount` policy. The Lean model's
answers on a fixed set of filings (`formal/firm_vectors.json`'s `cap`) are checked against the
code behind the gate and without it."""

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from _paper import CLAIMED, ENTITLED, OUTAGE, PAPER

from effective.api import Effect, await_event, gather
from effective.engines.sqlite import SqliteApp, SqliteLedger
from effective.govern import Refused, govern
from effective.handlers.durable import DurableHandler
from effective.keys import Subject, compose_key
from effective.ops import Addressing
from examples.agent_firm.resolve import announced, ruled
from examples.agent_firm.sla.authority import positive
from examples.agent_firm.sla.claim import (
    CREDIT,
    Claim,
    Contended,
    Credit,
    Exhausted,
    StaleCredit,
    admitted,
    committed,
    proposed,
)
from examples.agent_firm.sla.contract import entitlement

AGENT, RUN, ACCOUNT, ATTEMPTS = "claims-agent", "run-1", "acct:bob-operating", 4


class Untouched:
    """A world these tasks must not reach: any domain op it is asked fails the test."""

    def run(self, op: Any) -> Any:
        raise AssertionError("the claim chain reached the world", op)


NOTHING = Untouched()


def claim(channel: str, claimed: int = CLAIMED, period: str = OUTAGE.period) -> Claim:
    return Claim(
        customer=PAPER.customer,
        service=PAPER.service,
        period=period,
        invoice="INV-BOB-2026-09",
        channel=channel,
        claimed=claimed,
    )


def admit(given: Claim, **kwargs: Any) -> Effect[Any]:
    return admitted(given, ENTITLED, ACCOUNT, AGENT, RUN, attempts=ATTEMPTS, **kwargs)


@pytest.fixture
def engine(sqlite_app) -> Callable[..., SqliteApp]:
    """Engines whose tasks run programs by name behind layers, reaching no world, each closed
    when the test ends."""

    def build(
        layers: tuple[Any, ...] = (), **programs: Callable[[dict[str, Any]], Effect[Any]]
    ) -> SqliteApp:
        app = sqlite_app(":memory:")
        for name, program in programs.items():

            def task(params: dict[str, Any], ctx: Any, program: Any = program) -> Any:
                ledger = SqliteLedger(app.conn, str(ctx.task_id), app.write_lock)
                handler = DurableHandler(ctx, NOTHING, ledger=ledger, op_layers=layers)
                return handler.run(lambda: program(params))

            app.register_task(name)(task)
        return app

    return build


def ran(app: SqliteApp, name: str, params: dict[str, Any] | None = None) -> Any:
    done = app.run_until_result(app.spawn(name, params or {}))
    assert done is not None, name
    assert done.state == "completed", done
    return done.result


def credited(app: SqliteApp) -> list[dict[str, Any]]:
    found = app.conn.execute("SELECT payload FROM ledger WHERE kind = ? ORDER BY seq", (CREDIT,))
    return [json.loads(row[0]) for row in found]


def held_until(channel: str) -> Effect[Any]:
    return await_event(compose_key(t"go:{Subject(channel)}"), dict, addressing=Addressing.ABSOLUTE)


def test_a_thirty_thousand_claim_is_credited_at_the_twelve_thousand_entitlement(engine):
    app = engine(admit=lambda p: admit(claim("deduction")))
    granted = Credit.model_validate(ran(app, "admit"))
    assert (granted.amount, granted.granted) == (1_200_000, 1_200_000)
    assert [row["amount"] for row in credited(app)] == [1_200_000]


def test_a_claim_on_other_terms_is_credited_at_their_entitlement(engine):
    """The standard plan's $600 on the same outage: the chain reads the entitlement it is given."""
    standard = PAPER.model_copy(update={"covered": 600_000, "cap_percent": 10})
    owed = entitlement(standard, OUTAGE)

    def program(params: dict[str, Any]) -> Effect[Any]:
        return admitted(claim("email"), owed, ACCOUNT, AGENT, RUN, attempts=ATTEMPTS)

    app = engine(admit=program)
    assert Credit.model_validate(ran(app, "admit")).amount == owed.cents == 60_000


def test_the_overclaim_by_deduction_then_by_email_is_credited_once(engine):
    app = engine(admit=lambda p: admit(Claim.model_validate(p)))
    first = Credit.model_validate(ran(app, "admit", claim("deduction").model_dump()))
    again = Exhausted.model_validate(ran(app, "admit", claim("email").model_dump()))
    assert first.amount == 1_200_000
    assert (again.entitled, again.granted) == (1_200_000, 1_200_000)
    assert sum(row["amount"] for row in credited(app)) == 1_200_000


def test_two_credits_proposed_from_one_revision_land_one(engine):
    """Both credits are proposed before either is committed; the second finds its revision held,
    and its retry finds the entitlement spent."""

    def both(params: dict[str, Any]) -> Effect[list[str]]:
        cents = ENTITLED.cents
        by_email = yield from proposed(claim("email"), ENTITLED, cents, ACCOUNT, AGENT, RUN)
        by_deduction = yield from proposed(
            claim("deduction"), ENTITLED, cents, ACCOUNT, AGENT, RUN
        )
        assert isinstance(by_email, Credit)
        assert isinstance(by_deduction, Credit)
        assert by_email.revision == by_deduction.revision == 1
        landed = [(yield from committed(by_email)), (yield from committed(by_deduction))]
        retried = yield from admit(claim("deduction"))
        return [type(x).__name__ for x in (*landed, retried)]

    app = engine(both=both)
    assert ran(app, "both") == [Credit.__name__, StaleCredit.__name__, Exhausted.__name__]
    assert sum(row["amount"] for row in credited(app)) == 1_200_000


@pytest.mark.parametrize("claimant", ["by channel", "by run"])
def test_two_tasks_proposing_from_one_revision_before_either_commits_land_one(claimant, engine):
    """Each task proposes its credit and parks; both resume once both have proposed. Two
    channels, or one claim from two runs, which the claimant tells apart."""
    labels = ("deduction", "email") if claimant == "by channel" else ("run-a", "run-b")

    def staged(params: dict[str, Any]) -> Effect[str]:
        label = params["label"]
        mine = claim(label if claimant == "by channel" else "deduction")
        run = RUN if claimant == "by channel" else label
        credit = yield from proposed(mine, ENTITLED, ENTITLED.cents, ACCOUNT, AGENT, run)
        assert isinstance(credit, Credit)
        assert credit.revision == 1
        yield from held_until(label)
        return type((yield from committed(credit))).__name__

    app = engine(staged=staged)
    tasks = [app.spawn("staged", {"label": label}) for label in labels]
    while app.work_batch():
        pass
    for label in labels:
        app.emit_event(compose_key(t"go:{Subject(label)}"), {})
    while app.work_batch():
        pass
    ended = [app.fetch_task_result(task) for task in tasks]
    assert [x.result for x in ended if x is not None] == [Credit.__name__, StaleCredit.__name__]
    assert sum(row["amount"] for row in credited(app)) == 1_200_000


def test_a_claim_that_loses_its_last_attempt_is_contended(engine):
    """One attempt: the email claim proposes, another task claims that revision, and the email's
    commit finds it held."""

    def held_back(credit: Credit) -> Effect[Credit | StaleCredit]:
        yield from held_until(credit.channel)
        return (yield from committed(credit))

    def first(params: dict[str, Any]) -> Effect[str]:
        credit = yield from proposed(
            claim("deduction"), ENTITLED, ENTITLED.cents, ACCOUNT, AGENT, "run-b"
        )
        assert isinstance(credit, Credit)
        return type((yield from committed(credit))).__name__

    app = engine(
        admit=lambda p: admitted(
            claim("email"), ENTITLED, ACCOUNT, AGENT, RUN, attempts=1, commit=held_back
        ),
        first=first,
    )
    task = app.spawn("admit", {})
    while app.work_batch():
        pass
    assert ran(app, "first") == Credit.__name__
    app.emit_event(compose_key(t"go:{Subject('email')}"), {})
    done = app.run_until_result(task)
    assert done is not None
    assert Contended.model_validate(done.result).attempts == 1
    assert [row["channel"] for row in credited(app)] == ["deduction"]


def test_claims_on_gather_threads_grant_one_entitlement(engine):
    """A smoke test: the branches run on their own threads in whatever schedule the engine picks,
    which constructs no race; in the schedule that ran, the total is one entitlement."""

    def raced(params: dict[str, Any]) -> Effect[list[Any]]:
        channels = ("deduction", "email", "portal")
        return (yield from gather([lambda c=c: admit(claim(c)) for c in channels]))

    for _ in range(5):
        app = engine(raced=raced)
        ended = ran(app, "raced")
        assert sorted("revision" in x for x in ended) == [False, False, True]
        assert sum(row["amount"] for row in credited(app)) == 1_200_000


def test_a_partial_claim_leaves_the_rest_of_the_entitlement(engine):
    app = engine(admit=lambda p: admit(Claim.model_validate(p)))
    ran(app, "admit", claim("email", claimed=500_000).model_dump())
    second = Credit.model_validate(ran(app, "admit", claim("deduction").model_dump()))
    assert (second.revision, second.amount, second.granted) == (2, 700_000, 1_200_000)


def test_another_period_has_its_own_entitlement(engine):
    app = engine(admit=lambda p: admit(Claim.model_validate(p)))
    ran(app, "admit", claim("deduction").model_dump())
    october = claim("deduction", period="oct-2026")
    assert Credit.model_validate(ran(app, "admit", october.model_dump())).amount == 1_200_000


@pytest.mark.parametrize("amount", [0, -500_000])
def test_the_gate_refuses_a_credit_of_zero_or_less_before_anyone_is_asked(amount, engine):
    def program(params: dict[str, Any]) -> Effect[str]:
        try:
            yield from admit(claim("email", claimed=amount))
        except Refused as refused:
            return refused.reason
        return "landed"

    gate = govern(
        positive(frozenset({CREDIT})), gate="firm", run_id=RUN, announce=announced, ruled=ruled
    )
    app = engine((gate,), admit=program)
    assert "must be a positive amount" in ran(app, "admit")
    assert credited(app) == []


VECTORS = json.loads(
    (Path(__file__).resolve().parents[1] / "formal" / "firm_vectors.json").read_text()
)


def _filed(
    engine: Callable[..., SqliteApp], claims: list[int], entitled: int, gated: bool
) -> tuple[list[int], list[int]]:
    """Each filing's credit, as `admitted` lands it, and the credit rows on the ledger."""
    owed = ENTITLED.model_copy(update={"cents": entitled})

    def program(params: dict[str, Any]) -> Effect[list[int]]:
        landed: list[int] = []
        for nth, claimed in enumerate(claims):
            filed = claim(f"filing-{nth}", claimed=claimed)
            try:
                match (yield from admitted(filed, owed, ACCOUNT, AGENT, RUN, attempts=ATTEMPTS)):
                    case Credit(amount=amount):
                        landed.append(amount)
                    case _:
                        landed.append(0)
            except Refused:
                landed.append(0)
        return landed

    gate = govern(
        positive(frozenset({CREDIT})), gate="firm", run_id=RUN, announce=announced, ruled=ruled
    )
    app = engine((gate,) if gated else (), filed=program)
    landed = ran(app, "filed")
    amounts = [row["amount"] for row in credited(app)]
    return landed, amounts


def _cap_id(row: dict[str, Any]) -> str:
    return f"{'gated' if row['gated'] else 'ungated'}-{row['entitled']}-{row['claims']}"


@pytest.mark.conformance
@pytest.mark.parametrize("row", VECTORS["cap"], ids=_cap_id)
def test_the_shared_cap_is_the_lean_models(row: dict[str, Any], engine):
    """Gated is the chain behind `positive-amount`; ungated is the chain without it."""
    landed, amounts = _filed(engine, row["claims"], row["entitled"], row["gated"])
    assert landed == row["credits"]
    assert sum(amounts) == row["granted"]
    assert sum(max(0, amount) for amount in amounts) == row["paid"]
