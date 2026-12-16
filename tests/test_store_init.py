"""`effective store init` on Postgres: a database set up from zero for this release, and the
refusal an engine gives a database that lacks a part of it."""

import hashlib
import io
import json
import threading
from collections.abc import Callable, Iterator

import psycopg
import pytest
from _databases import empty_database

from effective import engines, migrate, nouns
from effective.engines import absurd_install
from effective.engines.absurd_install import StoreNotSetUp


@pytest.fixture
def empty() -> Iterator[str]:
    with empty_database("store_init") as dsn:
        yield dsn


def effective(capsys, monkeypatch, *argv: str) -> tuple[int, list[dict], str]:
    """`effective ARGV`'s exit code, its records, and its standard error."""
    monkeypatch.setattr("sys.stdin", io.StringIO(""))
    code = nouns.main([*argv, "--format", "jsonl"])
    out, err = capsys.readouterr()
    return code, [json.loads(line) for line in out.splitlines() if line], err


def _state(dsn: str) -> tuple[str | None, list[str], int]:
    """The database's Absurd release, its queues, and its migration version."""
    with psycopg.connect(dsn, autocommit=True) as conn:
        queues = [q for (q,) in conn.execute("SELECT queue_name FROM absurd.list_queues()")]
        return absurd_install.version(conn), sorted(queues), migrate.applied(conn)


@pytest.mark.spine
def test_store_init_sets_an_empty_database_up_and_a_second_run_changes_nothing(
    empty, capsys, monkeypatch
):
    code, (record,), _ = effective(capsys, monkeypatch, "store", "init", "--store", empty)
    assert code == 0
    assert (record["absurd"], record["queue"]) == (absurd_install.pinned(), "default")
    assert "effective@" not in record["store"]  # named without its user and password
    set_up = _state(empty)
    assert set_up == (absurd_install.pinned(), ["default"], migrate.head())

    code, (again,), _ = effective(capsys, monkeypatch, "store", "init", "--store", empty)
    assert (code, again) == (0, record)
    assert _state(empty) == set_up
    with psycopg.connect(empty, autocommit=True) as conn:
        assert absurd_install.install(conn) == []
    engines.open(empty).close()


def test_installers_at_once_install_the_schema_once(empty):
    """Several connections set one empty database up at once; they take turns, so the first
    installs the schema, the others find it installed, and none fails on a half-made schema."""
    passed: list[list[str]] = []
    failures: list[BaseException] = []
    start = threading.Barrier(4)

    def installer():
        try:
            with psycopg.connect(empty, autocommit=True) as conn:
                start.wait()
                passed.append(absurd_install.install(conn))
        except BaseException as failure:  # reported by the assertion below
            failures.append(failure)

    threads = [threading.Thread(target=installer) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert failures == []
    assert sorted(passed) == [[], [], [], [absurd_install.pinned()]]


def _schema_only(dsn: str) -> None:
    with psycopg.connect(dsn, autocommit=True) as conn:
        absurd_install.install(conn)


def _queue_too(dsn: str) -> None:
    with psycopg.connect(dsn, autocommit=True) as conn:
        absurd_install.install(conn)
        absurd_install.create_queue(conn, "default")


@pytest.mark.parametrize(
    ("prepared", "queue", "lacking"),
    [
        (lambda dsn: None, "default", "schema"),
        (_schema_only, "default", "queue"),
        (_queue_too, "default", "tables"),
        (lambda dsn: absurd_install.set_up(dsn, "default"), "other", "queue"),
    ],
    ids=["empty", "no queue", "no tables", "another queue"],
)
def test_an_engine_refuses_a_store_that_lacks_a_part_and_names_store_init(
    empty, capsys, monkeypatch, prepared, queue, lacking
):
    prepared(empty)
    if lacking != "queue":  # a queue is the engine's caller's to create
        with pytest.raises(StoreNotSetUp) as refused:
            engines.open(empty, queue=queue)
        assert refused.value.lacking == lacking
    for verb in (["run", "list"], ["event", "send", "reviewed"]):
        code, records, err = effective(
            capsys, monkeypatch, *verb, "--store", empty, "--queue", queue
        )
        assert (code, records) == (2, [])
        assert "store init" in err


def test_a_vendored_file_unlike_its_pin_is_refused_before_it_is_applied(
    empty, capsys, monkeypatch
):
    monkeypatch.setattr(absurd_install, "_digests", lambda: {})
    code, records, err = effective(capsys, monkeypatch, "store", "init", "--store", empty)
    assert (code, records) == (2, [])
    assert "PIN.txt" in err
    assert _state_or_none(empty) is None


def _state_or_none(dsn: str) -> str | None:
    with psycopg.connect(dsn, autocommit=True) as conn:
        return absurd_install.version(conn)


def test_a_release_no_vendored_migration_starts_from_is_refused():
    with pytest.raises(absurd_install.NoMigration):
        absurd_install._step_from("0.3.0")


def test_store_init_keeps_a_queue_the_database_made_partitioned(empty, capsys, monkeypatch):
    absurd_install.set_up(empty, "default")
    with psycopg.connect(empty, autocommit=True) as conn:
        conn.execute("SELECT absurd.create_queue('sharded', 'partitioned')")
    code, (record,), _ = effective(
        capsys, monkeypatch, "store", "init", "--store", empty, "--queue", "sharded"
    )
    assert (code, record["queue"]) == (0, "sharded")


@pytest.fixture
def at_a_later_pin(tmp_path, monkeypatch, empty) -> Callable[[str, str], None]:
    """A database at the vendored release, and a package that pins a later one and vendors the
    migration `name` holding `sql` toward it, digests matching."""
    absurd_install.set_up(empty, "default")
    have = absurd_install.pinned()
    monkeypatch.setattr(absurd_install, "pinned", lambda: "99.0.0")
    monkeypatch.setattr(absurd_install, "SCHEMA", tmp_path)
    (tmp_path / "migrations").mkdir()

    digests: dict[str, str] = {}
    monkeypatch.setattr(absurd_install, "_digests", lambda: digests)

    def vendored(name: str, sql: str) -> None:
        path = tmp_path / "migrations" / name.format(have=have)
        path.write_text(sql.format(have=have))
        digests[f"migrations/{path.name}"] = hashlib.sha256(path.read_bytes()).hexdigest()

    return vendored


def reports(release: str) -> str:
    """A migration's SQL that leaves the schema reporting `release`."""
    return (
        "CREATE OR REPLACE FUNCTION absurd.get_schema_version() RETURNS text "
        "LANGUAGE sql AS $$ SELECT '" + release + "' $$"
    )


@pytest.mark.adversarial
def test_migrations_that_lead_back_to_a_release_passed_are_refused(empty, at_a_later_pin):
    at_a_later_pin("{have}-98.0.0.sql", reports("98.0.0"))
    at_a_later_pin("98.0.0-{have}.sql", reports("{have}"))
    with (
        psycopg.connect(empty, autocommit=True) as conn,
        pytest.raises(absurd_install.NoMigration),
    ):
        absurd_install.install(conn)


@pytest.mark.adversarial
@pytest.mark.parametrize(
    ("name", "sql", "refused"),
    [
        ("{have}-99.0.0.sql", "SELECT 1", absurd_install.StepMissed),
        ("{have}-{have}.sql", "SELECT 1", absurd_install.NoMigration),
        ("{have}-later.sql", "SELECT 1", absurd_install.NoMigration),
    ],
    ids=["leaves the release as it was", "to its own release", "to no release"],
)
def test_a_migration_that_does_not_reach_the_release_its_name_says_is_refused(
    empty, at_a_later_pin, name, sql, refused
):
    at_a_later_pin(name, sql)
    with psycopg.connect(empty, autocommit=True) as conn:
        before = absurd_install.version(conn)
        with pytest.raises(refused):
            absurd_install.install(conn)
        assert absurd_install.version(conn) == before
