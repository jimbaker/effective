"""A database of the test server's with nothing in it, for a test that sets one up from zero."""

import os
from collections.abc import Iterator
from contextlib import contextmanager
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import psycopg
import pytest
from _durable import pg_ready


def named(dsn: str, dbname: str) -> str:
    """`dsn` pointed at the database `dbname` on the same server."""
    return urlunsplit(urlsplit(dsn)._replace(path=f"/{dbname}"))


@contextmanager
def empty_database(prefix: str) -> Iterator[str]:
    """The URL of a new, empty database on the server `DATABASE_URL` names, dropped after; the
    test is skipped where no Postgres is up, as every Postgres test is."""
    if not pg_ready():
        pytest.skip("needs Postgres (just pgt-up)")
    base = os.environ["DATABASE_URL"]
    name = f"{prefix}_{uuid4().hex[:12]}"
    with psycopg.connect(named(base, "postgres"), autocommit=True) as admin:
        admin.execute(t"CREATE DATABASE {name:i} TEMPLATE template0")
    try:
        yield named(base, name)
    finally:
        with psycopg.connect(named(base, "postgres"), autocommit=True) as admin:
            admin.execute(t"DROP DATABASE IF EXISTS {name:i} WITH (FORCE)")
