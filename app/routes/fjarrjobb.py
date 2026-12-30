"""JSON-API för fjärrjobb (/api/fjarrjobb/...): brytaren och datorns läge.

Avbrott av ett enskilt jobb ligger på `POST /api/modelljobb/{uuid}/avbryt`.
"""

from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app import datorlage, fjarrjobb

router = APIRouter(prefix="/api/fjarrjobb")


def kraver_eget_ursprung(request: Request) -> None:
    """Portalen saknar inloggning, så en främmande sida får inte styra den.

    Webbläsaren skickar alltid Origin vid POST och PUT från en annan sida.
    Porten ingår, eftersom många andra tjänster delar värdnamnet.
    Skript och curl skickar ingen Origin och släpps igenom.
    """
    origin = request.headers.get("origin")
    if origin is not None and urlsplit(origin).netloc.lower() != request.headers.get("host", "").lower():
        raise HTTPException(403, "Anropet kommer från en annan webbplats och får inte styra jobben.")


class BrytareIn(BaseModel):
    pa: bool
    # Utelämnad: rasmus-dator3, som före registret.
    dator: str | None = Field(None, max_length=64)
    # Vad som händer med jobb som redan kör när brytaren slås av.
    pagaende: Literal["klart", "avbryt"] = "klart"


def _med_dator(dator: str | None, lage: dict) -> dict:
    """Namnet skickas bara när frågan hade det, så äldre svar är oförändrade."""
    return lage if dator is None else {"dator": dator, **lage}


@router.get("/brytare")
def las_brytare(dator: str | None = None):
    return _med_dator(dator, fjarrjobb.brytare(fjarrjobb.DATOR if dator is None else dator))


@router.put("/brytare", dependencies=[Depends(kraver_eget_ursprung)])
def satt_brytare(payload: BrytareIn):
    dator = fjarrjobb.DATOR if payload.dator is None else payload.dator
    try:
        lage = fjarrjobb.satt_brytare(payload.pa, payload.pagaende == "avbryt", dator)
    except fjarrjobb.OkandDator as exc:
        raise HTTPException(404, str(exc)) from exc
    except fjarrjobb.TarInteJobb as exc:
        raise HTTPException(409, str(exc)) from exc
    return _med_dator(payload.dator, lage)


# Fälten den här adressen hade före processor och minne. De får inte bli fler.
_DATORFALT = ("dator", "svarar", "gpu", "fel", "kontrollerad")


@router.get("/dator")
def dator(dator: str | None = None):
    lage = datorlage.las(fjarrjobb.DATOR if dator is None else dator)
    if lage is None:
        raise HTTPException(404, "Portalen läser inte den datorns läge.")
    return {k: lage[k] for k in _DATORFALT}
