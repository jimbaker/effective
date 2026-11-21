"""Tavily's search API itself, with `TAVILY_API_KEY`: one basic search, which costs one credit.
`just tavily-test` runs it, and `just test` leaves the `tavily` tier out."""

import os
from pathlib import Path

import pytest

from effective.domain import CallTool
from effective.interpreters.web import Searched, TavilySearch
from effective.spend import TokenBudget

pytestmark = [
    pytest.mark.tavily,
    pytest.mark.skipif("TAVILY_API_KEY" not in os.environ, reason="TAVILY_API_KEY is not set"),
]


def test_a_tavily_search_is_paid_once_kept_without_its_key_and_then_answered_from_disk(
    tmp_path: Path,
):
    key = os.environ["TAVILY_API_KEY"]
    credits = TokenBudget(tmp_path / "credits", limit=1)
    tool = TavilySearch(key, credits, tmp_path / "raw", count=5)
    op = CallTool(
        name="search", args={"queries": ["DBOS durable execution"]}, result_schema=Searched
    )
    first, again = tool(op), tool(op)
    assert first.hits
    assert all(hit.url.startswith("http") and hit.title for hit in first.hits)
    assert (first.sent, again.sent, again.kept, again.hits) == (1, 0, True, first.hits)
    assert credits.spent == 1
    (kept,) = (tmp_path / "raw").iterdir()
    assert key not in kept.read_text()
