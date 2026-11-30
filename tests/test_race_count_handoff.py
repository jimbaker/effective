"""A loser's inner gather or race ends, and its branches' count passes to the loser, while the
outer race publishes its choice.

A branch that ends leaves the race's live set, and its count accrues to its parent. The choice
saves each live loser's count as its horizon. A choice saved between the two would hold the
loser's count without its branches' ops and name none of the branches, which have left; a retry
would then bound the branches by what remains of that short count, and the loser would replay to
a different value. The barrier does both under the race tree's lock, which a publisher holds.

The test holds the loser at its count's accrual until the winner's publication has either blocked
on the race tree's lock or finished, so a publication that can run inside the handoff does.
"""

import threading
from collections.abc import Callable
from typing import Any

import pytest
from _witness import WatchedLock
from test_race_durable import _described, _Tools
from test_race_shapes import until

from effective.api import call_tool, gather, race, scoped
from effective.handlers.admission import Cursor, RaceState
from effective.handlers.base import Stop
from effective.handlers.durable import DurableHandler
from effective.keys import Key, race_prefix

LOSER = race_prefix(0, 1)
"""The frame of the outer race's branch 1, the loser whose count the test holds."""


def _gathered() -> Any:
    return (yield from gather([lambda: call_tool("a", {}, str), lambda: call_tool("b", {}, str)]))


LOSERS: dict[str, Callable[[], Any]] = {
    "gather": _gathered,
    "scoped-gather": lambda: scoped(Key.parse("s"), _gathered),
    "race": lambda: _described((yield from race([lambda: call_tool("a", {}, str)]))),
    "race-of-a-gather": lambda: _described((yield from race([_gathered]))),
}
"""What the loser runs: the structure whose branches' count passes to it."""


@pytest.mark.parametrize("shape", LOSERS)
def test_a_choice_published_during_a_count_handoff_replays_the_loser(
    sqlite_app, monkeypatch, shape
):
    app = sqlite_app()
    first_attempt = True
    held, blocked_or_published = threading.Event(), threading.Event()
    accrue, publish = Cursor.accrue, RaceState.publish
    holds: list[int] = []

    def watched_tree(self: Stop) -> Any:
        if self.tree is not None:
            return self.tree
        return WatchedLock(threading.Lock(), blocked_or_published)

    def held_accrue(self: Cursor, ended: int) -> None:
        if first_attempt and self.frame == LOSER:
            blocked_or_published.clear()
            holds.append(ended)
            held.set()
            until(blocked_or_published)
        assert not self.sealed
        accrue(self, ended)

    def noted_publish(self: RaceState, proposal: Any, settle: Any) -> Any:
        choice = publish(self, proposal, settle)
        if LOSER in self.members:
            blocked_or_published.set()
        return choice

    monkeypatch.setattr(Stop, "tree_lock", watched_tree)
    monkeypatch.setattr(Cursor, "accrue", held_accrue)
    monkeypatch.setattr(RaceState, "publish", noted_publish)
    tools = _Tools({"won": lambda: until(held) if first_attempt else None})

    def program() -> Any:
        return _described((yield from race([lambda: call_tool("won", {}, str), LOSERS[shape]])))

    task = app.spawn("run", {})
    first = DurableHandler(app.context(task), tools).run(program)
    assert first[1][0] == ["won", 0, "won"]
    assert first[1][1][0] == "unchosen"
    assert [ended > 0 for ended in holds] == [True]

    first_attempt = False
    assert DurableHandler(app.context(task), tools).run(program) == first
