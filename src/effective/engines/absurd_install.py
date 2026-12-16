"""Absurd's schema installed on a Postgres database, from the copy this package vendors.

The schema is `absurd_schema/absurd.sql`, at the release `absurd_schema/PIN.txt` pins, with a
migration for each release step after the first this package shipped (`{from}-{to}.sql`).
`absurd.sql` creates its functions with a bare `create function`, so it applies to a database
without the schema only; a database with an earlier release takes the migrations, one release at a
time, until it reaches the pinned one. Each file is checked against the digest the pin records
before it is applied, and two installers on one database take turns on an advisory lock, so the
second finds the work done.

`effective store init --store postgresql://...` installs the schema, creates the queue, and applies
Effective's own tables (`effective.migrate`). `engines.open` refuses a database that lacks the
schema at the pinned release or the tables (`StoreNotSetUp`); the operating verbs refuse one that
also lacks the queue they name.
"""

import hashlib
import posixpath
import re
from functools import cache
from importlib.resources import files
from typing import Any, Literal, LiteralString, cast

import psycopg

from effective.migrate import applied, head, migrate
from effective.postgres import connect, redacted

SCHEMA = files("effective.engines").joinpath("absurd_schema")
"""The vendored schema: `absurd.sql`, its migrations, and the pin that records their digests."""

_LOCK = 0x0AB5E7D
"""The advisory lock two installers on one database take turns on."""

_MIGRATION = re.compile(r"(\d+\.\d+\.\d+)-(\d+\.\d+\.\d+)\.sql")
"""A migration's file name: the release it starts from, and the one it leads to."""

_DIGEST = re.compile(r"^(\S+)\.sha256\s+([0-9a-f]{64})$", re.M)


@cache
def pinned() -> str:
    """The Absurd release the vendored schema is: `tag` in `PIN.txt`."""
    found = re.search(r"^tag: (\S+)$", SCHEMA.joinpath("PIN.txt").read_text(), re.M)
    assert found is not None, "PIN.txt names the vendored release's tag"
    return found[1]


@cache
def _digests() -> dict[str, str]:
    return dict(_DIGEST.findall(SCHEMA.joinpath("PIN.txt").read_text()))


def _vendored(name: str) -> str:
    """The vendored file `name`, once its digest matches the one `PIN.txt` records for it."""
    text = SCHEMA.joinpath(name).read_bytes()
    if hashlib.sha256(text).hexdigest() != _digests().get(name):
        raise NotAsPinned(name)
    return text.decode()


def version(conn: psycopg.Connection[Any]) -> str | None:
    """The Absurd release a database's schema is, or `None` when it has none."""
    present = conn.execute("SELECT to_regprocedure('absurd.get_schema_version()')").fetchone()
    if present is None or present[0] is None:
        return None
    row = conn.execute("SELECT absurd.get_schema_version()").fetchone()
    return None if row is None else row[0]


def install(conn: psycopg.Connection[Any]) -> list[str]:
    """Bring the database `conn` reaches, in autocommit, to the pinned release: install the
    schema where there is none, or apply the migrations from the release it has. The releases it
    passed through, newest last; none when it was already there. Raises `NoMigration` for a
    release no vendored migration starts from."""
    conn.execute(t"SELECT pg_advisory_lock({_LOCK})")
    try:
        have, steps = version(conn), list[str]()
        if have is None:
            _apply(conn, "absurd.sql", reaching=pinned())
            steps.append(pinned())
            return steps
        passed = {have}
        while have != pinned():
            name, to = _step_from(have)
            if to in passed:
                raise NoMigration(have, pinned())
            passed.add(to)
            _apply(conn, posixpath.join("migrations", name), reaching=to)
            have = to
            steps.append(have)
        return steps
    finally:
        conn.execute(t"SELECT pg_advisory_unlock({_LOCK})")


def _step_from(release: str) -> tuple[str, str]:
    """The vendored migration from `release`, and the release it leads to: the one file named
    `{release}-{to}.sql`."""
    steps = [
        (m.name, found[2])
        for m in SCHEMA.joinpath("migrations").iterdir()
        if (found := _MIGRATION.fullmatch(m.name)) is not None and found[1] == release
    ]
    match steps:
        case [step]:
            return step
        case _:
            raise NoMigration(release, pinned())


def _apply(conn: psycopg.Connection[Any], name: str, *, reaching: str) -> None:
    """Apply the vendored file `name` in one transaction, which commits only when the database's
    schema is then at the release `reaching`."""
    with conn.transaction():
        # The package's own file, checked against its pin: a `LiteralString` in all but its type.
        conn.execute(cast(LiteralString, _vendored(name)))
        if (reached := version(conn)) != reaching:
            raise StepMissed(name, reaching, reached)


def has_queue(conn: psycopg.Connection[Any], queue: str) -> bool:
    """Whether the database's Absurd schema has the queue `queue`."""
    row = conn.execute(
        t"SELECT count(*) FROM absurd.list_queues() WHERE queue_name = {queue}"
    ).fetchone()
    return row is not None and row[0] == 1


def create_queue(conn: psycopg.Connection[Any], queue: str) -> None:
    """Create the queue `queue` unless the database has it. Absurd's own `create_queue` refuses a
    queue made in another storage mode than the unpartitioned one it asks for, so a partitioned
    queue is left as it is here."""
    if not has_queue(conn, queue):
        conn.execute(t"SELECT absurd.create_queue({queue})")


class NotAsPinned(RuntimeError):
    """A vendored schema file whose digest is not the one `PIN.txt` records for it."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name

    def __str__(self) -> str:
        return f"the vendored {self.name} is not the file PIN.txt records; reinstall effective"


class StepMissed(RuntimeError):
    """A vendored file that, once applied, left the schema at another release than its name
    says; its transaction is rolled back."""

    def __init__(self, name: str, wanted: str, reached: str | None) -> None:
        super().__init__(name, wanted, reached)
        self.name, self.wanted, self.reached = name, wanted, reached

    def __str__(self) -> str:
        return (
            f"the vendored {self.name} left Absurd's schema at {self.reached}, not "
            f"{self.wanted}, so it was rolled back; reinstall effective"
        )


class NoMigration(RuntimeError):
    """A database's Absurd release that no vendored migration starts from."""

    def __init__(self, release: str, wanted: str) -> None:
        super().__init__(release, wanted)
        self.release, self.wanted = release, wanted

    def __str__(self) -> str:
        return (
            f"the database's Absurd schema is {self.release}, and no vendored migration leads "
            f"from it to {self.wanted}"
        )


def set_up(dsn: str, queue: str) -> str:
    """Set the database at `dsn` up for this release: Absurd's schema at the pinned release, the
    queue `queue`, and Effective's own tables (`effective.migrate`). Running it again changes
    nothing. The Absurd release the database is at."""
    with connect(dsn, autocommit=True) as conn:
        install(conn)
        create_queue(conn, queue)
    migrate(dsn)
    return pinned()


type Lacking = Literal["schema", "release", "queue", "tables"]
"""What a store lacks for an engine to work it: Absurd's schema, the pinned release of it, the
queue, or Effective's tables at this release."""


def missing(dsn: str, queue: str | None) -> Lacking | None:
    """What the database at `dsn` lacks at this release, the queue `queue` among it unless that
    is `None`; or `None` when it lacks nothing."""
    with connect(dsn, autocommit=True) as conn:
        return lacks(conn, queue)


def lacks(conn: psycopg.Connection[Any], queue: str | None) -> Lacking | None:
    """What the database `conn` reaches lacks at this release: Absurd's schema at the pinned
    release, the queue `queue` unless it is `None`, or Effective's tables; `None` when nothing."""
    match version(conn):
        case None:
            return "schema"
        case release if release != pinned():
            return "release"
        case _:
            pass
    if queue is not None and not has_queue(conn, queue):
        return "queue"
    if applied(conn) < head():
        return "tables"
    return None


class StoreNotSetUp(RuntimeError):
    """A Postgres store an engine cannot work, for what it lacks: `effective store init` sets it
    up."""

    def __init__(self, dsn: str, queue: str, lacking: Lacking) -> None:
        super().__init__(redacted(dsn), queue, lacking)
        self.shown, self.queue, self.lacking = redacted(dsn), queue, lacking

    def __str__(self) -> str:
        match self.lacking:
            case "schema":
                lacks = "Absurd's schema"
            case "release":
                lacks = f"Absurd's schema at {pinned()}"
            case "queue":
                lacks = f"the queue {self.queue}"
            case "tables":
                lacks = "Effective's tables at this release"
        return (
            f"the store {self.shown} lacks {lacks}: set it up with "
            f"`effective store init --store URL --queue {self.queue}`"
        )
