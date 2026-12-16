"""The migrations of the Postgres tables Effective keeps beside Absurd's, the ledger and the root
scope, and the runner that applies them.

Each migration is a SQL file this package ships, `migrations/NNNN_name.sql`, numbered from 1 with
no gap. The runner applies the ones a database lacks, in order, each in a transaction of its own
that also records it in `effective_migrations`, so a migration that fails leaves the database at
the one before. Two runners on one database take turns on an advisory lock, and the second finds
the work done.

    python -m effective.migrate --database postgresql://...   # or DATABASE_URL

Absurd's own schema is its SQL file's, applied before this (`scripts/setup_absurd.sh`).
"""

import os
import re
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from importlib.resources import files
from typing import Any, Literal, LiteralString, cast

import psycopg
from pydantic import BaseModel

from effective import config as cfg
from effective.cli import command, configurable
from effective.command import Records, Refusal
from effective.command import run as run_command
from effective.postgres import connect

_FILE = re.compile(r"(\d{4})_([a-z0-9_]+)\.sql")

_LOCK = 0x0EFFEC71
"""The advisory lock two runners on one database take turns on."""


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str


def _migrations() -> tuple[Migration, ...]:
    found = []
    for entry in files("effective").joinpath("migrations").iterdir():
        match _FILE.fullmatch(entry.name):
            case None:
                continue
            case matched:
                found.append(Migration(int(matched[1]), matched[2], entry.read_text()))
    return tuple(sorted(found, key=lambda m: m.version))


MIGRATIONS = _migrations()
"""Every migration, oldest first."""


def head() -> int:
    """The version of the newest migration."""
    return MIGRATIONS[-1].version


def applied(conn: psycopg.Connection[Any]) -> int:
    """A database's migration version: the highest version it records, or 0 when it records
    none."""
    present = conn.execute("SELECT to_regclass('effective_migrations')").fetchone()
    if present is None or present[0] is None:
        return 0
    row = conn.execute("SELECT max(version) FROM effective_migrations").fetchone()
    return 0 if row is None or row[0] is None else row[0]


def migrate(dsn: str, *, through: int | None = None) -> list[Migration]:
    """Apply, in order, the migrations the database at `dsn` lacks, through the version `through`
    or the newest; the ones applied, none for a database already there."""
    with connect(dsn, autocommit=True) as conn:
        conn.execute(t"SELECT pg_advisory_lock({_LOCK})")
        try:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS effective_migrations ("
                "version INTEGER PRIMARY KEY, name VARCHAR NOT NULL, "
                "applied_at TIMESTAMPTZ NOT NULL DEFAULT now())"
            )
            at = applied(conn)
            done = []
            for migration in MIGRATIONS:
                if migration.version <= at or (
                    through is not None and migration.version > through
                ):
                    continue
                with conn.transaction():
                    # The package's own file, so a `LiteralString` in all but its type.
                    conn.execute(cast(LiteralString, migration.sql))
                    conn.execute(
                        t"INSERT INTO effective_migrations (version, name) "
                        t"VALUES ({migration.version}, {migration.name})"
                    )
                done.append(migration)
            return done
        finally:
            conn.execute(t"SELECT pg_advisory_unlock({_LOCK})")


class Applied(BaseModel):
    """A migration the runner applied."""

    kind: Literal["migration"] = "migration"
    version: int
    name: str


class Migrating(BaseModel):
    database: str
    """The database's URL; empty for `DATABASE_URL`'s."""


def _migrated(asked: Migrating) -> Records | Refusal:
    dsn = asked.database or os.environ.get("DATABASE_URL", "")
    if not dsn:
        return Refusal("name the database: --database, or DATABASE_URL")
    return Records([Applied(version=m.version, name=m.name) for m in migrate(dsn)])


def main(argv: Sequence[str] | None = None) -> int:
    """`python -m effective.migrate`."""
    migrating = command(cfg.given("database", "", cfg.STR), Migrating, _migrated)
    return run_command(configurable(migrating), sys.argv[1:] if argv is None else argv)


if __name__ == "__main__":
    sys.exit(main())


__all__ = ["MIGRATIONS", "Applied", "Migration", "applied", "head", "main", "migrate"]
