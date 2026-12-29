"""JSON-API för fjärrjobb (/api/fjarrjobb/...): brytaren och datorns läge.

Avbrott av ett enskilt jobb ligger på `POST /api/modelljobb/{uuid}/avbryt`.
"""

from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel

from app import fjarrjobb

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
    # Vad som händer med jobb som redan kör när brytaren slås av.
    pagaende: Literal["klart", "avbryt"] = "klart"


@router.get("/brytare")
def las_brytare():
    return fjarrjobb.brytare()


@router.put("/brytare", dependencies=[Depends(kraver_eget_ursprung)])
def satt_brytare(payload: BrytareIn):
    return fjarrjobb.satt_brytare(payload.pa, payload.pagaende == "avbryt")


@router.get("/dator")
def dator():
    return fjarrjobb.dator_lage()
