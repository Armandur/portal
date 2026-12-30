"""JSON-API för Datorkraft (/api/datorkraft/...): datorer, tjänster och jobb.

Varje väg anropar samma funktion som sin motsvarighet under /api/ollama,
/api/fjarrjobb eller /api/modelljobb. Skillnaden är att alla vägar som ändrar
något nekar anrop från en främmande webbplats, och att jobben bär `slag`.

Ingen väg lägger till eller ändrar en dator. Det sker i `app/datorer.py`.
"""

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel

from app import anropsraknare, datorer, datorkraft, datorlage, jobblista
from app.routes import fjarrjobb as gamla_fjarr
from app.routes import modelljobb as gamla_jobb
from app.routes import ollama as gamla_ollama

router = APIRouter(prefix="/api/datorkraft")
_EGET = [Depends(gamla_fjarr.kraver_eget_ursprung)]


# --- Datorer ----------------------------------------------------------------

@router.get("/datorer")
def lista_datorer(probe: int = 0):
    return datorkraft.datorlista(gamla_ollama.list_endpoints(probe))


@router.get("/datorer/{namn}/lage")
def dator_lage(namn: str):
    lage = datorlage.las(namn)
    if lage is None:
        raise HTTPException(404, "Portalen läser inte den datorns läge.")
    return lage


class BrytareIn(BaseModel):
    pa: bool
    pagaende: Literal["klart", "avbryt"] = "klart"


@router.put("/datorer/{namn}/brytare", dependencies=_EGET)
def satt_brytare(namn: str, payload: BrytareIn):
    if datorer.hamta(namn) is None:
        raise HTTPException(404, f"Portalen känner ingen dator som heter {namn}.")
    svar = gamla_fjarr.satt_brytare(gamla_fjarr.BrytareIn(
        pa=payload.pa, pagaende=payload.pagaende, dator=namn))
    return {**svar, "dator": namn}


# --- Tjänster ---------------------------------------------------------------

router.add_api_route("/tjanster", gamla_ollama.list_endpoints, methods=["GET"])
router.add_api_route("/tjanster", gamla_ollama.add_endpoint, methods=["POST"], dependencies=_EGET)
router.add_api_route("/tjanster/aktiv/{typ}", gamla_ollama.active_endpoint_for_typ, methods=["GET"])
router.add_api_route("/tjanster/aktiv", gamla_ollama.set_active_endpoint, methods=["POST"],
                     dependencies=_EGET)
router.add_api_route("/tjanster/{name}", gamla_ollama.delete_endpoint, methods=["DELETE"],
                     dependencies=_EGET)
router.add_api_route("/tjanster/{name}/ansprak", gamla_ollama.las_ansprak, methods=["GET"])
router.add_api_route("/tjanster/{name}/ansprak", gamla_ollama.gor_ansprak, methods=["POST"],
                     dependencies=_EGET)
router.add_api_route("/tjanster/{name}/ansprak", gamla_ollama.slapp_ansprak, methods=["DELETE"],
                     dependencies=_EGET)


# --- Jobb -------------------------------------------------------------------

@router.get("/jobb")
def lista_jobb(
    filter: Literal["alla", "processor", "grafikkort", "sprakmodell"] = "alla",
    antal: int = Query(10, ge=0, le=100),
    fore_senast: float | None = None,
    fore_uuid: str | None = None,
):
    """Pågående jobb och en sida avslutade. Äldre hämtas med `fore_*`."""
    if (fore_senast is None) != (fore_uuid is None):
        raise HTTPException(400, "fore_senast och fore_uuid hör ihop.")
    fore = None if fore_senast is None else (fore_senast, fore_uuid)
    return jobblista.lista(filter, antal, fore)


@router.get("/jobb/{uuid}")
def hamta_jobb(uuid: str):
    return datorkraft.ny_form(gamla_jobb.hamta(uuid))


@router.put("/jobb/{uuid}", dependencies=_EGET)
def spara_jobb(uuid: str, payload: gamla_jobb.JobbIn):
    return datorkraft.ny_form(gamla_jobb.spara(uuid, payload))


@router.post("/jobb/{uuid}/avbryt", dependencies=_EGET)
def avbryt_jobb(uuid: str):
    return datorkraft.ny_form(gamla_jobb.avbryt(uuid))


router.add_api_route("/jobb/{uuid}", gamla_jobb.ta_bort, methods=["DELETE"], dependencies=_EGET)
router.add_api_route("/jobb/{uuid}/preview", gamla_jobb.lagg_till_preview, methods=["POST"],
                     dependencies=_EGET)
router.add_api_route("/jobb/{uuid}/preview/{preview_id}/{del_}", gamla_jobb.preview_bild,
                     methods=["GET"])


# --- Kvarvarande gamla anrop ------------------------------------------------

@router.get("/anrop")
def anrop():
    """Anrop till de gamla adresserna per dag, adressmönster och klientnamn."""
    return anropsraknare.lista()
