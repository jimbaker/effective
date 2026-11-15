"""The agent firm stood up by a config, and its runs drawn from their tapes.

    uv run python examples/configured_firm.py

It runs offline, on the scripted Odoo and the scripted models, and prints five sections, which
the README copies between `<!-- output: examples/configured_firm.py#NAME -->` markers:

| section       | what it shows                                                          |
|---------------|------------------------------------------------------------------------|
| `command`     | `python -m examples.agent_firm sla-cap`, and what the run printed      |
| `composition` | a layer over the firm's config, and two parts that disagree            |
| `show`        | `--no-critic --show`: each name, its value, the layer that set it      |
| `run`         | the run's tape as a graph, the steps the critic adds marked            |
| `outcome`     | the two runs' books side by side                                       |

Each run has a fixed id, so what it prints is the same each time, but for one digest the
`command` section elides.
"""

import contextlib
import io
import re
import sqlite3
import tempfile
from collections.abc import Callable
from pathlib import Path
from uuid import UUID

from effective.checkpoints import keys, read_sqlite_conn
from effective.config.combinator import Conflict, both, digest, given, history
from effective.graph.lineage import canonical
from effective.graph.view import Node, from_keys, to_mermaid
from examples.agent_firm.__main__ import FIRM, NO_CRITIC, main, settle

RUNS = {"the critic": (FIRM, "with-critic"), "no critic": (NO_CRITIC, "no-critic")}
"""Each run's config and the id it runs under."""


def named(node: Node) -> str:
    """A step by its op, and a ledger row or read by its event. Every row belongs to the one
    settlement, `INV-BOB-2026-09` paid by `PAY-BOB-70`, so the drawing leaves the settlement
    out."""
    head, _, rest = node.key.partition(";")
    match node.kind:
        case "ledger":
            return rest.partition(";")[0].partition(",")[0]
        case "read":
            return f"{head} {rest.partition(',')[0]}"
        case _:
            return node.key.rpartition(";")[2]


def section(name: str) -> None:
    print(f"== {name} ==")


def captured(run: Callable[[], object]) -> str:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        run()
    return out.getvalue()


def settled(config, run_id: str) -> tuple[str, tuple[str, ...]]:
    """What a run under `config` printed, and its tape's keys with its run id scrubbed."""
    with tempfile.TemporaryDirectory() as directory:
        printed = captured(lambda: settle(config, kept_in=Path(directory), run_id=run_id))
        with contextlib.closing(sqlite3.connect(Path(directory) / "firm.db")) as conn:
            (task,) = conn.execute("SELECT task_id FROM tasks").fetchone()
            tape = keys(read_sqlite_conn(conn, UUID(task)))
    return printed, canonical(tape, scrub={run_id: "run"})


def books(printed: str) -> dict[str, str]:
    """The credit memo and what is still owed, from what a run printed."""
    lines = [line.split() for line in printed.splitlines()]
    memo = [line[2] for line in lines if line[:2] == ["entry:", "credit-memo"]]
    (owed,) = [line[1] for line in lines if line[0] == "owed:"]
    return {"credit memo": memo[0] if memo else "none", "still owed": owed}


def main_() -> None:
    runs = {name: settled(config, run_id) for name, (config, run_id) in RUNS.items()}

    section("command")
    print("$ python -m examples.agent_firm sla-cap")
    # The approval binds the settlement it approves, which holds the claim's idempotency key, and
    # that key is minted afresh each run, so its digest is elided here.
    print(re.sub(r"sha256-[0-9a-f]+", "sha256-…", runs["the critic"][0]), end="")

    section("composition")
    print('NO_CRITIC = over(FIRM, given("critic", False), layer="no-critic")')
    print("history(NO_CRITIC, 'critic') ->", history(NO_CRITIC, "critic"))
    print("digest(FIRM)      ->", digest(FIRM))
    print("digest(NO_CRITIC) ->", digest(NO_CRITIC))
    try:
        both(FIRM, given("critic", False))
    except Conflict as refused:
        print('both(FIRM, given("critic", False)) -> Conflict:', refused)

    section("show")
    print("$ python -m examples.agent_firm sla-cap --no-critic --show", end="\n\n")
    print(captured(lambda: main(["sla-cap", "--no-critic", "--show"])), end="")

    section("run")
    critic, plain = runs["the critic"][1], set(runs["no critic"][1])
    graph = to_mermaid(from_keys("run", critic), label=named)
    marked = [f"n{index}" for index, key in enumerate(critic) if key not in plain]
    print(graph)
    print("  classDef critic stroke-width:3px,stroke-dasharray:4 2")
    print(f"  class {','.join(marked)} critic")

    section("outcome")
    print("| run | credit memo | still owed |")
    print("|---|---|---|")
    for name, (printed, _) in runs.items():
        held = books(printed)
        print(f"| {name} | {held['credit memo']} | {held['still owed']} |")


if __name__ == "__main__":
    main_()
