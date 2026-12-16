"""`effective.lint` run from a tree built on effective rather than from effective's checkout.

Its own file lists name effective's files relative to its checkout, so a tree elsewhere takes its
role sets from its own `[tool.effective.lint]`, which must name them, and a check over every
minted key reads effective's package beside the tree's sources.
"""

import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = [pytest.mark.coding, pytest.mark.spine]

PYPROJECT = """\
[tool.effective.lint]
key_registry_srcs = ["src/app"]
workflow_role_srcs = ["src/app/flow.py"]
layer_role_srcs = []
"""

UNNAMED = """\
[tool.effective.lint]
key_registry_srcs = ["src/app"]
"""

FLOW = """\
from effective.api import step


def flow(n):
    return (yield from step("visit", n))
"""

DRIFTS = """\
import random

from effective.api import step


def flow(n):
    return (yield from step("visit", n + random.random()))
"""

MINTS = """\
from effective.keys import Index, compose_key


def visit(n):
    return compose_key(t"visit:{Index(n)}")
"""

DECLARES = """\
from effective.keys import AuthorityTag, Index, compose_key

MINE = AuthorityTag("mine")


def mine(n):
    return compose_key(t"{MINE}:{Index(n)}")
"""


def _tree(tmp_path: Path, source: str, flow: str = FLOW, pyproject: str = PYPROJECT) -> Path:
    (tmp_path / ".git").mkdir()
    (tmp_path / "pyproject.toml").write_text(pyproject)
    (tmp_path / "src" / "app").mkdir(parents=True)
    (tmp_path / "src" / "app" / "mints.py").write_text(source)
    (tmp_path / "src" / "app" / "flow.py").write_text(flow)
    return tmp_path


def _lint(tree: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-m", "effective.lint", *args],
        cwd=tree,
        capture_output=True,
        text=True,
    )


@pytest.mark.parametrize(
    "args",
    [(), ("--layers",), ("--key-registry",), ("--authority-tags", "src")],
)
def test_a_tree_built_on_effective_passes_the_gates(tmp_path, args):
    done = _lint(_tree(tmp_path, MINTS), *args)
    assert done.returncode == 0, done.stdout + done.stderr


def test_the_trees_configured_workflow_file_is_held_to_the_determinism_boundary(tmp_path):
    done = _lint(_tree(tmp_path, MINTS, flow=DRIFTS))
    assert done.returncode == 1
    assert "[no-nondeterminism]" in done.stdout


@pytest.mark.parametrize("args", [(), ("--layers",)])
def test_a_tree_that_names_no_role_set_is_refused_rather_than_linting_nothing(tmp_path, args):
    done = _lint(_tree(tmp_path, MINTS, pyproject=UNNAMED), *args)
    assert done.returncode == 2
    assert "[] if none" in done.stdout


def test_the_trees_key_map_holds_effectives_shapes_and_its_own(tmp_path):
    tree = _tree(tmp_path, MINTS)
    assert _lint(tree, "--key-registry").returncode == 0
    registry = (tree / "build" / "key-registry.json").read_text()
    assert '"visit"' in registry
    assert '"govern"' in registry


def test_a_tree_declaring_an_authority_tag_is_refused(tmp_path):
    """Only effective's `RESERVED_AUTHORITY_TAGS` can fence a tag, so a tree's own declaration
    is one an author-supplied await name could park on."""
    done = _lint(_tree(tmp_path, DECLARES), "--authority-tags", "src")
    assert done.returncode == 1
    assert "[unreserved-authority-tag] namespace 'mine:'" in done.stdout
