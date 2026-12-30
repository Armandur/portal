"""JSON-API för modelljobb (/api/modelljobb/...).

Klientkontraktet är `PUT /api/modelljobb/{uuid}` med hela jobbets läge och
`POST /api/modelljobb/{uuid}/preview` för ett svar att visa. Sidan läser
`GET /api/modelljobb`.
"""

import base64
import binascii
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import PlainTextResponse, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app import datorer, fjarrjobb, modelljobb
from app.routes.fjarrjobb import kraver_eget_ursprung

router = APIRouter(prefix="/api/modelljobb")


# Alla jobb läses i samma svar. Ett tal som blir oändligt i JSON eller i
# uträkningen av takten fäller därför hela listan, inte bara sitt eget jobb.
TAL_MAX = 10**13
Tid = Annotated[float, Field(ge=0, le=TAL_MAX)]


class In(BaseModel):
    model_config = ConfigDict(allow_inf_nan=False)


class SparIn(In):
    modell: str = Field(min_length=1, max_length=120)
    klara: int = Field(0, ge=0, le=TAL_MAX)
    totalt: int | None = Field(None, ge=0, le=TAL_MAX)
    fran: int = Field(0, ge=0, le=TAL_MAX)
    start: Tid | None = None
    slut: Tid | None = None
    # Spårets egen prompt, när den skiljer sig från jobbets.
    prompt: str | None = Field(None, max_length=modelljobb.PROMPT_MAX)
    # Klient VERSION 2: pågående anrop och summerade siffror från modellen.
    anrop_start: Tid | None = None
    anrop_rubrik: str | None = Field(None, max_length=200)
    tokens: int | None = Field(None, ge=0, le=TAL_MAX)
    eval_s: float | None = Field(None, ge=0, le=TAL_MAX)
    avklippta: int = Field(0, ge=0, le=TAL_MAX)


class FelIn(In):
    text: str = Field(max_length=300)
    modell: str | None = Field(None, max_length=120)
    tid: Tid | None = None


class AktuellIn(In):
    modell: str | None = Field(None, max_length=120)
    rubrik: str | None = Field(None, max_length=200)


class GpuIn(In):
    anvant_mb: float | None = Field(None, ge=0, le=TAL_MAX)
    fritt_mb: float | None = Field(None, ge=0, le=TAL_MAX)
    belastning: float | None = Field(None, ge=0, le=100)


class BehovIn(In):
    """Vad jobbet behöver låna. Det som saknas får portalens standardvärde."""
    karnor: int | None = Field(None, ge=1, le=1024)
    minne_gb: float | None = Field(None, gt=0, le=TAL_MAX)
    grafikminne_mb: int | None = Field(None, ge=0, le=TAL_MAX)


DatorNamn = Annotated[str, Field(min_length=1, max_length=64)]


class ValIn(In):
    """Vad jobbet kräver av datorn. Med fältet väljer portalen dator."""
    # Datorerna jobbet går att köra på, enligt klienten.
    kan: list[DatorNamn] = Field(min_length=1, max_length=10)
    miljo: str | None = Field(None, max_length=40)
    # "hemma" får inte lämna hemmet.
    data: Literal["oppet", "hemma"]
    onskad: DatorNamn | None = None
    # Samma sorts jobb delar tidigare körtider.
    sort: str | None = Field(None, max_length=200)
    # Datorer som nyss sagt nej eller inte svarat.
    utom: list[DatorNamn] = Field(default_factory=list, max_length=10)


class FjarrIn(In):
    """Var jobbet körs och hur det går. Jobb med fältet får `styr` i svaret."""
    # Ett namn ur datorregistret, eller reservdatorn ubuntu-ai.
    dator: str = Field(max_length=64)
    lage: Literal[("vantar", "kor") + fjarrjobb.SLUTLAGEN]
    kraver_gpu: bool = False
    vantar_pa: str | None = Field(None, max_length=300)
    logg: list[Annotated[str, Field(max_length=300)]] = Field(default_factory=list, max_length=30)
    # Blir en länk på sidan, så andra scheman än http och https avvisas.
    resultat: str | None = Field(None, max_length=2000, pattern=r"^https?://\S+$")
    gpu: GpuIn | None = None
    # Utelämnat: en äldre klient, som räknas som att den tar hela datorn.
    behov: BehovIn | None = None
    # Falskt medan klienten väntar ut ett nej från datorn. Då lånas inget.
    lan_onskas: bool = True
    val: ValIn | None = None

    @field_validator("dator")
    @classmethod
    def kand_dator(cls, namn: str) -> str:
        if not datorer.giltig_i_rapport(namn):
            raise ValueError("Datorn finns inte i portalens datorregister.")
        return namn


class JobbIn(In):
    beskrivning: str = Field(min_length=1, max_length=200)
    projekt: str | None = Field(None, max_length=80)
    agare: str | None = Field(None, max_length=80)
    endpoint: str | None = Field(None, max_length=300)
    host: str | None = Field(None, max_length=80)
    pid: int | None = None
    version: str | None = Field(None, max_length=20)
    start: Tid | None = None
    skickad: Tid | None = None
    klar: bool = False
    # False stänger av ntfy-notiserna för just det här jobbet.
    notis: bool = True
    prompt: str | None = Field(None, max_length=modelljobb.PROMPT_MAX)
    spar: list[SparIn] = Field(default_factory=list, max_length=20)
    fel: list[FelIn] = Field(default_factory=list, max_length=50)
    aktuell: AktuellIn | None = None
    fjarr: FjarrIn | None = None


class DelIn(In):
    text: str | None = None
    bild_base64: str | None = Field(None, max_length=280_000)


class MetaIn(In):
    """Modellens egna siffror för ett svar, t.ex. ur ollamas /api/chat."""
    tokens: int | None = Field(None, ge=0, le=TAL_MAX)
    tok_per_s: float | None = Field(None, ge=0, le=TAL_MAX)
    total_s: float | None = Field(None, ge=0, le=TAL_MAX)
    done_reason: str | None = Field(None, max_length=40)


class PreviewIn(In):
    spar: str = Field(min_length=1, max_length=120)
    rubrik: str = Field(min_length=1, max_length=200)
    indata: DelIn | None = None
    svar: DelIn | None = None
    format: Literal["text", "json"] = "text"
    jamfor: bool = False
    meta: MetaIn | None = None


@router.get("")
def lista():
    return modelljobb.lista()


@router.get("/klient.py", response_class=PlainTextResponse)
def klient():
    """Klientmodulen, att hämta in i ett projekt med curl."""
    return PlainTextResponse(
        modelljobb.KLIENT.read_text(encoding="utf-8"), media_type="text/x-python; charset=utf-8"
    )


@router.put("/{uuid}")
def spara(uuid: str, payload: JobbIn):
    try:
        return modelljobb.spara(uuid, payload.model_dump())
    except modelljobb.JobbFel as exc:
        raise HTTPException(400, str(exc)) from exc


@router.get("/{uuid}")
def hamta(uuid: str):
    try:
        jobb = modelljobb.hamta(uuid)
    except modelljobb.JobbFel as exc:
        raise HTTPException(400, str(exc)) from exc
    if jobb is None:
        raise HTTPException(404, "Jobbet finns inte.")
    return jobb


@router.delete("/{uuid}")
def ta_bort(uuid: str):
    try:
        if not modelljobb.ta_bort(uuid):
            raise HTTPException(404, "Jobbet finns inte.")
    except modelljobb.JobbFel as exc:
        raise HTTPException(400, str(exc)) from exc
    return {"status": "borttaget", "uuid": uuid}


@router.post("/{uuid}/avbryt", dependencies=[Depends(kraver_eget_ursprung)])
def avbryt(uuid: str):
    """Begär avbrott. Klienten läser det i `styr` och stoppar jobbet själv."""
    hamta(uuid)
    if not fjarrjobb.begar_avbrott(uuid):
        raise HTTPException(409, "Jobbet är redan klart eller går inte att avbryta härifrån.")
    return hamta(uuid)


@router.post("/{uuid}/preview")
def lagg_till_preview(uuid: str, payload: PreviewIn):
    delar = {}
    for namn in modelljobb.DELAR:
        del_ = getattr(payload, namn)
        if del_ is None:
            continue
        bild = None
        if del_.bild_base64:
            try:
                bild = base64.b64decode(del_.bild_base64, validate=True)
            except (binascii.Error, ValueError) as exc:
                raise HTTPException(400, f"Bilden i {namn} är inte giltig base64.") from exc
        delar[namn] = {"text": del_.text, "bild": bild}
    try:
        return modelljobb.lagg_till_preview(
            uuid, payload.spar, payload.rubrik, delar, payload.format, payload.jamfor,
            payload.meta.model_dump(exclude_none=True) if payload.meta else None,
        )
    except modelljobb.JobbFel as exc:
        raise HTTPException(400, str(exc)) from exc
    except LookupError as exc:
        raise HTTPException(404, "Jobbet finns inte. Skicka jobbets läge med PUT först.") from exc


@router.get("/{uuid}/preview/{preview_id}/{del_}")
def preview_bild(uuid: str, preview_id: int, del_: Literal["indata", "svar"]):
    try:
        traff = modelljobb.preview_bild(uuid, preview_id, del_)
    except modelljobb.JobbFel as exc:
        raise HTTPException(400, str(exc)) from exc
    if traff is None:
        raise HTTPException(404, "Bilden finns inte.")
    data, typ = traff
    # Bilderna kommer från vilken klient som helst och serveras från portalens
    # eget ursprung, så webbläsaren får inte gissa typ.
    return Response(data, media_type=typ, headers={
        "X-Content-Type-Options": "nosniff",
        # En preview ändras aldrig under sitt id, så webbläsaren får spara den.
        "Cache-Control": "private, max-age=86400, immutable",
    })
