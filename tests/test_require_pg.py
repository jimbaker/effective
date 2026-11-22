"""A test session needs Postgres, and runs without it only when someone says so.

| Postgres | `EFFECTIVE_SKIP_PG` | the session        |
|----------|---------------------|--------------------|
| down     | unset, or not `1`   | refuses to start   |
| down     | `1`                 | runs, Absurd skips |
| up       | unset               | runs both engines  |

A run that skips the reference engine reports success for tests that never ran, so skipping is
an override the user gives, not a default.
"""

import os
import subprocess
import sys
from pathlib import Path

import _durable
import pytest
from conftest import _require_pg

ROOT = Path(__file__).resolve().parent.parent
DEAD = "postgresql://dead:dead@127.0.0.1:1/dead"


@pytest.mark.parametrize(
    ("ready", "override", "refused"),
    [(False, None, True), (False, "true", True), (False, "1", False), (True, None, False)],
    ids=["down, no override", "down, not the override", "down, overridden", "up"],
)
def test_a_session_runs_without_postgres_only_when_told_to(monkeypatch, ready, override, refused):
    monkeypatch.setattr(_durable, "pg_ready", lambda: ready)
    if override is None:
        monkeypatch.delenv("EFFECTIVE_SKIP_PG", raising=False)
    else:
        monkeypatch.setenv("EFFECTIVE_SKIP_PG", override)
    if refused:
        with pytest.raises(pytest.UsageError, match="just pgt-up"):
            _require_pg()
    else:
        _require_pg()


@pytest.mark.parametrize(
    ("override", "exit_code"), [(None, 4), ("1", 0)], ids=["refused", "skips"]
)
def test_a_real_session_with_no_postgres_starts_only_under_the_override(override, exit_code):
    """The check is wired into the session's start, not only callable: a nested pytest over a
    test file that needs no database, pointed at a dead one."""
    env = {k: v for k, v in os.environ.items() if not k.startswith(("PYTEST_", "COV_"))}
    env["DATABASE_URL"] = DEAD
    env.pop("EFFECTIVE_SKIP_PG", None)
    if override is not None:
        env["EFFECTIVE_SKIP_PG"] = override
    run = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "--no-cov",
            "-p",
            "no:cacheprovider",
            "-p",
            "no:randomly",
            "tests/test_roles.py",
        ],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert run.returncode == exit_code, run.stdout[-1500:] + run.stderr[-1500:]
    if exit_code:
        assert "just pgt-up" in run.stdout + run.stderr
