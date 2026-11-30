"""The formal recipes' timing log: append a run's step times, and report the run against the
earlier ones.

Input, one line a step, the step `total` among them:

    printf 'lake build\t19.7\ntotal\t43.5\n' | python3 scripts/formal_timing.py formal --jobs 1

Output: rows of `formal/.timings.tsv` (untracked; `FORMAL_TIMINGS` names another file), each
`when, host, commit, recipe, jobs, step, seconds`, with `+` after a commit whose tree had changes;
and on stdout, the total against the median of up to five earlier runs of the recipe on the host
at the same jobs, with each step more than 25% and at least 10 seconds above its own median.
The exit status is 0 whatever happens to the log: a timing problem is printed and never fails
the recipe that ran the checks. `formal/quint/README.md` says why.
"""

import argparse
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from statistics import median

REPO = Path(__file__).resolve().parent.parent
LOG = REPO / "formal" / ".timings.tsv"
HEADER = ("when", "host", "commit", "recipe", "jobs", "step", "seconds")
RECENT = 5  # the earlier runs a step is compared with
SLOWER = 1.25  # a step this many times its median, and
SLOWER_BY = 10.0  # this many seconds over it, is named as slower


def commit() -> str:
    """HEAD's short hash, with `+` when the working tree has changes; `-` outside a checkout."""

    def git(*args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(REPO), *args], capture_output=True, text=True, check=True
        ).stdout.strip()

    try:
        return git("rev-parse", "--short", "HEAD") + ("+" if git("status", "--porcelain") else "")
    except OSError, subprocess.CalledProcessError:
        return "-"


def parse(lines: list[str]) -> dict[str, float]:
    """The steps a recipe reported, `step<TAB>seconds` a line; blank lines are skipped."""
    steps = {}
    for line in lines:
        if not line.strip():
            continue
        step, _, seconds = line.rstrip("\n").rpartition("\t")
        if not step:
            raise ValueError(f"not a step<TAB>seconds line: {line!r}")
        steps[step.replace("\t", " ")] = float(seconds)  # a tab would split the log's row
    return steps


def history(log: Path, host: str, recipe: str, jobs: int) -> dict[str, list[float]]:
    """Each step's earlier times for this recipe on this host at these jobs, oldest first."""
    if not log.exists():
        return {}
    past: dict[str, list[float]] = {}
    for line in log.read_text().splitlines()[1:]:
        row = dict(zip(HEADER, line.split("\t"), strict=True))
        if (row["host"], row["recipe"], row["jobs"]) == (host, recipe, str(jobs)):
            past.setdefault(row["step"], []).append(float(row["seconds"]))
    return past


def report(recipe: str, steps: dict[str, float], past: dict[str, list[float]]) -> list[str]:
    """The run against the earlier ones: its total, and each step much slower than usual."""
    total = steps.get("total")
    earlier = past.get("total", [])[-RECENT:]
    if total is None:
        lines = []
    elif not earlier:
        lines = [f"{recipe}: {total:.0f}s; the first run timed here"]
    else:
        usual = median(earlier)
        change = (total - usual) / usual * 100 if usual else 0.0
        lines = [
            f"{recipe}: {total:.0f}s against a median of {usual:.0f}s over the last "
            f"{len(earlier)} run(s) here ({change:+.0f}%)"
        ]
    for step, seconds in steps.items():
        recent = past.get(step, [])[-RECENT:]
        if step == "total" or not recent:
            continue
        usual = median(recent)
        if seconds > usual * SLOWER and seconds - usual >= SLOWER_BY:
            lines.append(f"  slower than usual: {step}: {seconds:.0f}s, median {usual:.0f}s")
    return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Log a formal run's step times.")
    parser.add_argument("recipe")
    parser.add_argument("--jobs", type=int, default=1)
    args = parser.parse_args(argv)
    try:
        steps = parse(sys.stdin.readlines())
        log = Path(os.environ.get("FORMAL_TIMINGS", LOG))
        host = socket.gethostname()
        for line in report(args.recipe, steps, history(log, host, args.recipe, args.jobs)):
            print(line)
        when = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        head = commit()
        new = not log.exists()
        with log.open("a") as out:
            if new:
                out.write("\t".join(HEADER) + "\n")
            for step, seconds in steps.items():
                row = (when, host, head, args.recipe, str(args.jobs), step, f"{seconds:.1f}")
                out.write("\t".join(row) + "\n")
    except (OSError, ValueError) as error:
        print(f"{args.recipe}: the run was not timed: {error}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
