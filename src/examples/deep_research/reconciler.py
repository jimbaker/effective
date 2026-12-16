"""The reconciling model's caller: OpenAI's structured output, priced and under a token cap,
answering the `RECONCILER` route, and the cache entry naming its model. A command that serves the
route builds the OpenAI client, from `OPENAI_API_KEY`, and the cache.

Its tokens count against `DIR/openai-spend`, where each call holds an estimate while it runs: the
cap holds to within what calls run at once spend past it.
"""

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from effective.cache import Answerable
from effective.cost import LLMCall, Usage
from effective.domain import AskLLM
from effective.interpreters.openai import GPT6_LUNA, Price, messages_to_openai, structured_extract
from effective.spend import TokenBudget
from examples.deep_research.judging import RECONCILER

MODEL = "gpt-6-luna"
PRICES: dict[str, Price] = {"gpt-6-luna": GPT6_LUNA}
"""The models reconciling is priced for; effective's price table holds them."""
JUDGMENT_TOKENS = 1_500
"""Tokens held on the cap while a judgment or a grouping runs. On 2026-11-18, reconciling a
LangGraph crawl's 67 claims with gpt-6-luna spent 44k tokens, about 650 a call, summed from
`DIR/openai-spend`; the estimate is not a bound on one call."""


@dataclass(frozen=True)
class OpenAIStructured:
    """An `AskLLM` answered by OpenAI's structured output, priced and under a token cap."""

    model: str
    budget: TokenBudget
    estimate: int
    client: Any

    def __call__(self, op: AskLLM[Any]) -> tuple[Any, Usage]:
        reserved = self.budget.reserve(self.estimate)
        parsed, usage = structured_extract(
            self.client,
            model=self.model,
            messages=messages_to_openai(op.messages),
            response_format=op.response_schema,
            price=PRICES[self.model],
        )
        reserved.settle(usage.prompt_tokens + usage.completion_tokens)
        return parsed, usage


def reconciler(root: Path, model: str, client: Any, tokens: int) -> dict[str, LLMCall]:
    """The `RECONCILER` route's caller, which may spend `tokens` over every run in `root`."""
    budget = TokenBudget(root / "openai-spend", tokens)
    return {RECONCILER: OpenAIStructured(model, budget, JUDGMENT_TOKENS, client)}


def answered(model: str) -> dict[Answerable, str]:
    """The cache entry naming `model` as what answers the `RECONCILER` route."""
    return {(AskLLM, RECONCILER): model}
