"""Lån av kärnor, minne och grafikminne, så att flera fjärrjobb kan köra samtidigt.

Ett jobb som anger `fjarr.behov` i sin rapport ber om ett lån. Portalen räknar
och beviljar under samma skrivlås som den sparar rapporten med. Två samtidiga
frågor får därför aldrig samma resurs. Jobbets rapporter förnyar lånet och
jobbets eget slutbesked släpper det. Ett tyst jobb förlorar det efter en stund.
Varje lån har jobbets uuid som nyckel, så en sen rapport når bara sitt eget.

Lånet är en plan. Datorn mäter själv ledigt minne innan jobbet startar.

Turordningen: portalen går igenom kön i den ordning jobben kom. Ett äldre jobb
som får plats får sitt behov reserverat. Ett som inte får plats får passeras i
två minuter. Därefter reserveras dess behov ändå, så att det inte svälter.

En klient utan `behov` är äldre. Portalen räknar den som hela taket.
"""

import json
import logging
import sqlite3
import time

from app import datorer, ollama

logger = logging.getLogger(__name__)

RESURSER = ("karnor", "minne_gb", "grafikminne_mb")

# Gäller när jobbet inte säger något. Försiktigt: två sådana jobb får plats.
STANDARD_KARNOR = 3
STANDARD_MINNE_GB = 8
STANDARD_GRAFIKMINNE_MB = 4000

# Ett lån utan rapport så här länge går ut. Klienten rapporterar var femte
# sekund, även medan filer kopieras.
GILTIGT_SEKUNDER = 90
# Så länge får yngre jobb gå förbi ett som inte får plats.
FORBIGANG_SEKUNDER = 120

# Portalens eget anspråk i växlaren medan något grafikjobb har ett lån.
ANSPRAKSAGARE = "fjarrjobb"
ANSPRAK_MINUTER = 10

_SCHEMA = """
CREATE TABLE IF NOT EXISTS lan (
    uuid TEXT PRIMARY KEY,
    dator TEXT NOT NULL,
    karnor INTEGER NOT NULL,
    minne_gb REAL NOT NULL,
    grafikminne_mb INTEGER NOT NULL,
    beviljat REAL NOT NULL,
    utgar REAL NOT NULL
);
"""


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(_SCHEMA)


def tak(dator: dict | None) -> dict | None:
    """Det datorn som mest lånar ut. None när datorn inte lånar ut något."""
    if not dator or not dator.get("tar_fjarrjobb") or not dator.get("lan_karnor"):
        return None
    return {"karnor": dator["lan_karnor"], "minne_gb": dator["lan_minne_gb"],
            "grafikminne_mb": dator["lan_grafikminne_mb"] or 0}


def behov(angivet: dict, grafik: bool) -> dict:
    """Det angivna behovet med standardvärden för det som saknas."""
    gpu = angivet.get("grafikminne_mb")
    return {
        "karnor": angivet.get("karnor") or STANDARD_KARNOR,
        "minne_gb": angivet.get("minne_gb") or STANDARD_MINNE_GB,
        "grafikminne_mb": (STANDARD_GRAFIKMINNE_MB if gpu is None else gpu) if grafik else 0,
    }


def _antal_karnor(n) -> str:
    return f"{n:g} {'kärna' if n == 1 else 'kärnor'}"


def _for_stort(vill: dict, hogst: dict, dator: str) -> str | None:
    namn = {"karnor": "kärnor", "minne_gb": "GB minne", "grafikminne_mb": "MB grafikminne"}
    for r in RESURSER:
        if vill[r] > hogst[r]:
            return (f"jobbet behöver {vill[r]:g} {namn[r]}, {dator} lånar ut högst "
                    f"{hogst[r]:g}. Ange ett mindre behov.")
    return None


def _ryms(vill: dict, ledigt: dict) -> bool:
    return all(vill[r] <= ledigt[r] for r in RESURSER if vill[r])


def _dra(ledigt: dict, vill: dict) -> None:
    for r in RESURSER:
        ledigt[r] -= vill[r]


def _endpoint(conn: sqlite3.Connection, dator: str) -> str | None:
    """Någon tjänst på datorn. Anspråket tas med dess namn men gäller hela datorn."""
    rad = conn.execute(
        "SELECT name FROM ollama_endpoints WHERE vard = ? ORDER BY name LIMIT 1", (dator,)
    ).fetchone()
    return rad["name"] if rad else None


def _annans_ansprak(conn: sqlite3.Connection, dator: str) -> str | None:
    """Ägaren när någon annan än portalens utlåning har anspråk på datorn."""
    namn = _endpoint(conn, dator)
    a = ollama.las_ansprak(namn, conn) if namn else None
    return a["agare"] if a and a["agare"] != ANSPRAKSAGARE else None


def _stall_ansprak(conn: sqlite3.Connection, dator: str) -> None:
    """Anspråket finns så länge något grafiklån finns, och släpps efter det sista."""
    namn = _endpoint(conn, dator)
    if not namn:
        return
    antal = conn.execute(
        "SELECT COUNT(*) FROM lan WHERE dator = ? AND grafikminne_mb > 0 AND utgar > ?",
        (dator, time.time()),
    ).fetchone()[0]
    nuvarande = ollama.las_ansprak(namn, conn)
    eget = nuvarande and nuvarande["agare"] == ANSPRAKSAGARE
    if antal and (eget or not nuvarande):
        ollama.gor_ansprak(namn, ANSPRAKSAGARE, ANSPRAK_MINUTER, f"{antal} grafikjobb", conn)
    elif not antal and eget:
        ollama.slapp_ansprak(namn, ANSPRAKSAGARE, conn)


def _aldre_klienter(conn: sqlite3.Connection, dator: str, nu: float, tyst: int) -> list[str]:
    """Körande jobb utan behov. De tar hela taket."""
    return [r["beskrivning"] for r in conn.execute(
        "SELECT beskrivning FROM modelljobb WHERE klar = 0 AND senast >= ?"
        " AND json_extract(fjarr, '$.dator') = ? AND json_extract(fjarr, '$.lage') = 'kor'"
        " AND json_extract(fjarr, '$.behov') IS NULL", (nu - tyst, dator))]


def _aktiva(conn: sqlite3.Connection, dator: str, nu: float) -> list[sqlite3.Row]:
    return conn.execute(
        "SELECT lan.*, m.beskrivning, m.agare, m.projekt FROM lan"
        " LEFT JOIN modelljobb m ON m.uuid = lan.uuid"
        " WHERE lan.dator = ? AND lan.utgar > ? ORDER BY lan.beviljat", (dator, nu)
    ).fetchall()


def _ledigt(conn, dator: str, hogst: dict, nu: float, tyst: int) -> tuple[dict, list[str]]:
    """(det som inte är utlånat, vilka som lånar)."""
    ledigt, vilka = dict(hogst), []
    aldre = _aldre_klienter(conn, dator, nu, tyst)
    if aldre:
        ledigt = dict.fromkeys(RESURSER, 0)
        vilka += aldre
    for rad in _aktiva(conn, dator, nu):
        _dra(ledigt, rad)
        vilka.append(rad["beskrivning"] or rad["uuid"])
    return ledigt, vilka


def _prova(conn, uuid: str, dator: str, vill: dict, hogst: dict, nu: float,
           ko_tyst: int, tyst: int) -> tuple[bool, str | None]:
    """(ryms jobbet nu, varför inte). Går igenom kön fram till jobbet."""
    ledigt, vilka = _ledigt(conn, dator, hogst, nu, tyst)
    annan = _annans_ansprak(conn, dator)
    if vill["grafikminne_mb"] and annan:
        return False, f"{annan} har anspråk på {dator}"
    egen = conn.execute("SELECT konr FROM modelljobb WHERE uuid = ?", (uuid,)).fetchone()
    fore = conn.execute(
        "SELECT beskrivning, fjarr, vantat_fran FROM modelljobb WHERE klar = 0 AND senast >= ?"
        " AND konr < ? AND json_extract(fjarr, '$.dator') = ?"
        " AND json_extract(fjarr, '$.lage') = 'vantar'"
        # Den som redan har fått sitt lån men inte börjat räknas inte två gånger.
        " AND uuid NOT IN (SELECT uuid FROM lan WHERE utgar > ?) ORDER BY konr",
        (nu - ko_tyst, egen["konr"], dator, nu),
    ).fetchall()
    reserverat_for = None
    for rad in fore:
        fjarr = json.loads(rad["fjarr"])
        annat = fjarr.get("behov") or hogst
        # Ett jobb som väntar på någon annans anspråk ska inte stoppa kön.
        kort = fjarr.get("kraver_gpu") if not fjarr.get("behov") else annat["grafikminne_mb"]
        if kort and annan:
            continue
        ryms = _ryms(annat, ledigt)
        if ryms or nu - (rad["vantat_fran"] or nu) >= FORBIGANG_SEKUNDER:
            _dra(ledigt, annat)
            reserverat_for = rad["beskrivning"]
    if _ryms(vill, ledigt):
        return True, None
    delar = []
    if vilka:
        delar.append(f"{', '.join(vilka[:3])} lånar resurserna")
    if reserverat_for:
        delar.append(f"{reserverat_for} står före i kön")
    delar.append(f"jobbet behöver {_antal_karnor(vill['karnor'])} och {vill['minne_gb']:g} GB minne"
                 + (f" och {vill['grafikminne_mb']:g} MB grafikminne" if vill["grafikminne_mb"] else ""))
    return False, ", ".join(delar)


def _upsert(conn, uuid: str, dator: str, vill: dict, nu: float) -> None:
    conn.execute(
        "INSERT INTO lan (uuid, dator, karnor, minne_gb, grafikminne_mb, beviljat, utgar)"
        " VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(uuid) DO UPDATE SET dator = excluded.dator,"
        " karnor = excluded.karnor, minne_gb = excluded.minne_gb,"
        " grafikminne_mb = excluded.grafikminne_mb, utgar = excluded.utgar",
        (uuid, dator, vill["karnor"], vill["minne_gb"], vill["grafikminne_mb"], nu,
         nu + GILTIGT_SEKUNDER),
    )


def slapp(conn: sqlite3.Connection, uuid: str) -> None:
    """Släpper jobbets eget lån, och anspråket om det var det sista grafiklånet."""
    rad = conn.execute("SELECT dator FROM lan WHERE uuid = ?", (uuid,)).fetchone()
    if rad:
        conn.execute("DELETE FROM lan WHERE uuid = ?", (uuid,))
        _stall_ansprak(conn, rad["dator"])


def stada(conn: sqlite3.Connection, nu: float) -> None:
    """Tar bort utgångna lån."""
    datorer_ = [r["dator"] for r in conn.execute("SELECT DISTINCT dator FROM lan WHERE utgar <= ?", (nu,))]
    conn.execute("DELETE FROM lan WHERE utgar <= ?", (nu,))
    for dator in datorer_:
        _stall_ansprak(conn, dator)


def rapport(conn: sqlite3.Connection, uuid: str, fjarr: dict | None, klar: bool,
            brytare_pa: bool, ko_tyst: int, tyst: int) -> dict | None:
    """Uppdaterar lånet efter en sparad rapport. Anroparen håller skrivlåset.

    Svaret går till klienten som `styr.lan`. None för klienter utan behov.
    """
    nu = time.time()
    stada(conn, nu)
    vill = (fjarr or {}).get("behov")
    dator = (fjarr or {}).get("dator")
    hogst = tak(datorer.hamta(dator)) if vill else None
    if not hogst or klar or fjarr["lage"] not in ("vantar", "kor"):
        slapp(conn, uuid)
        return None if not hogst else {"beviljat": False, "tak": hogst, **vill}
    svar = {"beviljat": False, "tak": hogst, "vantar_pa": None, "nekad": None, **vill}
    har = conn.execute("SELECT 1 FROM lan WHERE uuid = ?", (uuid,)).fetchone()
    if fjarr["lage"] == "kor":
        # Jobbet kör redan. Det räknas, även om lånet hann gå ut.
        _upsert(conn, uuid, dator, vill, nu)
        _stall_ansprak(conn, dator)
        return {**svar, "beviljat": True}
    svar["nekad"] = _for_stort(vill, hogst, dator)
    if svar["nekad"] or not fjarr.get("lan_onskas", True) or not brytare_pa:
        slapp(conn, uuid)
        return svar
    if not har:
        ryms, svar["vantar_pa"] = _prova(conn, uuid, dator, vill, hogst, nu, ko_tyst, tyst)
        if not ryms:
            return svar
    _upsert(conn, uuid, dator, vill, nu)
    _stall_ansprak(conn, dator)
    return {**svar, "beviljat": True}


def aldre_far_starta(conn: sqlite3.Connection, dator: str) -> bool:
    """En klient utan behov tar hela taket och väntar så länge något lån finns."""
    return not _aktiva(conn, dator, time.time())


def oversikt(conn: sqlite3.Connection, dator: dict, tyst: int) -> dict | None:
    """Det sidan visar om datorns lån."""
    hogst = tak(dator)
    if not hogst:
        return None
    nu = time.time()
    lantagare = [{"uuid": None, "beskrivning": b, "hela": True, **hogst}
                 for b in _aldre_klienter(conn, dator["namn"], nu, tyst)]
    lantagare += [{"uuid": r["uuid"], "beskrivning": r["beskrivning"], "projekt": r["projekt"],
                   "agare": r["agare"], "hela": False, **{k: r[k] for k in RESURSER}}
                  for r in _aktiva(conn, dator["namn"], nu)]
    lanat = {r: min(hogst[r], sum(x[r] for x in lantagare)) for r in RESURSER}
    return {"tak": hogst, "lanat": lanat, "lantagare": lantagare,
            "fria_karnor": max(0, (dator["karnor"] or 0) - hogst["karnor"])}
