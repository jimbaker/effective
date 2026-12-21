"""The Jev caller: the wire both ways, kept answers, and the budget refused before a call."""

import asyncio
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from pydantic import ValidationError

sdk = pytest.importorskip("typesafe_sdk")

from effective.cost import Billed, MeteredInterpreter, Usage  # noqa: E402
from effective.domain import (  # noqa: E402
    ChoiceAnswer,
    Identity,
    Judge,
    NoulAnswer,
    ScoreAnswer,
    WireChoice,
    WireNoul,
    WireScore,
)
from effective.interpreters.aio import shared_loop  # noqa: E402
from effective.interpreters.jev import AsyncJev, Jev  # noqa: E402
from effective.spend import Reservation, TokenBudget, TokenBudgetExhausted  # noqa: E402

JUDGED = Judge(
    state={"visitor": "Alice Smith"},
    questions={
        "kind": WireChoice(instructions="Which kind?", criteria={"delivery": None, "guest": "x"}),
        "expected": WireNoul(instructions="Expected?", criteria={"true": "expected"}),
        "size": WireScore(instructions="How big?", criteria=["small", "large"]),
    },
    response_schema=dict,
)


@dataclass
class FakeClient:
    """Answers every question it is asked and counts the calls, reporting `tokens` of input. A
    call waits on `hold` once counted, when one is given."""

    asked: list[dict[str, Any]] = field(default_factory=list)
    tokens: int | None = 400
    hold: threading.Event | None = None
    noul: float = 0.1

    def system_one(self, *, state, questions, model):
        self.asked.append({"state": state, "questions": questions, "model": model})
        if self.hold is not None:
            self.hold.wait(5)
        return sdk.SystemOneResponse(
            model=model,
            usage=sdk.Usage(input_tokens=self.tokens, output_tokens=None),
            answers={
                "kind": sdk.ChoiceAnswer(
                    choice="delivery", confidence=0.8, probabilities={"delivery": 0.8}
                ),
                "expected": sdk.NoulAnswer(noul=self.noul),
                "size": sdk.ScoreAnswer(
                    score=1.0, confidence=0.6, legend={}, probabilities={0: 0.4, 1: 0.6}
                ),
            },
        )


@dataclass
class AsyncFakeClient(FakeClient):
    """`FakeClient`, awaited, noting the thread each call ran on."""

    threads: list[str] = field(default_factory=list)
    loops: list[Any] = field(default_factory=list)

    async def system_one(self, *, state, questions, model):
        self.threads.append(threading.current_thread().name)
        self.loops.append(asyncio.get_running_loop())
        return super().system_one(state=state, questions=questions, model=model)


FLAVORS = ["sync", "async"]


def _client(flavor: str, **settings: Any) -> FakeClient:
    return FakeClient(**settings) if flavor == "sync" else AsyncFakeClient(**settings)


def _jev(
    flavor: str, client: Any, budget: TokenBudget, *, estimate: int = 0, cache: Path | None = None
) -> Jev:
    made = Jev if flavor == "sync" else AsyncJev
    return made(client, budget, cache=cache, estimate=estimate)


@pytest.mark.parametrize("flavor", FLAVORS)
def test_jev_converts_the_wire_both_ways_and_meters_input_tokens(tmp_path, flavor):
    client = _client(flavor)
    budget = TokenBudget(tmp_path / "spend.json", 1_000_000)
    answers, usage = _jev(flavor, client, budget)(JUDGED)
    [asked] = client.asked
    assert isinstance(asked["questions"]["expected"], sdk.Noul)
    assert asked["questions"]["expected"].criteria == {"true": "expected"}
    assert answers.root == {
        "kind": ChoiceAnswer(choice="delivery", confidence=0.8, probabilities={"delivery": 0.8}),
        "expected": NoulAnswer(p=0.1),
        "size": ScoreAnswer(score=1.0, confidence=0.6, probabilities={"0": 0.4, "1": 0.6}),
    }
    assert (usage.prompt_tokens, budget.spent) == (400, 400)


@pytest.mark.parametrize("flavor", FLAVORS)
def test_each_answer_names_the_model_that_gave_it(tmp_path, flavor):
    budget = TokenBudget(tmp_path / "spend.json", 1_000_000)
    judging = _jev(flavor, _client(flavor), budget)
    interpreter = MeteredInterpreter(llm=_unasked, tools=_unasked, judge=judging)
    answers, _ = interpreter.run_metered(JUDGED)
    assert {answer.by for answer in answers.root.values()} == {
        Identity(provider="typesafe", model="jev-latest")
    }


def _unasked(op):
    raise AssertionError("only the judge is asked")


@pytest.mark.parametrize("flavor", FLAVORS)
def test_a_kept_answer_is_served_free_and_asks_nothing(tmp_path, flavor):
    client = _client(flavor)
    budget = TokenBudget(tmp_path / "spend.json", 1_000_000)
    jev = _jev(flavor, client, budget, cache=tmp_path / "kept")
    first, _ = jev(JUDGED)
    again, usage = jev(JUDGED)
    assert again == first
    assert (len(client.asked), usage.prompt_tokens, budget.spent) == (1, 0, 400)


@pytest.mark.parametrize("flavor", FLAVORS)
def test_a_spent_budget_refuses_before_the_call_and_binds_across_instances(tmp_path, flavor):
    ledger = tmp_path / "spend.json"
    TokenBudget(ledger, 400).add(400)
    client = _client(flavor)
    with pytest.raises(TokenBudgetExhausted):
        _jev(flavor, client, TokenBudget(ledger, 400))(JUDGED)
    assert client.asked == []


@pytest.mark.parametrize("flavor", FLAVORS)
def test_concurrent_judgments_hold_the_cap_they_share(tmp_path, flavor):
    """A cap with room for one judgment's estimate refuses a second judgment while the first is
    out, before it reaches Jev; the first settles to what it spent, and the room it did not
    spend admits the next."""
    release = threading.Event()
    client = _client(flavor, hold=release)
    budget = TokenBudget(tmp_path / "spend", 900)
    jev = _jev(flavor, client, budget, estimate=500)
    with ThreadPoolExecutor(max_workers=1) as worker:
        first = worker.submit(jev, JUDGED)
        try:
            for _ in range(500):
                if client.asked:
                    break
                release.wait(0.01)
            with pytest.raises(TokenBudgetExhausted):
                jev(JUDGED)
            assert len(client.asked) == 1
        finally:
            release.set()
        first.result(timeout=5)
    jev(JUDGED)
    assert (len(client.asked), budget.spent) == (2, 800)


@pytest.mark.parametrize("flavor", FLAVORS)
def test_a_reply_without_input_tokens_keeps_its_estimate_on_the_cap_and_spends_nothing(
    tmp_path, flavor
):
    budget = TokenBudget(tmp_path / "spend", 10**6)
    _, usage = _jev(flavor, _client(flavor, tokens=None), budget, estimate=500)(JUDGED)
    assert (usage, budget.spent) == (Usage(), 500)


def test_a_judgment_with_no_questions_asks_nothing_and_holds_nothing(tmp_path):
    client = FakeClient()
    budget = TokenBudget(tmp_path / "spend", 0)
    empty = Judge(state={"visitor": "Alice"}, questions={}, response_schema=dict)
    answers, usage = Jev(client, budget, estimate=500)(empty)
    assert (answers.root, usage, client.asked, budget.spent) == ({}, Usage(), [], 0)


def test_a_score_question_needs_a_level():
    with pytest.raises(ValidationError):
        WireScore(instructions="How big?", criteria=[])


def test_a_judgment_whose_cap_cannot_be_written_still_raises_its_bill(tmp_path, monkeypatch):
    def unwritable(_reserved: Reservation, _spent: int) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(Reservation, "settle", unwritable)
    with pytest.raises(Billed) as failed:
        Jev(FakeClient(), TokenBudget(tmp_path / "spend", 10**6), estimate=0)(JUDGED)
    assert (type(failed.value.__cause__), failed.value.usage.prompt_tokens) == (OSError, 400)


@pytest.mark.parametrize("flavor", FLAVORS)
@pytest.mark.parametrize("noul", [1.5, -0.1, float("nan")])
def test_an_answer_that_is_no_probability_is_refused_with_its_bill(tmp_path, flavor, noul):
    budget = TokenBudget(tmp_path / "spend.json", 1_000_000)
    with pytest.raises(Billed) as failed:
        _jev(flavor, _client(flavor, noul=noul), budget)(JUDGED)
    assert type(failed.value.__cause__) is ValidationError
    assert (failed.value.usage.prompt_tokens, budget.spent) == (400, 400)


def test_an_unreadable_kept_answer_is_asked_again(tmp_path):
    client = FakeClient()
    jev = Jev(client, TokenBudget(tmp_path / "spend", 10**6), cache=tmp_path / "kept", estimate=0)
    jev(JUDGED)
    [kept] = (tmp_path / "kept").iterdir()
    kept.write_text('{"answers": ')
    answers, _ = jev(JUDGED)
    assert len(client.asked) == 2
    assert answers.root["expected"] == NoulAnswer(p=0.1)


def test_callers_keeping_one_answer_at_once_all_succeed(tmp_path):
    client = FakeClient()
    jev = Jev(client, TokenBudget(tmp_path / "spend", 10**6), cache=tmp_path / "kept", estimate=0)
    failures: list[BaseException] = []

    def ask() -> None:
        try:
            jev(JUDGED)
        except BaseException as err:
            failures.append(err)

    callers = [threading.Thread(target=ask) for _ in range(8)]
    for caller in callers:
        caller.start()
    for caller in callers:
        caller.join()
    assert failures == []
    assert list((tmp_path / "kept").glob("*.partial")) == []


def test_the_async_judge_is_awaited_on_the_loop_and_answered_to_a_synchronous_caller(tmp_path):
    client = AsyncFakeClient()
    answers, _ = AsyncJev(client, TokenBudget(tmp_path / "spend", 10**6), estimate=0)(JUDGED)
    assert client.threads == ["interpreter-loop"]
    assert client.loops == [shared_loop().loop], "the judge ran on the process's one loop"
    assert threading.current_thread().name != "interpreter-loop"
    assert answers.root["expected"] == NoulAnswer(p=0.1)
