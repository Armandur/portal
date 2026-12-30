"""Datorregistret: vilka datorer portalen känner och vad de får göra.

Koden är sanningen. Raderna i `_DATORER` skrivs till databasen vid varje
start. Portalen saknar inloggning, så ingen route lägger till en dator eller
ändrar ssh-alias, maskinvara, tillåten data eller om den tar emot fjärrjobb.

En modellserver i växlaren hör till en dator genom sitt fält `vard`.
`ubuntu-ai` får rapportera jobb men är ingen dator i registret.
"""

import json
import sqlite3

from app.database import _ensure_column, get_conn

# Körs det reservjobb här rapporterar klienten det här namnet.
RESERV = "ubuntu-ai"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS datorer (
    namn TEXT PRIMARY KEY,
    maskinvara TEXT NOT NULL,
    karnor INTEGER,
    tradar INTEGER,
    minne_gb REAL,
    grafikkort TEXT,
    grafikminne_mb INTEGER,
    tar_fjarrjobb INTEGER NOT NULL DEFAULT 0,
    ssh_alias TEXT,
    data TEXT NOT NULL DEFAULT '[]',
    lan_karnor INTEGER,
    lan_minne_gb REAL,
    lan_grafikminne_mb INTEGER
);
"""

_FALT = ("namn", "maskinvara", "karnor", "tradar", "minne_gb", "grafikkort",
         "grafikminne_mb", "tar_fjarrjobb", "ssh_alias", "data",
         "lan_karnor", "lan_minne_gb", "lan_grafikminne_mb")

# `data` säger vilken sorts data som får skickas dit: "oppet" får lämna
# hemmet, "hemma" får inte det. Utan ssh_alias ansluter portalen aldrig dit.
# De tre sista talen är det datorn som mest lånar ut till fjärrjobb. Resten av
# kärnorna är alltid fria för den som sitter vid datorn. Utan tal lånas inget ut.
# Mätningen bakom talen finns i fjarrjobb, docs/matning-dator3.md.
_DATORER = (
    ("rasmus-dator3", "Ryzen 7 9800X3D, 61,5 GB minne, RTX 3080 Ti", 8, 16, 61.5,
     "NVIDIA GeForce RTX 3080 Ti", 12288, 1, "rasmus-dator3", '["oppet", "hemma"]',
     6, 24, 10240),
    ("tervo2", "Unraid-servern, RTX 2080 Ti", None, None, None,
     "NVIDIA GeForce RTX 2080 Ti", 11264, 0, None, '["oppet", "hemma"]',
     None, None, None),
)


def init_schema(conn: sqlite3.Connection) -> None:
    """Skapar tabellen och skriver kodens rader. Idempotent.

    Skriver bara när något skiljer, så starten inte väntar på andras lås.
    """
    conn.executescript(_SCHEMA)
    _ensure_column(conn, "datorer", "lan_karnor", "INTEGER")
    _ensure_column(conn, "datorer", "lan_minne_gb", "REAL")
    _ensure_column(conn, "datorer", "lan_grafikminne_mb", "INTEGER")
    kolumner = ", ".join(_FALT)
    for rad in _DATORER:
        sparad = conn.execute(f"SELECT {kolumner} FROM datorer WHERE namn = ?", (rad[0],)).fetchone()
        if sparad is None or tuple(sparad) != rad:
            conn.execute(
                f"INSERT OR REPLACE INTO datorer ({kolumner}) VALUES ({', '.join('?' * len(_FALT))})",
                rad,
            )


def _rad(row: sqlite3.Row) -> dict:
    return {**dict(row), "tar_fjarrjobb": bool(row["tar_fjarrjobb"]), "data": json.loads(row["data"])}


def lista() -> list[dict]:
    """Datorerna med fjärrjobb först, sedan i namnordning."""
    with get_conn() as conn:
        rader = conn.execute("SELECT * FROM datorer ORDER BY tar_fjarrjobb DESC, namn").fetchall()
    return [_rad(r) for r in rader]


def hamta(namn: str) -> dict | None:
    with get_conn() as conn:
        rad = conn.execute("SELECT * FROM datorer WHERE namn = ?", (namn,)).fetchone()
    return _rad(rad) if rad else None


def tar_fjarrjobb(namn: str) -> bool:
    dator = hamta(namn)
    return bool(dator and dator["tar_fjarrjobb"])


def giltig_i_rapport(namn: str) -> bool:
    return namn == RESERV or hamta(namn) is not None
