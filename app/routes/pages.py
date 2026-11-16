"""Webbsidor: kortvyn (klientrenderad) och dokumentationsvyn (serverrenderad)."""

from pathlib import Path

import markdown
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    PlainTextResponse,
    RedirectResponse,
)
from fastapi.templating import Jinja2Templates

from app import database as db
from app import beslut, testruns
from app.config import BASE_DIR, SERVICE_HOST, SHARE_DIR
from app.share_render import render_markdown_page

router = APIRouter()
templates = Jinja2Templates(directory=BASE_DIR / "app" / "templates")
# Testpunkter får innehålla adresser att klicka på. Filtret escapar texten och
# gör bara http(s)-mönster till länkar - ingen HTML från indata släpps igenom.
templates.env.filters["linkify"] = testruns.linkify


def _render_markdown(text: str) -> str:
    return markdown.markdown(text, extensions=["fenced_code", "tables"])


@router.get("/", response_class=HTMLResponse)
def index(request: Request):
    return templates.TemplateResponse(request, "index.html", {})


@router.get("/modelljobb", response_class=HTMLResponse)
def modelljobb_sida(request: Request):
    return templates.TemplateResponse(request, "modelljobb.html", {})


@router.get("/tema", response_class=HTMLResponse)
def tema(request: Request):
    return templates.TemplateResponse(request, "tema.html", {})


@router.get("/docs/{name}", response_class=HTMLResponse)
def service_docs(request: Request, name: str):
    svc = db.get_service(name)
    if svc is None:
        raise HTTPException(404, f"Ingen tjänst med namnet '{name}' är registrerad.")

    error = None
    content_html = None
    if svc.get("docs_path"):
        path = Path(svc["docs_path"])
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            error = (
                f"Dokumentationsfilen kunde inte läsas: {path}. "
                "Kontrollera att sökvägen finns och är läsbar."
            )
        else:
            if path.suffix.lower() in (".html", ".htm"):
                # HTML-dokumentation serveras som fristående sida, inte i templaten
                return HTMLResponse(text)
            content_html = _render_markdown(text)
    if content_html is None and error is None and svc.get("docs_md"):
        content_html = _render_markdown(svc["docs_md"])

    service_url = (
        f"http://{SERVICE_HOST}:{svc['port']}{svc.get('url_path') or '/'}"
        if svc.get("port") is not None
        else None
    )
    return templates.TemplateResponse(request, "docs.html", {
        "service": svc,
        "content_html": content_html,
        "error": error,
        "service_url": service_url,
    })


@router.get("/share/{uid}")
def share_root(uid: str, download: int = 0):
    share = db.get_share(uid)
    if share is None:
        raise HTTPException(404, "Delningen finns inte eller har gått ut.")
    # Kanonisk URL med filnamn (så webbläsaren namnger nedladdningen rätt)
    target = f"/share/{uid}/{share['filename']}"
    if download:
        target += "?download=1"
    return RedirectResponse(target, status_code=302)


@router.get("/share/{uid}/{filename}")
def share_file(uid: str, filename: str, raw: int = 0, download: int = 0):
    share = db.get_share(uid)
    if share is None or share["filename"] != filename:
        raise HTTPException(404, "Delningen finns inte eller har gått ut.")
    path = SHARE_DIR / uid / share["filename"]
    if not path.is_file():
        raise HTTPException(404, "Delningens fil saknas.")
    if download:
        return FileResponse(
            path,
            media_type=share["content_type"] or "application/octet-stream",
            filename=share["filename"],
            content_disposition_type="attachment",
        )
    # Markdown renderas som stylad, sanerad läsvy; ?raw=1 ger källan som text.
    if Path(share["filename"]).suffix.lower() in (".md", ".markdown"):
        text = path.read_text(encoding="utf-8", errors="replace")
        if raw:
            return PlainTextResponse(text)
        raw_url = f"/share/{uid}/{filename}?raw=1"
        return HTMLResponse(render_markdown_page(text, share["filename"], raw_url))
    # inline: bilder/PDF/HTML visas i webbläsaren, annat laddas ned
    return FileResponse(
        path,
        media_type=share["content_type"] or "application/octet-stream",
        content_disposition_type="inline",
    )


@router.get("/test", response_class=HTMLResponse)
def test_sessions_index(request: Request):
    """Alla testlistor med framsteg. Filtreras klientsidan (öppna/stängda/alla)."""
    return templates.TemplateResponse(
        request, "tests.html", {"sessions": testruns.list_sessions()}
    )


@router.get("/test/{slug}", response_class=HTMLResponse)
def test_session(request: Request, slug: str):
    """Testlista att beta av."""
    session = testruns.get_session(slug)
    if session is None:
        raise HTTPException(404, f"Ingen testsession med namnet '{slug}' finns.")
    return templates.TemplateResponse(request, "test.html", {"session": session})


@router.get("/beslut", response_class=HTMLResponse)
def beslut_index(request: Request):
    """Alla beslutsvyer, öppna först."""
    vyer = sorted(beslut.lista(), key=lambda v: v["closed_at"] is not None)
    return templates.TemplateResponse(request, "beslut_lista.html", {"vyer": vyer})


@router.get("/beslut/{slug}", response_class=HTMLResponse)
def beslut_vy(request: Request, slug: str):
    """En beslutsvy. Sidan ritas i beslut.js ur API:t, all text som text."""
    if beslut.hamta(slug) is None:
        raise HTTPException(404, f"Ingen beslutsvy med namnet '{slug}' finns.")
    return templates.TemplateResponse(request, "beslut.html", {"slug": slug})
