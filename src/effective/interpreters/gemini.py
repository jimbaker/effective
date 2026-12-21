"""Serve the `Judge` op with Gemini's Decisions API, metered against a token budget.

The API takes the state as JSON text, apart from the questions, and bills input tokens alone. A
question's name is its id there, so it holds only letters, digits, `_`, and `-`.

| what came of a call              | raised as          | tokens counted for it              |
|----------------------------------|--------------------|------------------------------------|
| answers to what was asked        | none               | the input tokens the reply reports |
| answers that do not fit the asks | `Unasked`, in      | the same: the call was billed      |
|                                  | `Billed`           |                                    |
| the provider is throttling (429) | `RateLimited`      | none: it answered nothing          |
| it failed (5xx)                  | `TransientError`   | none                               |
| it refused the request (4xx)     | `Unserved`         | none                               |
| it was never reached             | `TransientError`   | none                               |
| the connection was lost after    | `TransientError`   | the estimate, which it may have    |
| it was sent                      |                    | billed                             |
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, assert_never

import httpx2

from effective.config.secrets import Secret
from effective.cost import Usage, billed
from effective.domain import (
    Answers,
    ChoiceAnswer,
    Identity,
    Judge,
    NoulAnswer,
    ScoreAnswer,
    WireChoice,
    WireNoul,
    WireQuestion,
    WireScore,
)
from effective.judgment import Unasked, checked
from effective.layers import RateLimited, TransientError
from effective.markdown import plain
from effective.spend import Reservation, TokenBudget

DECISIONS = "https://generativelanguage.googleapis.com/v1beta/decisions"

SIDES = {"true": "true_description", "false": "false_description"}
"""Gemini's names for the two sides of a yes or no."""

UNREACHED = (httpx2.ConnectError, httpx2.ConnectTimeout, httpx2.PoolTimeout)
"""The failures of a request that never reached the provider, which therefore bills nothing."""


class Unserved(RuntimeError):
    """The provider refused the request, with its reason."""


def asked(question: WireQuestion) -> dict[str, Any]:
    """`question` as Gemini takes it: an empty description where a label has none, and its own
    names for the two sides of a yes or no."""
    shown = question.model_dump()
    match question:
        case WireChoice(criteria=criteria):
            return shown | {"criteria": {label: said or "" for label, said in criteria.items()}}
        case WireNoul(criteria=criteria):
            sides = {SIDES[side]: said for side, said in criteria.items()}
            return shown | {"criteria": sides}
        case WireScore():
            return shown
        case never:
            assert_never(never)


def answered(said: Any) -> ChoiceAnswer | NoulAnswer | ScoreAnswer:
    """One of Gemini's answers in the op's shape. It carries fields the op has no place for."""
    match said:
        case {"type": "choice", "choice": choice, "confidence": sure, "probabilities": each}:
            return ChoiceAnswer(choice=choice, confidence=sure, probabilities=each)
        case {"type": "noul", "noul": p}:
            return NoulAnswer(p=p)
        case {"type": "score", "score": score, "confidence": sure, "probabilities": each}:
            return ScoreAnswer(score=score, confidence=sure, probabilities=each)
        case _:
            raise Unasked(plain(t"an answer of no known shape: {said}"))


def _after(headers: httpx2.Headers) -> float | None:
    said = headers.get("retry-after", "")
    return float(said) if said.isdigit() else None


@dataclass(frozen=True)
class GeminiDecisions:
    """An `Answerer`: pass it as `MeteredInterpreter(judge=...)`. `input_per_mtok` is what the
    model bills in US dollars for a million input tokens, from the provider's price page."""

    model: str
    key: Secret
    budget: TokenBudget
    input_per_mtok: float
    http: httpx2.Client
    estimate: int = 4_000
    """Tokens reserved on `budget` while a call runs, corrected to its spend when it returns."""

    @property
    def identity(self) -> Identity:
        """Gemini's model `model`, which answers."""
        return Identity(provider="gemini", model=self.model)

    def __call__(self, op: Judge[Any]) -> tuple[Answers, Usage]:
        if not op.questions:
            return Answers({}), Usage()
        reserved = self.budget.reserve(self.estimate)
        body = self._said(
            reserved,
            {
                "model": self.model,
                "input": [{"type": "text", "text": json.dumps(op.state)}],
                "questions": {name: asked(question) for name, question in op.questions.items()},
            },
        )
        tokens = body["usage"]["total_input_tokens"]
        usage = Usage(prompt_tokens=tokens, cost=tokens * self.input_per_mtok / 1_000_000)
        with billed(usage):
            reserved.settle(tokens)
            answers = {name: answered(said) for name, said in body["answers"].items()}
            checked(op.questions, answers)
            return Answers(answers), usage

    def _said(self, reserved: Reservation, request: Mapping[str, Any]) -> Any:
        """The reply's body, or the failure the table above names."""
        try:
            reply = self.http.post(
                DECISIONS, headers={"x-goog-api-key": self.key.reveal()}, json=request
            )
        except httpx2.TransportError as failed:
            if isinstance(failed, UNREACHED):
                reserved.settle(0)
            raise TransientError(type(failed).__name__) from None
        if reply.is_success:
            return reply.json()
        reserved.settle(0)
        if reply.status_code == 429:
            raise RateLimited(429, after=_after(reply.headers))
        if reply.status_code >= 500:
            raise TransientError(reply.status_code)
        raise Unserved(plain(t"{self.model} refused with {reply.status_code}: {reply.text}"))
