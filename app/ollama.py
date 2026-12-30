"""Växlaren: vilken modellserver projekten ska prata med, per tjänsttyp.

Portalen äger valet. Klienter frågar `GET /api/ollama/active` och får en
bas-URL tillbaka, så en flytt mellan TERVO2 och en annan maskin inte kräver
att varje projekt redigeras.

Varje endpoint har en tjänsttyp (`TYPER`), och varje typ har sin egen aktiva
rad. Den gamla vägen svarar bara med ollama, eftersom varje klient där bygger
`{url}/api/chat` på svaret och skulle gå sönder av en whisper-adress.

Anspråken sitter på värden, inte på endpointen. Ollama och whisper på samma
maskin delar grafikminnet, så ett anspråk via den ena gäller också den andra.
Varje endpoint pekar på en värd (`vard`), som är endpointens namn om inget
annat anges.

Läsvägen är en ren databasuppslagning utan nätverksanrop. Varje LLM-anrop i
varje projekt passerar den, så den får inte betala för en hälsokoll.
Livskontrollen ligger i `probe()`, som bara kortet anropar.
"""

import json
import re
import sqlite3
import urllib.error
import urllib.request
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone

from app.database import get_conn

_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,31}$")

# Portalen seedar den här vid start, så den aldrig svarar utan aktiv
# endpoint. TERVO2 gällde innan växlaren fanns.
_SEED = ("tervo2", "http://192.168.1.2:11434", "Unraid-servern, RTX 2080 Ti")

PROBE_TIMEOUT = 2.0

TYPER = ("ollama", "whisper")


class OllamaError(ValueError):
    """Ogiltig indata från användare eller API-klient."""


class OkandEndpoint(OllamaError):
    """Namnet finns inte i registret."""


class AnsprakUpptaget(OllamaError):
    """Någon annan har ett levande anspråk."""


# Anspråket hämtas från värden. Kolumnerna räknas upp, eftersom äldre
# databaser har kvar oanvända anspråkskolumner på endpointraden.
_SELECT = (
    "SELECT e.name, e.url, e.description, e.is_active, e.stopgap, e.typ, e.vard,"
    " v.claimed_by, v.claimed_until, v.claim_note"
    " FROM ollama_endpoints e LEFT JOIN ollama_vardar v ON v.name = e.vard"
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


MAX_ANSPRAK_MINUTER = 24 * 60


def _ansprak(row: sqlite3.Row | None) -> dict | None:
    """Aktivt anspråk, eller None om det saknas eller gått ut.

    Anspråket är rådgivande, precis som filanspråken i `arbetar`. Det hindrar
    ingen från att skicka jobb - det talar om att någon annan är igång, och
    upphör av sig självt så ett glömt anspråk inte låser maskinen för alltid.
    """
    if row is None or not row["claimed_by"] or not row["claimed_until"]:
        return None
    try:
        slut = datetime.fromisoformat(row["claimed_until"])
    except ValueError:
        return None
    kvar = (slut - datetime.now(timezone.utc)).total_seconds()
    if kvar <= 0:
        return None
    return {
        "agare": row["claimed_by"],
        "till": row["claimed_until"],
        "minuter_kvar": round(kvar / 60),
        "notis": row["claim_note"],
    }


def _row(row: sqlite3.Row) -> dict:
    return {
        "name": row["name"],
        "url": row["url"],
        "description": row["description"],
        "is_active": bool(row["is_active"]),
        "stopgap": bool(row["stopgap"]),
        "typ": row["typ"],
        "vard": row["vard"],
        "ansprak": _ansprak(row),
    }


def normalize_url(url: str) -> str:
    """Validerar och trimmar en endpoint-URL.

    Funktionen klipper bort avslutande snedstreck. Klienterna sätter ihop
    `{url}/api/chat` och ska slippa gissa om basen redan har ett.
    """
    url = (url or "").strip().rstrip("/")
    if not url.startswith(("http://", "https://")):
        raise OllamaError("Adressen måste börja med http:// eller https://")
    if len(url) > 300:
        raise OllamaError("Adressen är för lång.")
    return url


def validate_name(name: str) -> str:
    name = (name or "").strip().lower()
    if not _NAME_RE.match(name):
        raise OllamaError(
            "Namnet får bara innehålla små bokstäver, siffror och bindestreck "
            "(max 32 tecken)."
        )
    return name


def validate_typ(typ: str) -> str:
    typ = (typ or "").strip().lower()
    if typ not in TYPER:
        raise OllamaError(f"Okänd tjänsttyp. Välj en av: {', '.join(TYPER)}.")
    return typ


def ensure_seed() -> None:
    """Skapar default-endpointen om ingen ollama-rad finns. Idempotent."""
    with get_conn() as conn:
        if conn.execute(
            "SELECT 1 FROM ollama_endpoints WHERE typ = 'ollama' LIMIT 1"
        ).fetchone():
            return
        name, url, desc = _SEED
        now = _now()
        conn.execute(
            "INSERT INTO ollama_endpoints"
            " (name, url, description, is_active, vard, created_at, updated_at)"
            " VALUES (?, ?, ?, 1, ?, ?, ?)",
            (name, url, desc, name, now, now),
        )


def list_endpoints() -> list[dict]:
    with get_conn() as conn:
        rows = conn.execute(
            f"{_SELECT} ORDER BY e.typ, e.is_active DESC, e.name"
        ).fetchall()
    return [_row(r) for r in rows]


def get_active(typ: str = "ollama") -> dict | None:
    """Aktiv endpoint för en tjänsttyp. Ren databasläsning, inget nätverk."""
    with get_conn() as conn:
        row = conn.execute(
            f"{_SELECT} WHERE e.is_active = 1 AND e.typ = ? ORDER BY e.name LIMIT 1",
            (typ,),
        ).fetchone()
    return _row(row) if row else None


def set_active(name: str) -> dict | None:
    """Gör en endpoint aktiv inom sin typ. Returnerar None om namnet saknas.

    Samma transaktion nollställer den gamla och sätter den nya. Ett avbrott
    kan därför aldrig lämna typen utan aktiv endpoint. Andra typer rörs inte,
    så ett byte av whisper-server flyttar inte ollama-trafiken.
    """
    name = validate_name(name)
    with get_conn() as conn:
        row = conn.execute(
            "SELECT typ FROM ollama_endpoints WHERE name = ?", (name,)
        ).fetchone()
        if row is None:
            return None
        conn.execute(
            "UPDATE ollama_endpoints SET is_active = 0 WHERE is_active = 1 AND typ = ?",
            (row["typ"],),
        )
        conn.execute(
            "UPDATE ollama_endpoints SET is_active = 1, updated_at = ? WHERE name = ?",
            (_now(), name),
        )
    return get_active(row["typ"])


def add_endpoint(
    name: str,
    url: str,
    description: str | None = None,
    stopgap: bool = False,
    typ: str | None = None,
    vard: str | None = None,
) -> dict:
    """Lägger till eller uppdaterar en endpoint.

    Utelämnad typ betyder ollama för en ny rad och oförändrad typ för en
    befintlig. En befintlig rad kan inte byta typ. Utelämnad värd betyder endpointens namn för en ny rad och
    oförändrad värd för en befintlig, så en uppdatering inte tyst bryter
    ett delat anspråk. Den första raden av en typ blir aktiv, så varje typ
    som finns också har ett svar.
    """
    name = validate_name(name)
    url = normalize_url(url)
    typ = validate_typ(typ) if typ is not None else None
    vard = validate_name(vard) if vard else None
    now = _now()
    desc = (description or "").strip() or None
    with get_conn() as conn:
        befintlig = conn.execute(
            "SELECT typ, is_active, vard FROM ollama_endpoints WHERE name = ?", (name,)
        ).fetchone()
        if befintlig is None:
            typ = typ or "ollama"
            conn.execute(
                "INSERT INTO ollama_endpoints (name, url, description, is_active,"
                " stopgap, typ, vard, created_at, updated_at)"
                " VALUES (?, ?, ?, 0, ?, ?, ?, ?, ?)",
                (name, url, desc, int(stopgap), typ, vard or name, now, now),
            )
        else:
            # Typbyte nekas helt. En whisper som blev ollama av misstag kunde
            # annars växlas in och ge ollama-klienterna en whisper-adress.
            if typ and typ != befintlig["typ"]:
                raise OllamaError(
                    f"{name} är registrerad som {befintlig['typ']} och kan inte byta "
                    "typ. Ta bort den och lägg till den igen med den nya typen."
                )
            typ = typ or befintlig["typ"]
            conn.execute(
                "UPDATE ollama_endpoints SET url = ?, description = ?, stopgap = ?,"
                " typ = ?, vard = ?, updated_at = ? WHERE name = ?",
                (url, desc, int(stopgap), typ, vard or befintlig["vard"], now, name),
            )
        if not conn.execute(
            "SELECT 1 FROM ollama_endpoints WHERE is_active = 1 AND typ = ?", (typ,)
        ).fetchone():
            conn.execute(
                "UPDATE ollama_endpoints SET is_active = 1 WHERE name = ?", (name,)
            )
    with get_conn() as conn:
        row = conn.execute(f"{_SELECT} WHERE e.name = ?", (name,)).fetchone()
    return _row(row)


def delete_endpoint(name: str) -> bool:
    """Tar bort en endpoint. Den aktiva i sin typ går inte att ta bort.

    Undantaget är den enda raden av en annan typ än ollama. Den är alltid
    aktiv och skulle annars sitta fast. Efteråt svarar `/active/{typ}` 503,
    som innan typen hade någon rad. Ollama har alltid ett svar, eftersom
    varje LLM-klient i varje projekt frågar efter det.
    """
    name = validate_name(name)
    with get_conn() as conn:
        row = conn.execute(
            "SELECT is_active, typ FROM ollama_endpoints WHERE name = ?", (name,)
        ).fetchone()
        if row is None:
            return False
        ensam = conn.execute(
            "SELECT COUNT(*) FROM ollama_endpoints WHERE typ = ?", (row["typ"],)
        ).fetchone()[0] == 1
        if row["is_active"] and not (ensam and row["typ"] != "ollama"):
            raise OllamaError(
                "Den aktiva endpointen går inte att ta bort - växla till en "
                "annan först."
            )
        conn.execute("DELETE FROM ollama_endpoints WHERE name = ?", (name,))
    return True


def _koppling(conn: sqlite3.Connection | None):
    """Anroparens transaktion när den finns, annars en egen.

    Den som redan håller skrivlåset måste ta anspråket på samma anslutning.
    En ny anslutning skulle vänta på låset tills den gav upp.
    """
    return nullcontext(conn) if conn else get_conn()


def vard_for(name: str, conn: sqlite3.Connection | None = None) -> str:
    """Värden en endpoint pekar på. Anspråken gäller värden."""
    name = validate_name(name)
    with _koppling(conn) as conn:
        row = conn.execute(
            "SELECT vard FROM ollama_endpoints WHERE name = ?", (name,)
        ).fetchone()
    if row is None:
        raise OkandEndpoint(f"Ingen endpoint med namnet '{name}' finns.")
    return row["vard"]


def _las_vard(vard: str, conn: sqlite3.Connection | None = None) -> dict | None:
    with _koppling(conn) as conn:
        row = conn.execute(
            "SELECT * FROM ollama_vardar WHERE name = ?", (vard,)
        ).fetchone()
    return _ansprak(row)


def las_ansprak(name: str, conn: sqlite3.Connection | None = None) -> dict | None:
    """Anspråket på endpointens värd. Ren databasläsning, ingen nätverkstrafik.

    En session som frågar "är någon igång?" före varje batch ska inte betala
    en rundtur till ollama-värden för svaret.
    """
    return _las_vard(vard_for(name, conn), conn)


def gor_ansprak(name: str, agare: str, minuter: int, notis: str | None = None,
                conn: sqlite3.Connection | None = None) -> dict:
    """Tar anspråk på endpointens värd. Skriver över ett utgånget anspråk.

    Ett levande anspråk från någon annan avvisas - inte för att spärra
    maskinen, utan för att två sessioner som båda tror sig äga den är värre
    än en som får veta att den ska vänta. Anspråket gäller alla endpoints
    på samma värd.
    """
    vard = vard_for(name, conn)
    agare = (agare or "").strip()
    if not agare:
        raise OllamaError("Anspråket behöver en ägare - vem är det som kör?")
    if len(agare) > 80:
        raise OllamaError("Ägarnamnet är för långt (max 80 tecken).")
    if not 1 <= minuter <= MAX_ANSPRAK_MINUTER:
        raise OllamaError(
            f"Anspråket måste gälla mellan 1 och {MAX_ANSPRAK_MINUTER} minuter."
        )

    befintligt = _las_vard(vard, conn)
    if befintligt and befintligt["agare"] != agare:
        raise AnsprakUpptaget(
            f"{befintligt['agare']} har anspråk på värden {vard} i "
            f"{befintligt['minuter_kvar']} minuter till."
        )

    till = (datetime.now(timezone.utc) + timedelta(minutes=minuter)).isoformat()
    with _koppling(conn) as c:
        c.execute(
            "INSERT INTO ollama_vardar"
            " (name, claimed_by, claimed_until, claim_note, updated_at)"
            " VALUES (?, ?, ?, ?, ?) ON CONFLICT(name) DO UPDATE SET"
            " claimed_by = excluded.claimed_by, claimed_until = excluded.claimed_until,"
            " claim_note = excluded.claim_note, updated_at = excluded.updated_at",
            (vard, agare, till, (notis or "").strip() or None, _now()),
        )
    return _las_vard(vard, conn)


def slapp_ansprak(name: str, agare: str | None = None,
                  conn: sqlite3.Connection | None = None) -> bool:
    """Släpper anspråket på endpointens värd. Med ägare släpps bara det egna."""
    vard = vard_for(name, conn)
    befintligt = _las_vard(vard, conn)
    if befintligt is None:
        return False
    if agare and befintligt["agare"] != agare:
        raise AnsprakUpptaget(
            f"Anspråket på värden {vard} tillhör {befintligt['agare']}, inte {agare}."
        )
    with _koppling(conn) as c:
        c.execute(
            "UPDATE ollama_vardar SET claimed_by = NULL, claimed_until = NULL,"
            " claim_note = NULL, updated_at = ? WHERE name = ?",
            (_now(), vard),
        )
    return True


def _hamta(url: str, timeout: float) -> dict | None:
    """GET som returnerar None i stället för att kasta när servern tiger."""
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (urllib.error.URLError, OSError, ValueError):
        return None


def _minuter_kvar(expires_at: str | None) -> int | None:
    """Minuter tills keep-alive lastar ur modellen.

    Ollama svarar med sin egen lokala tid plus offset, så jämförelsen sker i
    UTC. Ett oläsbart värde ger None i stället för att fälla hela probet.
    """
    if not expires_at:
        return None
    try:
        slut = datetime.fromisoformat(expires_at)
    except ValueError:
        return None
    if slut.tzinfo is None:
        return None
    kvar = (slut - datetime.now(timezone.utc)).total_seconds()
    return max(0, round(kvar / 60))


def _laddade(ps: dict | None) -> list[dict]:
    rader = []
    for m in (ps or {}).get("models", []):
        storlek, i_vram = m.get("size") or 0, m.get("size_vram") or 0
        rader.append({
            "namn": m.get("name"),
            "storlek_gb": round(storlek / 1e9, 1) if storlek else None,
            "gpu_procent": round(i_vram / storlek * 100) if storlek else None,
            "context": m.get("context_length"),
            "minuter_kvar": _minuter_kvar(m.get("expires_at")),
        })
    return rader


def probe(url: str, timeout: float = PROBE_TIMEOUT) -> dict:
    """Frågar en endpoint om den lever, vad den har och vad som är laddat.

    Funktionen returnerar alltid en dict. En nedsläckt Windows-burk är ett
    väntat utfall här, inte ett fel att kasta uppåt.

    Modellistan avgör om servern lever. Svarar den inte hoppas de två andra
    anropen över, så en död endpoint kostar en timeout och inte tre.
    """
    tags = _hamta(f"{url}/api/tags", timeout)
    if tags is None:
        return {"up": False, "models": [], "laddade": [], "version": None}
    ps = _hamta(f"{url}/api/ps", timeout)
    version = (_hamta(f"{url}/api/version", timeout) or {}).get("version")
    return {
        "up": True,
        "models": [m["name"] for m in tags.get("models", []) if "name" in m],
        "laddade": _laddade(ps),
        "version": version,
    }
