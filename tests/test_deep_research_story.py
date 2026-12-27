"""A search told as a story: why each round looked where it did, what its pages settled, and why it
stopped, from the run's record alone."""

from pathlib import Path
from typing import Any

import pytest
from test_agentfirm_story import said, steps, unsaid
from test_deep_research import ASKED, asked, deploying, in_kestrel, no_keys

from effective import runread, storyread
from effective.interpreters.web import Fetched, Unreached
from effective.operating import Registration
from examples.deep_research import deployment, kestrel, runner
from examples.deep_research.kestrel import PRICE, Reconciling, World, interpreter

__all__ = ["in_kestrel", "no_keys"]

pytestmark = pytest.mark.spine


def ran(root: Path, world: World, reconcile: Any = None, **settings: Any) -> storyread.Reading:
    """A search of `world` with `settings`, read back by a reader that can ask nothing."""
    store = root / "runs.db"
    wanted = runner.requested(asked(**settings) if settings else ASKED, reconcile)
    task = runner.investigate(
        store, runner.registration(lambda _: interpreter(world, PRICE)), wanted
    ).task
    return read_back(store, runner.registration(unasked), task)


def unasked(_session: str) -> Any:
    raise AssertionError("a reader opened what answers a run")


def read_back(store: Path, register: Registration, task: Any) -> storyread.Reading:
    with runread.opened(str(store)) as reads:
        return storyread.reading(reads, register, task)


CHOOSE, SEARCH, WEIGH, STOP = (
    "Choose where to look",
    "Search, and read what it finds",
    "Weigh what the pages say",
    "Stop, and give the answer",
)
OPERATOR = "operator: settled at orbital survey agency, by agency.example and news.example"


def test_each_round_says_why_it_looked_where_it_did_and_what_its_pages_settled(tmp_path):
    told = said(ran(tmp_path, World()).parts)
    turns = [one for one in told if one[0] in (CHOOSE, WEIGH, STOP)]
    disagree = "launch: sites disagree, 2029 (blog.example) or 2031 (news.example)"
    assert turns == [
        (CHOOSE, None, "launch and operator, as nothing is read yet"),
        (WEIGH, "checked", "; ".join([disagree, OPERATOR])),
        (
            CHOOSE,
            None,
            "launch, as sites disagree, 2029 (blog.example) or 2031 (news.example): search for "
            '“Kestrel probe the year the Kestrel probe launched "2029" OR "2031"” and '
            "“Kestrel launch date encyclopedia” (judged 60% likely to settle it)",
        ),
        (
            WEIGH,
            "checked",
            "; ".join(["launch: settled at 2031, by news.example and wiki.example", OPERATOR]),
        ),
        (
            STOP,
            "checked",
            "Every fact is settled. launch: 2031; operator: orbital survey agency",
        ),
    ]


@pytest.mark.parametrize(
    ("settings", "why"),
    [
        ({"steps": 1}, "It had looked as often as it was allowed"),
        ({"until_settled": False, "steps": 20}, "It had nowhere left to look"),
        ({"budget": 0.0}, "A limit on what it may spend stopped it"),
        ({"budget": 2 * PRICE, "steps": 1}, "A limit on what it may spend stopped it"),
    ],
    ids=["out of steps", "out of leads", "refused reading", "refused scoring"],
)
@pytest.mark.parametrize("reconcile", [None, "gpt-6-luna"], ids=["quoted", "judged"])
def test_a_step_covers_all_a_search_asks_and_the_last_says_why_it_stopped(
    tmp_path, settings, why, reconcile
):
    read = ran(tmp_path, Reconciling(), reconcile, **settings)
    assert isinstance(read.ends, storyread.Returned)
    assert unsaid(read.parts) == []
    assert [one.does for one in steps(read.parts) if one.ended == "done" and one.error] == []
    last, standing, outcome = said(read.parts)[-1]
    assert (last, standing) == (STOP, "checked")
    if reconcile is None:
        assert outcome.startswith(why)


def test_a_quote_a_second_model_turns_down_is_told_with_its_reason(tmp_path):
    read = ran(tmp_path, Reconciling(), "gpt-6-luna")
    judged = [one.outcome for one in steps(read.parts) if one.does.startswith("Have a second")]
    refused = {one.text for one in judged if one is not None and one.standing == "refused"}
    assert refused == {"launch: 2029. The words do not say so: It names the year of a myth"}


def test_a_search_says_which_pages_it_opened_of_those_it_found_and_what_they_suggest(tmp_path):
    class Wide(World):
        def urls(self, query: str) -> list[str]:
            return [kestrel.NEWS, kestrel.AGENCY, kestrel.WIKI, kestrel.BLOG]

    read = ran(tmp_path, Wide(), steps=1)
    told = [one.outcome.text for one in steps(read.parts) if one.outcome is not None]
    assert "news.example, agency.example, and wiki.example, the first 3 of 4 that it found" in told
    assert (
        "operator: orbital survey agency (agency.example). It suggests a search for "
        "“Orbital Survey Agency missions”"
    ) in told


def test_a_page_that_could_not_be_read_is_told_as_refused(tmp_path):
    class Down(World):
        def tool(self, op: Any) -> Any:
            if op.args.get("url") == kestrel.BLOG:
                return Fetched.of(kestrel.BLOG, Unreached(reason="no answer"))
            return super().tool(op)

    read = ran(tmp_path, Down())
    opened = [one.outcome for one in steps(read.parts) if one.does == "Open a page"]
    refused = [one.text for one in opened if one is not None and one.standing == "refused"]
    assert refused == ["https://blog.example/kestrel-myths could not be read"]


def beside(store: Path) -> list[str]:
    """What the deployment's directory holds beside its store."""
    return sorted(one.name for one in store.parent.iterdir() if store.name not in one.name)


def test_a_live_search_is_read_back_with_no_key_of_the_services_it_asked(tmp_path, no_keys):
    """A page that reads a story opens no service, and writes nothing to the deployment."""
    live = deploying(tmp_path)
    store = tmp_path / "runs.db"
    wanted = live.requested(ASKED)
    register = runner.registration(lambda _: interpreter(World()), {**live.services})
    task = runner.investigate(store, register, wanted).task
    kept = beside(store)
    read = read_back(store, deployment.registration(live), task)
    assert isinstance(read.ends, storyread.Returned)
    assert beside(store) == kept
