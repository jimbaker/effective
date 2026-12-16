"""Ledger rows as stored, on either engine.

A run's reader (`sqlite_payloads`, `pg_payloads`) returns its canonical rows, `NOT hypothetical`,
so a fork's rows never join the record. A kind's reader (`sqlite_kind`, `pg_kind`) returns the
rows of every run with each row's run and its `hypothetical` mark, for a caller that keeps each
fork's rows to its own lineage. A run's reader returns its rows in append order (`seq`); a kind's
reader returns the canonical rows first, then the hypothetical ones, each group in append order.
Payloads are decoded to dicts, so a reader such as `runview.run_view` sees the same value
whichever engine answered.
"""

import sqlite3
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any

from effective.engines.sqlite import read_json
from effective.sql import bind

if TYPE_CHECKING:
    import psycopg


def sqlite_payloads(conn: sqlite3.Connection, run_id: str) -> tuple[dict[str, Any], ...]:
    """The rows of `run_id`, read as Postgres's `jsonb` keeps them; a store with no ledger table
    has none."""
    try:
        rows = conn.execute(
            *bind(
                t"SELECT payload FROM ledger WHERE workflow_run_id={run_id} AND NOT hypothetical "
                t"ORDER BY seq"
            )
        ).fetchall()
    except sqlite3.OperationalError:
        return ()
    return tuple(read_json(row[0]) for row in rows)


def pg_payloads(conn: psycopg.Connection[Any], run_id: str) -> tuple[dict[str, Any], ...]:
    """The rows of `run_id`; `jsonb` arrives decoded."""
    rows = conn.execute(
        t"SELECT payload FROM ledger WHERE workflow_run_id={run_id} AND NOT hypothetical "
        t"ORDER BY seq"
    ).fetchall()
    return tuple(row[0] for row in rows)


@dataclass(frozen=True)
class StoredRow:
    """One stored ledger row with the run it was written under, and whether a fork wrote it."""

    run_id: str | None
    """The ledger run the row was written under, or `None` for a writer that names none."""
    hypothetical: bool
    row: dict[str, Any]
    recorded_at: datetime
    """When the row was appended, in UTC."""


def sqlite_kind(conn: sqlite3.Connection, kind: str) -> tuple[StoredRow, ...]:
    """Every row of `kind` in the store, of any run, the canonical rows in append order and then
    the hypothetical ones, for a reader that sorts them into lineages itself."""
    try:
        rows = conn.execute(
            *bind(
                t"SELECT workflow_run_id, hypothetical, payload, recorded_at FROM ledger "
                t"WHERE kind={kind} ORDER BY hypothetical, seq"
            )
        ).fetchall()
    except sqlite3.OperationalError:
        return ()
    return tuple(
        StoredRow(run_id, bool(hyp), read_json(payload), datetime.fromtimestamp(at, UTC))
        for run_id, hyp, payload, at in rows
    )


def pg_kind(conn: psycopg.Connection[Any], kind: str) -> tuple[StoredRow, ...]:
    """Every row of `kind` in the database, ordered as `sqlite_kind` orders them."""
    rows = conn.execute(
        t"SELECT workflow_run_id, hypothetical, payload, recorded_at FROM ledger "
        t"WHERE kind={kind} ORDER BY hypothetical, seq"
    ).fetchall()
    return tuple(
        StoredRow(run_id, hyp, payload, at.astimezone(UTC)) for run_id, hyp, payload, at in rows
    )
