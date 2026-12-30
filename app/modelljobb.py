"""Modelljobb: förlopp, beräknad sluttid och previews för körningar mot modeller.

Klienten skickar hela sitt läge som en ögonblicksbild (`spara`), nyckad på ett
uuid den själv skapat, så klienten kan strypa fritt. Senaste skrivning vinner,
utom när rapporten bevisligen är äldre än den sparade (se `_for_gammal`).
Portalen stämplar mottagningstiden själv och flyttar klientens tider med
skillnaden mellan klockorna, så en maskin med fel klocka ger ändå rätt takt.

Jobb mot en endpoint i ollama-växlaren tar och förlänger växlarens rådgivande
anspråk vid varje rapport, och släpper det när jobbet blir klart. Anspråket
gäller endpointens värd, så ett whisper-jobb och ett ollama-jobb på samma
maskin krockar. Det sker här
och inte i klienten, så varje klient får anspråken gratis.
"""

import json
import logging
import re
import shutil
import sqlite3
import time

from app import config, fjarrjobb, lan, modelljobb_notis, ollama
from app.database import _ensure_column, get_conn

logger = logging.getLogger(__name__)

_UUID_RE = re.compile(r"^[A-Za-z0-9-]{8,64}$")

_SCHEMA = """
CREATE TABLE IF NOT EXISTS modelljobb (
    uuid TEXT PRIMARY KEY,
    beskrivning TEXT NOT NULL,
    projekt TEXT,
    agare TEXT,
    endpoint TEXT,
    host TEXT,
    pid INTEGER,
    version TEXT,
    start REAL NOT NULL,
    senast REAL NOT NULL,
    klar INTEGER NOT NULL DEFAULT 0,
    spar TEXT NOT NULL,
    fel TEXT NOT NULL,
    aktuell TEXT,
    tog_ansprak INTEGER NOT NULL DEFAULT 0,
    ansprak_konflikt TEXT,
    prompt TEXT,
    notis INTEGER NOT NULL DEFAULT 1,
    notis_lage TEXT,
    skickad REAL
);

CREATE TABLE IF NOT EXISTS modelljobb_preview (
    id INTEGER PRIMARY KEY,
    jobb TEXT NOT NULL,
    spar TEXT NOT NULL,
    rubrik TEXT NOT NULL,
    format TEXT NOT NULL DEFAULT 'text',
    indata_text TEXT,
    indata_bild TEXT,
    svar_text TEXT,
    svar_bild TEXT,
    jamfor INTEGER NOT NULL DEFAULT 0,
    meta TEXT,
    skapad REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS modelljobb_preview_jobb ON modelljobb_preview (jobb, spar);
"""

# Klientmodulen som projekten hämtar via /api/modelljobb/klient.py.
KLIENT = config.BASE_DIR / "cli" / "modelljobb.py"

# Hur länge ett anspråk räcker per rapport. Nästa rapport förlänger det, och
# ett kraschat jobb släpper det av sig själv.
ANSPRAK_MINUTER = 30

# Löpande previews per spår. Jämförelsepreviews har ett eget, större tak och
# trängs aldrig undan av de löpande: spåren körs efter varandra, så annars
# hinner första modellens svar försvinna innan nästa modell når samma rubrik.
MAX_LOPANDE = 12
MAX_JAMFOR = 30

TEXT_MAX = 4000
PROMPT_MAX = 20000

# En preview har två delar, och båda kan vara text och/eller bild. Så passar
# samma vy både bildtolkning (bild in, text ut), textjobb (text in, text ut)
# och bildgenerering (text in, bild ut).
DELAR = ("indata", "svar")
FORMAT = ("text", "json")
BILD_MAX_BYTES = 200 * 1024

# Ett jobb som inte hörts av på så här länge räknas som övergivet. Fjärrjobb
# har en kortare gräns, fjarrjobb.AVSLUTAT_TYST_SEKUNDER.
OVERGIVET_SEKUNDER = 6 * 3600

TYST_MIN = 120
ANROP_FASTNAT_MIN = 60

_BILDTYPER = (
    (b"\xff\xd8\xff", "image/jpeg", "jpg"),
    (b"\x89PNG\r\n\x1a\n", "image/png", "png"),
)


class JobbFel(ValueError):
    """Ogiltig indata från klienten."""


def init_schema() -> None:
    conn = get_conn()
    try:
        conn.executescript(_SCHEMA)
        # Kolumner som kom till efter första versionen.
        _ensure_column(conn, "modelljobb", "notis", "INTEGER NOT NULL DEFAULT 1")
        _ensure_column(conn, "modelljobb", "notis_lage", "TEXT")
        # Klientens egen klocka för den sparade rapporten, oskiftad.
        _ensure_column(conn, "modelljobb", "skickad", "REAL")
        _ensure_column(conn, "modelljobb_preview", "meta", "TEXT")
        fjarrjobb.init_schema(conn)
        conn.commit()
    finally:
        conn.close()


def validera_uuid(uuid: str) -> str:
    if not _UUID_RE.match(uuid or ""):
        raise JobbFel("Jobb-id får bara innehålla bokstäver, siffror och bindestreck (8-64 tecken).")
    return uuid


def _katalog(uuid: str):
    return config.MODELLJOBB_DIR / uuid


def _endpointnamn(endpoint: str | None) -> str | None:
    """Namnet i växlaren för en endpoint som anges som namn eller URL."""
    if not endpoint:
        return None
    endpoints = ollama.list_endpoints()
    for e in endpoints:
        if e["name"] == endpoint:
            return e["name"]
    try:
        url = ollama.normalize_url(endpoint)
    except ollama.OllamaError:
        return None
    return next((e["name"] for e in endpoints if e["url"] == url), None)


def _forlang_ansprak(namn: str, agare: str, notis: str, conn: sqlite3.Connection) -> bool:
    """Tar eller förlänger anspråket, men kortar aldrig ett längre eget.

    Svarar True när det inte fanns något eget anspråk innan, alltså när
    jobbet självt tog det.
    """
    befintligt = ollama.las_ansprak(namn, conn)
    eget = bool(befintligt and befintligt["agare"] == agare)
    minuter = max(ANSPRAK_MINUTER, befintligt["minuter_kvar"]) if eget else ANSPRAK_MINUTER
    ollama.gor_ansprak(namn, agare, minuter, notis, conn)
    return not eget


def _hantera_ansprak(data: dict, tidigare: sqlite3.Row | None, namn: str | None,
                     conn: sqlite3.Connection) -> tuple[bool, str | None]:
    """Returnerar (tog_ansprak, konflikt) för jobbraden."""
    tog = bool(tidigare["tog_ansprak"]) if tidigare else False
    agare = data["agare"]
    if not namn or not agare:
        return tog, None
    if data["klar"]:
        # Släpp bara ett anspråk jobbet självt tog. Sessionen kan ha ett eget
        # som ska leva vidare efter det här jobbet.
        if tog:
            try:
                ollama.slapp_ansprak(namn, agare, conn)
            except ollama.AnsprakUpptaget as exc:
                # Någon annan har tagit över, och då är det inte vårt att släppa.
                logger.info("Släppte inte anspråket på %s: %s", namn, exc)
        return False, None
    if (data.get("fjarr") or {}).get("lage") == "vantar":
        # Ett köande jobb använder inte grafikkortet och ska inte hålla det.
        return tog, None
    try:
        tog_nu = _forlang_ansprak(namn, agare, data["beskrivning"], conn)
    except ollama.AnsprakUpptaget as exc:
        return tog, str(exc)
    return tog or tog_nu, None


def _for_gammal(data: dict, tidigare: sqlite3.Row | None) -> bool:
    """En sen rapport som inte får skriva över den sparade.

    Klienten väntar bara 2 s på svar, men portalen kan spara rapporten långt
    senare. `skickad` jämförs rakt av, eftersom båda kommer från samma klocka.
    Ett klart jobb blir aldrig pågående igen, inte heller utan `skickad`.
    """
    if tidigare is None:
        return False
    if tidigare["klar"] and not data["klar"]:
        return True
    ny, sparad = data.get("skickad"), tidigare["skickad"]
    return ny is not None and sparad is not None and ny < sparad


def _svar(uuid: str, fjarr: dict | None, utlaning: dict | None = None) -> dict:
    jobb = hamta(uuid)
    if fjarr:
        # Den sparade datorn gäller, eftersom portalen kan ha valt en annan.
        jobb["styr"] = fjarrjobb.styr(uuid, (jobb.get("fjarr") or fjarr)["dator"], utlaning)
    return jobb


def _behall_skal(fjarr: dict | None, tidigare: sqlite3.Row | None) -> dict | None:
    """Skälet till valet av dator följer jobbet. `_ratt_skal` rensar ett inaktuellt."""
    if not fjarr or not fjarr.get("val") or not tidigare or not tidigare["fjarr"]:
        return fjarr
    forra = json.loads(tidigare["fjarr"])
    return {**fjarr, "skal": forra["skal"]} if forra.get("skal") else fjarr


def _ratt_skal(fjarr: dict) -> dict:
    """Skälet börjar med datorns namn och gäller bara medan jobbet är på den datorn."""
    skal = fjarr.get("skal")
    if skal and not skal.startswith(f"{fjarr['dator']}:"):
        return {**fjarr, "skal": None}
    return fjarr


def spara(uuid: str, data: dict) -> dict:
    """Sparar klientens ögonblicksbild. `data` är redan schemavaliderad.

    Skickar klienten `fjarr` får den även `styr` i svaret.
    """
    uuid = validera_uuid(uuid)
    nu = time.time()
    # Klientens klocka kan gå fel. Med dess sändtid flyttas alla tider till
    # portalens klocka. Utan sändtid litar portalen på klienten.
    skift = nu - data["skickad"] if data.get("skickad") else 0.0

    def flytta(t):
        return t + skift if t is not None else None

    spar = []
    for s in data["spar"]:
        spar.append({**s, "start": flytta(s.get("start")), "slut": flytta(s.get("slut")),
                     "anrop_start": flytta(s.get("anrop_start"))})
    fel = [{**f, "tid": flytta(f.get("tid")) or nu} for f in data["fel"][-20:]]

    fjarr = data.get("fjarr")
    if fjarr and fjarr.get("behov") is not None:
        fjarr = {**fjarr, "behov": lan.behov(fjarr["behov"], fjarr.get("kraver_gpu", False))}
        if fjarr.get("val") is None:
            fjarr.pop("val", None)
    elif fjarr:
        # Äldre klienter ska få tillbaka exakt de fält de skickade.
        fjarr = {k: v for k, v in fjarr.items() if k not in ("behov", "lan_onskas", "val")}
    data = {**data, "fjarr": fjarr}
    # Utlåningen sköter anspråket för jobb med behov, så att flera kan dela det.
    namn = None if fjarr and fjarr.get("behov") else _endpointnamn(data["endpoint"])
    with get_conn() as conn:
        # Skrivlåset före läsningen, så två rapporter inte kan gå om varandra.
        conn.execute("BEGIN IMMEDIATE")
        tidigare = conn.execute("SELECT * FROM modelljobb WHERE uuid = ?", (uuid,)).fetchone()
        if _for_gammal(data, tidigare):
            conn.rollback()
            return _svar(uuid, fjarr)
        start = flytta(data.get("start")) or (tidigare["start"] if tidigare else nu)
        fjarr = _behall_skal(fjarr, tidigare)
        tog, konflikt = _hantera_ansprak(data, tidigare, namn, conn)
        conn.execute(
            """INSERT INTO modelljobb (uuid, beskrivning, projekt, agare, endpoint, host,
                   pid, version, start, senast, klar, spar, fel, aktuell, tog_ansprak,
                   ansprak_konflikt, prompt, notis, fjarr, skickad, vantat_fran, konr)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,
                   (SELECT COALESCE(MAX(konr), 0) + 1 FROM modelljobb))
               ON CONFLICT(uuid) DO UPDATE SET
                   beskrivning = excluded.beskrivning, projekt = excluded.projekt,
                   agare = excluded.agare, endpoint = excluded.endpoint,
                   host = excluded.host, pid = excluded.pid, version = excluded.version,
                   start = excluded.start, senast = excluded.senast, klar = excluded.klar,
                   spar = excluded.spar, fel = excluded.fel, aktuell = excluded.aktuell,
                   tog_ansprak = excluded.tog_ansprak,
                   ansprak_konflikt = excluded.ansprak_konflikt,
                   prompt = excluded.prompt, notis = excluded.notis,
                   fjarr = excluded.fjarr,
                   skickad = COALESCE(excluded.skickad, modelljobb.skickad),
                   vantat_fran = COALESCE(modelljobb.vantat_fran, excluded.vantat_fran),
                   konr = COALESCE(modelljobb.konr, excluded.konr)""",
            (
                uuid, data["beskrivning"], data.get("projekt"), data.get("agare"),
                data.get("endpoint"), data.get("host"), data.get("pid"), data.get("version"),
                start, nu, int(data["klar"]), json.dumps(spar, ensure_ascii=False),
                json.dumps(fel, ensure_ascii=False),
                json.dumps(data.get("aktuell"), ensure_ascii=False) if data.get("aktuell") else None,
                int(tog), konflikt, data.get("prompt"), int(data.get("notis", True)),
                json.dumps(fjarr, ensure_ascii=False) if fjarr else None,
                data.get("skickad"),
                nu if fjarr and fjarr.get("lage") == "vantar" else None,
            ),
        )
        utlaning, andringar = fjarrjobb.lan_efter_rapport(conn, uuid, fjarr, data["klar"])
        if andringar:
            fjarr = _ratt_skal({**fjarr, **andringar})
            conn.execute("UPDATE modelljobb SET fjarr = ? WHERE uuid = ?",
                         (json.dumps(fjarr, ensure_ascii=False), uuid))
    jobb = _svar(uuid, fjarr, utlaning)
    modelljobb_notis.efter_rapport(jobb, var_klar=bool(tidigare and tidigare["klar"]))
    return jobb


def _berakna_spar(s: dict, nu: float) -> dict:
    """Förlopp, takt och tid kvar för ett spår. Samma logik som storstil_status."""
    klara, totalt, fran = s["klara"], s.get("totalt"), s.get("fran") or 0
    start, slut = s.get("start"), s.get("slut")
    gjorda = klara - fran
    tid = ((slut or nu) - start) if start else 0
    per_enhet = round(tid / gjorda, 1) if gjorda > 0 and tid > 0 else None
    kvar = None
    if per_enhet and totalt is not None and not slut:
        kvar = round(max(0, totalt - klara) * per_enhet)
    lage = "klar" if slut else "pågår" if start else "väntar"

    # Ett anrop som väntat mycket längre än spårets takt har troligen fastnat,
    # t.ex. i en upprepning som aldrig når ett stopptecken.
    anrop_start = s.get("anrop_start")
    vantar = round(nu - anrop_start) if anrop_start and not slut else None
    fastnat = vantar is not None and vantar > max(ANROP_FASTNAT_MIN, 5 * (per_enhet or 0))
    tokens, eval_s = s.get("tokens"), s.get("eval_s")
    tok_per_s = round(tokens / eval_s, 1) if tokens and eval_s and eval_s >= 0.001 else None
    procent = None
    if totalt:
        procent = min(100, round(100 * klara / totalt))
    elif totalt == 0:
        procent = 100
    return {**s, "procent": procent, "per_enhet": per_enhet, "kvar_sekunder": kvar, "lage": lage,
            "vantar_sekunder": vantar, "fastnat": fastnat, "tok_per_s": tok_per_s}


def _previews(conn: sqlite3.Connection, uuid: str) -> list[dict]:
    rows = conn.execute(
        "SELECT * FROM modelljobb_preview WHERE jobb = ? ORDER BY skapad DESC, id DESC",
        (uuid,),
    ).fetchall()
    def bild(r, del_):
        if not r[f"{del_}_bild"]:
            return None
        return f"/api/modelljobb/{uuid}/preview/{r['id']}/{del_}"

    return [
        {
            "id": r["id"],
            "spar": r["spar"],
            "rubrik": r["rubrik"],
            "format": r["format"],
            "jamfor": bool(r["jamfor"]),
            "meta": json.loads(r["meta"]) if r["meta"] else None,
            "skapad": r["skapad"],
            **{d: {"text": r[f"{d}_text"], "bild": bild(r, d)} for d in DELAR},
        }
        for r in rows
    ]


def berakna(row: sqlite3.Row, conn: sqlite3.Connection, nu: float) -> dict:
    spar = [_berakna_spar(s, nu) for s in json.loads(row["spar"])]
    klar = bool(row["klar"])
    sedan = round(nu - row["senast"])

    # Sluttid för hela jobbet bara när varje återstående spår har en takt.
    # Ett spår som inte startat har ingen, och då gissar sidan inte.
    kvar = 0
    for s in spar:
        if s["lage"] == "klar":
            continue
        if s["kvar_sekunder"] is None:
            kvar = None
            break
        kvar += s["kvar_sekunder"]

    takter = [s["per_enhet"] for s in spar if s["per_enhet"]]
    grans = max(TYST_MIN, 3 * max(takter)) if takter else TYST_MIN
    grans_overgivet = fjarrjobb.AVSLUTAT_TYST_SEKUNDER if row["fjarr"] else OVERGIVET_SEKUNDER
    overgivet = not klar and sedan > grans_overgivet
    return {
        "uuid": row["uuid"],
        "beskrivning": row["beskrivning"],
        "projekt": row["projekt"],
        "agare": row["agare"],
        "endpoint": row["endpoint"],
        "endpointnamn": _endpointnamn(row["endpoint"]),
        "host": row["host"],
        "pid": row["pid"],
        "version": row["version"],
        "start": row["start"],
        "senast": row["senast"],
        "sedan": sedan,
        "tid": round((row["senast"] if klar else nu) - row["start"]),
        "klar": klar,
        "overgivet": overgivet,
        "tyst": not klar and not overgivet and sedan > grans,
        "tyst_grans": round(grans),
        "kvar_sekunder": None if klar else kvar,
        "spar": spar,
        "fel": json.loads(row["fel"]),
        "aktuell": json.loads(row["aktuell"]) if row["aktuell"] else None,
        "tog_ansprak": bool(row["tog_ansprak"]),
        "ansprak_konflikt": row["ansprak_konflikt"],
        "prompt": row["prompt"],
        "notis": bool(row["notis"]),
        "notis_lage": row["notis_lage"],
        "previews": _previews(conn, row["uuid"]),
        **_fjarrfalt(row),
    }


def _fjarrfalt(row: sqlite3.Row) -> dict:
    """Bara för fjärrjobb, så svaret till övriga klienter är oförändrat."""
    if not row["fjarr"]:
        return {}
    return {"fjarr": json.loads(row["fjarr"]), "avbryt_begard": row["avbryt_begard"], "konr": row["konr"]}


def hamta(uuid: str) -> dict | None:
    validera_uuid(uuid)
    with get_conn() as conn:
        row = conn.execute("SELECT * FROM modelljobb WHERE uuid = ?", (uuid,)).fetchone()
        return berakna(row, conn, time.time()) if row else None


def lista() -> dict:
    """Pågående jobb och de som avslutats eller övergetts, nyast först."""
    stada()
    nu = time.time()
    with get_conn() as conn:
        rows = conn.execute("SELECT * FROM modelljobb ORDER BY start DESC").fetchall()
        jobb = [berakna(r, conn, nu) for r in rows]
    pagaende = [j for j in jobb if not j["klar"] and not j["overgivet"]]
    avslutade = [j for j in jobb if j["klar"] or j["overgivet"]]
    avslutade.sort(key=lambda j: j["senast"], reverse=True)
    return {"pagaende": pagaende, "avslutade": avslutade}


def ta_bort(uuid: str) -> bool:
    validera_uuid(uuid)
    with get_conn() as conn:
        lan.slapp(conn, uuid)
        cur = conn.execute("DELETE FROM modelljobb WHERE uuid = ?", (uuid,))
        conn.execute("DELETE FROM modelljobb_preview WHERE jobb = ?", (uuid,))
    shutil.rmtree(_katalog(uuid), ignore_errors=True)
    return cur.rowcount > 0


def stada() -> int:
    """Tar bort jobb som inte hörts av på TTL-tiden, med previews och bilder."""
    grans = time.time() - config.MODELLJOBB_TTL_DAGAR * 86400
    with get_conn() as conn:
        gamla = [r["uuid"] for r in conn.execute(
            "SELECT uuid FROM modelljobb WHERE senast < ?", (grans,)
        ).fetchall()]
    for uuid in gamla:
        ta_bort(uuid)
    return len(gamla)


def _bildtyp(data: bytes) -> tuple[str, str]:
    """Typen ur filens magiska bytes. Klientens påstådda typ litar vi inte på."""
    for magi, typ, andelse in _BILDTYPER:
        if data.startswith(magi):
            return typ, andelse
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp", "webp"
    raise JobbFel("Bilden måste vara JPEG, PNG eller WebP.")


def lagg_till_preview(uuid: str, spar: str, rubrik: str, delar: dict,
                      format: str = "text", jamfor: bool = False, meta: dict | None = None) -> dict:
    """`delar` är {"indata"|"svar": {"text": str|None, "bild": bytes|None}}."""
    validera_uuid(uuid)
    if format not in FORMAT:
        raise JobbFel(f"Formatet måste vara ett av: {', '.join(FORMAT)}.")
    bilder = {}
    for del_ in DELAR:
        bild = (delar.get(del_) or {}).get("bild")
        if bild is None:
            continue
        if len(bild) > BILD_MAX_BYTES:
            raise JobbFel(f"Bilden är för stor (max {BILD_MAX_BYTES // 1024} kB). Skala ner den först.")
        bilder[del_] = (bild, _bildtyp(bild)[1])
    texter = [((delar.get(d) or {}).get("text") or "")[:TEXT_MAX] or None for d in DELAR]
    with get_conn() as conn:
        if not conn.execute("SELECT 1 FROM modelljobb WHERE uuid = ?", (uuid,)).fetchone():
            raise LookupError(uuid)
        cur = conn.execute(
            "INSERT INTO modelljobb_preview (jobb, spar, rubrik, format, indata_text, svar_text,"
            " jamfor, meta, skapad) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (uuid, spar, rubrik, format, *texter, int(jamfor),
             json.dumps(meta, ensure_ascii=False) if meta else None, time.time()),
        )
        pid = cur.lastrowid
        for del_, (bild, andelse) in bilder.items():
            filnamn = f"{pid}-{del_}.{andelse}"
            _katalog(uuid).mkdir(parents=True, exist_ok=True)
            (_katalog(uuid) / filnamn).write_bytes(bild)
            conn.execute(f"UPDATE modelljobb_preview SET {del_}_bild = ? WHERE id = ?", (filnamn, pid))
        _trimma(conn, uuid, spar, jamfor, MAX_JAMFOR if jamfor else MAX_LOPANDE)
    return {"id": pid}


def _trimma(conn: sqlite3.Connection, uuid: str, spar: str, jamfor: bool, tak: int) -> None:
    overflodiga = conn.execute(
        "SELECT id, indata_bild, svar_bild FROM modelljobb_preview"
        " WHERE jobb = ? AND spar = ? AND jamfor = ?"
        " ORDER BY skapad DESC, id DESC LIMIT -1 OFFSET ?",
        (uuid, spar, int(jamfor), tak),
    ).fetchall()
    for r in overflodiga:
        conn.execute("DELETE FROM modelljobb_preview WHERE id = ?", (r["id"],))
        for filnamn in (r["indata_bild"], r["svar_bild"]):
            if filnamn:
                (_katalog(uuid) / filnamn).unlink(missing_ok=True)


def preview_bild(uuid: str, preview_id: int, del_: str) -> tuple[bytes, str] | None:
    validera_uuid(uuid)
    if del_ not in DELAR:
        return None
    with get_conn() as conn:
        row = conn.execute(
            f"SELECT {del_}_bild AS bild FROM modelljobb_preview WHERE id = ? AND jobb = ?",
            (preview_id, uuid),
        ).fetchone()
    if not row or not row["bild"]:
        return None
    try:
        data = (_katalog(uuid) / row["bild"]).read_bytes()
    except OSError:
        return None
    return data, _bildtyp(data)[0]
