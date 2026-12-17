"""A run's ledger rows read back canonical: a fork's rows under the same run id stay fenced off."""

import uuid
from contextlib import closing
from datetime import UTC, datetime, timedelta

import psycopg
import pytest
from _durable import DSN, pg_ready

from effective.engines.sqlite import SqliteLedger
from effective.keys import Segment, compose_key
from effective.ledger import PostgresLedger
from effective.ledgerread import pg_kind, pg_payloads, sqlite_kind, sqlite_payloads
from effective.ops import LedgerRow


def _row(kind: str, run_id: str) -> LedgerRow:
    return LedgerRow(event_id=compose_key(t"entry:{Segment(kind)},{Segment(run_id)}"), kind=kind)


def test_sqlite_reads_the_canonical_rows_in_append_order(sqlite_app):
    app = sqlite_app()
    run_id = "r1"
    for kind, hypothetical in (("first", False), ("forked", True), ("second", False)):
        ledger = SqliteLedger(app.conn, run_id, app.write_lock, hypothetical=hypothetical)
        ledger.append(_row(kind, run_id))
    assert [row["kind"] for row in sqlite_payloads(app.conn, run_id)] == ["first", "second"]


def test_sqlite_reads_no_rows_from_a_store_with_no_ledger(tmp_path):
    import sqlite3

    with closing(sqlite3.connect(tmp_path / "empty.db")) as conn:
        assert sqlite_payloads(conn, "r1") == ()


@pytest.mark.skipif(not pg_ready(), reason="needs the test Postgres (just pgt-up)")
def test_postgres_reads_the_canonical_rows_in_append_order():
    run_id = str(uuid.uuid4())
    for kind, hypothetical in (("first", False), ("forked", True), ("second", False)):
        ledger = PostgresLedger(DSN, workflow_run_id=run_id, hypothetical=hypothetical)
        ledger.append(_row(kind, run_id))
        ledger.close()
    with psycopg.connect(DSN) as conn:
        assert [row["kind"] for row in pg_payloads(conn, run_id)] == ["first", "second"]


def _awkward(run_id: str) -> LedgerRow:
    return LedgerRow(
        event_id=compose_key(t"entry:awkward,{Segment(run_id)}"),
        kind="awkward",
        zz={"b": 1, "a": -0.0},
        n=1e16,
    )


@pytest.mark.skipif(not pg_ready(), reason="needs the test Postgres (just pgt-up)")
def test_either_ledger_hands_an_append_back_as_handed_and_reads_it_as_jsonb_keeps_it(sqlite_app):
    """The append returns the row as it was handed, and a reader of the run's rows, a second
    append of the same id and a lookup by id get what Postgres's `jsonb` keeps, on either
    engine."""
    app, run_id = sqlite_app(), str(uuid.uuid4())
    sqlite_ledger = SqliteLedger(app.conn, run_id, app.write_lock)
    postgres_ledger = PostgresLedger(DSN, workflow_run_id=run_id)
    try:
        ledgers = (sqlite_ledger, postgres_ledger)
        handed = [repr(ledger.append(_awkward(run_id))) for ledger in ledgers]
        again = [repr(ledger.append(_awkward(run_id))) for ledger in ledgers]
        looked_up = [repr(ledger.read(_awkward(run_id).event_id)) for ledger in ledgers]
        with psycopg.connect(DSN) as conn:
            read = [repr(sqlite_payloads(app.conn, run_id)), repr(pg_payloads(conn, run_id))]
    finally:
        postgres_ledger.close()
    assert handed == [repr(_awkward(run_id).model_dump(mode="json"))] * 2
    assert read[0] == read[1]
    assert "-0.0" not in read[0]
    assert again[0] == again[1] == looked_up[0] == looked_up[1]
    assert "-0.0" not in again[0]


@pytest.mark.skipif(not pg_ready(), reason="needs the test Postgres (just pgt-up)")
def test_either_ledger_reads_a_kind_with_the_time_each_row_was_recorded(sqlite_app):
    """A row read by kind carries when it was appended, as an aware UTC time, on either engine."""
    app, run_id = sqlite_app(), str(uuid.uuid4())
    before = datetime.now(UTC)
    SqliteLedger(app.conn, run_id, app.write_lock).append(_row("timed", run_id))
    postgres_ledger = PostgresLedger(DSN, workflow_run_id=run_id)
    try:
        postgres_ledger.append(_row("timed", run_id))
    finally:
        postgres_ledger.close()
    with psycopg.connect(DSN) as conn:
        conn.execute("SET TIME ZONE 'America/Denver'")
        read = [sqlite_kind(app.conn, "timed"), pg_kind(conn, "timed")]
    after = datetime.now(UTC)
    for rows in read:
        (row,) = [row for row in rows if row.run_id == run_id]
        assert row.recorded_at.utcoffset() == timedelta(0)
        assert before <= row.recorded_at <= after
