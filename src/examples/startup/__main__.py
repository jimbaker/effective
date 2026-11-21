"""Run a startup workflow against its scripted world.

`uv run python -m examples.startup incident`, and likewise `launch` and `voice`.
"""

from typing import Literal

from cyclopts import App

from .engine import run
from .scenarios import SCENARIOS

type ScenarioName = Literal["incident", "launch", "voice"]
"""The names `SCENARIOS` holds its scenarios under."""

app = App(name="examples.startup", help_format="markdown", version_flags=[])


@app.default
def main(scenario: ScenarioName, /) -> None:
    """Run a startup workflow against its scripted world, and print what it did.

    Parameters
    ----------
    scenario
        The workflow to run.
    """
    chosen = SCENARIOS[scenario]
    world = chosen.world()
    ran = run(chosen.program, world, chosen.deliver)
    print("result:   ", ran.result)
    print("ops:      ", *ran.keys)
    print("parked on:", *ran.delivered or ("nothing",))
    print("calls:    ", dict(world.calls), "over", ran.attempts, "attempts")


if __name__ == "__main__":
    app()
