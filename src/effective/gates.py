"""The lint gates every tree built on Effective runs, from one entry point.

    uv run python -m effective.gates            # run every gate; exit 1 if any fails
    uv run python -m effective.gates --dry-run  # print each gate's command instead

The gates are this package's: ruff and ty at the pins below, ruff under the rules in
`effective/ruff.toml`, every `effective.lint` mode, and the sweeps in `effective.sweeps`. A tree
says only where each gate looks, in `[tool.effective.lint.gates]`:

| the table                          | the run                                         |
|------------------------------------|-------------------------------------------------|
| names every gate in `GATES`        | each gate over the roots its row gives          |
| a row of `[]`                      | that gate over its own default set              |
| omits a gate, or names an unknown  | refused before any gate runs, naming each one   |

The gates run at once, as many as the machine has cores, and each one's output is printed whole, in
the order of `GATES`. No gate may read what another writes.

So the set of gates is the same in every tree, and a tree's reach for each is one visible row.
ruff reads only the packaged rules, so a tree's own `[tool.ruff]` settings, `extend-exclude`
included, do not reach the gate. The ruff and ty gates run through `uvx`, which has to be on the
`PATH`.
"""

import argparse
import os
import subprocess
import sys
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from importlib.resources import files

from effective.config import configured

RUFF = "ruff@0.17.0"
"""The ruff every tree lints with, run through `uvx`, so every tree lints at this release whatever
its lock holds."""

TY = "ty@0.0.73"
"""The ty every tree type-checks with; `uvx ty` alone would take the newest release."""


@dataclass(frozen=True)
class Gate:
    name: str
    command: tuple[str, ...]
    """The command before the roots."""


def _lint(*flags: str) -> tuple[str, ...]:
    return (sys.executable, "-m", "effective.lint", *flags)


GATES: tuple[Gate, ...] = (
    Gate("ruff", ("uvx", RUFF, "check", "--config", str(files("effective") / "ruff.toml"))),
    Gate("determinism-boundary", _lint()),
    *(
        Gate(mode, _lint("--" + mode))
        for mode in (
            "layers",
            "schemas",
            "channels",
            "story-words",
            "deps",
            "ledger-reads",
            "sql-templates",
            "decision-mint",
            "totality",
            "ordered-arms",
            "totality-escapes",
            "key-composition",
            "terminal-holes",
            "authority-tags",
            "authority-scopes",
            "key-registry",
            "coordinate-roles",
            "python-codegen",
            "key-borrowing",
            "key-literals",
            "forged-join",
        )
    ),
    Gate("fstring-sweep", (sys.executable, "-m", "effective.sweeps.fstring", "--gate")),
    Gate("flatten-sweep", (sys.executable, "-m", "effective.sweeps.flatten", "--gate")),
    Gate("sleep-sweep", (sys.executable, "-m", "effective.sweeps.sleep", "--gate")),
    Gate("package-sweep", (sys.executable, "-m", "effective.sweeps.packages")),
    *(
        Gate(mode, _lint("--" + mode))
        for mode in (
            "lazy-imports",
            "sdk-private",
            "working-notes",
            "public-prose",
            "role-coverage",
            "layer-coverage",
            "test-citations",
        )
    ),
    Gate("ty", ("uvx", TY, "check", "--python", ".venv")),
)
"""Every gate, in the order a run takes them."""


class TableMismatch(ValueError):
    """The tree's `[tool.effective.lint.gates]` and `GATES` name different gates."""

    def __init__(self, missing: tuple[str, ...], unknown: tuple[str, ...]) -> None:
        super().__init__(missing, unknown)
        self.missing = missing
        self.unknown = unknown

    def __str__(self) -> str:
        lines = ["[tool.effective.lint.gates] must name every gate in effective.gates.GATES"]
        lines += [f"  missing: {name}" for name in self.missing]
        lines += [f"  unknown: {name}" for name in self.unknown]
        return "\n".join(lines)


def commands(table: dict[str, list[str]]) -> list[tuple[str, tuple[str, ...]]]:
    """`(gate, command)` for every gate, its roots appended from `table`."""
    names = [gate.name for gate in GATES]
    missing = tuple(name for name in names if name not in table)
    unknown = tuple(sorted(set(table) - set(names)))
    if missing or unknown:
        raise TableMismatch(missing, unknown)
    return [(gate.name, (*gate.command, *table[gate.name])) for gate in GATES]


def _run(planned: tuple[str, tuple[str, ...]]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(planned[1], capture_output=True, text=True, check=False)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m effective.gates")
    parser.add_argument("--dry-run", action="store_true", help="print each command, run none")
    args = parser.parse_args(argv)
    try:
        planned = commands(configured("gates") or {})
    except TableMismatch as mismatch:
        print(mismatch, file=sys.stderr)
        return 2
    if args.dry_run:
        for _name, command in planned:
            print(" ".join(command))
        return 0
    failed: list[str] = []
    with ThreadPoolExecutor(os.process_cpu_count()) as pool:
        for (name, _), done in zip(planned, pool.map(_run, planned), strict=True):
            print(done.stdout, end="", flush=True)
            print(done.stderr, end="", file=sys.stderr, flush=True)
            if done.returncode != 0:
                failed.append(name)
    for name in failed:
        print("gate failed:", name, file=sys.stderr)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
