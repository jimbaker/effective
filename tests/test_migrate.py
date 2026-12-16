"""The ledger's schema, migrated by `effective.migrate` from the SQL files the package ships."""

import os
import threading
from collections.abc import Iterator
from urllib.parse import urlsplit, urlunsplit
from uuid import uuid4

import psycopg
import pytest
from _durable import pg_ready

from effective import migrate


def _named(dsn: str, dbname: str) -> str:
    return urlunsplit(urlsplit(dsn)._replace(path=f"/{dbname}"))


@pytest.fixture
def empty() -> Iterator[str]:
    """A database of the test server's with nothing in it, dropped after the test."""
    if not pg_ready():
        pytest.skip("needs Postgres (just pgt-up)")
    base = os.environ["DATABASE_URL"]
    name = f"migrate_{uuid4().hex[:12]}"
    with psycopg.connect(_named(base, "postgres"), autocommit=True) as admin:
        admin.execute(t"CREATE DATABASE {name:i} TEMPLATE template0")
    try:
        yield _named(base, name)
    finally:
        with psycopg.connect(_named(base, "postgres"), autocommit=True) as admin:
            admin.execute(t"DROP DATABASE IF EXISTS {name:i} WITH (FORCE)")


def _tables(dsn: str) -> set[str]:
    with psycopg.connect(dsn) as conn:
        rows = conn.execute("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        return {name for (name,) in rows}


def _at(dsn: str) -> int:
    with psycopg.connect(dsn) as conn:
        return migrate.applied(conn)


def test_the_migrations_are_numbered_from_one_without_a_gap():
    assert [m.version for m in migrate.MIGRATIONS] == list(range(1, len(migrate.MIGRATIONS) + 1))
    assert migrate.head() == migrate.MIGRATIONS[-1].version


def test_an_empty_database_migrates_to_the_head(empty):
    assert _at(empty) == 0
    done = migrate.migrate(empty)
    assert [m.version for m in done] == [m.version for m in migrate.MIGRATIONS]
    assert _at(empty) == migrate.head()
    assert {"ledger", "root_scope", "effective_migrations"} <= _tables(empty)


def test_a_database_at_the_head_applies_nothing(empty):
    migrate.migrate(empty)
    assert migrate.migrate(empty) == []
    assert _at(empty) == migrate.head()


def test_a_database_partway_takes_the_rest_in_order(empty):
    assert [m.version for m in migrate.migrate(empty, through=2)] == [1, 2]
    assert _at(empty) == 2
    assert [m.version for m in migrate.migrate(empty)] == list(range(3, migrate.head() + 1))


def test_two_runners_at_once_apply_each_migration_once(empty):
    applied: list[list[migrate.Migration]] = []
    failures: list[BaseException] = []

    def runner():
        try:
            applied.append(migrate.migrate(empty))
        except BaseException as failure:  # reported by the assertion below
            failures.append(failure)

    threads = [threading.Thread(target=runner) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert failures == []
    assert sorted(m.version for done in applied for m in done) == [
        m.version for m in migrate.MIGRATIONS
    ]


def test_the_ledger_it_makes_is_append_only(empty):
    migrate.migrate(empty)
    with psycopg.connect(empty) as conn:
        conn.execute("INSERT INTO ledger (event_id, kind, payload) VALUES ('e', 'k', '{}'::jsonb)")
        conn.commit()
        with pytest.raises(psycopg.errors.RaiseException, match="append-only"):
            conn.execute("UPDATE ledger SET kind = 'other'")


def test_the_command_migrates_the_database_it_names(empty):
    assert migrate.main(["--database", empty]) == 0
    assert _at(empty) == migrate.head()
