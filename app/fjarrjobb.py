"""Fjärrjobb: brytaren per dator, avbrott, kön och datorns läge.

Vilka datorer som finns står i registret (`app/datorer.py`).
Jobben själva ligger i modelljobb-tabellen (kolumnerna `fjarr`,
`avbryt_begard` och `konr`). Portalen stoppar aldrig något. Den sparar vad
Rasmus begärt, och klienten läser det i svaret på sin nästa rapport.
"""

import logging
import sqlite3
import subprocess
import threading
import time

from app import datorer
from app.database import _ensure_column, get_conn

logger = logging.getLogger(__name__)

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

# Bara läsning. PowerShell är skal på dator3, och raden fungerar oförändrad där.
_FRAGA = ("nvidia-smi --query-gpu=memory.used,memory.free,utilization.gpu"
          " --format=csv,noheader,nounits")
_SSH = ["ssh", "-n", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=4",
        "-o", "ConnectionAttempts=1", DATOR, _FRAGA]
SSH_TIMEOUT = 8
CACHE_SEKUNDER = 12

_las = threading.Lock()
_senaste: dict | None = None


class OkandDator(ValueError):
    """Datorn finns inte i registret."""


class TarInteJobb(ValueError):
    """Datorn tar inte emot fjärrjobb."""


def init_schema(conn: sqlite3.Connection) -> None:
    datorer.init_schema(conn)
    conn.executescript(_SCHEMA)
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


def styr(uuid: str, dator: str) -> dict:
    """Det klienten ska rätta sig efter, i svaret på varje rapport."""
    with get_conn() as conn:
        rad = conn.execute(
            "SELECT avbryt_begard, konr FROM modelljobb WHERE uuid = ?", (uuid,)
        ).fetchone()
        fore = conn.execute(
            "SELECT 1 FROM modelljobb WHERE klar = 0 AND senast >= ? AND konr < ?"
            " AND json_extract(fjarr, '$.dator') = ?"
            " AND json_extract(fjarr, '$.lage') = 'vantar' LIMIT 1",
            (time.time() - KO_TYST_SEKUNDER, rad["konr"], dator),
        ).fetchone()
    return {"avbryt": rad["avbryt_begard"] is not None, "brytare_pa": brytare(dator)["pa"],
            "forst_i_kon": fore is None}


def _tal(text: str) -> int | None:
    try:
        return int(text.strip())
    except ValueError:
        return None  # nvidia-smi svarar "[N/A]" för värden kortet inte mäter.


def _fraga_dator() -> dict:
    svar = {"dator": DATOR, "svarar": False, "gpu": None, "fel": None, "kontrollerad": time.time()}
    try:
        r = subprocess.run(_SSH, capture_output=True, text=True, errors="replace", timeout=SSH_TIMEOUT)
    except subprocess.TimeoutExpired:
        return {**svar, "fel": "Datorn svarade inte i tid."}
    except OSError as exc:
        logger.warning("Kunde inte starta ssh: %s", exc)
        return {**svar, "fel": "Portalen kunde inte starta ssh."}
    if r.returncode == 255:  # ssh:s egen kod när anslutningen inte gick.
        logger.info("ssh till %s misslyckades: %s", DATOR, r.stderr.strip())
        return {**svar, "fel": "Det gick inte att ansluta till datorn."}
    svar["svarar"] = True
    varden = [_tal(v) for v in (r.stdout.strip().splitlines() or [""])[0].split(",")]
    if r.returncode or len(varden) != 3:
        logger.warning("nvidia-smi på %s gav kod %s: %s", DATOR, r.returncode,
                       (r.stderr or r.stdout).strip()[:300])
        return {**svar, "fel": "Datorn svarar, men grafikkortet gick inte att läsa."}
    return {**svar, "gpu": dict(zip(("anvant_mb", "fritt_mb", "belastning"), varden))}


def dator_lage() -> dict:
    """Datorns läge, högst en ssh-fråga åt gången och en per CACHE_SEKUNDER.

    Pågår redan en fråga svarar den här med det senast kända läget, så flera
    öppna sidor aldrig köar bakom en avstängd dator.
    """
    global _senaste
    if not _las.acquire(blocking=False):
        return _senaste or {"dator": DATOR, "svarar": None, "gpu": None, "fel": None, "kontrollerad": None}
    try:
        if _senaste is None or time.time() - _senaste["kontrollerad"] >= CACHE_SEKUNDER:
            svar = _fraga_dator()
            # Cachen räknas från svaret, inte från frågan.
            _senaste = {**svar, "kontrollerad": time.time()}
        return _senaste
    finally:
        _las.release()
