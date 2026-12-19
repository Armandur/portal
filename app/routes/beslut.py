"""JSON-API för beslutsvyer (/api/beslut/...).

Definitionen har samma form som beslutsvy-skillens `.beslut.json` och
valideras här, vid systemgränsen. Sidan läser `GET /api/beslut/{slug}` och
skickar svar till `.../svar` och `.../kommentar`. Agenten svarar via
`.../agent` och stänger med `.../close`.
"""

import sqlite3

from fastapi import APIRouter, HTTPException, Response
from pydantic import BaseModel, Field, field_validator, model_validator

from app import beslut, beslutsbilder

router = APIRouter(prefix="/api/beslut")

SLUG = r"^[a-z0-9][a-z0-9-]{0,47}$"
KORT_ID = r"^[A-Za-z0-9][A-Za-z0-9_-]{0,19}$"


def _som_text(v):
    # Skillens exempel har "id": "1", men ett tal ska inte ge ett obegripligt fel.
    return str(v) if isinstance(v, int) else v


class Underlag(BaseModel):
    text: str | None = Field(None, max_length=200)
    url: str = Field(min_length=1, max_length=500)


class Alternativ(BaseModel):
    id: str = Field(pattern=KORT_ID)
    text: str = Field(min_length=1, max_length=1000)
    foljd: str | None = Field(None, max_length=4000)
    rekommenderat: bool = False
    bild: object = None
    bildtext: str | None = Field(None, max_length=1000)

    _id = field_validator("id", mode="before")(_som_text)


class Kort(BaseModel):
    id: str = Field(pattern=KORT_ID)
    titel: str = Field(min_length=1, max_length=300)
    forslag: str | None = Field(None, max_length=4000)
    foljd: str | None = Field(None, max_length=4000)
    alternativ: list[Alternativ] | None = None
    bild: object = None
    bildtext: str | None = Field(None, max_length=4000)

    _id = field_validator("id", mode="before")(_som_text)

    @model_validator(mode="after")
    def _form(self):
        if self.alternativ is None:
            if not self.forslag:
                raise ValueError(f"Kort {self.id}: ett ja/nej-kort behöver ett förslag.")
            return self
        ider = [a.id for a in self.alternativ]
        if len(ider) < 2:
            raise ValueError(f"Kort {self.id}: ett flervalskort behöver minst två alternativ.")
        if len(ider) != len(set(ider)):
            raise ValueError(f"Kort {self.id}: två alternativ har samma id.")
        if beslut.VET_EJ in ider:
            raise ValueError(f"Kort {self.id}: '{beslut.VET_EJ}' är upptaget, välj ett annat id.")
        if sum(a.rekommenderat for a in self.alternativ) != 1:
            raise ValueError(f"Kort {self.id}: exakt ett alternativ ska vara rekommenderat.")
        return self


class Definition(BaseModel):
    titel: str = Field(min_length=1, max_length=200)
    underrubrik: str | None = Field(None, max_length=500)
    underlag: Underlag | None = None
    ingress: str | None = Field(None, max_length=4000)
    agentnamn: str | None = Field(None, max_length=60)
    beslut: list[Kort] = Field(min_length=1, max_length=50)

    @model_validator(mode="after")
    def _unika(self):
        ider = [k.id for k in self.beslut]
        if len(ider) != len(set(ider)):
            raise ValueError("Två kort har samma id.")
        return self

    def med_bilder(self, slug: str) -> tuple[dict, list[beslutsbilder.Bild]]:
        # exclude_none ger samma JSON varje gång, så ett oförändrat kort
        # känns igen vid uppdatering och behåller sin tid.
        definition = self.model_dump(exclude_none=True)
        return definition, beslutsbilder.forbered(slug, definition["beslut"])


class VyIn(BaseModel):
    slug: str = Field(pattern=SLUG)
    definition: Definition
    task_ref: str | None = Field(None, max_length=40)
    project: str | None = Field(None, max_length=80)


class VyPatch(BaseModel):
    """Bara fält som skickas ändras. `task_ref: null` tar bort tasken."""

    definition: Definition | None = None
    task_ref: str | None = Field(None, max_length=40)
    project: str | None = Field(None, max_length=80)


class SvarIn(BaseModel):
    """Bara fälten som skickas ändras. Sidan skickar val och kommentar var för
    sig, och ett anrop med ett gammalt värde i det andra fältet skulle annars
    skriva över det som just sparats."""

    kort: str = Field(max_length=20)
    val: str | None = Field(None, max_length=20)
    kommentar: str | None = Field(None, max_length=4000)


class KommentarIn(BaseModel):
    kommentar: str = Field("", max_length=4000)


class LyssnaIn(BaseModel):
    namn: str | None = Field(None, max_length=60)


class AgentIn(BaseModel):
    kort: str | None = Field(None, max_length=20)
    text: str = Field(min_length=1, max_length=8000)


def _saknas(slug: str) -> HTTPException:
    return HTTPException(404, f"Ingen beslutsvy med namnet '{slug}' finns.")


@router.get("")
def lista_vyer():
    return {"vyer": beslut.lista()}


@router.post("")
def skapa_vy(payload: VyIn):
    try:
        definition, bilder = payload.definition.med_bilder(payload.slug)
        beslut.skapa(payload.slug, definition, payload.task_ref, payload.project, bilder=bilder)
    except beslutsbilder.OgiltigBild as fel:
        raise HTTPException(422, str(fel)) from fel
    except sqlite3.IntegrityError:
        raise HTTPException(409, f"Det finns redan en beslutsvy som heter '{payload.slug}'.")
    return beslut.hamta(payload.slug)


@router.get("/{slug}")
def hamta_vy(slug: str):
    vy = beslut.hamta(slug)
    if vy is None:
        raise _saknas(slug)
    return vy


@router.get("/{slug}/bilder/{bild_id}")
def hamta_bild(slug: str, bild_id: str):
    bild = beslutsbilder.hamta(slug, bild_id)
    if bild is None:
        raise HTTPException(404, "Bilden finns inte i beslutsvyn.")
    mediatyp, data = bild
    return Response(data, media_type=mediatyp, headers={
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "sandbox; default-src 'none'; style-src 'unsafe-inline'",
        "Cache-Control": "no-store",
    })


@router.patch("/{slug}")
def uppdatera_vy(slug: str, payload: VyPatch):
    meta = {f: getattr(payload, f) for f in ("task_ref", "project") if f in payload.model_fields_set}
    try:
        definition, bilder = payload.definition.med_bilder(slug) if payload.definition else (None, None)
        uppdaterad = beslut.uppdatera(slug, definition, bilder=bilder, **meta)
    except beslutsbilder.OgiltigBild as fel:
        raise HTTPException(422, str(fel)) from fel
    if not uppdaterad:
        raise _saknas(slug)
    return beslut.hamta(slug)


@router.delete("/{slug}")
def ta_bort_vy(slug: str):
    if not beslut.ta_bort(slug):
        raise _saknas(slug)
    return {"status": "borttagen", "slug": slug}


@router.post("/{slug}/svar")
def svara(slug: str, payload: SvarIn):
    try:
        andring = {f: getattr(payload, f) for f in ("val", "kommentar")
                   if f in payload.model_fields_set and getattr(payload, f) is not None}
        kort = beslut.svara(slug, payload.kort, **andring)
    except beslut.Stangd as fel:
        raise HTTPException(409, str(fel))
    except beslut.OgiltigtSvar as fel:
        raise HTTPException(400, str(fel))
    if kort is None:
        raise HTTPException(404, "Beslutsvyn eller kortet finns inte.")
    return kort


@router.post("/{slug}/kommentar")
def kommentera(slug: str, payload: KommentarIn):
    try:
        svar = beslut.kommentera_vyn(slug, payload.kommentar)
    except beslut.Stangd as fel:
        raise HTTPException(409, str(fel))
    if svar is None:
        raise _saknas(slug)
    return svar


@router.post("/{slug}/agent")
def agent_svarar(slug: str, payload: AgentIn):
    if not beslut.agent_svarar(slug, payload.kort, payload.text):
        raise HTTPException(404, "Beslutsvyn eller kortet finns inte.")
    return {"status": "sparat"}


@router.post("/{slug}/skicka")
def skicka(slug: str):
    """Knappen Skicka till agenten. Väcker den som kör `svc beslut vanta`."""
    try:
        svar = beslut.skicka(slug)
    except beslut.Stangd as fel:
        raise HTTPException(409, str(fel))
    if svar is None:
        raise _saknas(slug)
    return svar


@router.post("/{slug}/lyssnar")
def lyssnar(slug: str, payload: LyssnaIn):
    """`svc beslut vanta` hör av sig här, så sidan vet att någon lyssnar."""
    svar = beslut.lyssna(slug, payload.namn)
    if svar is None:
        raise _saknas(slug)
    return svar


@router.post("/{slug}/close")
def stang(slug: str):
    resultat = beslut.stang(slug)
    if resultat is None:
        raise _saknas(slug)
    return resultat
