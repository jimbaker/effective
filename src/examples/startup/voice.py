"""A customer-voice radar: read a ticket corpus larger than one prompt, settle its themes, and send
each theme to the team that owns its kind.

| stage    | shape      | what decides                                             |
|----------|------------|----------------------------------------------------------|
| read     | `recurse`  | a model per page of tickets; the counts merge in a tree  |
| settle   | `fixpoint` | the model merges near-duplicate themes until none remain |
| dispatch | `route`    | a `select` among the kinds the code names, one per theme |

Convergence is a test in code: the theme names stop changing. A model that keeps renaming themes
spends the budget, and the radar reports `settled=False`. An answer still refused after its
re-prompts fails the run with `Unanswered`, since a skipped page or merge would be counted wrong.
"""

from collections import Counter
from collections.abc import Sequence
from functools import partial
from typing import assert_never

from pydantic import BaseModel

from effective import story
from effective.api import Effect, call_tool, gather, select
from effective.channels import Field, Repair
from effective.combinators import Converged, Unconverged, fixpoint, recurse, route
from effective.judgment import NO_MATCH
from effective.markdown import plain

from .asking import asked

KINDS = {
    "bug": "the product does something wrong",
    "capability": "the product cannot do something customers ask for",
    "onboarding": "new customers get stuck before their first success",
    "pricing": "customers misread what they pay or why",
}

PAGE = 3
"""Tickets one model call reads."""

ROUNDS = 3
"""Consolidation rounds before the radar reports the themes as they stand."""

type Themes = dict[str, int]
"""Each theme's name and the tickets that raise it."""


class Unanswered(Exception):
    """The model's answer was still refused after every re-prompt."""


class Read(BaseModel):
    themes: Themes


class Radar(BaseModel):
    themes: Themes
    settled: bool
    routed: dict[str, str]
    """Each theme and the board it was filed on."""


def radar(since: str) -> Effect[Radar]:
    tickets = yield from taken(since)
    if not tickets:
        return Radar(themes={}, settled=True, routed={})
    end = yield from settle((yield from count(tickets)))
    boards = yield from gather([partial(send, name) for name in end.value])
    return Radar(
        themes=end.value,
        settled=isinstance(end, Converged),
        routed=dict(zip(end.value, boards, strict=True)),
    )


def many(n: int, thing: str) -> str:
    return plain(t"{n or 'No'} {thing}{'' if n < 2 else 's'}")


@story.step(
    "Take the customers' tickets",
    reason="The radar counts what customers wrote, not what a team remembers",
    outcome=lambda tickets, since: story.Outcome(
        t"{many(len(tickets), 'ticket')} since {since}", standing="confirmed"
    ),
)
def taken(since: str) -> Effect[list[str]]:
    return (yield from call_tool("tickets", {"since": since}, list[str]))


@story.step(
    "Read what the tickets raise",
    reason="There can be more tickets than one prompt holds, so they are read a page at a time",
    outcome=lambda themes, tickets: story.Outcome(
        t"{many(len(themes), 'theme')} in {many(len(tickets), 'ticket')}", standing="claimed"
    ),
)
def count(tickets: Sequence[str]) -> Effect[Themes]:
    return (yield from recurse(tickets, pages, observe, merged))


def pages(tickets: Sequence[str]) -> Effect[Sequence[Sequence[str]]]:
    yield from ()
    return [tickets[i : i + PAGE] for i in range(0, len(tickets), PAGE)]


def raised(themes: Themes, page: Sequence[str]) -> story.Outcome:
    names = ", ".join(themes) or "no theme"
    return story.Outcome(t"{many(len(page), 'ticket')}: {names}", standing="claimed")


@story.step("Read a page of tickets", outcome=raised)
def observe(page: Sequence[str]) -> Effect[Themes]:
    tickets = [t"- {ticket:data}\n" for ticket in page]
    themes = Field(dict[str, int])
    template = t"""Support tickets:
{tickets}Name each problem these tickets raise, with how many tickets raise it: {themes}"""
    match (yield from asked("observe", template, Read)):
        case Repair(reason=reason):
            raise Unanswered(reason)
        case Read(themes=found):
            return found
        case unreachable:
            assert_never(unreachable)


def merged(counts: Sequence[Themes]) -> Effect[Themes]:
    yield from ()
    total: Counter[str] = Counter()
    for count in counts:
        total.update(count)
    return dict(total)


def ended(end: Converged[Themes] | Unconverged[Themes], _counted: Themes) -> story.Outcome:
    themes = many(len(end.value), "theme")
    match end:
        case Converged():
            return story.Outcome(
                t"{themes}, and another pass changes none of them", standing="checked"
            )
        case Unconverged():
            return story.Outcome(
                t"Still changing after {ROUNDS} passes, with {themes}", standing="claimed"
            )
        case unreachable:
            assert_never(unreachable)


@story.step(
    "Settle the themes",
    reason="Two pages can give one problem two names, and it would be counted as two",
    outcome=ended,
)
def settle(counted: Themes) -> Effect[Converged[Themes] | Unconverged[Themes]]:
    return (
        yield from fixpoint(
            counted, consolidate, budget=ROUNDS, converged=same_names, kind="reconcile"
        )
    )


def became(after: Themes, before: Themes) -> story.Outcome:
    themes = many(len(after), "theme")
    if same_names(before, after):
        return story.Outcome(t"Every theme kept its name", standing="claimed")
    if len(after) == len(before):
        return story.Outcome(t"{themes}, under another name", standing="claimed")
    return story.Outcome(t"{many(len(before), 'theme')} became {len(after)}", standing="claimed")


@story.step(
    "Merge the themes that name one problem",
    reason="A merge can bring two more alike, so it is done until a pass keeps every name",
    outcome=became,
)
def consolidate(current: Themes) -> Effect[Themes]:
    listed = [t"- {name:data}: {tickets}\n" for name, tickets in current.items()]
    themes = Field(dict[str, int])
    template = t"""Themes from support tickets, with their ticket counts:
{listed}Merge themes that name the same problem, adding their counts: {themes}"""
    match (yield from asked("consolidate", template, Read)):
        case Repair(reason=reason):
            raise Unanswered(reason)
        case Read(themes=found):
            return found
        case unreachable:
            assert_never(unreachable)


def same_names(before: Themes, after: Themes) -> bool:
    return before.keys() == after.keys()


@story.step(
    "Send a theme to the team that owns it",
    reason="A team works from its own board",
    outcome=lambda board, theme: story.Outcome(
        t"{theme} is on the {board} board", standing="confirmed"
    ),
)
def send(theme: str) -> Effect[str]:
    owners = {kind: partial(file, kind) for kind in KINDS} | {NO_MATCH: partial(file, "triage")}
    return (yield from route(theme, kind_of, owners))


def kind_of(theme: str) -> Effect[str]:
    chosen = yield from select("kind", t"{theme} Which kind of problem is this theme?", KINDS)
    return chosen.choice


def file(kind: str, theme: str) -> Effect[str]:
    return (yield from call_tool("file", {"board": kind, "theme": theme}, str))
