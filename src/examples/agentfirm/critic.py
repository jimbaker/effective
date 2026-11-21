"""The deduction review's program: an outside critic checks the firm's proposed resolution of a
customer's deduction against the contract, run durably on SQLite.

Bob's company deducted $30,000, 30% of its whole $100,000 fee, and the firm proposes accepting
the deduction as claimed (`REVIEW`); a critic that reads the contract finds the $12,000 it grants
on the $40,000 the service levels cover.

`run` performs one review and `replay` re-drives a finished run from its checkpoints with every
interpreter raising if asked, so a replayed review is the recorded one.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, assert_never
from uuid import UUID

from pydantic import BaseModel

from effective import MeteredInterpreter
from effective.api import Effect
from effective.channels import Repair
from effective.checkpoints import read_sqlite_task
from effective.engines.sqlite import SqliteApp
from effective.handlers.base import content_digest
from effective.handlers.durable import DurableHandler
from effective.viewing import ViewingCtx

from . import paper
from .cases import BANKED, Case
from .engage import Critique, Proposal, engage
from .world import World


class Review(BaseModel):
    """What the review returned: the critic's critique, or why every answer it gave was refused."""

    critique: Critique | None
    refused: str | None


@dataclass(frozen=True)
class Scenario:
    """A deduction to review: the case, the firm's proposal on it, and what a critique that read
    the contract finds."""

    case: Case
    proposal: Proposal
    found: Callable[[Review], bool]

    @property
    def digest(self) -> str:
        """The scenario's identity: the case's banked fields (its name, and what a model is shown
        of it) and the proposal, by content."""
        return content_digest(
            {
                "case": self.case.model_dump(mode="json", include=set(BANKED)),
                "proposal": self.proposal.model_dump(mode="json"),
            }
        )


class ScenarioChanged(Exception):
    """A banked review replayed against a scenario other than the one it reviewed."""

    def __init__(self, banked: str | None, now: str) -> None:
        super().__init__(banked, now)
        self.banked, self.now = banked, now

    def __str__(self) -> str:
        return f"the review was of scenario {self.banked}, and the scenario now is {self.now}"


def critiqued(scenario: Scenario) -> Effect[Review]:
    match (yield from engage(scenario.case, scenario.proposal)):
        case Repair(reason=reason):
            return Review(critique=None, refused=reason)
        case Critique() as critique:
            return Review(critique=critique, refused=None)
        case unreachable:
            assert_never(unreachable)


REVIEW = Scenario(
    paper.CASE, paper.AS_CLAIMED, lambda review: paper.finds_the_entitlement(review.critique)
)
"""The paper's deduction, as the firm proposes it and as its critic must revise it."""


def run(world: World, db: Path, scenario: Scenario = REVIEW) -> Review:
    """One critique of `scenario`, as a durable run on the SQLite database `db`."""
    app = SqliteApp(str(db))

    @app.register_task("critique")
    def task(params: dict[str, Any], ctx: Any) -> Any:
        return DurableHandler(ctx, world.domain(), ledger=None).run(lambda: critiqued(scenario))

    try:
        done = app.run_until_result(app.spawn("critique", {"scenario": scenario.digest}))
        if done is None or done.state != "completed":
            raise RuntimeError(f"the run ended {done}")
        return Review.model_validate(done.result)
    finally:
        app.close()


def _unasked(op: Any) -> Any:
    raise AssertionError("replay asked a model")


def replay(db: Path, scenario: Scenario = REVIEW) -> Review:
    """Re-drive the finished run in `db` over its checkpoints, with every interpreter raising if
    called. A run records the digest of the scenario it reviewed, and a replay against another
    scenario raises `ScenarioChanged`."""
    app = SqliteApp(str(db))
    try:
        ((task_id, params),) = app.conn.execute("SELECT task_id, params FROM tasks").fetchall()
        banked = json.loads(params).get("scenario")
        task_id = UUID(str(task_id))
        tape = {checkpoint.key for checkpoint in read_sqlite_task(db, task_id)}
        ctx = ViewingCtx(app.context(task_id), tape)
        interpreter = MeteredInterpreter(llm=_unasked, tools=_unasked, judge=_unasked)
        handler = DurableHandler(ctx, interpreter, ledger=None)

        def checked() -> Effect[Review]:
            # Checked as the program starts, after the handler has read the run's format.
            if banked != scenario.digest:
                raise ScenarioChanged(banked, scenario.digest)
            return (yield from critiqued(scenario))

        return Review.model_validate(handler.run(checked))
    finally:
        app.close()
