"""A Postgres URL's password stays out of every error a store raises: one psycopg cannot read is
refused without its text, and a location no reader opens is named without its password."""

import traceback

import pytest

from effective.postgres import UnreadableDsn, checked, connect, redacted
from effective.runread import UnreadableLocation, located

pytestmark = pytest.mark.adversarial

CANARY = "CANARY-PASSWORD"
SECRET = "s3cr3t-7f3a"
"""A canary without the word a substring check looks for."""


def _told(raised: BaseException) -> str:
    return "".join(traceback.format_exception(raised))


@pytest.mark.parametrize("opening", [checked, connect], ids=["checked", "connected"])
def test_a_url_psycopg_cannot_read_is_refused_without_its_password(opening):
    with pytest.raises(UnreadableDsn) as refused:
        opening(f"postgresql://u:{CANARY}%XX@localhost:1/db")
    assert CANARY not in _told(refused.value)
    assert refused.value.__context__ is None
    assert "postgresql://localhost:1/db" in str(refused.value)


def test_a_location_no_reader_opens_is_named_without_its_password():
    with pytest.raises(UnreadableLocation) as refused:
        located(f"postgresx://u:{CANARY}@db.example.com/runs")
    assert CANARY not in _told(refused.value)
    assert "postgresx://db.example.com/runs" in str(refused.value)


@pytest.mark.parametrize(
    "dsn",
    [
        f"postgresql://u@localhost:1/db?password={CANARY}%XX",
        f"postgresql://localhost:1/db?password={CANARY}%XX",
    ],
    ids=["beside a user", "alone"],
)
def test_a_password_in_the_query_stays_out_of_the_refusal(dsn):
    with pytest.raises(UnreadableDsn) as refused:
        checked(dsn)
    assert CANARY not in _told(refused.value)


@pytest.mark.parametrize("named", ["password", "%70assword", "PassWord"])
def test_a_query_password_under_any_encoding_stays_out_of_the_refusal(named):
    with pytest.raises(UnreadableDsn) as refused:
        checked(f"postgresql://localhost:1/db?{named}={SECRET}%XX")
    assert SECRET not in _told(refused.value)


def test_a_location_with_a_password_in_its_query_is_named_without_it():
    with pytest.raises(UnreadableLocation) as refused:
        located(f"postgresx://db.example.com/runs?password={CANARY}")
    assert CANARY not in _told(refused.value)


REDACTED = {
    "a password": (
        "postgresql://u:p@h:5432/d?sslmode=require",
        "postgresql://h:5432/d?sslmode=require",
    ),
    "a user alone": ("postgresql://u@h/d", "postgresql://h/d"),
    "no user": ("postgresql://h/d", "postgresql://h/d"),
    "a password in the query": (
        "postgresql://h/d?password=p&sslmode=require",
        "postgresql://h/d?sslmode=require",
    ),
    "a query of shown names": (
        "postgresql://h/d?sslmode=require",
        "postgresql://h/d?sslmode=require",
    ),
    "a SQLite URL with a user": (f"sqlite://u:{SECRET}@h/runs.db", "sqlite://h/runs.db"),
    "a SQLite URL with a password in its query": (
        f"sqlite:///runs.db?mode=ro&%70assword={SECRET}",
        "sqlite:/runs.db?mode=ro",
    ),
    "a keyword string": ("host=h password=p", "a Postgres connection string"),
    "a SQLite URL": ("sqlite:///runs.db?mode=ro", "sqlite:///runs.db?mode=ro"),
    "a SQLite path": ("runs.db", "runs.db"),
}


@pytest.mark.parametrize(("dsn", "shown"), REDACTED.values(), ids=REDACTED)
def test_a_url_is_shown_without_its_password(dsn, shown):
    assert redacted(dsn) == shown


@pytest.mark.parametrize(
    "dsn",
    [
        f"postgresql://u:{CANARY}?x%XX@localhost:1/db",
        f"postgresql://u:{CANARY}#x%XX@localhost:1/db",
        f"postgresql://u:front@{CANARY}@localhost:1/db",
        f"postgresql://u:{CANARY}?x=y@localhost:1/db",
        f"postgresql://u:1234?sslmode={CANARY}%XX@localhost:1/db",
        f"postgresql://u:1234?x={CANARY}@localhost:1/db",
        f"postgresql://u:x/{CANARY}@localhost:1/db",
        f"postgresql://127.0.0.1:{CANARY}\x00@localhost/db",
        f"postgresql://u:{CANARY}\n@localhost:1/db",
        f"postgresql://u:{CANARY}\uff0f@localhost/db",
    ],
    ids=[
        "a question mark in the password",
        "a hash in the password",
        "an unescaped at sign",
        "a question mark and an equals sign in the password",
        "a numeric start and a shown parameter's name in the password",
        "a numeric start in the password",
        "a slash in the password",
        "a NUL in the password",
        "a newline in the password",
        "a character NFKC folds into a slash",
    ],
)
def test_a_password_with_a_url_delimiter_stays_out_of_every_error(dsn):
    with pytest.raises(UnreadableDsn) as refused:
        connect(dsn, connect_timeout=1)
    assert CANARY not in _told(refused.value)
    assert CANARY not in redacted(dsn)


def test_a_connection_string_read_as_a_path_is_named_without_its_password():
    from effective.runread import StoreNotFound, runs

    with pytest.raises(StoreNotFound) as refused:
        runs(f"host=localhost password={CANARY} dbname=db")
    assert CANARY not in _told(refused.value)


@pytest.mark.parametrize(
    "dsn",
    ["postgresql://u:p@localhost:1/db", "postgresql://localhost:1/db?user=name@server"],
    ids=["a user part", "an at sign in a query's value"],
)
def test_a_url_whose_user_part_is_plain_is_read(dsn):
    assert checked(dsn) == dsn


@pytest.mark.parametrize(
    "location",
    [f"sqlite:///missing.db?password=front@{CANARY}", f"postgresql://h/d?password=front@{CANARY}"],
    ids=["a SQLite URL", "a Postgres URL"],
)
def test_a_query_password_holding_an_at_sign_stays_out_of_the_name(location):
    assert CANARY not in redacted(location)


def test_an_unreadable_url_with_a_query_password_holding_an_at_sign_is_refused_without_it():
    with pytest.raises(UnreadableDsn) as refused:
        checked(f"postgresql://localhost/db?password=front@{CANARY}%XX")
    assert CANARY not in _told(refused.value)


FOLDED = f"postgresql://u:{CANARY}\uff0f@localhost/db"
"""A URL `urlsplit` refuses with an error that quotes its netloc, password and all."""


@pytest.mark.parametrize(
    "store",
    [
        FOLDED,
        f"sqlite://u:{CANARY}@host/runs.db",
        f"sqlite:///runs.db?password={CANARY}",
    ],
    ids=["a URL urlsplit refuses", "a SQLite URL with a user part", "a SQLite URL with a query"],
)
@pytest.mark.parametrize(
    ("opening", "refusal"),
    [
        ("engine", "a store URL urlsplit cannot read|a SQLite URL names a file path"),
        ("reader", "urlsplit cannot read it|a SQLite URL names a file path"),
    ],
)
def test_a_store_no_engine_or_reader_opens_is_refused_without_its_password(
    opening, refusal, store
):
    from effective import engines
    from effective.runread import runs

    opened = {"engine": engines.open, "reader": runs}[opening]
    with pytest.raises(ValueError, match=refusal) as refused:
        opened(store)
    assert CANARY not in _told(refused.value)
