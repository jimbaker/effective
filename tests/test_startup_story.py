"""The customer-voice radar told as a story: a loop that runs until nothing changes, branches, and
an answer asked for again, each from the workflow's own functions."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from _office import office_store, work
from test_agentfirm_story import unsaid

from effective import runread, storyread
from effective.handlers.durable import DurableHandler
from effective.storyread import StoryRecord, StoryStepRecord
from examples.startup import voice
from examples.startup.engine import World
from examples.startup.scenarios import SCENARIOS

pytestmark = pytest.mark.spine

RADAR = SCENARIOS["voice"]


def _told(
    world: World, tmp_path: Path, view: storyread.StoryView = "story"
) -> tuple[StoryRecord, list[StoryStepRecord]]:
    """The story of the radar's run over `world`, which leaves no recorded step untold."""

    def register(engine: Any) -> None:
        @engine.register_task("radar", default_max_attempts=1)
        def body(_params: dict[str, Any], ctx: Any) -> Any:
            return DurableHandler(ctx, world.domain(), ledger=None).run(RADAR.program)

    with office_store("sqlite", tmp_path) as (engine, url, queue):
        register(engine)
        task = engine.spawn("radar", {})
        work(engine)
        with runread.opened(url, queue=queue) as reads:
            assert unsaid(storyread.reading(reads, register, task).parts) == []
        found = storyread.told(url, register, task, queue=queue, view=view)
    assert found is not None
    about, *steps = found
    assert isinstance(about, StoryRecord)
    return about, [step for step in steps if isinstance(step, StoryStepRecord)]


def _lines(
    steps: list[StoryStepRecord], *numbers: str
) -> list[tuple[str, str | None, str | None]]:
    return [(one.step, one.standing, one.outcome) for one in steps if one.number in numbers]


def test_the_radar_is_told_from_the_tickets_it_took_to_the_boards_it_filed_on(tmp_path):
    about, steps = _told(RADAR.world(), tmp_path)
    assert about.ends == "completed"
    assert _lines(steps, *"123456") == [
        ("Take the customers' tickets", "confirmed", "7 tickets since 2026-09-01"),
        ("Read what the tickets raise", "claimed", "4 themes in 7 tickets"),
        ("Settle the themes", "checked", "3 themes, and another pass changes none of them"),
        ("Send a theme to the team that owns it", "confirmed", "login fails is on the bug board"),
        (
            "Send a theme to the team that owns it",
            "confirmed",
            "no CSV export is on the capability board",
        ),
        (
            "Send a theme to the team that owns it",
            "confirmed",
            "invoice is wrong is on the pricing board",
        ),
    ]
    assert _lines(steps, "2.3", "3.1", "3.2") == [
        ("Read a page of tickets", "claimed", "1 ticket: cannot sign in"),
        ("Merge the themes that name one problem", "claimed", "4 themes became 3"),
        ("Merge the themes that name one problem", "claimed", "Every theme kept its name"),
    ]


def _once(asking: str, answer: Any) -> Callable[[str], Any]:
    """The radar's model, which gives `answer` to the first prompt that holds `asking`."""
    given: list[Any] = [answer]
    settled = RADAR.world().llm
    return lambda prompt: given.pop() if asking in prompt and given else settled(prompt)


def test_an_answer_refused_and_asked_for_again_is_an_issue_the_next_ask_resolves(tmp_path):
    world = replace(RADAR.world(), llm=_once("Merge themes", {"themes": "prose"}))
    about, (refused,) = _told(world, tmp_path, "issues")
    assert (refused.number, refused.step, refused.standing) == (
        "3.1.1",
        "Ask the model",
        "refused",
    )
    (issue,) = about.issues
    assert (issue.resolved, issue.escalated) == ("tried again", False)
    assert issue.then is not None
    assert issue.then.number == "3.1.2"


def test_themes_that_never_settle_are_told_as_they_stand(tmp_path):
    names = iter(range(voice.ROUNDS))
    settled = RADAR.world().llm

    def restless(prompt: str) -> Any:
        if "Merge themes" in prompt:
            return {"themes": {"theme " + str(next(names)): 7}}
        return settled(prompt)

    world = replace(RADAR.world(), llm=restless, judge=lambda _op: _PRICING)
    about, steps = _told(world, tmp_path)
    (unsettled,) = about.issues
    assert (unsettled.step, unsettled.resolved) == ("Settle the themes", None)
    (loop,) = unsettled.ran_out
    assert (loop.kind, loop.passes) == ("reconcile", voice.ROUNDS)
    assert _lines(steps, "3", "3.3") == [
        ("Settle the themes", "claimed", "Still changing after 3 passes, with 1 theme"),
        ("Merge the themes that name one problem", "claimed", "1 theme, under another name"),
    ]


_PRICING = {
    "pick": {"choice": "pricing", "confidence": 0.9, "probabilities": {"pricing": 0.9}},
}


def test_no_tickets_make_a_short_story(tmp_path):
    base = RADAR.world()
    world = replace(base, tools={**base.tools, "tickets": lambda _args: []})
    _, steps = _told(world, tmp_path)
    assert _lines(steps, *"123") == [
        ("Take the customers' tickets", "confirmed", "No ticket since 2026-09-01")
    ]
