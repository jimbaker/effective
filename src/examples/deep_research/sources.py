"""Sources a search can ask beside the web: what each holds, what an ask costs, and whether it
limits how often it is asked. A source answers with pages, read as the web's are, so what it states
counts as one more site.

Each row that describes a source holds for it:

| a source      | is asked                                                                      |
|---------------|-------------------------------------------------------------------------------|
| any           | by a round's lead that it is likely enough to answer                          |
| at a price    | only while its chance of settling the fact is worth more than the share of    |
|               | what is set aside that it costs, so never past what is set aside              |
| one at a time | by one lead a round; once it says "too often", every question for it waits    |
|               | behind the others, and the run sleeps until it can be asked only when nothing |
|               | else is left to do                                                            |

A run keeps its sources whole in its params, prices included, so a price changed later leaves the
choices of an earlier run as they were made.
"""

from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from typing import Annotated, Any, Literal, assert_never

from pydantic import BaseModel, ConfigDict, Field

from effective import story
from effective.api import Effect, call_tool, sleep_until
from effective.interpreters.web import Fetched
from effective.markdown import plain

WEB = "web"
"""The source of a lead that is a web search."""

SOURCE_TOOL = "ask_source"
"""The tool every source but the web answers, by its name and a query."""


class DataSource(BaseModel):
    """One source beside the web."""

    model_config = ConfigDict(frozen=True, extra="forbid", use_attribute_docstrings=True)
    name: str
    called: str
    """What a sentence calls it: `the telemetry archive`."""
    holds: str
    """What it keeps, which the model that judges an ask of it is told."""
    price: Annotated[float, Field(ge=0, allow_inf_nan=False)] = 0.0
    """The dollars an ask costs, known before it is asked."""
    one_at_a_time: bool = False
    """Whether it limits how often it is asked."""


class Records(BaseModel):
    """What the source holds on the query, each record a page of its own."""

    kind: Literal["records"] = "records"
    pages: list[Fetched]


class TooOften(BaseModel):
    """The source answered nothing, having been asked too often. Nothing is charged."""

    kind: Literal["too often"] = "too often"
    again: datetime
    """When it can be asked again."""


class Reply(BaseModel):
    """What asking a source came to."""

    outcome: Annotated[Records | TooOften, Field(discriminator="kind")]


ASIDE = 0.5
"""The part of a question's budget set aside for the sources that charge, when it has any."""


def set_aside(budget: float, sources: Sequence[DataSource]) -> float:
    """The dollars of `budget` kept for sources that charge: `ASIDE` of it when that buys an ask,
    and none otherwise. The rest is the models' limit, which their last calls can pass
    (`examples.deep_research.runner.registration`)."""
    aside = budget * ASIDE
    return aside if any(0 < one.price <= aside for one in sources) else 0.0


def dollars(amount: float) -> str:
    return plain(t"${amount:.2f}")


def _at(when: datetime) -> str:
    return plain(t"{when.astimezone(UTC):%H:%M:%S} UTC")


def _replied(reply: Reply, source: DataSource, query: str) -> story.Outcome:
    match reply.outcome:
        case TooOften(again=again):
            return story.Outcome(
                t"Asked too often: {source.called} can be asked again at {_at(again)}",
                standing="refused",
            )
        case Records(pages=pages):
            held = "nothing" if not pages else "a record" if len(pages) == 1 else "records"
            price = plain(t", for {dollars(source.price)}") if source.price else ""
            return story.Outcome(t"“{query}”: {source.called} holds {held}{price}")
        case unreachable:
            assert_never(unreachable)


@story.step(
    "Ask a source that keeps records",
    reason="It holds what the web may lack or get wrong, and counts as one more site",
    outcome=_replied,
)
def consulted(source: DataSource, query: str) -> Effect[Reply]:
    return call_tool(SOURCE_TOOL, {"source": source.name, "query": query}, Reply)


def _waited(_: Any, source: DataSource, until: datetime) -> story.Outcome:
    return story.Outcome(t"Waited until {_at(until)} to ask {source.called} again")


@story.step(
    "Wait until the source can be asked",
    reason="It limits how often it is asked, and nothing else was left to look at",
    outcome=_waited,
)
def waited(source: DataSource, until: datetime) -> Effect[None]:
    return sleep_until(until)


def charged(sources: Mapping[str, DataSource], name: str, reply: Reply) -> float:
    """The dollars an ask of the source `name` cost, by what it replied."""
    match reply.outcome:
        case Records():
            return sources[name].price
        case TooOften():
            return 0.0
        case unreachable:
            assert_never(unreachable)


__all__ = [
    "SOURCE_TOOL",
    "WEB",
    "DataSource",
    "Records",
    "Reply",
    "TooOften",
    "charged",
    "consulted",
    "dollars",
    "set_aside",
    "waited",
]
