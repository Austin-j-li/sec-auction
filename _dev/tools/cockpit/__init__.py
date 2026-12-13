"""Shared SQLite reads for a cockpit that may not have a workspace database yet."""

import sqlite3


def query_rows(conn: sqlite3.Connection | None, query: str, params=()) -> list[sqlite3.Row]:
    if conn is None:
        return []
    try:
        return conn.execute(query, params).fetchall()
    except sqlite3.OperationalError as exc:
        if str(exc).startswith("no such table:"):
            return []
        raise
