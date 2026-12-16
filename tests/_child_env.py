"""What a test hands a child process that runs another Python."""

import os
from collections.abc import Mapping


def for_a_gil_build(env: Mapping[str, str] | None = None) -> dict[str, str]:
    """`env`, or this process's environment, without `PYTHON_GIL`: the free-threaded run sets it
    to 0, and a GIL build of Python refuses to start with it, as the project's own interpreter,
    which `uv build` and the formal scripts run, is."""
    return {name: value for name, value in (env or os.environ).items() if name != "PYTHON_GIL"}
