"""The `deep-research` command, installed from effective's built wheel into a fresh environment
with uv, researches offline in Kestrel; the wheel carries no other example.

The environment takes the locked versions of the core and the `research` extra
(`uv export --frozen`), then the wheel itself, so the run resolves nothing the lock does not
hold. It reads the package index for whatever uv's cache lacks."""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from _child_env import for_a_gil_build

ROOT = Path(__file__).resolve().parent.parent

pytestmark = [
    pytest.mark.journey,
    pytest.mark.skipif(shutil.which("uv") is None, reason="needs uv"),
]


def uv(*args: str | Path, env: Path | None = None) -> None:
    extra = {} if env is None else {"VIRTUAL_ENV": str(env)}
    subprocess.run(
        ["uv", *map(str, args)],
        cwd=ROOT,
        check=True,
        capture_output=True,
        env={**for_a_gil_build(), **extra},
    )


@pytest.fixture(scope="module")
def installed(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A fresh environment holding the built wheel and its `research` extra."""
    root = tmp_path_factory.mktemp("installed")
    uv("build", "--wheel", "--quiet", "-o", root / "dist")
    uv("export", "--quiet", "--frozen", "--no-dev", "--extra", "research", "--no-emit-project",
       "--no-hashes", "-o", root / "locked.txt")  # fmt: skip
    uv("venv", "--quiet", "--python", sys.executable, root / "env")
    uv("pip", "install", "--quiet", "-r", root / "locked.txt", env=root / "env")
    (wheel,) = (root / "dist").glob("*.whl")
    uv("pip", "install", "--quiet", "--no-deps", wheel, env=root / "env")
    return root / "env"


def test_the_installed_command_researches_kestrel_offline(installed: Path, tmp_path: Path):
    (kestrel,) = installed.glob("lib/*/site-packages/examples/deep_research/deploy/kestrel.yaml")
    command = installed / "bin" / "deep-research"
    asking = ["Kestrel probe", "launch=the year the Kestrel probe launched"]
    ran = subprocess.run(
        [command, "research", *asking, "--format", "json"],
        cwd=tmp_path,
        env={**os.environ, "RESEARCH_CONFIG": str(kestrel)},
        check=True,
        capture_output=True,
        text=True,
    )
    assert json.loads(ran.stdout)["cells"]["launch"]["value"] == "2031"


@pytest.mark.parametrize(("module", "found"), [("deep_research", True), ("agentfirm", False)])
def test_the_wheel_carries_the_deep_research_example_alone(
    installed: Path, tmp_path: Path, module: str, found: bool
):
    probe = f"import importlib.util as u; print(u.find_spec('examples.{module}') is not None)"
    ran = subprocess.run(
        [installed / "bin" / "python", "-c", probe],
        cwd=tmp_path,
        check=True,
        capture_output=True,
        text=True,
    )
    assert ran.stdout.strip() == str(found)
