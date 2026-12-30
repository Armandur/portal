"""Städsidan och åtgärder i tjänsteregistret."""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field

from app import stadning
from app.config import BASE_DIR
from app.routes.delningar import NO_CACHE, _require_same_origin

router = APIRouter()
templates = Jinja2Templates(directory=BASE_DIR / "app" / "templates")


def _eget_ursprung(request: Request) -> None:
    try:
        _require_same_origin(request)
    except HTTPException as exc:
        raise HTTPException(403, "Öppna portalen för att ändra en post.") from exc


class Postversion(BaseModel):
    name: str
    id: int
    version: str
    grupp: Literal["dod", "testserver"] | None = None


class Andring(BaseModel):
    atgard: Literal["ta-bort", "behall", "angra"]
    poster: list[Postversion] = Field(min_length=1)


@router.get("/stadning", response_class=HTMLResponse)
def sida(request: Request):
    return templates.TemplateResponse(request, "stadning.html", {}, headers=NO_CACHE)


@router.get("/api/stadning")
def lista():
    return JSONResponse(stadning.granska(), headers=NO_CACHE)


@router.post("/api/stadning", dependencies=[Depends(_eget_ursprung)])
def andra(body: Andring):
    valda = tuple(((p.name, p.id, p.version), p.grupp) for p in body.poster)
    svar = stadning.granska(body.atgard, valda)
    kod = 200
    if svar["fel"] == stadning.OTILLGANGLIGT:
        kod = 503
    elif svar["fel"] == stadning.ANDRAT:
        kod = 409
    return JSONResponse(svar, status_code=kod, headers=NO_CACHE)
