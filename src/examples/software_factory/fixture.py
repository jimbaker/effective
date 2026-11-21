"""A synthetic repo holding each trap the `branch-archaeology` skill names.

The org, people, tickets and branches are invented. The repo is a ledger service promoted
slowly, observed at `AS_OF` over the review window `WINDOW`, for the subject Sam Rivera:

| trap                                  | where it is                                            |
|---------------------------------------|--------------------------------------------------------|
| a stale default branch                | `origin/HEAD` names `origin/master`, last touched 2022 |
| a runtime-named live line             | `origin/py314-pg17` is the newest tip; version sort on |
|                                       | `release-*` picks the abandoned `release-2.10.0`       |
| work landed by rebase, another author | LED-101 is on the live line as Ren Castillo's commit,  |
|                                       | same patch, new hash; Sam's commit is no ancestor      |
| a stalled promotion rebase            | LED-202 has `-release-2.9` and `-release-2.10`         |
|                                       | variants, no line carries it, the live line moved on   |
| local-only commits                    | `sam/ledger-notes` and a stash are on no remote        |
| two people sharing a first name       | Sam Ito committed only in 2020, Sam Rivera only in     |
|                                       | the window                                             |
| two people sharing a surname          | Alex Rivera commits in the window too                  |

Ren Castillo's "Retry a failed posting batch" changes LED-101's file after its landing: a
dependent, reached through the rebased copy rather than through Sam's commit. Sam has two
stashes; `--all` reaches only the latest.

The remote is simulated: its branches are written as `refs/remotes/origin/*` in the one repo,
since the skill reads local refs only and never fetches. Names, emails, dates and contents are
fixed, so two builds hold the same object ids. Copied from effective-workspace's
`scripts/archaeology_fixture.py`, less its command line; both builders produce identical refs.
"""

import os
import subprocess
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

AS_OF = "2026-06-30T23:59:59+00:00"
WINDOW = ("2025-07-01T00:00:00+00:00", "2026-06-30T23:59:59+00:00")
"""The review window, with explicit times: git reads a bare date as that day at the time now."""
IDLE_DAYS = 180
"""How long a branch with real work goes without a commit before it counts as rotting."""

PEOPLE = {
    "ito": ("Sam Ito", "sam.ito@example.org"),
    "rivera": ("Sam Rivera", "sam.rivera@example.org"),
    "castillo": ("Ren Castillo", "ren.castillo@example.org"),
    "alex": ("Alex Rivera", "alex.rivera@example.org"),
}

POSTING = (
    "def post(entries, batch=500):\n"
    "    for i in range(0, len(entries), batch):\n"
    "        yield entries[i : i + batch]\n"
)
RETRY = (
    "def post(entries, batch=500):\n"
    "    for i in range(0, len(entries), batch):\n"
    "        yield entries[i : i + batch]\n"
    "\n"
    "\n"
    "def retry(batch):\n"
    "    return post(batch)\n"
)
STASHES = (
    ("2026-06-27", "# Month-end close\n\nCount the open batches.\n"),
    ("2026-06-28", "# Month-end close\n\nTie out.\n"),
)


@dataclass(frozen=True)
class Commit:
    """One commit: on `branch`, created from `start` when the branch does not exist yet."""

    branch: str
    day: str
    who: str
    subject: str
    files: dict[str, str] = field(default_factory=dict)
    start: str | None = None


HISTORY = [
    Commit("master", "2020-02-03", "ito", "Start the ledger", {"ledger.py": "ACCOUNTS = {}\n"}),
    Commit(
        "master", "2020-05-11", "ito", "Add account balances", {"balances.py": "def b(): ...\n"}
    ),
    Commit(
        "master", "2022-03-01", "castillo", "Pin dependencies", {"requirements.txt": "pg==3\n"}
    ),
    Commit("release-2.9.0", "2023-04-02", "castillo", "Cut release 2.9.0", start="master"),
    Commit(
        "release-2.9.0", "2024-05-14", "castillo", "Fix rounding", {"balances.py": "ROUND = 2\n"}
    ),
    Commit(
        "release-2.10.0", "2024-09-09", "castillo", "Cut release 2.10.0", start="release-2.9.0"
    ),
    Commit(
        "py314-pg17",
        "2025-06-02",
        "castillo",
        "Move to Python 3.14 and Postgres 17",
        {"requirements.txt": "pg==3\npython>=3.14\n"},
        start="release-2.9.0",
    ),
    Commit(
        "feature/LED-202-fx-rates",
        "2025-08-05",
        "rivera",
        "LED-202 Add exchange rates",
        {"fx.py": "RATES = {}\n"},
        start="py314-pg17",
    ),
    Commit(
        "feature/LED-202-fx-rates",
        "2025-08-20",
        "rivera",
        "LED-202 Convert balances at posting time",
        {"fx.py": "RATES = {}\n\n\ndef convert(amount, rate):\n    return amount * rate\n"},
    ),
    Commit(
        "feature/LED-101-batch-posting",
        "2025-09-10",
        "rivera",
        "LED-101 Post entries in batches",
        {"posting.py": POSTING},
        start="py314-pg17",
    ),
    Commit(
        "LED-202-release-2.9",
        "2025-09-15",
        "rivera",
        "LED-202 Add exchange rates and convert balances",
        {"fx.py": "RATES = {}\n\n\ndef convert(amount, rate):\n    return amount * rate\n"},
        start="release-2.9.0",
    ),
    Commit(
        "py314-pg17",
        "2025-10-01",
        "castillo",
        "LED-101 Post entries in batches",
        {"posting.py": POSTING},
    ),
    Commit(
        "LED-202-release-2.10",
        "2025-10-06",
        "rivera",
        "LED-202 Add exchange rates and convert balances",
        {"fx.py": "RATES = {}\n\n\ndef convert(amount, rate):\n    return amount * rate\n"},
        start="release-2.10.0",
    ),
    Commit(
        "py314-pg17",
        "2025-11-12",
        "alex",
        "Report unposted entries",
        {"report.py": "def unposted(entries): ...\n"},
    ),
    Commit(
        "py314-pg17",
        "2026-03-02",
        "castillo",
        "Retry a failed posting batch",
        {"posting.py": RETRY},
    ),
    Commit(
        "py314-pg17",
        "2026-06-20",
        "castillo",
        "Index entries by posting date",
        {"ledger.py": "ACCOUNTS = {}\nINDEX = 'posted_on'\n"},
    ),
    Commit(
        "sam/ledger-notes",
        "2026-06-24",
        "rivera",
        "Sketch the month-end close",
        {"close.md": "# Month-end close\n"},
        start="py314-pg17",
    ),
    Commit(
        "sam/ledger-notes",
        "2026-06-26",
        "rivera",
        "Draft reconciliation notes",
        {"close.md": "# Month-end close\n\nReconcile before posting.\n"},
    ),
]

LOCAL = ("sam/ledger-notes", "py314-pg17")
"""Branches kept local; every branch is also on the simulated remote except `sam/ledger-notes`."""


def environment(who: str, day: str) -> dict[str, str]:
    name, email = PEOPLE[who]
    when = datetime.fromisoformat(day).replace(hour=10, tzinfo=UTC).isoformat()
    return {
        "PATH": os.environ.get("PATH", ""),
        "HOME": os.devnull,
        "GIT_CONFIG_GLOBAL": os.devnull,
        "GIT_CONFIG_NOSYSTEM": "1",
        "GIT_AUTHOR_NAME": name,
        "GIT_AUTHOR_EMAIL": email,
        "GIT_AUTHOR_DATE": when,
        "GIT_COMMITTER_NAME": name,
        "GIT_COMMITTER_EMAIL": email,
        "GIT_COMMITTER_DATE": when,
    }


def build(root: Path) -> Path:
    """Build the repo at `root`, which must not exist yet, and return it."""
    root.mkdir(parents=True)

    def git(*args: str, who: str = "castillo", day: str = "2020-01-01") -> None:
        subprocess.run(
            ["git", "-C", str(root), *args],
            check=True,
            capture_output=True,
            env=environment(who, day),
        )

    git("init", "--quiet", "--initial-branch=master")
    branches: set[str] = set()
    for c in HISTORY:
        if c.branch in branches:
            git("switch", "--quiet", c.branch)
        elif c.start is None:
            branches.add(c.branch)
        else:
            git("switch", "--quiet", "--create", c.branch, c.start)
            branches.add(c.branch)
        for name, text in c.files.items():
            (root / name).write_text(text, encoding="utf-8")
        git("add", "--all")
        git("commit", "--quiet", "--allow-empty", "--message", c.subject, who=c.who, day=c.day)

    for day, text in STASHES:
        (root / "close.md").write_text(text, encoding="utf-8")
        git("stash", "push", "--quiet", who="rivera", day=day)
    published = subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "for-each-ref",
            "--exclude=refs/heads/sam/ledger-notes",
            "--format=update refs/remotes/origin/%(refname:lstrip=2) %(objectname)",
            "refs/heads",
        ],
        check=True,
        capture_output=True,
        text=True,
        env=environment("castillo", "2020-01-01"),
    ).stdout
    subprocess.run(
        ["git", "-C", str(root), "update-ref", "--stdin"],
        check=True,
        capture_output=True,
        text=True,
        input=published,
        env=environment("castillo", "2020-01-01"),
    )
    for branch in sorted(branches - {*LOCAL}):
        git("branch", "--quiet", "--delete", "--force", branch)
    git("symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/master")
    return root
