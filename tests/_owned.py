"""What the test helpers open on a test's behalf, closed when the test ends.

A helper that opens a connection, an engine, or a ledger for a test registers it here, and the
`conftest` fixture `_close_what_helpers_opened` closes each after the test, whether or not the
test closed it first: every `close` it calls is idempotent. A resource dropped unclosed holds its
Postgres connection until the collector finalizes it, which free-threaded CPython does later than
the GIL build, so a run of many workers crossed the server's connection limit.
"""

from contextlib import ExitStack
from typing import Protocol


class Closes(Protocol):
    def close(self) -> None: ...


_opened = ExitStack()


def owned[R: Closes](resource: R) -> R:
    """`resource`, to be closed when the current test ends."""
    _opened.callback(resource.close)
    return resource


def close_all() -> None:
    """Close what the current test's helpers opened, newest first. Every close is attempted, and
    an error from one is raised after the rest have run."""
    _opened.close()
