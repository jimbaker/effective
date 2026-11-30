"""A model's run replayed on the code, one step at a time, with what the code shows checked against
what the model says after every step.

A run of a model is a sequence of states, each reached from the one before by one step: the
model's small-step semantics, followed along one path. A replay takes each step on the code, as
the model's adapter defines it, and then compares the code's observable state with the model
state's projection onto it, so a replay that passes shows the two agree at every state of the
run. A model step may be no step of the code, or one the code takes after a delay the model
leaves out, and its adapter says so. A model supplies the correspondence as the adapter:

| part            | what it does                                                   |
|-----------------|----------------------------------------------------------------|
| `step(step)`    | takes the step's action on the code                            |
| `observe()`     | reads what the code shows now                                  |
| `expect(state)` | what the code should show in the model state, for every state  |

A run carries no trace format: it is its states as Python values under the model's variable
names. The model records the action that produced each state in a variable (`last` by default)
as a tuple led by the action's name, and records a stutter as the action `stutter`, which the
replay leaves out. An action that changes nothing is still an action, so the run's own record,
not a comparison of states, says which steps are stutters. `tests/_itf.py` reads a run from a
model checker's ITF trace.

The tape is the code's own record of its small steps, the same for every combinator, so a model
step can be compared with the segment of the tape it appends: what the run recorded during the
step, by checkpoint name. `replay_taped` compares that segment at every step with the one the
adapter says the step appends, and any other checkpoint written then fails the replay. A step the
model takes that the code records nothing for appends an empty segment. What the tape cannot show,
such as where a run is parked, stays an off-tape observation, and the adapter says why:

| part              | what it does                                                     |
|-------------------|------------------------------------------------------------------|
| `tape()`          | the run's checkpoints now, by name                               |
| `segment(step)`   | what the model step appends to the tape, by name                 |

Code that runs concurrently cannot be paused between steps from outside, so a scheduled adapter
runs the whole schedule at once and returns what it observed after each step, and the tape as it
stood at the start and after each step, which the replay then compares in the same way
(`replay_scheduled`). A tape read once the run has ended is split into steps by the adapter, at
the ops its schedule orders.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Protocol

type State = Mapping[str, Any]

STUTTER = "stutter"
"""The action name a model records for a step that changes nothing."""


@dataclass(frozen=True)
class Step:
    """One step of a run: its action and the state it leads to. `index` counts from 1, the start
    state being 0."""

    index: int
    action: tuple[Any, ...]
    state: State


class Diverged(AssertionError):
    """The code and the model part at a step."""

    def __init__(self, step: Step, expected: Any, observed: Any) -> None:
        super().__init__(
            f"step {step.index}, {step.action!r}: the model expects {expected!r}, the code shows "
            f"{observed!r}"
        )
        self.step, self.expected, self.observed = step, expected, observed


def steps(run: Sequence[State], action: str = "last") -> list[Step]:
    """The run's steps in order, its stutters left out."""
    return [
        Step(i, state[action], state)
        for i, state in enumerate(run[1:], start=1)
        if state[action][0] != STUTTER
    ]


class Stepped[O](Protocol):
    def step(self, step: Step, /) -> None: ...
    def observe(self) -> O: ...
    def expect(self, state: State, /) -> O: ...


class Taped[O](Stepped[O], Protocol):
    """A stepped adapter that also reads the run's tape. `replay_taped` calls `segment` once per
    step, in the run's order, after the step is taken, so an adapter may keep what earlier
    segments appended."""

    def tape(self) -> Mapping[str, Any]: ...
    def segment(self, step: Step, /) -> Mapping[str, Any]: ...


class _Removed:
    """The type of `REMOVED`, a value no checkpoint holds."""

    def __repr__(self) -> str:
        return "REMOVED"


REMOVED = _Removed()
"""A segment's value for a checkpoint the step took off the tape, which an append-only tape never
does."""


def gained[K](before: Mapping[K, Any], after: Mapping[K, Any]) -> dict[K, Any]:
    """The tape's segment between two readings: each checkpoint written since `before` or holding
    another value now, and each one gone, as `REMOVED`."""
    segment = {
        name: value for name, value in after.items() if name not in before or before[name] != value
    }
    return segment | dict.fromkeys(before.keys() - after.keys(), REMOVED)


class Scheduled[O](Protocol):
    def run(self, steps: Sequence[Step], /) -> Sequence[O]:
        """The code run under the steps' schedule: what it showed after each step, in order."""
        ...

    def tapes(self) -> Sequence[Mapping[Any, Any]]:
        """The run's tape at its start and after each step, read once `run` has returned."""
        ...

    def segment(self, step: Step, /) -> Mapping[Any, Any]: ...
    def expect(self, state: State, /) -> O: ...


def replay[O](run: Sequence[State], adapter: Stepped[O], action: str = "last") -> list[Step]:
    """Require the code to show what the model's start state expects, then take each step of
    `run` on the code through `adapter` and require the same after it. Return the steps taken;
    raise `Diverged` at the first state where the two part."""
    if (observed := adapter.observe()) != (expected := adapter.expect(run[0])):
        raise Diverged(Step(0, ("start",), run[0]), expected, observed)
    taken = steps(run, action)
    for step in taken:
        adapter.step(step)
        if (observed := adapter.observe()) != (expected := adapter.expect(step.state)):
            raise Diverged(step, expected, observed)
    return taken


def replay_taped[O](run: Sequence[State], adapter: Taped[O], action: str = "last") -> list[Step]:
    """Require the tape to hold what the model's start state appends and the code to show what it
    expects off the tape, then take each step of `run` on the code through `adapter` and require
    the segment the tape gained to be the one the model step appends, and the off-tape
    observation to be the model's. Return the steps taken; raise `Diverged` at the first that
    parts."""
    start = Step(0, ("start",), run[0])
    before = dict(adapter.tape())
    if before != (expected := dict(adapter.segment(start))):
        raise Diverged(start, ("tape", expected), ("tape", before))
    if (observed := adapter.observe()) != (expected_off := adapter.expect(run[0])):
        raise Diverged(start, expected_off, observed)
    taken = steps(run, action)
    for step in taken:
        adapter.step(step)
        after = dict(adapter.tape())
        if (segment := gained(before, after)) != (expected := dict(adapter.segment(step))):
            raise Diverged(step, ("tape", expected), ("tape", segment))
        if (observed := adapter.observe()) != (expected_off := adapter.expect(step.state)):
            raise Diverged(step, expected_off, observed)
        before = after
    return taken


def replay_scheduled[O](
    run: Sequence[State], adapter: Scheduled[O], action: str = "last"
) -> list[Step]:
    """Run the code under `run`'s schedule through `adapter`, then require its tape at the start
    to hold what the model's start state appends, and after each step the segment the tape gained
    to be the one the model step appends and what the code showed to be what the model expects,
    one tape and one observation per step. Return the steps; raise `Diverged` at the first that
    parts."""
    taken = steps(run, action)
    observed = list(adapter.run(taken))
    tapes = [dict(tape) for tape in adapter.tapes()]
    start = Step(0, ("start",), run[0])
    if tapes[:1] != [expected := dict(adapter.segment(start))]:
        raise Diverged(start, ("tape", expected), ("tape", tapes[:1]))
    for step, before, after, shown in zip(taken, tapes, tapes[1:], observed, strict=False):
        if (segment := gained(before, after)) != (expected := dict(adapter.segment(step))):
            raise Diverged(step, ("tape", expected), ("tape", segment))
        if shown != (expected_off := adapter.expect(step.state)):
            raise Diverged(step, expected_off, shown)
    if (len(observed), len(tapes)) != (len(taken), len(taken) + 1):
        took = f"the code took {len(observed)} steps and {len(tapes) - 1} tape segments"
        raise AssertionError(f"{took}, the run {len(taken)}: {observed!r}")
    return taken
