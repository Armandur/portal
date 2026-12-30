"""Räknar anropen till de gamla adresserna, så vi vet när de kan tas bort.

Räknas per dag, metod, adressmönster och klientens uppgivna namn. Namnet är
huvudet `X-Klient`, annars programnamnet först i `User-Agent` utan version.
Inga IP-adresser och inga hela User-Agent-strängar sparas.

Räknaren ligger i minnet och skrivs till databasen av en egen tråd.
`/api/ollama/active` passeras av varje modellanrop, så ett anrop får aldrig
kosta en skrivning.
"""

import logging
import re
import sqlite3
import threading
from collections import Counter
from datetime import date

from app.database import get_conn

logger = logging.getLogger(__name__)

PREFIX = ("/api/modelljobb", "/api/ollama", "/api/fjarrjobb")
SPOLA_SEKUNDER = 60
# Tak för skilda klientnamn mellan två skrivningar, så okända klienter inte
# kan fylla minnet eller tabellen.
MAX_KLIENTER = 50
_NAMN = re.compile(r"[^A-Za-z0-9 ._-]+")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS anrop_gamla (
    dag TEXT NOT NULL,
    metod TEXT NOT NULL,
    monster TEXT NOT NULL,
    klient TEXT NOT NULL,
    antal INTEGER NOT NULL,
    PRIMARY KEY (dag, metod, monster, klient)
);
"""

_las = threading.Lock()
_raknat: Counter = Counter()
_trad: threading.Thread | None = None
_stopp = threading.Event()


def klientnamn(huvuden: dict[bytes, bytes]) -> str:
    namn = huvuden.get(b"x-klient") or huvuden.get(b"user-agent", b"").split(b"/")[0]
    return _NAMN.sub("", namn.decode("latin-1")).strip()[:40] or "okänd"


class Raknare:
    """ASGI-lager. Mönstret läses efter anropet, när routern har valt route."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        try:
            await self.app(scope, receive, send)
        finally:
            if scope["type"] == "http" and scope["path"].startswith(PREFIX):
                _rakna(scope)


def _rakna(scope) -> None:
    monster = getattr(scope.get("route"), "path", None)
    if not monster:
        return  # Ingen route svarade, så det finns inget att ta bort.
    klient = klientnamn(dict(scope["headers"]))
    with _las:
        if len({k[3] for k in _raknat}) >= MAX_KLIENTER and not any(k[3] == klient for k in _raknat):
            klient = "övriga"
        _raknat[(date.today().isoformat(), scope["method"], monster, klient)] += 1


def spola() -> None:
    """Skriver det räknade till databasen. Går det inte behålls siffrorna."""
    with _las:
        rader = dict(_raknat)
        _raknat.clear()
    try:
        with get_conn() as conn:
            conn.executescript(_SCHEMA)
            conn.executemany(
                "INSERT INTO anrop_gamla (dag, metod, monster, klient, antal) VALUES (?, ?, ?, ?, ?)"
                " ON CONFLICT(dag, metod, monster, klient) DO UPDATE SET antal = antal + excluded.antal",
                [(*nyckel, antal) for nyckel, antal in rader.items()],
            )
    except sqlite3.Error as exc:
        logger.warning("Anropsräkningen kunde inte sparas: %s", exc)
        with _las:
            _raknat.update(rader)


def lista() -> list[dict]:
    spola()
    with get_conn() as conn:
        rader = conn.execute(
            "SELECT * FROM anrop_gamla ORDER BY dag DESC, monster, metod, klient"
        ).fetchall()
    return [dict(r) for r in rader]


def _spola_lopande() -> None:
    while not _stopp.wait(SPOLA_SEKUNDER):
        spola()


def starta() -> None:
    global _trad
    if _trad and _trad.is_alive():
        return
    _stopp.clear()
    _trad = threading.Thread(target=_spola_lopande, name="anropsraknare", daemon=True)
    _trad.start()


def stoppa() -> None:
    _stopp.set()
    spola()
