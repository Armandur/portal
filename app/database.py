"""SQLite-lager för portalens schema, tjänster, reservationer och teman."""

import logging
import re
import sqlite3
from datetime import datetime, timezone
from uuid import uuid4

from app.config import DB_PATH

logger = logging.getLogger(__name__)

_SLUG_RE = re.compile(r"^[a-z0-9-]+$")

# Så länge väntar en skrivare på en annan. Standardvärdet 5 s räckte inte när
# maskinen var överlastad. Längre än så bör inte en trådpoolstråd stå still.
BUSY_TIMEOUT = 20.0

_SCHEMA = """
CREATE TABLE IF NOT EXISTS services (
    id INTEGER PRIMARY KEY,
    name TEXT UNIQUE NOT NULL,
    project TEXT NOT NULL,
    port INTEGER UNIQUE,
    pid INTEGER,
    description TEXT,
    url_path TEXT DEFAULT '/',
    docs_path TEXT,
    docs_md TEXT,
    started_by TEXT,
    kind TEXT DEFAULT 'ephemeral',
    unit TEXT,
    autostart INTEGER DEFAULT 0,
    log_path TEXT,
    backlog_project TEXT,
    created_at TEXT,
    updated_at TEXT,
    nere_sedan TEXT,
    stadning_saknas_sedan TEXT,
    stadning_behall INTEGER NOT NULL DEFAULT 0,
    stadning_version TEXT
);

CREATE TABLE IF NOT EXISTS reservations (
    port INTEGER PRIMARY KEY,
    note TEXT,
    reserved_at TEXT
);

CREATE TABLE IF NOT EXISTS shares (
    id INTEGER PRIMARY KEY,
    uid TEXT UNIQUE NOT NULL,
    filename TEXT NOT NULL,
    content_type TEXT,
    size INTEGER,
    description TEXT,
    created_at TEXT NOT NULL,
    expires_at TEXT,
    project TEXT,
    source_path TEXT,
    last_shared_at TEXT
);

CREATE TABLE IF NOT EXISTS ollama_endpoints (
    id INTEGER PRIMARY KEY,
    name TEXT UNIQUE NOT NULL,
    url TEXT NOT NULL,
    description TEXT,
    is_active INTEGER NOT NULL DEFAULT 0,
    stopgap INTEGER NOT NULL DEFAULT 0,
    typ TEXT NOT NULL DEFAULT 'ollama',
    vard TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Anspråken sitter på värden, så endpoints på samma maskin delar dem.
-- En rad uppstår första gången någon tar anspråk på värden.
CREATE TABLE IF NOT EXISTS ollama_vardar (
    name TEXT PRIMARY KEY,
    claimed_by TEXT,
    claimed_until TEXT,
    claim_note TEXT,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS themes (
    id INTEGER PRIMARY KEY,
    name TEXT UNIQUE NOT NULL,
    spec TEXT NOT NULL,
    tokens_css TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""


def get_conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=BUSY_TIMEOUT)
    conn.row_factory = sqlite3.Row
    return conn


def _byt_till_wal(conn: sqlite3.Connection) -> None:
    """I WAL-läget kan alla läsa medan en skrivning pågår.

    Läget sparas i databasfilen. `synchronous` står kvar på FULL, så ett
    strömavbrott tappar inga kvitterade svar. Går bytet inte nu startar
    portalen ändå och försöker vid nästa start.
    """
    try:
        lage = conn.execute("PRAGMA journal_mode=WAL").fetchone()[0]
    except sqlite3.OperationalError as exc:
        logger.warning("Databasen är upptagen och bytte inte till WAL: %s", exc)
        return
    if lage != "wal":
        logger.warning("Databasen bytte inte till WAL utan står kvar i %s.", lage)


def _ensure_column(conn: sqlite3.Connection, table: str, column: str, decl: str) -> None:
    """ALTER TABLE-guard: lägg till kolumn om den saknas (migreringsmönster)."""
    cols = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
    if column not in cols:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")


def _migrate_port_nullable(conn: sqlite3.Connection) -> None:
    """Bygger om services-tabellen om port fortfarande har NOT NULL.

    SQLite kan inte droppa NOT NULL med ALTER TABLE, så tabellen byggs om:
    rename -> ny tabell från _SCHEMA -> kopiera rader -> droppa gamla.
    Idempotent: gör ingenting om port redan tillåter NULL.
    UNIQUE på port behålls (SQLite tillåter flera NULL i UNIQUE-kolumn).
    """
    info = conn.execute("PRAGMA table_info(services)").fetchall()
    port_col = next((r for r in info if r["name"] == "port"), None)
    if port_col is None or not port_col["notnull"]:
        return
    old_cols = {r["name"] for r in info}
    conn.execute("ALTER TABLE services RENAME TO services_old")
    conn.executescript(_SCHEMA)
    new_cols = {r["name"] for r in conn.execute("PRAGMA table_info(services)")}
    col_list = ", ".join(sorted(old_cols & new_cols))
    conn.execute(
        f"INSERT INTO services ({col_list}) SELECT {col_list} FROM services_old"
    )
    conn.execute("DROP TABLE services_old")


def _flytta_ansprak_till_vard(conn: sqlite3.Connection) -> None:
    """Flyttar anspråk från endpointraderna till värdtabellen. Idempotent.

    Anspråken satt förut på endpointen. Kolumnerna ligger kvar i äldre
    databaser, och ett levande anspråk där ska överleva bytet. Efter
    flytten är kolumnerna tomma, så nästa start har inget att flytta.
    """
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(ollama_endpoints)")}
    if "claimed_by" not in cols or not conn.execute(
        "SELECT 1 FROM ollama_endpoints WHERE claimed_by IS NOT NULL"
    ).fetchone():
        return
    conn.execute(
        "INSERT OR IGNORE INTO ollama_vardar"
        " (name, claimed_by, claimed_until, claim_note, updated_at)"
        " SELECT vard, claimed_by, claimed_until, claim_note, updated_at"
        " FROM ollama_endpoints WHERE claimed_by IS NOT NULL"
    )
    conn.execute(
        "UPDATE ollama_endpoints SET claimed_by = NULL, claimed_until = NULL,"
        " claim_note = NULL WHERE claimed_by IS NOT NULL"
    )


def init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = get_conn()
    try:
        _byt_till_wal(conn)
        conn.executescript(_SCHEMA)
        _migrate_port_nullable(conn)
        _ensure_column(conn, "shares", "project", "TEXT")
        _ensure_column(conn, "shares", "source_path", "TEXT")
        _ensure_column(conn, "shares", "last_shared_at", "TEXT")
        _ensure_column(conn, "services", "kind", "TEXT DEFAULT 'ephemeral'")
        _ensure_column(conn, "services", "unit", "TEXT")
        _ensure_column(conn, "services", "autostart", "INTEGER DEFAULT 0")
        _ensure_column(conn, "services", "log_path", "TEXT")
        _ensure_column(conn, "services", "backlog_project", "TEXT")
        # JSON-lista med extra länkar [{label, url_path}] på tjänstens egen port
        _ensure_column(conn, "services", "extra_links", "TEXT")
        _ensure_column(conn, "services", "nere_sedan", "TEXT")
        _ensure_column(conn, "services", "stadning_saknas_sedan", "TEXT")
        _ensure_column(conn, "services", "stadning_behall", "INTEGER NOT NULL DEFAULT 0")
        _ensure_column(conn, "services", "stadning_version", "TEXT")
        if conn.execute("SELECT 1 FROM services WHERE stadning_version IS NULL").fetchone():
            conn.execute(
                "UPDATE services SET stadning_version = lower(hex(randomblob(16))) "
                "WHERE stadning_version IS NULL"
            )
        _ensure_column(conn, "ollama_endpoints", "stopgap", "INTEGER NOT NULL DEFAULT 0")
        # Tjänsttyp i växlaren. Raderna från före typen är alla ollama.
        _ensure_column(conn, "ollama_endpoints", "typ", "TEXT NOT NULL DEFAULT 'ollama'")
        _ensure_column(conn, "ollama_endpoints", "vard", "TEXT")
        # Skriv bara när något saknas, så starten inte väntar på andras lås.
        if conn.execute("SELECT 1 FROM ollama_endpoints WHERE vard IS NULL").fetchone():
            conn.execute("UPDATE ollama_endpoints SET vard = name WHERE vard IS NULL")
        _flytta_ansprak_till_vard(conn)
        conn.commit()
    finally:
        conn.close()


def now_iso() -> str:
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def valid_slug(name: str) -> bool:
    return bool(_SLUG_RE.match(name or ""))


def row_to_dict(row: sqlite3.Row) -> dict:
    return dict(row)


def list_services() -> list[dict]:
    conn = get_conn()
    try:
        # Portlösa dokumentationsposter sorteras sist
        rows = conn.execute(
            "SELECT * FROM services ORDER BY port IS NULL, port"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_service(name: str) -> dict | None:
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM services WHERE name = ?", (name,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def get_service_by_port(port: int) -> dict | None:
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM services WHERE port = ?", (port,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def create_service(data: dict) -> dict:
    """Skapar en tjänst. Port kan vara None (dokumentationspost).
    Kastar sqlite3.IntegrityError vid namn-/portkrock."""
    ts = now_iso()
    conn = get_conn()
    try:
        conn.execute(
            """INSERT INTO services
               (name, project, port, pid, description, url_path, docs_path,
                docs_md, started_by, kind, unit, autostart, log_path,
                backlog_project, extra_links, created_at, updated_at, stadning_version)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                data["name"], data["project"], data.get("port"), data.get("pid"),
                data.get("description"), data.get("url_path") or "/",
                data.get("docs_path"), data.get("docs_md"),
                data.get("started_by"), data.get("kind") or "ephemeral",
                data.get("unit"), int(bool(data.get("autostart"))),
                data.get("log_path"), data.get("backlog_project"),
                data.get("extra_links"), data.get("created_at") or ts, ts, uuid4().hex,
            ),
        )
        # En reservation på porten förbrukas när tjänsten registreras
        if data.get("port") is not None:
            conn.execute("DELETE FROM reservations WHERE port = ?", (data["port"],))
        conn.commit()
    finally:
        conn.close()
    return get_service(data["name"])


def update_service(name: str, fields: dict) -> dict | None:
    """Uppdaterar angivna fält. Returnerar tjänsten eller None om den saknas."""
    allowed = {"project", "port", "pid", "description", "url_path",
               "docs_path", "docs_md", "started_by", "kind", "unit",
               "autostart", "log_path", "backlog_project", "extra_links"}
    updates = {k: v for k, v in fields.items() if k in allowed}
    if not updates:
        return get_service(name)
    updates["updated_at"] = now_iso()
    updates["stadning_version"] = uuid4().hex
    set_clause = ", ".join(f"{k} = ?" for k in updates)
    identity = {k: v for k, v in updates.items() if k in {"port", "pid", "kind", "unit"}}
    changed = " OR ".join(f"{k} IS NOT ?" for k in identity)
    if changed:
        set_clause += (
            f", nere_sedan = CASE WHEN {changed} THEN NULL ELSE nere_sedan END"
            f", stadning_saknas_sedan = CASE WHEN {changed} THEN NULL ELSE stadning_saknas_sedan END"
        )
    conn = get_conn()
    try:
        cur = conn.execute(
            f"UPDATE services SET {set_clause} WHERE name = ?",
            (*updates.values(), *identity.values(), *identity.values(), name),
        )
        conn.commit()
        if cur.rowcount == 0:
            return None
    finally:
        conn.close()
    return get_service(name)


def delete_service(name: str) -> bool:
    conn = get_conn()
    try:
        cur = conn.execute("DELETE FROM services WHERE name = ?", (name,))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def delete_dead_ephemeral_candidate(name: str, port: int, pid: int) -> bool:
    """Raderar kandidaten bara om städningens snapshot fortfarande gäller."""
    conn = get_conn()
    try:
        cur = conn.execute(
            """DELETE FROM services
               WHERE name = ? AND kind = 'ephemeral' AND port = ? AND pid = ?""",
            (name, port, pid),
        )
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()


def upsert_service(data: dict) -> dict:
    """Skapa eller uppdatera tjänst med givet namn (används vid självregistrering)."""
    existing = get_service(data["name"])
    if existing:
        return update_service(data["name"], data)
    return create_service(data)


# --- Namngivna teman (tema-buildern) -----------------------------------------


def list_themes() -> list[dict]:
    conn = get_conn()
    try:
        rows = conn.execute("SELECT * FROM themes ORDER BY name").fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def get_theme(name: str) -> dict | None:
    conn = get_conn()
    try:
        row = conn.execute("SELECT * FROM themes WHERE name = ?", (name,)).fetchone()
        return dict(row) if row else None
    finally:
        conn.close()


def upsert_theme(name: str, spec: str, tokens_css: str) -> dict:
    """Skapar temat, eller uppdaterar spec/tokens_css om namnet redan finns
    (created_at behålls vid uppdatering)."""
    ts = now_iso()
    conn = get_conn()
    try:
        conn.execute(
            """INSERT INTO themes (name, spec, tokens_css, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?)
               ON CONFLICT(name) DO UPDATE SET
                   spec = excluded.spec,
                   tokens_css = excluded.tokens_css,
                   updated_at = excluded.updated_at""",
            (name, spec, tokens_css, ts, ts),
        )
        conn.commit()
    finally:
        conn.close()
    return get_theme(name)


def delete_theme(name: str) -> bool:
    conn = get_conn()
    try:
        cur = conn.execute("DELETE FROM themes WHERE name = ?", (name,))
        conn.commit()
        return cur.rowcount > 0
    finally:
        conn.close()
