"""The research's tape, drawn: the Kestrel probe researched offline twice, once citing claims by
the quote check and once reconciling each claim, and each run's recorded op keys projected into
its frontier's steps. No key, no network and no spend: `examples.deep_research.kestrel` answers
every op.

    uv run python examples/research_tape.py

It prints sections, which `src/examples/deep_research/README.md` copies between
`<!-- output: examples/research_tape.py#NAME -->` markers:

| section      | what it shows                                                             |
|--------------|---------------------------------------------------------------------------|
| `steps`      | the quote-check run's tape, folded into each step's leads and its scoring |
| `reconciled` | the reconciled run's tape, with the phases whose ops differ marked        |
| `report`     | the cells each run settled                                                |
"""

import contextlib
import sqlite3
import tempfile
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any
from uuid import UUID

from effective import config as cfg
from effective.checkpoints import is_step_checkpoint, keys, read_sqlite_conn
from effective.graph.view import Link, from_keys, to_chain
from effective.interpreters.web import host
from examples.deep_research import kestrel
from examples.deep_research.phases import OPS, coordinates, op, phased
from examples.deep_research.runner import investigate, registration, requested
from examples.deep_research.settings import Reconciler, Research, asking
from examples.deep_research.sites import site

RUNS: dict[str, Reconciler | None] = {"quote check": None, "reconciled": "gpt-6-luna"}
"""Each run, and the model it reconciles with: `kestrel` answers in that model's stead."""


def section(name: str) -> None:
    print(f"== {name} ==")


type Tape = tuple[tuple[str, ...], dict[str, Any]]
"""A run's op keys, in the order they committed, and the value each recorded."""


def taped(reconcile: Reconciler | None) -> tuple[dict[str, Any], Tape]:
    """A Kestrel run's report and its tape."""
    asked = cfg.resolve(asking(kestrel.QUESTION, kestrel.CELLS), Research)
    wanted = requested(asked, reconcile)
    register = registration(lambda _session: kestrel.interpreter(kestrel.Reconciling()))
    with tempfile.TemporaryDirectory() as directory:
        store = Path(directory) / "runs.db"
        report = investigate(store, register, wanted).report
        with contextlib.closing(sqlite3.connect(store)) as conn:
            (task,) = conn.execute("SELECT task_id FROM tasks").fetchone()
            checkpoints = read_sqlite_conn(conn, UUID(task))
    steps = tuple(k for k in keys(checkpoints) if is_step_checkpoint(k))
    return report, (steps, {c.key.display(): c.state for c in checkpoints})


def leads(members: Sequence[str], states: dict[str, Any]) -> list[tuple[str, str]]:
    """The leads a phase acted on, each by its cell, its query's digest abbreviated, and the hosts
    its search found, from the search's recorded hits."""
    found = []
    for key in sorted(k for k in members if op(k) == "search"):
        cell, digest = coordinates(key)["lead"]
        hits = states[key]["hits"]
        hosts = ", ".join(sorted({host(hit["url"]).removesuffix(".example") for hit in hits}))
        found.append(
            ("lead", f"{cell} {digest.removeprefix('sha256-')[:4]} → {hosts or 'nothing'}")
        )
    return found


def counted(members: Sequence[str]) -> str:
    """How many times a phase ran each op, in the order the research runs them."""
    seen = Counter(op(key) for key in members)
    return ", ".join(f"{seen[name]} {name}" for name in OPS.values() if seen[name])


def folded(tape: Tape) -> dict[str, tuple[tuple[str, str], ...]]:
    """The tape folded into its phases, in the order they ran, each with what it did."""
    order, states = tape
    phases = {}
    for node in phased(from_keys("run", order)).nodes:
        phases[node.key] = (*leads(node.members, states), ("ops", counted(node.members)))
    return phases


def chain(tape: Tape, against: Tape | None = None) -> tuple[str, list[int]]:
    """The tape's phases as a Mermaid chain, and the phases that did otherwise in `against`."""
    phases = folded(tape)
    other = {} if against is None else folded(against)
    links = [Link(name, facts) for name, facts in phases.items()]
    changed = [i for i, name in enumerate(phases) if against and other.get(name) != phases[name]]
    return to_chain(links, direction="TD"), changed


def settled(found: dict[str, Any] | None) -> str:
    """A cell's value and the sites that state it, or `unsettled`."""
    if found is None:
        return "unsettled"
    sites = ", ".join(sorted({site(url).removesuffix(".example") for url in found["sources"]}))
    return f"{found['value']} ({sites})"


def main() -> None:
    runs = {name: taped(reconcile) for name, reconcile in RUNS.items()}
    plain, judged = runs["quote check"][1], runs["reconciled"][1]

    section("steps")
    print(chain(plain)[0])

    section("reconciled")
    drawn, changed = chain(judged, against=plain)
    print(drawn)
    print("  classDef changed stroke-width:3px,stroke-dasharray:4 2")
    print(f"  class {','.join(f'c{i}' for i in changed)} changed")

    section("report")
    print("| run | " + " | ".join(kestrel.CELLS) + " |")
    print("|---|" + "---|" * len(kestrel.CELLS))
    for name, (report, _) in runs.items():
        values = [settled(report["cells"][cell]) for cell in kestrel.CELLS]
        print(f"| {name} | " + " | ".join(values) + " |")


if __name__ == "__main__":
    main()
