"""Delningssidan, delade filer och delningarnas API."""

import base64
import binascii
import logging
import mimetypes
import secrets
import sqlite3
from datetime import datetime, timezone
from math import floor
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import quote, urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from app import delningar
from app.config import BASE_DIR, PORTAL_BASE_URL, SHARE_MAX_BYTES
from app.share_render import render_markdown_page

logger = logging.getLogger(__name__)
router = APIRouter()
templates = Jinja2Templates(directory=BASE_DIR / "app" / "templates")
SHARE_MISSING = "Delningen finns inte eller har gått ut."
NO_CACHE = {"Cache-Control": "no-store"}


class ShareIn(BaseModel):
    filename: str
    content_b64: str
    content_type: str | None = None
    description: str | None = None
    ttl_minutes: int | None = None
    project: str | None = None
    source_path: str | None = None
    new_link: bool = False


class ShareExpiryIn(BaseModel):
    # null tar bort slutdatum. Ett heltal lägger dagar till slutdatumet.
    extra_days: int | None = Field(ge=1, le=365)


class ShareDeleteIn(BaseModel):
    uids: list[str] = Field(min_length=1)


def _require_same_origin(request: Request) -> None:
    origin = request.headers.get("origin")
    if origin is None:
        return
    try:
        site = urlsplit(origin)
    except ValueError:
        raise HTTPException(403, "Öppna portalen för att ändra en delning.") from None
    if site.scheme != request.url.scheme or site.netloc.lower() != request.headers.get("host", "").lower():
        raise HTTPException(403, "Öppna portalen för att ändra en delning.")


def _safe_filename(name: str) -> str:
    name = name.replace("\\", "/").strip().rsplit("/", 1)[-1]
    if name in (".", "..") or "\0" in name:
        return ""
    return name


def _share_url(share: dict) -> str:
    return f"/share/{share['uid']}/{quote(share['filename'], safe='')}"


def _share_out(share: dict) -> dict:
    public = {key: value for key, value in share.items() if key != "source_path"}
    expires_at = delningar.expiry(share["expires_at"])
    if expires_at is not None:
        public["expires_at"] = expires_at.astimezone().isoformat()
    return {**public, "url": PORTAL_BASE_URL + _share_url(share)}


def _size_text(size: int | None) -> str:
    if size is None:
        return "Okänd storlek"
    if size < 1024:
        return f"{size} B"
    divisor, unit = (1024, "KB") if size < 1024**2 else (1024**2, "MB")
    return f"{size / divisor:.1f}".replace(".", ",") + f" {unit}"


def _time_left(expires_at: str | None) -> str:
    when = delningar.expiry(expires_at)
    if when is None:
        return "utan slutdatum"
    seconds = (when - datetime.now(timezone.utc)).total_seconds()
    if seconds <= 0:
        return "har gått ut"
    minutes = max(1, floor(seconds / 60 + 0.5))
    hours = floor(seconds / 3600 + 0.5)
    if hours >= 24:
        count = floor(seconds / 86400 + 0.5)
        singular, plural = "dag", "dagar"
    elif minutes >= 60:
        count, singular, plural = hours, "timme", "timmar"
    else:
        count, singular, plural = minutes, "minut", "minuter"
    return f"går ut om {count} {singular if count == 1 else plural}"


@router.get("/delningar", response_class=HTMLResponse)
def shares_page(request: Request):
    shares = delningar.list_shares(clean=False)
    projects = {}
    for share in shares:
        stamp = delningar.expiry(share["last_shared_at"] or share["created_at"])
        local_stamp = stamp.astimezone() if stamp else None
        projects.setdefault(share["project"], []).append({
            "uid": share["uid"],
            "title": (share["description"] or "").strip() or share["filename"],
            "filename": share["filename"],
            "url": _share_url(share),
            "size": _size_text(share["size"]),
            "time_left": _time_left(share["expires_at"]),
            "expires_at": share["expires_at"],
            "shared_at": local_stamp.isoformat(timespec="minutes") if local_stamp else None,
            "shared_label": local_stamp.strftime("%Y-%m-%d %H:%M") if local_stamp else None,
        })
    groups = sorted(projects.items(), key=lambda item: (item[0] is None, (item[0] or "").casefold()))
    return templates.TemplateResponse(request, "delningar.html", {
        "groups": groups, "total": len(shares),
    }, headers=NO_CACHE)


def _missing_page(request: Request):
    return templates.TemplateResponse(
        request, "delning_saknas.html", {}, status_code=404, headers=NO_CACHE,
    )


@router.get("/share/{uid}")
def share_root(request: Request, uid: str, download: int = 0):
    share = delningar.get_share(uid)
    if share is None or not delningar.share_path(share).is_file():
        return _missing_page(request)
    target = _share_url(share)
    if download:
        target += "?download=1"
    return RedirectResponse(target, status_code=302, headers=NO_CACHE)


@router.get("/share/{uid}/{filename}")
def share_file(request: Request, uid: str, filename: str, raw: int = 0, download: int = 0):
    share = delningar.get_share(uid)
    if share is None or share["filename"] != filename:
        return _missing_page(request)
    path = delningar.share_path(share)
    if not path.is_file():
        return _missing_page(request)
    if not download and Path(filename).suffix.lower() in (".md", ".markdown"):
        try:
            content = path.read_text(encoding="utf-8", errors="replace")
        except FileNotFoundError:
            return _missing_page(request)
        if raw:
            return PlainTextResponse(content, headers=NO_CACHE)
        raw_url = _share_url(share) + "?raw=1"
        return HTMLResponse(render_markdown_page(content, filename, raw_url), headers=NO_CACHE)
    return FileResponse(
        path, headers=NO_CACHE,
        media_type=share["content_type"] or "application/octet-stream",
        filename=filename if download else None,
        content_disposition_type="attachment" if download else "inline",
    )


@router.get("/api/shares")
def list_shares():
    return [_share_out(share) for share in delningar.list_shares()]


@router.post("/api/shares", status_code=201, dependencies=[Depends(_require_same_origin)])
def create_share(body: ShareIn):
    filename = _safe_filename(body.filename)
    if not filename:
        raise HTTPException(400, "Ogiltigt filnamn.")
    source_identity: str | bytes | None = body.source_path
    if body.source_path is not None:
        source = body.source_path
        absolute = PurePosixPath(source).is_absolute() or PureWindowsPath(source).is_absolute()
        if not absolute or "\0" in source:
            raise HTTPException(400, "Källsökvägen måste vara absolut.")
        try:
            source.encode("utf-8")
        except UnicodeEncodeError:
            try:
                # Linux lämnar sökvägens råa byte i surrogattecken. SQLite lagrar dem som BLOB.
                source_identity = source.encode("utf-8", errors="surrogateescape")
            except UnicodeEncodeError:
                raise HTTPException(400, "Ogiltig källsökväg.") from None
    try:
        content = base64.b64decode(body.content_b64, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(400, "Portalen kunde inte läsa filens innehåll.") from None
    if not content:
        raise HTTPException(400, "Filen är tom.")
    if len(content) > SHARE_MAX_BYTES:
        raise HTTPException(
            413, f"Filen är för stor (max {SHARE_MAX_BYTES // (1024 * 1024)} MB)."
        )
    content_type = body.content_type or mimetypes.guess_type(filename)[0]
    for _ in range(5):
        try:
            share = delningar.create_share(
                secrets.token_hex(6), filename, content, content_type,
                body.description, body.ttl_minutes,
                project=(body.project or "").strip() or None,
                source_path=source_identity, new_link=body.new_link,
            )
            return _share_out(share)
        except sqlite3.IntegrityError:
            continue
        except OverflowError:
            raise HTTPException(400, "Välj en kortare livslängd.") from None
        except (OSError, sqlite3.Error):
            logger.exception("Kunde inte spara delningen.")
            raise HTTPException(500, "Portalen kunde inte spara delningen. Försök igen.") from None
    raise HTTPException(500, "Portalen kunde inte spara delningen. Försök igen.")


@router.patch("/api/shares/{uid}", dependencies=[Depends(_require_same_origin)])
def update_share(uid: str, body: ShareExpiryIn):
    try:
        share = delningar.change_expiry(uid, body.extra_days)
    except OverflowError:
        raise HTTPException(400, "Välj en kortare förlängning.") from None
    if share is None:
        raise HTTPException(404, SHARE_MISSING)
    return {**_share_out(share), "time_left": _time_left(share["expires_at"])}


@router.delete("/api/shares/{uid}", dependencies=[Depends(_require_same_origin)])
def delete_share(uid: str):
    if not delningar.delete_shares([uid]):
        raise HTTPException(404, f"Ingen delning med id '{uid}' finns.")
    return {"status": "borttagen", "uid": uid}


@router.post("/api/shares/delete", dependencies=[Depends(_require_same_origin)])
def delete_shares(body: ShareDeleteIn):
    return {"deleted": delningar.delete_shares(body.uids)}
