"""The markers `pyproject.toml` registers are the roles and tiers `tests/conftest.py` knows."""

import tomllib
from pathlib import Path

from conftest import ROLES, TIERS


def test_the_registered_markers_are_the_roles_and_tiers():
    pyproject = tomllib.loads((Path(__file__).parent.parent / "pyproject.toml").read_text())
    markers = pyproject["tool"]["pytest"]["ini_options"]["markers"]
    assert {line.split(":", 1)[0].strip() for line in markers} == {*ROLES, *TIERS}
