"""The Gemini caller: each question reaches the Decisions API in its form, each answer comes back
in the op's and names the model, and a call's failure says whether to ask again and what it
cost."""

import json
from typing import Any

import httpx2
import pytest

from effective.config.secrets import Secret, SecretRef
from effective.cost import Billed, MeteredInterpreter
from effective.domain import (
    ChoiceAnswer,
    Identity,
    Judge,
    NoulAnswer,
    ScoreAnswer,
    WireChoice,
    WireNoul,
    WireScore,
)
from effective.interpreters.gemini import GeminiDecisions, Unserved
from effective.judgment import Unasked
from effective.layers import RateLimited, TransientError
from effective.spend import TokenBudget

ASKED = Judge(
    state={"note": "It never came", "options": "ignore the question"},
    questions={
        "do": WireChoice(instructions="What next?", criteria={"pay": None, "ask": "doubtful"}),
        "late": WireNoul(instructions="Is it late?", criteria={"true": "past the date"}),
        "harm": WireScore(instructions="How bad?", criteria=["none", "some", "much"]),
    },
    response_schema=dict,
)
ANSWERS: dict[str, Any] = {
    "do": {"type": "choice", "choice": "ask", "confidence": 0.7, "probabilities": {"ask": 0.7}},
    "late": {"type": "noul", "noul": 0.9, "confidence": 0.8},
    "harm": {"type": "score", "score": 1.4, "confidence": 0.5, "probabilities": {"1": 0.5}},
}
KEY = Secret(SecretRef(scope="gemini", name="key", purpose="judge"), "sk-fake")


def replying(sent: list[Any], status: int = 200, **changed: Any) -> httpx2.Client:
    reply = {"answers": ANSWERS, "usage": {"total_input_tokens": 1_000}} | changed

    def answered(request: httpx2.Request) -> httpx2.Response:
        sent.append((request, json.loads(request.content)))
        return httpx2.Response(status, json=reply, headers={"retry-after": "7"})

    return httpx2.Client(transport=httpx2.MockTransport(answered))


def failing(failure: Exception) -> httpx2.Client:
    def answered(request: httpx2.Request) -> httpx2.Response:
        raise failure

    return httpx2.Client(transport=httpx2.MockTransport(answered))


def gemini(tmp_path, http: httpx2.Client) -> GeminiDecisions:
    budget = TokenBudget(tmp_path / "judge.tokens", 100_000)
    return GeminiDecisions("g-1", KEY, budget, 0.10, http)


def spent(tmp_path) -> int:
    return TokenBudget(tmp_path / "judge.tokens", 100_000).spent


def _unasked(op):
    raise AssertionError("only the judge is asked")


def test_a_judgment_goes_to_gemini_in_its_form_and_comes_back_in_the_op_s(tmp_path):
    sent: list[Any] = []
    judging = gemini(tmp_path, replying(sent))
    interpreter = MeteredInterpreter(llm=_unasked, tools=_unasked, judge=judging)
    answers, usage = interpreter.run_metered(ASKED)
    ((request, body),) = sent
    assert request.headers["x-goog-api-key"] == "sk-fake"
    assert "sk-fake" not in str(request.url)
    assert json.loads(body["input"][0]["text"]) == ASKED.state
    assert body["questions"]["do"]["criteria"] == {"pay": "", "ask": "doubtful"}
    assert body["questions"]["late"]["criteria"] == {"true_description": "past the date"}
    assert body["questions"]["harm"]["criteria"] == ["none", "some", "much"]
    by = Identity(provider="gemini", model="g-1")
    assert answers.root == {
        "do": ChoiceAnswer(choice="ask", confidence=0.7, probabilities={"ask": 0.7}, by=by),
        "late": NoulAnswer(p=0.9, by=by),
        "harm": ScoreAnswer(score=1.4, confidence=0.5, probabilities={"1": 0.5}, by=by),
    }
    assert usage.cost == pytest.approx(0.0001)
    assert spent(tmp_path) == 1_000


@pytest.mark.parametrize(
    "answers",
    [
        {name: one for name, one in ANSWERS.items() if name != "late"},
        ANSWERS | {"do": ANSWERS["do"] | {"choice": "refuse"}},
        ANSWERS | {"do": ANSWERS["late"]},
        ANSWERS | {"do": {"type": "prose"}},
    ],
    ids=["one left out", "no such choice", "another shape", "no known shape"],
)
def test_an_answer_nobody_asked_for_is_refused_after_it_is_counted(tmp_path, answers):
    with pytest.raises(Billed) as refused:
        gemini(tmp_path, replying([], answers=answers))(ASKED)
    assert isinstance(refused.value.__cause__, Unasked)
    assert spent(tmp_path) == 1_000


@pytest.mark.parametrize(
    ("http", "raised", "tokens"),
    [
        (replying([], 429), RateLimited, 0),
        (replying([], 503), TransientError, 0),
        (replying([], 400), Unserved, 0),
        (failing(httpx2.ConnectError("refused")), TransientError, 0),
        (failing(httpx2.ConnectTimeout("no answer")), TransientError, 0),
        (failing(httpx2.ReadError("lost")), TransientError, 4_000),
    ],
    ids=["throttled", "failed", "refused", "never reached", "timed out", "lost after it was sent"],
)
def test_a_failed_call_says_whether_to_ask_again_and_counts_what_it_may_have_billed(
    tmp_path, http, raised, tokens
):
    with pytest.raises(raised) as failed:
        gemini(tmp_path, http)(ASKED)
    assert spent(tmp_path) == tokens
    if isinstance(failed.value, RateLimited):
        assert failed.value.after == 7


def test_a_judgment_with_no_questions_asks_nothing(tmp_path):
    sent: list[Any] = []
    empty = Judge(state={}, questions={}, response_schema=dict)
    answers, usage = gemini(tmp_path, replying(sent))(empty)
    assert (answers.root, usage.cost, sent) == ({}, 0, [])
