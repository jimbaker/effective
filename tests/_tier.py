"""Which tier the running test is in, as its markers say, for helpers that cannot see the test."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass


@dataclass
class Tier:
    odoo: bool = False
    """Whether the running test carries the `odoo` marker."""


RUNNING = Tier()
"""Set for each test, around its setup, call and teardown, by `tests/conftest.py`."""


@contextmanager
def running(*, odoo: bool) -> Iterator[None]:
    """The running test's tier, for as long as the test runs, and no tier after it."""
    RUNNING.odoo = odoo
    try:
        yield
    finally:
        RUNNING.odoo = False
