"""Screens as programs (`effective.screens`): what verbs are asked, and what a screen is told."""

from collections.abc import Mapping
from typing import Any

import pytest

from effective.screens import Observation, Seen, gather, observe, shown

HELD = {
    "run show": ({"state": "waiting", "run_id": "r1"},),
    "run history": ({"key": "ask"}, {"key": "act"}),
    "ledger show": ({"row": "due"},),
}


class Verbs:
    """Read verbs over `HELD`, which refuse those in `withheld`; `asked` lists what they were
    asked."""

    def __init__(self, *withheld: str) -> None:
        self.withheld = withheld
        self.asked: list[Observation] = []

    def __call__(self, observation: Observation) -> Seen:
        self.asked.append(observation)
        if observation.verb in self.withheld:
            return Seen(refused="no role grants it")
        return Seen(HELD[observation.verb])


def _drive(screen, verbs: Verbs) -> Any:
    return shown(screen, verbs)


def _run(task: str):
    """A run's page: its state and steps, and the rows of its ledger once it knows their run."""
    about, steps = yield from gather(
        observe("run show", task=task), observe("run history", task=task)
    )
    rows = yield from observe("ledger show", run=about.records[0]["run_id"])
    return [record["key"] for record in steps.records], rows.records, rows.refused


def test_a_screen_reads_what_it_names_and_a_later_read_uses_an_earlier_answer():
    verbs = Verbs()
    keys, rows, refused = _drive(_run("t1"), verbs)
    assert (keys, rows, refused) == (["ask", "act"], HELD["ledger show"], None)
    assert verbs.asked[-1] == Observation("ledger show", (("run", "r1"),))


def test_a_read_that_is_refused_says_so_and_the_screen_goes_on():
    keys, rows, refused = _drive(_run("t1"), Verbs("ledger show"))
    assert (keys, rows, refused) == (["ask", "act"], (), "no role grants it")


@pytest.mark.parametrize("order", [("run history", "run show"), ("run show", "run history")])
def test_gathered_reads_are_answered_in_the_order_they_were_named(order):
    seen = _drive(gather(*(observe(verb, task="t1") for verb in order)), Verbs())
    assert [each.records for each in seen] == [HELD[verb] for verb in order]


def test_a_screen_that_asks_one_thing_twice_is_told_one_answer():
    def twice():
        first = yield from observe("run show", task="t1")
        again, _ = yield from gather(
            observe("run show", task="t1"), observe("run show", task="t1")
        )
        return first is again

    verbs = Verbs()
    assert _drive(twice(), verbs)
    assert len(verbs.asked) == 1


def test_a_failed_read_ends_the_screen_with_its_error_and_closes_the_programs_under_way():
    closed = []

    def fails(_observation: Observation) -> Seen:
        raise OSError("the store is gone")

    def noting(name: str, screen):
        try:
            return (yield from screen)
        finally:
            closed.append(name)

    page = noting("page", gather(noting("branch", observe("run show", task="t1"))))
    with pytest.raises(OSError, match="the store is gone"):
        shown(page, fails)
    assert closed == ["branch", "page"]


def test_a_failed_read_stays_the_error_when_a_screen_s_cleanup_reads_or_fails():
    def fails(_observation: Observation) -> Seen:
        raise OSError("the store is gone")

    def reading_after():
        try:
            yield from observe("run show", task="t1")
        finally:
            yield from observe("run history", task="t1")

    with pytest.raises(OSError, match="the store is gone"):
        shown(reading_after(), fails)


def test_an_op_of_another_language_is_refused():
    def workflow() -> Any:
        yield Mapping

    with pytest.raises(AssertionError, match="Mapping"):
        _drive(workflow(), Verbs())
