"""The agent firm under two configs, and its runs drawn from their tapes.

    uv run python examples/configured_firm.py

It runs offline, on the scripted Odoo and the scripted models, and prints three sections, which
`src/examples/agentfirm/README.md` copies between
`<!-- output: examples/configured_firm.py#NAME -->` markers:

| section       | what it shows                                                          |
|---------------|------------------------------------------------------------------------|
| `composition` | a layer over the firm's deployment, and two parts that disagree        |
| `run`         | the run's tape in its phases, each with its steps and records          |
| `outcome`     | the runs of `examples.agentfirm.gaps`, what each decided and credited  |
"""

import contextlib
import sqlite3
from collections.abc import Iterable

from effective import config as cfg
from effective.checkpoints import keys, read_sqlite_conn
from effective.graph.lineage import canonical
from effective.graph.view import Link, Node, from_keys, regroup, restrict, to_chain
from examples.agentfirm import gaps
from examples.agentfirm.deployment import DEPLOYMENT
from examples.agentfirm.gaps import NO_CRITIC, STORE, resolved
from examples.agentfirm.phases import phases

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


def taped(config: cfg.Config) -> tuple[str, ...]:
    """The keys of the SLA case's tape under `config`, with the run's id scrubbed."""
    with resolved("sla-cap", config) as run, contextlib.closing(sqlite3.connect(STORE)) as conn:
        tape = keys(read_sqlite_conn(conn, run.task))
    return canonical(tape, scrub={run.factors.run_id: "run"})


def main_() -> None:
    section("composition")
    print('NO_CRITIC = cfg.over(DEPLOYMENT, cfg.given("critic", False), layer="no-critic")')
    print("cfg.history(NO_CRITIC, 'critic') ->", cfg.history(NO_CRITIC, "critic"))
    print("cfg.digest(DEPLOYMENT) ->", cfg.digest(DEPLOYMENT))
    print("cfg.digest(NO_CRITIC)  ->", cfg.digest(NO_CRITIC))
    try:
        cfg.union(DEPLOYMENT, cfg.given("critic", False))
    except cfg.Conflict as refused:
        print('cfg.union(DEPLOYMENT, cfg.given("critic", False)) -> Conflict:', refused)

    section("run")
    critic, plain = taped(DEPLOYMENT), set(taped(NO_CRITIC))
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
    print(gaps.shown())


if __name__ == "__main__":
    main_()
