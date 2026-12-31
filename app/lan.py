"""Lån av kärnor, minne och grafikminne, så att flera fjärrjobb kan köra samtidigt.

Ett jobb som anger `fjarr.behov` i sin rapport ber om ett lån. Portalen räknar
och beviljar under samma skrivlås som den sparar rapporten med. Två samtidiga
frågor får därför aldrig samma resurs. Jobbets rapporter förnyar lånet och
jobbets eget slutbesked släpper det. Ett tyst jobb förlorar det efter en stund.
Varje lån har jobbets uuid som nyckel, så en sen rapport når bara sitt eget.

Lånet är en plan. Datorn mäter själv ledigt minne innan jobbet startar.

Ett jobb som anger `fjarr.val` kan köra på flera datorer. Portalen väljer dator
när lånet beviljas, med reglerna i `app/val.py`. Lånets nyckel är jobbets uuid,
så jobbet kan aldrig ha lån på två datorer.

Turordningen: portalen går igenom kön i den ordning jobben kom. Ett äldre jobb
som får plats får sitt behov reserverat. Ett som inte får plats får passeras i
två minuter. Därefter reserveras dess behov ändå, så att det inte svälter.

En klient utan `behov` är äldre. Portalen räknar den som hela taket.
"""

import json
import logging
import sqlite3
import time

from app import datorer, egenlast, hemmakrav, kortid, ollama, val

logger = logging.getLogger(__name__)

RESURSER = val.RESURSER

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
        "SELECT lan.*, m.beskrivning, m.agare, m.projekt,"
        " json_extract(m.fjarr, '$.val.sort') AS sort FROM lan"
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
        val.dra(ledigt, rad)
        vilka.append(rad["beskrivning"] or rad["uuid"])
    return ledigt, vilka


def _hinder(namn: str, minne_gb: float = 0) -> str | None:
    """Varför datorn inte tar ett nytt jobb just nu."""
    return egenlast.hinder(namn, minne_gb) or hemmakrav.hinder(namn)


def _datorlista(pa) -> dict:
    """Det valet behöver veta om varje dator som lånar ut något."""
    return {d["namn"]: {"tak": tak(d), "brytare": pa(d["namn"]), "data": d["data"],
                        "miljoer": d["miljoer"], "ordning": d["ordning"] or 99}
            for d in datorer.lista() if tak(d)}


def _krav(fjarr: dict, lista: dict) -> dict:
    """Jobbets krav. Ett jobb utan `val` kan bara köra på sin egen dator."""
    v = fjarr.get("val")
    if v:
        return {**v, "behov": fjarr["behov"]}
    d = lista.get(fjarr["dator"])
    behovet = fjarr.get("behov")
    if not behovet:
        hela = d["tak"] if d else dict.fromkeys(RESURSER, 0)
        behovet = {**hela, "grafikminne_mb": hela["grafikminne_mb"] if fjarr.get("kraver_gpu") else 0}
    return {"behov": behovet, "kan": [fjarr["dator"]], "miljo": None, "data": None,
            "onskad": None, "utom": [], "sort": None}


def _ko(conn, uuid: str, lista: dict, nu: float, ko_tyst: int) -> list[dict]:
    """Äldre väntande jobb utan lån, i turordning."""
    egen = conn.execute("SELECT konr FROM modelljobb WHERE uuid = ?", (uuid,)).fetchone()
    rader = conn.execute(
        "SELECT beskrivning, fjarr, vantat_fran FROM modelljobb WHERE klar = 0 AND senast >= ?"
        " AND konr < ? AND json_extract(fjarr, '$.lage') = 'vantar'"
        # Den som redan har fått sitt lån men inte börjat räknas inte två gånger.
        " AND uuid NOT IN (SELECT uuid FROM lan WHERE utgar > ?) ORDER BY konr",
        (nu - ko_tyst, egen["konr"], nu),
    ).fetchall()
    ko = []
    for rad in rader:
        krav = _krav(json.loads(rad["fjarr"]), lista)
        ko.append({"krav": krav, "namn": rad["beskrivning"],
                   "vantat": nu - (rad["vantat_fran"] or nu),
                   "tider": kortid.medianer(conn, krav["sort"])})
    return ko


def _hellre_vanta(conn, vald: str, andra: list[str], vill: dict, ledigt: dict, tider: dict,
                  nu: float) -> str | None:
    """Text när en upptagen dator väntas bli klar med jobbet före den valda."""
    if vald not in tider:
        return None
    for namn in andra:
        if namn not in tider or tider[namn] >= tider[vald]:
            continue
        lopande = []
        for rad in _aktiva(conn, namn, nu):
            tid = kortid.medianer(conn, rad["sort"]).get(namn)
            lopande.append((None if tid is None else tid - (nu - rad["beviljat"]), rad))
        kvar = val.tid_till_plats(vill, ledigt[namn], lopande)
        if kvar is not None and kvar + tider[namn] < tider[vald]:
            return (f"{namn} väntas bli ledig om {kvar:.0f} s och blir då klar före {vald}")
    return None


def _prova(conn, uuid: str, krav: dict, lista: dict, nu: float,
           ko_tyst: int, tyst: int) -> tuple[str | None, str | None, str | None]:
    """(vald dator, skäl till valet, varför inte). Går igenom kön fram till jobbet."""
    kan, nej = val.tillatna(krav, lista)
    if not kan:
        return None, None, "; ".join(nej) or "datorn som väljs efter ett nej"
    ledigt, vilka, annan = {}, {}, {}
    ko = _ko(conn, uuid, lista, nu, ko_tyst)
    # Datorerna som det här jobbet eller ett äldre i kön kan få.
    berorda = set(kan).union(*(val.tillatna(j["krav"], lista)[0] for j in ko))
    for namn, d in lista.items():
        ledigt[namn], vilka[namn] = _ledigt(conn, namn, d["tak"], nu, tyst)
        annan[namn] = _annans_ansprak(conn, namn)
        egenlast.begransa(namn, ledigt[namn])
        # En påslagen dator som hoppas över får ingen plats sparad åt äldre jobb heller.
        if namn in berorda and hemmakrav.hinder(namn):
            ledigt[namn] = dict.fromkeys(RESURSER, 0)
    upptagna = {n for n, agare in annan.items() if agare}
    reserverat = val.placera(ko, lista, ledigt, upptagna, FORBIGANG_SEKUNDER)
    vill = krav["behov"]
    mojliga = [n for n in kan if not (vill["grafikminne_mb"] and n in upptagna)]
    passar = [n for n in mojliga if val.ryms(vill, ledigt[n])]
    if passar:
        tider = kortid.medianer(conn, krav["sort"])
        vald, skal = val.valj(passar, lista, tider)
        andra = [n for n in mojliga if n not in passar and n not in reserverat
                 and not _hinder(n, vill["minne_gb"])]
        vanta = _hellre_vanta(conn, vald, andra, vill, ledigt, tider, nu)
        return (None, None, vanta) if vanta else (vald, skal, None)
    hinder, orkar_inte = [], []
    for namn in kan:
        if nu_hinder := _hinder(namn, vill["minne_gb"]):
            orkar_inte.append(nu_hinder)
            continue
        if namn not in mojliga:
            text = f"{annan[namn]} har anspråk på {namn}"
        else:
            delar = []
            if vilka[namn]:
                delar.append(f"{', '.join(vilka[namn][:3])} lånar resurserna")
            if namn in reserverat:
                delar.append(f"{reserverat[namn]} står före i kön")
            # Behovet står redan på jobbkortet, så här räcker det vad som står i vägen.
            text = ", ".join(delar) or "lediga kärnor och ledigt minne"
            if len(kan) > 1:
                text = f"{namn}: {text}"
        hinder.append(text)
    # Först, eftersom klienten kapar en lång väntetext.
    return None, None, "; ".join(orkar_inte + hinder)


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
            pa, ko_tyst: int, tyst: int) -> tuple[dict | None, dict]:
    """Uppdaterar lånet efter en sparad rapport. Anroparen håller skrivlåset.

    `pa(dator)` säger om brytaren är på. Svaret är `styr.lan` till klienten
    (None för klienter utan behov) och det som ska ändras i jobbets `fjarr`.
    """
    nu = time.time()
    stada(conn, nu)
    vill = (fjarr or {}).get("behov")
    if not vill:
        slapp(conn, uuid)
        return None, {}
    lista = _datorlista(pa)
    flera = fjarr.get("val")
    har = conn.execute("SELECT dator, beviljat FROM lan WHERE uuid = ? AND utgar > ?",
                       (uuid, nu)).fetchone()
    if klar or fjarr["lage"] not in ("vantar", "kor"):
        if flera and har and fjarr["lage"] == "klart":
            kortid.spara(conn, flera["sort"], har["dator"], nu - har["beviljat"])
        slapp(conn, uuid)
        d = lista.get(fjarr["dator"])
        return (None if not d else {"beviljat": False, "tak": d["tak"], **vill}), {}
    krav = _krav(fjarr, lista)
    kan = val.tillatna(krav, lista)[0]
    # Håller svaret färskt så länge jobb som kan använda datorn hör av sig.
    for namn in kan:
        hemmakrav.skal(namn)
    if fjarr["lage"] == "kor":
        d = lista.get(fjarr["dator"])
        if not d:
            slapp(conn, uuid)
            return None, {}
        # Jobbet kör redan. Det räknas, även om lånet hann gå ut.
        _upsert(conn, uuid, fjarr["dator"], vill, nu)
        _stall_ansprak(conn, fjarr["dator"])
        return _svar(True, vill, d, flera, fjarr["dator"], kan), {}
    if not flera and fjarr["dator"] not in lista:
        slapp(conn, uuid)
        return None, {}
    # Ett beviljat jobb byter inte dator så länge den får ta jobbet.
    vald = har["dator"] if har and har["dator"] in kan else None
    # Ett lån som inte har börjat användas lämnas tillbaka när datorn inte orkar.
    if vald and _hinder(vald, vill["minne_gb"]):
        vald = None
    if har and not vald:
        slapp(conn, uuid)
    nekad = val.nekad(krav, lista) if flera else val.for_stort(
        vill, lista[fjarr["dator"]]["tak"], fjarr["dator"])
    vantar_pa = skal = None
    if nekad or not fjarr.get("lan_onskas", True):
        slapp(conn, uuid)
        vald = None
    elif not vald and (kan or flera):
        vald, skal, vantar_pa = _prova(conn, uuid, krav, lista, nu, ko_tyst, tyst)
    if vald:
        _upsert(conn, uuid, vald, vill, nu)
        _stall_ansprak(conn, vald)
    namn = vald or (kan[0] if kan else fjarr["dator"])
    svar = _svar(bool(vald), vill, lista.get(namn), flera, vald, kan)
    svar.update(vantar_pa=vantar_pa, nekad=nekad)
    andringar = {}
    if flera:
        andringar = {"dator": namn, "kan": kan}
        if skal:
            andringar["skal"] = skal
        elif not vald:
            andringar["skal"] = None
    return svar, andringar


def _svar(beviljat: bool, vill: dict, dator: dict | None, flera: dict | None,
          vald: str | None, kan: list[str]) -> dict:
    svar = {"beviljat": beviljat, "tak": dator["tak"] if dator else None,
            "vantar_pa": None, "nekad": None, **vill}
    if flera:
        svar.update(dator=vald, kan=kan)
    return svar


def aldre_far_starta(conn: sqlite3.Connection, dator: str) -> bool:
    """En klient utan behov tar hela taket och väntar så länge något lån finns."""
    return not _aktiva(conn, dator, time.time())


def oversikt(conn: sqlite3.Connection, dator: dict, tyst: int, paslagen: bool) -> dict | None:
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
            "fria_karnor": max(0, (dator["karnor"] or 0) - hogst["karnor"]),
            "hinder": egenlast.hinder(dator["namn"]),
            # Frågas bara när datorn är påslagen.
            "hoppas_over": hemmakrav.skal(dator["namn"]) if paslagen else None}
