"""A deduction reviewed by a live model: does a real critic find how much of a customer's
deduction the contract supports?

    uv run python -m examples.agentfirm.deduction_review --model haiku --calls 3
    uv run python -m examples.agentfirm.deduction_review --verify

Bob's company paid $70,000 against a $100,000 invoice and deducted $30,000, 30% of the whole fee,
as a service credit, and the firm proposes accepting the deduction as claimed. The contract
grants $12,000 on the $40,000 it covers, so a review counts (`finds_the_entitlement`) when it
revises the credit to exactly that and cites `MSA-BOB`.

Each call runs `critic`'s program once, durably, with a real model as the critic, and banks the
run under `deduction_reviews/<model>/<n>/`: `task.sql`, a text dump of its SQLite store, beside
`result.json`. All calls together spend at most `CAP` tokens, recorded in
`deduction_reviews/tokens.ledger`. `--verify` loads each dump into a fresh database and replays
it with every interpreter raising if asked, against the scenario the run recorded it reviewed.
A dump keeps the store's schema as banked, so its replay also checks that the current engine
opens a store an older one wrote.
"""

import json
import sqlite3
import sys
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated

from cyclopts import App, Parameter

from effective.cli import WHOLE
from effective.interpreters.cli import ClaudePrint
from effective.spend import TokenBudget
from examples.agentfirm.critic import REVIEW, Review, Scenario, replay, run
from examples.agentfirm.engage import CritiqueWire
from examples.agentfirm.world import World

BANK = Path(__file__).resolve().parent / "deduction_reviews"
CAP = 150_000
"""Tokens across every call of every arm."""
FOUND = "finds_the_entitlement"
"""What a banked result calls whether its review found what the contract grants."""


class Diverged(Exception):
    """A banked run whose replay differs from the result banked beside it."""


def banked(world: World, case: Path) -> bool:
    """One critique, kept in `case` as its store's dump beside its result; whether it found the
    entitlement."""
    case.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as directory:
        db = Path(directory) / "task.db"
        review = run(world, db)
        with closing(sqlite3.connect(db)) as store:
            (case / "task.sql").write_text("\n".join(store.iterdump()) + "\n")
    found = REVIEW.found(review)
    (case / "result.json").write_text(
        json.dumps({FOUND: found, **review.model_dump(mode="json")}, indent=2)
    )
    return found


def bank(model: str, calls: int) -> None:
    budget = TokenBudget(BANK / "tokens.ledger", CAP)
    critic = ClaudePrint(model=model, budget=budget, estimate=0)  # one call at a time
    for n in range(calls):
        if ((case := BANK / model / str(n)) / "result.json").exists():
            continue
        found = banked(World(critic=critic, critiques=frozenset({CritiqueWire})), case)
        print(
            case.relative_to(BANK), "finds the entitlement:", found, "tokens spent:", budget.spent
        )


def replayed(root: Path = BANK, scenario: Scenario = REVIEW) -> dict[str, Review]:
    """Every run banked under `root`, replayed from its dump against `scenario` and checked
    against its result."""
    runs = {}
    for case in sorted(path.parent for path in root.glob("*/*/task.sql")):
        with TemporaryDirectory() as directory:
            db = Path(directory) / "task.db"
            with closing(sqlite3.connect(db)) as store:
                store.executescript((case / "task.sql").read_text())
            review = replay(db, scenario)
        result = json.loads((case / "result.json").read_text())
        name = case.relative_to(root).as_posix()
        if review != Review.model_validate(result) or scenario.found(review) != result[FOUND]:
            raise Diverged(name)
        runs[name] = review
    return runs


app = App(
    help_format="markdown",
    version_flags=[],
    default_parameter=Parameter(negative=(), negative_iterable=()),
)


@app.default
def main(*, model: str = "haiku", calls: Annotated[int, WHOLE] = 3, verify: bool = False) -> None:
    """Bank the deduction review's runs, or replay the banked ones.

    Parameters
    ----------
    model
        The `claude -p` model the review runs on.
    calls
        Runs to bank.
    verify
        Replay the banked runs instead, and say whether each finds the entitlement.
    """
    if verify:
        if not (runs := replayed()):
            print("no banked runs under", BANK, file=sys.stderr)
            sys.exit(1)
        for name, review in runs.items():
            print(name, "replayed, finds the entitlement:", REVIEW.found(review))
        print("banked runs replayed:", len(runs))
    else:
        bank(model, calls)


if __name__ == "__main__":
    app()
