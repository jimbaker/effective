"""The formal gate fails on a check quint fails, and on an observation it looked for and missed.

The gate runs each entry under a stand-in `podman` that prints what quint would and exits as quint
would, so each case is one verdict of the real checker, read by the real gate.
"""

import os
import subprocess
from pathlib import Path

import pytest
from _child_env import for_a_gil_build

ROOT = Path(__file__).resolve().parents[1]
PODMAN = """#!/usr/bin/env bash
[[ $1 == image ]] && exit 0
printf '%b' "$FAKE_OUT"
exit "$FAKE_RC"
"""


@pytest.mark.adversarial
@pytest.mark.parametrize(
    ("args", "out", "rc", "passes"),
    [
        ("--temporal=liveness", "[violation] Found an issue\\n", 1, False),
        (
            "--observation=reachedA",
            "[not observed] No reachable state satisfies reachedA\\n",
            1,
            False,
        ),
        ("--search-observations", "", 125, False),
        (
            "--search-observations",
            "Observations:\\nreachedA was observed\\nreachedB was \\e[31mnot observed\\e[39m\\n",
            0,
            False,
        ),
        ("--search-observations", "[ok] No violation found\\n", 0, False),
        ("--search-observations", "Observations:\\nreachedA was observed\\n", 0, True),
    ],
    ids=[
        "check-fails",
        "observation-missed",
        "no-start",
        "search-misses-one",
        "search-lists-none",
        "all-reached",
    ],
)
def test_the_gate_passes_only_when_quint_does_and_every_observation_is_reached(
    tmp_path: Path, args: str, out: str, rc: int, passes: bool
) -> None:
    (tmp_path / "bin").mkdir()
    podman = tmp_path / "bin" / "podman"
    podman.write_text(PODMAN)
    podman.chmod(0o755)
    registry = tmp_path / "registry.sh"
    registry.write_text(
        f'source scripts/formal_checks.sh\nFORMAL_CHECKS=("verify m.qnt {args} --backend=tlc")\n'
        "FORMAL_EXPECT_VIOLATION=()\nFORMAL_TEETH=()\n"
    )
    env = {
        **for_a_gil_build(),
        "PATH": f"{tmp_path / 'bin'}:{os.environ['PATH']}",
        "FORMAL_REGISTRY": str(registry),
        "FORMAL_TIMINGS": str(tmp_path / "timings.tsv"),
        "FORMAL_JOBS": "1",
        "FAKE_OUT": out,
        "FAKE_RC": str(rc),
    }
    run = subprocess.run(
        ["bash", "scripts/formal_verify_container.sh"],
        cwd=ROOT,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert (run.returncode == 0) is passes, run.stdout + run.stderr
