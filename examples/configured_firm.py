"""The agent firm stood up by a config, and its runs drawn from their tapes.

    uv run python examples/configured_firm.py

It runs offline, on the scripted Odoo and the scripted models, and prints five sections, which
`src/examples/agentfirm/README.md` copies between
`<!-- output: examples/configured_firm.py#NAME -->` markers:

| section       | what it shows                                                          |
|---------------|------------------------------------------------------------------------|
| `command`     | `python -m examples.agentfirm sla-cap`, and what the run printed       |
| `composition` | a layer over the firm's config, and two parts that disagree            |
| `show`        | `config show`: each name, its value, the layer that set it             |
| `run`         | the run's tape in its phases, each with its steps and records          |
| `outcome`     | the two runs' books side by side                                       |

Each run has a fixed id, so what it prints is the same each time, but for one digest the
`command` section elides.
"""

import contextlib
import io
import re
import sqlite3
import tempfile
from collections.abc import Callable, Iterable
from pathlib import Path
from uuid import UUID

from effective import config as cfg
from effective.checkpoints import keys, read_sqlite_conn
from effective.graph.lineage import canonical
from effective.graph.view import Link, Node, from_keys, regroup, restrict, to_chain
from examples.agentfirm.__main__ import FIRM, NO_CRITIC, main, settle

RUNS = {
    "with the reviewer": (FIRM, "with-critic"),
    "without the reviewer": (NO_CRITIC, "no-critic"),
}
"""Each run's config and the id it runs under."""


PHASES = {
    "step;tool;knowledge:main": "open the case",
    "step;tool:apply-cash": "apply cash",
    "step;tool:claimant#2": "start the collector",
    "gather:0,0;repair:explain;d:0;step;llm:explain": "propose and review a credit",
    "ledger;claim:bob,api,sep-2026": "approve",
    "ledger;sla-generation:bob,api,sep-2026,rev=1": "post",
    "step;tool:statement#3": "record what is owed",
    "step;tool:task-state": "replace the collector and end the settlement",
}
"""The step that opens each phase of the settlement, in the order the run reaches them."""

WIDEST = 44
"""The most characters on one line of a phase's label, so the drawing's column fits a screen."""

COUNTERS = ("rev", "successor")
"""The coordinates that tell one row of a chain from the next, kept in a row's label."""


def named(node: Node) -> str:
    """A step by its op, a wait by the namespace it waits in, and a ledger row by its event with
    its place in its chain. Every row belongs to the one settlement, `INV-BOB-2026-09` paid by
    `PAY-BOB-70`, so the drawing leaves the settlement out."""
    if node.kind == "await":
        return node.key.partition(";")[2].partition(":")[0]
    if node.kind != "ledger":
        return node.key.rpartition(";")[2].removeprefix("tool:").partition("#")[0]
    tag, _, coordinates = node.key.partition(";")[2].partition(";")[0].partition(":")
    held = [c.partition("=") for c in coordinates.split(",")]
    return " ".join([tag, *(f"{name} {value}" for name, _, value in held if name in COUNTERS)])


def phases(nodes: tuple[Node, ...]) -> dict[str, str]:
    """Each node's phase: the phase of the last opening step at or before it."""
    phase, held = next(iter(PHASES.values())), {}
    for node in nodes:
        phase = PHASES.get(node.key, phase)
        held[node.key] = phase
    return held


def listed(names: Iterable[str]) -> str:
    """`names` in a list, packed whole into lines no wider than `WIDEST` with the fact's name
    before them."""
    lines: list[str] = []
    for name in names:
        if lines and len(f"records: {lines[-1]}, {name}") <= WIDEST:
            lines[-1] = f"{lines[-1]}, {name}"
        else:
            lines.append(name)
    return ",\n".join(lines)


def section(name: str) -> None:
    print(f"== {name} ==")


def captured(run: Callable[[], object]) -> str:
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        run()
    return out.getvalue()


def settled(config: cfg.Config, run_id: str) -> tuple[str, tuple[str, ...]]:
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
    print("$ python -m examples.agentfirm sla-cap")
    # The approval binds the credit row it approves by that row's digest, abbreviated here.
    print(re.sub(r"sha256-[0-9a-f]+", "sha256-…", runs["with the reviewer"][0]), end="")

    section("composition")
    print('NO_CRITIC = cfg.over(FIRM, cfg.given("critic", False), layer="no-critic")')
    print("cfg.history(NO_CRITIC, 'critic') ->", cfg.history(NO_CRITIC, "critic"))
    print("cfg.digest(FIRM)      ->", cfg.digest(FIRM))
    print("cfg.digest(NO_CRITIC) ->", cfg.digest(NO_CRITIC))
    try:
        cfg.union(FIRM, cfg.given("critic", False))
    except cfg.Conflict as refused:
        print('cfg.union(FIRM, cfg.given("critic", False)) -> Conflict:', refused)

    section("show")
    print("$ python -m examples.agentfirm config show sla-cap --no-critic", end="\n\n")
    print(captured(lambda: main(["config", "show", "sla-cap", "--no-critic"])), end="")

    section("run")
    critic, plain = runs["with the reviewer"][1], set(runs["without the reviewer"][1])
    shown = restrict(from_keys("run", critic), lambda node: node.kind != "read")
    of, by_key = phases(shown.nodes), {node.key: node for node in shown.nodes}
    links, marked = [], []
    for index, phase in enumerate(regroup(shown, of.__getitem__, dropped=()).nodes):
        held = [by_key[key] for key in phase.members]
        steps = listed(named(node) for node in held if node.kind not in ("ledger", "await"))
        waits = listed(named(node) for node in held if node.kind == "await")
        rows = listed(named(node) for node in held if node.kind == "ledger")
        facts = (("steps", steps), ("waits", waits), ("records", rows))
        links.append(Link(phase.key, tuple((name, text) for name, text in facts if text)))
        if any(node.key not in plain for node in held):
            marked.append(f"c{index}")
    print(to_chain(links, direction="TD"))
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
