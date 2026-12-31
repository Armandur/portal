"""Fjärrjobb: brytaren per dator, avbrott och kön.

Datorns läge läses i `app/datorlage.py`, och vilka datorer som finns står i
registret (`app/datorer.py`). Jobben själva ligger i modelljobb-tabellen (kolumnerna `fjarr`,
`avbryt_begard` och `konr`). Portalen stoppar aldrig något. Den sparar vad
Rasmus begärt, och klienten läser det i svaret på sin nästa rapport.
"""

import sqlite3
import time

from app import datorer, kortid, lan
from app.database import _ensure_column, get_conn

# Gäller när en adress eller en klient inte säger vilken dator den menar.
DATOR = "rasmus-dator3"
SLUTLAGEN = ("klart", "fel", "avbrutet")

# Ett köande jobb rapporterar var femte sekund. Har det tigit så här länge
# håller det inte längre sin plats.
KO_TYST_SEKUNDER = 120

# Har ett fjärrjobb tigit så här länge räknas det som avslutat. Klienten
# rapporterar var femte sekund men tiger medan den kopierar filer till och från
# datorn. Fem minuter täcker det, och jobbet kommer tillbaka om det hör av sig.
AVSLUTAT_TYST_SEKUNDER = 5 * 60

_SCHEMA = """
CREATE TABLE IF NOT EXISTS fjarrjobb_brytare (
    dator TEXT PRIMARY KEY,
    pa INTEGER NOT NULL DEFAULT 0,
    andrad REAL
);
"""

class OkandDator(ValueError):
    """Datorn finns inte i registret."""


class TarInteJobb(ValueError):
    """Datorn tar inte emot fjärrjobb."""


def init_schema(conn: sqlite3.Connection) -> None:
    datorer.init_schema(conn)
    conn.executescript(_SCHEMA)
    lan.init_schema(conn)
    kortid.init_schema(conn)
    # När jobbet först stod i kö. Turordningen räknar väntetiden härifrån.
    _ensure_column(conn, "modelljobb", "vantat_fran", "REAL")
    _ensure_column(conn, "modelljobb", "fjarr", "TEXT")
    _ensure_column(conn, "modelljobb", "avbryt_begard", "REAL")
    # Turordningen sätts en gång, när jobbet först hörs av. Starttiden duger
    # inte: portalen räknar om den mot klientens klocka vid varje rapport.
    _ensure_column(conn, "modelljobb", "konr", "INTEGER")


def brytare(dator: str = DATOR) -> dict:
    """Okänd dator, eller en som inte tar emot fjärrjobb, räknas som avslagen."""
    av = {"pa": False, "andrad": None}
    if not datorer.tar_fjarrjobb(dator):
        return av
    with get_conn() as conn:
        rad = conn.execute(
            "SELECT pa, andrad FROM fjarrjobb_brytare WHERE dator = ?", (dator,)
        ).fetchone()
    return {"pa": bool(rad["pa"]), "andrad": rad["andrad"]} if rad else av


def satt_brytare(pa: bool, avbryt_pagaende: bool = False, dator: str = DATOR) -> dict:
    """Läget och avbrotten sparas i samma transaktion.

    Kastar OkandDator för ett namn utanför registret och TarInteJobb när
    brytaren ska slås på för en dator utan fjärrjobb.
    """
    rad = datorer.hamta(dator)
    if rad is None:
        raise OkandDator(f"Portalen känner ingen dator som heter {dator}.")
    if not rad["tar_fjarrjobb"]:
        if pa:
            raise TarInteJobb(f"{dator} tar inte emot fjärrjobb och går inte att slå på.")
        return brytare(dator)
    nu = time.time()
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO fjarrjobb_brytare (dator, pa, andrad) VALUES (?, ?, ?)"
            " ON CONFLICT(dator) DO UPDATE SET pa = excluded.pa, andrad = excluded.andrad",
            (dator, int(pa), nu),
        )
        if avbryt_pagaende and not pa:
            conn.execute(
                "UPDATE modelljobb SET avbryt_begard = COALESCE(avbryt_begard, ?)"
                " WHERE klar = 0 AND json_extract(fjarr, '$.dator') = ?"
                " AND json_extract(fjarr, '$.lage') = 'kor'",
                (nu, dator),
            )
    return brytare(dator)


def begar_avbrott(uuid: str) -> bool:
    """False när jobbet inte kan avbrytas: det saknar `fjarr` eller är redan klart."""
    with get_conn() as conn:
        cur = conn.execute(
            "UPDATE modelljobb SET avbryt_begard = COALESCE(avbryt_begard, ?)"
            " WHERE uuid = ? AND klar = 0 AND fjarr IS NOT NULL"
            f" AND json_extract(fjarr, '$.lage') NOT IN ({', '.join('?' * len(SLUTLAGEN))})",
            (time.time(), uuid, *SLUTLAGEN),
        )
    return cur.rowcount > 0


def lan_efter_rapport(conn: sqlite3.Connection, uuid: str, fjarr: dict | None,
                      klar: bool) -> tuple[dict | None, dict]:
    """Förnyar, beviljar eller släpper jobbets lån under rapportens skrivlås."""
    return lan.rapport(conn, uuid, fjarr, klar, lambda dator: brytare(dator)["pa"],
                       KO_TYST_SEKUNDER, AVSLUTAT_TYST_SEKUNDER)


def styr(uuid: str, dator: str, utlaning: dict | None = None) -> dict:
    """Det klienten ska rätta sig efter, i svaret på varje rapport."""
    with get_conn() as conn:
        rad = conn.execute(
            "SELECT avbryt_begard, konr FROM modelljobb WHERE uuid = ?", (uuid,)
        ).fetchone()
        egen = conn.execute("SELECT fjarr FROM modelljobb WHERE uuid = ?", (uuid,)).fetchone()
        aldre = egen["fjarr"] and '"behov"' not in egen["fjarr"]
        lanat = aldre and not lan.aldre_far_starta(conn, dator)
        fore = conn.execute(
            "SELECT 1 FROM modelljobb WHERE klar = 0 AND senast >= ? AND konr < ?"
            " AND json_extract(fjarr, '$.dator') = ?"
            " AND json_extract(fjarr, '$.lage') = 'vantar' LIMIT 1",
            (time.time() - KO_TYST_SEKUNDER, rad["konr"], dator),
        ).fetchone()
    return {"avbryt": rad["avbryt_begard"] is not None, "brytare_pa": brytare(dator)["pa"],
            "forst_i_kon": fore is None and not lanat,
            **({"lan": utlaning} if utlaning else {})}
