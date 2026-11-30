"""The replay harness, on a counter: the model's `inc` adds one, `keep` changes nothing and
`reset` clears it, and the code under test is a Python counter driven through an adapter; and
the segment `gained` reads between two readings of a tape."""

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import pytest
from _replay import REMOVED, Diverged, State, Step, gained, replay, replay_scheduled, steps

RUN = [
    {"n": 0, "last": ("init",)},
    {"n": 1, "last": ("inc",)},
    {"n": 1, "last": ("stutter",)},
    {"n": 1, "last": ("keep",)},
    {"n": 1, "last": ("keep",)},  # the state before it again, and still an action
    {"n": 2, "last": ("inc",)},
    {"n": 0, "last": ("reset",)},
]


@dataclass
class Counter:
    """The code: a counter whose `inc` adds `by`, one when it is right, and whose `keep` adds
    nothing when it is right; a `keep` numbered `faulty_keep` adds one."""

    by: int = 1
    faulty_keep: int = 0
    n: int = 0
    keeps: int = 0

    def step(self, step: Step) -> None:
        match step.action:
            case ("inc",):
                self.n += self.by
            case ("keep",):
                self.keeps += 1
                self.n += self.keeps == self.faulty_keep
            case ("reset",):
                self.n = 0

    def observe(self) -> int:
        return self.n

    def expect(self, state: State) -> int:
        return state["n"]


@dataclass
class ScheduledCounter:
    """The same code run under the whole schedule at once, observed after each step. Its tape
    holds what each `inc` and `reset` left the counter at; a `keep` writes nothing, unless
    `keep_writes`."""

    by: int = 1
    faulty_keep: int = 0
    extra: int = 0
    keep_writes: bool = False
    shown: list[int] = field(default_factory=list, init=False)
    taped: list[dict[tuple[str, int], int]] = field(default_factory=lambda: [{}], init=False)

    def run(self, taken: Sequence[Step]) -> list[int]:
        counter, tape = Counter(self.by, self.faulty_keep), {}
        for step in taken:
            counter.step(step)
            if step.action != ("keep",) or self.keep_writes:
                tape[(step.action[0], step.index)] = counter.observe()
            self.taped.append(dict(tape))
            self.shown.append(counter.observe())
        return self.shown + [counter.observe()] * self.extra

    def tapes(self) -> list[dict[tuple[str, int], int]]:
        return self.taped

    def segment(self, step: Step) -> dict[tuple[str, int], int]:
        if step.action in {("start",), ("keep",)}:
            return {}
        return {(step.action[0], step.index): step.state["n"]}

    def expect(self, state: State) -> int:
        return state["n"]


def replayed(how: str, **code: Any) -> list[Step]:
    if how == "stepped":
        return replay(RUN, Counter(**code))
    return replay_scheduled(RUN, ScheduledCounter(**code))


def test_a_run_is_its_steps_in_order_with_its_stutters_left_out_and_its_other_actions_kept():
    assert [(s.index, s.action) for s in steps(RUN)] == [
        (1, ("inc",)),
        (3, ("keep",)),
        (4, ("keep",)),
        (5, ("inc",)),
        (6, ("reset",)),
    ]


@pytest.mark.parametrize("how", ["stepped", "scheduled"])
def test_code_that_follows_the_model_replays_every_step(how):
    assert [s.index for s in replayed(how)] == [1, 3, 4, 5, 6]


@pytest.mark.adversarial
@pytest.mark.parametrize("how", ["stepped", "scheduled"])
@pytest.mark.parametrize(
    ("code", "parts"),
    [
        ({"by": 2}, r"step 1, \('inc',\): the model expects .*1.*, the code shows .*2"),
        ({"faulty_keep": 2}, r"step 4, \('keep',\): the model expects 1, the code shows 2"),
    ],
    ids=["wrong-then-reset", "the-second-of-two-actions-that-change-nothing"],
)
def test_code_that_parts_from_the_model_fails_at_the_step_it_parts(how, code, parts):
    """Both runs end at the model's 0 after the reset, so only a comparison after every step
    finds them; the second `keep` leaves the state as it was, so only the run's record of its
    action keeps it a step. A scheduled run's tape shows the wrong `inc` first."""
    with pytest.raises(Diverged, match=parts):
        replayed(how, **code)


@pytest.mark.adversarial
def test_code_that_starts_elsewhere_fails_at_the_start():
    with pytest.raises(Diverged, match=r"step 0, \('start',\): the model expects 0"):
        replay(RUN, Counter(n=5))


@pytest.mark.adversarial
def test_a_scheduled_run_that_takes_more_steps_than_the_model_fails():
    with pytest.raises(
        AssertionError, match="the code took 6 steps and 5 tape segments, the run 5"
    ):
        replay_scheduled(RUN, ScheduledCounter(extra=1))


@pytest.mark.adversarial
def test_a_scheduled_run_whose_tape_gains_what_the_step_does_not_append_fails_at_that_step():
    """The counter still shows the model's value after every step; only its tape parts."""
    with pytest.raises(Diverged, match=r"step 3, \('keep',\): the model expects \('tape', \{\}\)"):
        replay_scheduled(RUN, ScheduledCounter(keep_writes=True))


@pytest.mark.parametrize(
    ("before", "after", "segment"),
    [
        ({"a": 1}, {"a": 1, "b": 2}, {"b": 2}),
        ({"a": 1}, {"a": 3}, {"a": 3}),
        ({"a": 1}, {}, {"a": REMOVED}),
        ({}, {"a": "<removed>"}, {"a": "<removed>"}),
        ({}, {"a": None}, {"a": None}),
    ],
    ids=["written", "rewritten", "removed", "any-value-is-a-value", "none-is-a-value"],
)
def test_a_tapes_segment_is_each_checkpoint_written_changed_or_gone(before, after, segment):
    assert gained(before, after) == segment
