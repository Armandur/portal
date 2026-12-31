"""Datorregistret: vilka datorer portalen känner och vad de får göra.

Koden är sanningen. Raderna i `_DATORER` skrivs till databasen vid varje
start. Portalen saknar inloggning, så ingen route lägger till en dator eller
ändrar ssh-alias, maskinvara, tillåten data eller om den tar emot fjärrjobb.

En modellserver i växlaren hör till en dator genom sitt fält `vard`.
`ubuntu-ai` får alltid rapportera jobb. Så länge den står i `URKOPPLADE` har
den ingen rad, inget kort och ingen brytare, och får inga jobb.
"""

import json
import sqlite3

from app.database import _ensure_column, get_conn

# Körs det reservjobb här rapporterar klienten det här namnet.
RESERV = "ubuntu-ai"

# Datorer som koden beskriver men som inte är inkopplade. Ta bort namnet här
# för att koppla in datorn. Brytaren är ändå av tills Rasmus slår på den.
URKOPPLADE: set[str] = {"rasmus-laptop3"}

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
    lan_grafikminne_mb INTEGER,
    system TEXT,
    miljoer TEXT,
    ordning INTEGER
);
"""

_FALT = ("namn", "maskinvara", "karnor", "tradar", "minne_gb", "grafikkort",
         "grafikminne_mb", "tar_fjarrjobb", "ssh_alias", "data",
         "lan_karnor", "lan_minne_gb", "lan_grafikminne_mb", "system", "miljoer", "ordning")

# `data` säger vilken sorts data som får skickas dit: "oppet" får lämna
# hemmet, "hemma" får inte det. Utan ssh_alias ansluter portalen aldrig dit.
# De tre talen efter det är datorns tak: det mesta den lånar ut till fjärrjobb.
# Resten av kärnorna lånas aldrig ut. Utan tal lånas inget ut.
# `miljoer` är miljöerna som finns på datorn. None betyder att jobbet tar med
# sin egen, som på ubuntu-ai. `ordning` är hastigheten: lägst tal väljs först
# när det saknas tidigare körtider.
# Mätningen bakom talen finns i fjarrjobb, docs/matning-dator3.md och
# docs/matning-ubuntu-ai.md och docs/matning-laptop3.md.
# rasmus-laptop3 lämnar hemmet. Kraven för den står i app/hemmakrav.py. Den saknar
# ssh_alias, så sidan frågar den aldrig om belastning.
_DATORER = (
    ("rasmus-dator3", "Ryzen 7 9800X3D, 61,5 GB minne, RTX 3080 Ti", 8, 16, 61.5,
     "NVIDIA GeForce RTX 3080 Ti", 12288, 1, "rasmus-dator3", '["oppet", "hemma"]',
     6, 24, 10240, "windows", '["atlas", "bygge", "torch", "triposg", "warp", "webb"]', 1),
    ("rasmus-laptop3", "Ryzen 7 PRO 7840U, 30,7 GB minne", 8, 16, 30.7, None, None, 1, None,
     '["oppet", "hemma"]', 6, 10, 0, "linux", None, 2),
    (RESERV, "Core i5-10400T, 31 GB minne", 6, 12, 31.0, None, None, 1, None,
     '["oppet", "hemma"]', 3, 8, 0, "linux", None, 3),
    ("tervo2", "Unraid-servern, RTX 2080 Ti", None, None, None,
     "NVIDIA GeForce RTX 2080 Ti", 11264, 0, None, '["oppet", "hemma"]',
     None, None, None, None, "[]", None),
)


def init_schema(conn: sqlite3.Connection) -> None:
    """Skapar tabellen och skriver kodens rader. Idempotent.

    Skriver bara när något skiljer, så starten inte väntar på andras lås.
    """
    conn.executescript(_SCHEMA)
    _ensure_column(conn, "datorer", "lan_karnor", "INTEGER")
    _ensure_column(conn, "datorer", "lan_minne_gb", "REAL")
    _ensure_column(conn, "datorer", "lan_grafikminne_mb", "INTEGER")
    _ensure_column(conn, "datorer", "system", "TEXT")
    _ensure_column(conn, "datorer", "miljoer", "TEXT")
    _ensure_column(conn, "datorer", "ordning", "INTEGER")
    kolumner = ", ".join(_FALT)
    for namn in URKOPPLADE:
        if conn.execute("SELECT 1 FROM datorer WHERE namn = ?", (namn,)).fetchone():
            conn.execute("DELETE FROM datorer WHERE namn = ?", (namn,))
    for rad in _DATORER:
        if rad[0] in URKOPPLADE:
            continue
        sparad = conn.execute(f"SELECT {kolumner} FROM datorer WHERE namn = ?", (rad[0],)).fetchone()
        if sparad is None or tuple(sparad) != rad:
            conn.execute(
                f"INSERT OR REPLACE INTO datorer ({kolumner}) VALUES ({', '.join('?' * len(_FALT))})",
                rad,
            )


def _rad(row: sqlite3.Row) -> dict:
    return {**dict(row), "tar_fjarrjobb": bool(row["tar_fjarrjobb"]), "data": json.loads(row["data"]),
            "miljoer": None if row["miljoer"] is None else json.loads(row["miljoer"])}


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
