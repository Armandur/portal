"""Sidan /datorkraft, och vidaresändningen från /modelljobb."""

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates

from app.config import BASE_DIR

router = APIRouter()
templates = Jinja2Templates(directory=BASE_DIR / "app" / "templates")


@router.get("/datorkraft", response_class=HTMLResponse)
def datorkraft_sida(request: Request):
    return templates.TemplateResponse(request, "datorkraft.html", {})


@router.get("/modelljobb")
def modelljobb_flyttad(request: Request):
    """Gamla länkar leder hit. Webbläsaren behåller själv delen efter #."""
    fraga = f"?{request.url.query}" if request.url.query else ""
    return RedirectResponse(f"/datorkraft{fraga}", status_code=307)
