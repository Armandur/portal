"""Lagring och livscykel för delade filer."""

import logging
import os
import shutil
import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import mkdtemp

from app.config import SHARE_DIR, SHARE_TTL_MINUTES
from app.database import get_conn, now_iso

logger = logging.getLogger(__name__)


def share_path(share: dict) -> Path:
    return SHARE_DIR / share["uid"] / share["filename"]


def expiry(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def expired(share: dict, now: datetime) -> bool:
    when = expiry(share["expires_at"])
    return when is not None and when <= now


def _remove_directory(directory: Path) -> None:
    try:
        shutil.rmtree(directory)
    except FileNotFoundError:
        pass
    except OSError:
        logger.exception("Kunde inte städa delningen %s.", directory.name)


def _replace_file(conn: sqlite3.Connection, path: Path, content: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = Path(mkdtemp(dir=path.parent))
    try:
        staged = temporary / "ny"
        previous = temporary / "forra"
        staged.write_bytes(content)
        if path.is_file():
            os.link(path, previous)
        os.replace(staged, path)
        try:
            conn.commit()
        except sqlite3.Error:
            if previous.exists():
                os.replace(previous, path)
            else:
                path.unlink()
            raise
    finally:
        _remove_directory(temporary)


def create_share(
    uid: str, filename: str, content: bytes, content_type: str | None,
    description: str | None, ttl_minutes: int | None,
    *, project: str | None = None, source_path: str | bytes | None = None,
    new_link: bool = False,
) -> dict:
    with closing(get_conn()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        now = datetime.now(timezone.utc)
        previous = None
        if source_path and not new_link:
            rows = conn.execute(
                """SELECT * FROM shares WHERE project IS ? AND source_path = ?
                   ORDER BY id DESC""",
                (project, source_path),
            )
            previous = next((row for row in rows if not expired(row, now)), None)

        ttl = SHARE_TTL_MINUTES if ttl_minutes is None else ttl_minutes
        new_expiry = now + timedelta(minutes=ttl) if ttl > 0 else None
        if ttl_minutes is None and previous is not None:
            current_expiry = expiry(previous["expires_at"])
            if current_expiry is None:
                new_expiry = None
            elif new_expiry is not None:
                new_expiry = max(current_expiry, new_expiry)
        expires_at = new_expiry.astimezone().isoformat(timespec="seconds") if new_expiry else None
        last_shared_at = now.isoformat()
        if previous is not None:
            uid, filename = previous["uid"], previous["filename"]
            description = previous["description"] if description is None else description
            conn.execute(
                """UPDATE shares SET content_type = ?, size = ?, description = ?,
                   expires_at = ?, last_shared_at = ? WHERE uid = ?""",
                (content_type, len(content), description, expires_at, last_shared_at, uid),
            )
        else:
            conn.execute(
                """INSERT INTO shares (uid, filename, content_type, size, description,
                   created_at, expires_at, project, source_path, last_shared_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (uid, filename, content_type, len(content), description, now_iso(),
                 expires_at, project, source_path, last_shared_at),
            )

        share = dict(conn.execute("SELECT * FROM shares WHERE uid = ?", (uid,)).fetchone())
        _replace_file(conn, share_path(share), content)
        return share


def get_share(uid: str) -> dict | None:
    with closing(get_conn()) as conn:
        row = conn.execute("SELECT * FROM shares WHERE uid = ?", (uid,)).fetchone()
    if row is None or expired(row, datetime.now(timezone.utc)):
        return None
    return dict(row)


def _remove_shares(conn: sqlite3.Connection, uids: list[str]) -> int:
    removed = []
    for uid in uids:
        if conn.execute("DELETE FROM shares WHERE uid = ?", (uid,)).rowcount:
            removed.append(uid)
    conn.commit()
    for uid in removed:
        _remove_directory(SHARE_DIR / uid)
    return len(removed)


def delete_shares(uids: list[str]) -> int:
    with closing(get_conn()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        return _remove_shares(conn, uids)


def clean_expired_shares() -> int:
    with closing(get_conn()) as conn, conn:
        sql = "SELECT uid, expires_at FROM shares WHERE expires_at IS NOT NULL"
        now = datetime.now(timezone.utc)
        if not any(expired(row, now) for row in conn.execute(sql)):
            return 0
        # Läs om under skrivlåset. Delningen kan ha förlängts efter första läsningen.
        conn.execute("BEGIN IMMEDIATE")
        now = datetime.now(timezone.utc)
        return _remove_shares(conn, [row["uid"] for row in conn.execute(sql) if expired(row, now)])


def list_shares(*, clean: bool = True) -> list[dict]:
    if clean:
        clean_expired_shares()
    with closing(get_conn()) as conn:
        rows = conn.execute("""
            SELECT * FROM shares
            ORDER BY julianday(COALESCE(last_shared_at, created_at)) DESC,
                     last_shared_at DESC, id DESC
        """)
        now = datetime.now(timezone.utc)
        return [dict(row) for row in rows if not expired(row, now) and share_path(row).is_file()]


def change_expiry(uid: str, extra_days: int | None) -> dict | None:
    with closing(get_conn()) as conn, conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT * FROM shares WHERE uid = ?", (uid,)).fetchone()
        if row is None or expired(row, datetime.now(timezone.utc)) or not share_path(row).is_file():
            return None
        share = dict(row)
        when = expiry(share["expires_at"])
        expires_at = None
        if when is not None and extra_days is not None:
            expires_at = (when + timedelta(days=extra_days)).astimezone().isoformat(timespec="seconds")
        conn.execute("UPDATE shares SET expires_at = ? WHERE uid = ?", (expires_at, uid))
        return {**share, "expires_at": expires_at}
