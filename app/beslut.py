"""Beslutsvyer: Rasmus svarar per beslut i en sida, agenten läser och svarar.

En vy har ett huvud (titel, underlag, ingress) och en lista kort. Ett kort är
antingen ja/nej på ett förslag eller ett val mellan alternativ, där ett är
rekommenderat. Vet inte än finns på alla kort. Svaren följer kortets id, inte
dess text: agenten skriver ofta om ett kort just för att Rasmus frågat något,
och då ska svaret stå kvar. Ett kort som ändrats efter svaret flaggas i stället.

Definitionen valideras i routen. Här litar modulen på formen.
"""

import json
from datetime import datetime, timedelta

from app import beslutsbilder, testruns
from app.config import PORTAL_PORT, SERVICE_HOST
from app.database import _ensure_column, get_conn

VAL_JA_NEJ = ("ja", "nej")
VET_EJ = "vet-ej"
VALTEXT = {"ja": "Ja", "nej": "Nej", VET_EJ: "Vet inte än", "": "Obesvarat"}
HUVUDFALT = ("titel", "underrubrik", "underlag", "ingress", "agentnamn")
# `svc beslut vanta` hör av sig med några sekunders mellanrum. Har det gått
# längre än så här sedan sist lyssnar ingen agent, och sidan säger det.
LYSSNAR_SEKUNDER = 20

_SCHEMA = """
CREATE TABLE IF NOT EXISTS beslut_vyer (
    id INTEGER PRIMARY KEY,
    slug TEXT UNIQUE NOT NULL,
    huvud TEXT NOT NULL,
    task_ref TEXT,
    project TEXT,
    kommentar TEXT NOT NULL DEFAULT '',
    kommentar_andrad TEXT,
    agent TEXT,
    agent_andrad TEXT,
    created_at TEXT NOT NULL,
    closed_at TEXT,
    skickad_at TEXT,
    lyssnar_at TEXT,
    lyssnar_namn TEXT
);

CREATE TABLE IF NOT EXISTS beslut_kort (
    vy_id INTEGER NOT NULL REFERENCES beslut_vyer(id) ON DELETE CASCADE,
    kort_id TEXT NOT NULL,
    position INTEGER NOT NULL,
    data TEXT NOT NULL,
    andrad TEXT NOT NULL,
    PRIMARY KEY (vy_id, kort_id)
);

CREATE TABLE IF NOT EXISTS beslut_svar (
    vy_id INTEGER NOT NULL REFERENCES beslut_vyer(id) ON DELETE CASCADE,
    kort_id TEXT NOT NULL,
    val TEXT NOT NULL DEFAULT '',
    kommentar TEXT NOT NULL DEFAULT '',
    andrad TEXT,
    agent TEXT,
    agent_andrad TEXT,
    PRIMARY KEY (vy_id, kort_id)
);
"""


class OgiltigtSvar(ValueError):
    """Svaret passar inte kortet. Texten visas för den som svarade."""


class Stangd(ValueError):
    """Vyn är stängd och tar inte emot svar."""


def init_schema() -> None:
    conn = get_conn()
    try:
        conn.executescript(_SCHEMA + beslutsbilder.SCHEMA)
        for kolumn in ("skickad_at", "lyssnar_at", "lyssnar_namn"):
            _ensure_column(conn, "beslut_vyer", kolumn, "TEXT")
        conn.commit()
    finally:
        conn.close()


def _nu() -> str:
    # Mikrosekunder, så ett svar och en omskrivning samma sekund går att ordna.
    return datetime.now().isoformat(timespec="microseconds")


def vy_url(slug: str) -> str:
    return f"http://{SERVICE_HOST}:{PORTAL_PORT}/beslut/{slug}"


def _tillatna_val(kort: dict) -> set[str]:
    if kort.get("alternativ"):
        return {a["id"] for a in kort["alternativ"]} | {VET_EJ, ""}
    return {*VAL_JA_NEJ, VET_EJ, ""}


def _vy_id(conn, slug: str) -> int | None:
    row = conn.execute("SELECT id FROM beslut_vyer WHERE slug = ?", (slug,)).fetchone()
    return row["id"] if row else None


def _skriv_kort(conn, vy_id: int, kort: list[dict]) -> None:
    """Ersätter korten. Ett kort med oförändrat innehåll behåller sin tid."""
    gamla = {
        r["kort_id"]: (r["data"], r["andrad"])
        for r in conn.execute("SELECT kort_id, data, andrad FROM beslut_kort WHERE vy_id = ?", (vy_id,))
    }
    conn.execute("DELETE FROM beslut_kort WHERE vy_id = ?", (vy_id,))
    nu = _nu()
    for pos, k in enumerate(kort, start=1):
        data = json.dumps(k, ensure_ascii=False, sort_keys=True)
        forra = gamla.get(k["id"])
        andrad = forra[1] if forra and forra[0] == data else nu
        conn.execute(
            "INSERT INTO beslut_kort (vy_id, kort_id, position, data, andrad) VALUES (?, ?, ?, ?, ?)",
            (vy_id, k["id"], pos, data, andrad),
        )


def skapa(slug: str, definition: dict, task_ref: str | None = None, project: str | None = None,
          *, bilder: list[beslutsbilder.Bild] | None = None) -> None:
    """Kastar sqlite3.IntegrityError om slugen redan finns."""
    huvud = {f: definition.get(f) for f in HUVUDFALT}
    conn = get_conn()
    try:
        cur = conn.execute(
            "INSERT INTO beslut_vyer (slug, huvud, task_ref, project, created_at) VALUES (?, ?, ?, ?, ?)",
            (slug, json.dumps(huvud, ensure_ascii=False), task_ref, project, _nu()),
        )
        _skriv_kort(conn, cur.lastrowid, definition["beslut"])
        beslutsbilder.ersatt(conn, cur.lastrowid, bilder or [])
        conn.commit()
    finally:
        conn.close()


def uppdatera(slug: str, definition: dict | None = None,
              *, bilder: list[beslutsbilder.Bild] | None = None, **meta) -> bool:
    """Byter definition och/eller task_ref/project. Återöppnar alltid vyn.

    Svaren rörs inte. Ett kort som försvinner behåller sitt svar i tabellen,
    så det kommer tillbaka om kortet läggs in igen med samma id.
    """
    conn = get_conn()
    try:
        vy_id = _vy_id(conn, slug)
        if vy_id is None:
            return False
        if definition is not None:
            huvud = {f: definition.get(f) for f in HUVUDFALT}
            conn.execute("UPDATE beslut_vyer SET huvud = ? WHERE id = ?",
                         (json.dumps(huvud, ensure_ascii=False), vy_id))
            _skriv_kort(conn, vy_id, definition["beslut"])
            beslutsbilder.ersatt(conn, vy_id, bilder or [])
        for falt in ("task_ref", "project"):
            if falt in meta:
                conn.execute(f"UPDATE beslut_vyer SET {falt} = ? WHERE id = ?", (meta[falt] or None, vy_id))
        conn.execute("UPDATE beslut_vyer SET closed_at = NULL WHERE id = ?", (vy_id,))
        conn.commit()
        return True
    finally:
        conn.close()


def sammanfatta(kort: list[dict]) -> dict:
    s = {"total": len(kort), "ja": 0, "nej": 0, "valt": 0, "vet_ej": 0, "obesvarade": 0}
    for k in kort:
        val = k["svar"]["val"]
        if val in VAL_JA_NEJ:
            s[val] += 1
        elif val == VET_EJ:
            s["vet_ej"] += 1
        elif val:
            s["valt"] += 1
        else:
            s["obesvarade"] += 1
    return s


def hamta(slug: str) -> dict | None:
    conn = get_conn()
    try:
        vy = conn.execute("SELECT * FROM beslut_vyer WHERE slug = ?", (slug,)).fetchone()
        if vy is None:
            return None
        svar = {
            r["kort_id"]: dict(r)
            for r in conn.execute("SELECT * FROM beslut_svar WHERE vy_id = ?", (vy["id"],))
        }
        kort = []
        for r in conn.execute(
            "SELECT kort_id, data, andrad FROM beslut_kort WHERE vy_id = ? ORDER BY position", (vy["id"],)
        ):
            k = json.loads(r["data"])
            s = svar.get(r["kort_id"], {})
            k["andrad"] = r["andrad"]
            k["svar"] = {
                "val": s.get("val", ""),
                "kommentar": s.get("kommentar", ""),
                "andrad": s.get("andrad"),
                "agent": s.get("agent"),
                "agent_andrad": s.get("agent_andrad"),
            }
            # Bara Rasmus egna svar räknas. Agentens svar under kortet gör
            # inte att ett omskrivet kort ser genomläst ut.
            k["andrat_efter_svar"] = bool(s.get("andrad") and r["andrad"] > s["andrad"])
            kort.append(k)
    finally:
        conn.close()
    return {
        "slug": vy["slug"],
        **json.loads(vy["huvud"]),
        "task_ref": vy["task_ref"],
        "project": vy["project"],
        "kommentar": vy["kommentar"],
        "kommentar_andrad": vy["kommentar_andrad"],
        "agent": vy["agent"],
        "agent_andrad": vy["agent_andrad"],
        "created_at": vy["created_at"],
        "closed_at": vy["closed_at"],
        "skickad_at": vy["skickad_at"],
        "lyssnar": _lyssnar(vy["lyssnar_at"]),
        "lyssnar_namn": vy["lyssnar_namn"],
        "beslut": kort,
        "summary": sammanfatta(kort),
        "url": vy_url(vy["slug"]),
    }


def lista() -> list[dict]:
    conn = get_conn()
    try:
        slugs = [r["slug"] for r in conn.execute("SELECT slug FROM beslut_vyer ORDER BY created_at DESC")]
    finally:
        conn.close()
    vyer = []
    for slug in slugs:
        v = hamta(slug)
        if v:
            vyer.append({f: v[f] for f in ("slug", "titel", "task_ref", "project", "created_at",
                                           "closed_at", "summary", "url")})
    return vyer


def svara(slug: str, kort_id: str, val: str | None = None, kommentar: str | None = None) -> dict | None:
    """Rasmus svar på ett kort. None om vyn eller kortet saknas.

    Ett utelämnat fält behåller sitt sparade värde.
    """
    conn = get_conn()
    try:
        vy = conn.execute("SELECT id, closed_at FROM beslut_vyer WHERE slug = ?", (slug,)).fetchone()
        if vy is None:
            return None
        if vy["closed_at"]:
            raise Stangd("Beslutsvyn är stängd.")
        row = conn.execute("SELECT data FROM beslut_kort WHERE vy_id = ? AND kort_id = ?",
                           (vy["id"], kort_id)).fetchone()
        if row is None:
            return None
        if val is not None and val not in _tillatna_val(json.loads(row["data"])):
            raise OgiltigtSvar("Valet finns inte på det här kortet.")
        forra = conn.execute("SELECT val, kommentar FROM beslut_svar WHERE vy_id = ? AND kort_id = ?",
                             (vy["id"], kort_id)).fetchone()
        val = val if val is not None else (forra["val"] if forra else "")
        kommentar = kommentar if kommentar is not None else (forra["kommentar"] if forra else "")
        conn.execute(
            """INSERT INTO beslut_svar (vy_id, kort_id, val, kommentar, andrad) VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(vy_id, kort_id) DO UPDATE SET
                 val = excluded.val, kommentar = excluded.kommentar, andrad = excluded.andrad""",
            (vy["id"], kort_id, val, kommentar, _nu()),
        )
        conn.commit()
    finally:
        conn.close()
    return next(k for k in hamta(slug)["beslut"] if k["id"] == kort_id)


def kommentera_vyn(slug: str, kommentar: str) -> dict | None:
    """Rasmus kommentar till hela vyn, inte knuten till något kort."""
    conn = get_conn()
    try:
        vy = conn.execute("SELECT id, closed_at FROM beslut_vyer WHERE slug = ?", (slug,)).fetchone()
        if vy is None:
            return None
        if vy["closed_at"]:
            raise Stangd("Beslutsvyn är stängd.")
        nu = _nu()
        conn.execute("UPDATE beslut_vyer SET kommentar = ?, kommentar_andrad = ? WHERE id = ?",
                     (kommentar, nu, vy["id"]))
        conn.commit()
    finally:
        conn.close()
    return {"kommentar": kommentar, "kommentar_andrad": nu}


def agent_svarar(slug: str, kort_id: str | None, text: str) -> bool:
    """Agentens svar under ett kort, eller under hela vyn när kort_id är None.

    Fungerar även på en stängd vy, så agenten kan svara på en sen fråga.
    """
    conn = get_conn()
    try:
        vy_id = _vy_id(conn, slug)
        if vy_id is None:
            return False
        nu = _nu()
        if kort_id is None:
            conn.execute("UPDATE beslut_vyer SET agent = ?, agent_andrad = ? WHERE id = ?", (text, nu, vy_id))
        else:
            if conn.execute("SELECT 1 FROM beslut_kort WHERE vy_id = ? AND kort_id = ?",
                            (vy_id, kort_id)).fetchone() is None:
                return False
            conn.execute(
                """INSERT INTO beslut_svar (vy_id, kort_id, agent, agent_andrad) VALUES (?, ?, ?, ?)
                   ON CONFLICT(vy_id, kort_id) DO UPDATE SET
                     agent = excluded.agent, agent_andrad = excluded.agent_andrad""",
                (vy_id, kort_id, text, nu),
            )
        conn.commit()
        return True
    finally:
        conn.close()


def _lyssnar(lyssnar_at: str | None) -> bool:
    if not lyssnar_at:
        return False
    return datetime.fromisoformat(lyssnar_at) > datetime.now() - timedelta(seconds=LYSSNAR_SEKUNDER)


def skicka(slug: str) -> dict | None:
    """Rasmus trycker Skicka till agenten. Den som väntar ser att tiden ändras."""
    conn = get_conn()
    try:
        vy = conn.execute("SELECT id, closed_at, lyssnar_at, lyssnar_namn FROM beslut_vyer WHERE slug = ?",
                          (slug,)).fetchone()
        if vy is None:
            return None
        if vy["closed_at"]:
            raise Stangd("Beslutsvyn är stängd.")
        nu = _nu()
        conn.execute("UPDATE beslut_vyer SET skickad_at = ? WHERE id = ?", (nu, vy["id"]))
        conn.commit()
    finally:
        conn.close()
    return {"skickad_at": nu, "lyssnar": _lyssnar(vy["lyssnar_at"]), "lyssnar_namn": vy["lyssnar_namn"]}


def lyssna(slug: str, namn: str | None) -> dict | None:
    """En väntande agent hör av sig. Svarar med det den behöver för att se ett tryck."""
    conn = get_conn()
    try:
        vy = conn.execute("SELECT id, skickad_at, closed_at FROM beslut_vyer WHERE slug = ?", (slug,)).fetchone()
        if vy is None:
            return None
        conn.execute("UPDATE beslut_vyer SET lyssnar_at = ?, lyssnar_namn = ? WHERE id = ?",
                     (_nu(), namn, vy["id"]))
        conn.commit()
    finally:
        conn.close()
    return {"skickad_at": vy["skickad_at"], "closed_at": vy["closed_at"]}


def valtext(kort: dict, val: str) -> str:
    for a in kort.get("alternativ") or []:
        if a["id"] == val:
            return a["text"] + (" (rekommenderat)" if a.get("rekommenderat") else "")
    return VALTEXT.get(val, val)


def _indrag(text: str) -> str:
    return text.replace("\n", "\n   ")


def sammanfattning(vy: dict) -> str:
    """Texten som läggs på tasken när vyn stängs."""
    s = vy["summary"]
    besvarade = s["total"] - s["obesvarade"]
    delar = [f"{s['ja']} ja", f"{s['nej']} nej"]
    if s["valt"]:
        delar.append(f"{s['valt']} val bland alternativ")
    delar.append(f"{s['vet_ej']} vet inte än")
    rader = [
        f"Beslut via portalen: {vy['titel']}",
        vy["url"],
        f"{besvarade} av {s['total']} kort besvarade ({', '.join(delar)}).",
    ]
    for k in vy["beslut"]:
        sv = k["svar"]
        rader += ["", f"[{k['id']}] {k['titel']}", f"   Svar: {valtext(k, sv['val'])}"]
        if sv["kommentar"]:
            rader.append(f"   Kommentar: {_indrag(sv['kommentar'])}")
        if k["andrat_efter_svar"]:
            rader.append("   Kortet ändrades efter svaret.")
    if vy["kommentar"]:
        rader += ["", f"Kommentar till hela vyn: {_indrag(vy['kommentar'])}"]
    return "\n".join(rader)


def stang(slug: str, skriv_till_backlog: bool = True) -> dict | None:
    """Stänger vyn och lägger sammanfattningen på tasken.

    Det ersätter inte agentens eget arbete: besluten ska fortfarande in i
    backlog memory och tasks, och det kan portalen inte bedöma.
    """
    vy = hamta(slug)
    if vy is None:
        return None
    conn = get_conn()
    try:
        conn.execute("UPDATE beslut_vyer SET closed_at = ? WHERE slug = ?", (_nu(), slug))
        conn.commit()
    finally:
        conn.close()
    text = sammanfattning(vy)
    resultat = {"slug": slug, "summary": vy["summary"], "kommentar": text,
                "task_ref": vy["task_ref"], "skriven_till_backlog": False}
    if skriv_till_backlog and vy["task_ref"]:
        ok, fel = testruns.kommentera_task(vy["task_ref"], text)
        resultat["skriven_till_backlog"] = ok
        if fel:
            resultat["fel"] = fel
    return resultat


def ta_bort(slug: str) -> bool:
    conn = get_conn()
    try:
        vy_id = _vy_id(conn, slug)
        if vy_id is None:
            return False
        for tabell in ("beslut_svar", "beslut_kort", "beslut_bilder"):
            conn.execute(f"DELETE FROM {tabell} WHERE vy_id = ?", (vy_id,))
        conn.execute("DELETE FROM beslut_vyer WHERE id = ?", (vy_id,))
        conn.commit()
        return True
    finally:
        conn.close()
