"""Hur länge samma sorts jobb har tagit på varje dator. Underlag för valet av dator.

Sparar sort, dator och sekunder. Inget om vem som körde.
"""

import sqlite3
import statistics
import time

SPARADE = 5

_SCHEMA = """
CREATE TABLE IF NOT EXISTS kortid (
    sort TEXT NOT NULL,
    dator TEXT NOT NULL,
    sekunder REAL NOT NULL,
    slut REAL NOT NULL
);
"""


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA)


def spara(conn: sqlite3.Connection, sort: str | None, dator: str, sekunder: float) -> None:
    """Behåller de senaste körningarna av sorten på datorn."""
    if not sort:
        return
    conn.execute("INSERT INTO kortid (sort, dator, sekunder, slut) VALUES (?, ?, ?, ?)",
                 (sort, dator, sekunder, time.time()))
    conn.execute(
        "DELETE FROM kortid WHERE sort = ? AND dator = ? AND rowid NOT IN ("
        "SELECT rowid FROM kortid WHERE sort = ? AND dator = ? ORDER BY slut DESC LIMIT ?)",
        (sort, dator, sort, dator, SPARADE),
    )


def medianer(conn: sqlite3.Connection, sort: str | None) -> dict[str, float]:
    """{dator: median i sekunder} för sorten."""
    tider: dict[str, list[float]] = {}
    if sort:
        for rad in conn.execute("SELECT dator, sekunder FROM kortid WHERE sort = ?", (sort,)):
            tider.setdefault(rad["dator"], []).append(rad["sekunder"])
    return {dator: statistics.median(t) for dator, t in tider.items()}
