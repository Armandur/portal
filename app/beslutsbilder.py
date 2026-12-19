"""Bildvalidering och lagring för beslutsvyer."""

import base64
import re
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
from struct import error as Strukturfel
from xml.etree import ElementTree

from PIL import Image

from app.database import get_conn

MAX_BYTES = 5 * 1024 * 1024  # Samma gräns som i cli/svc.
MAX_VY_BYTES = 20 * 1024 * 1024
MAX_BILDPIXLAR = 16_000_000
MAX_PIXLAR_MED_BILDRUTOR = 64_000_000
MIME = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp", "svg": "image/svg+xml"}
RASTERFORMAT = {"png": "PNG", "jpg": "JPEG", "webp": "WEBP"}
BILDLANK = re.compile(r"/api/beslut/([a-z0-9][a-z0-9-]{0,47})/bilder/([0-9a-f]{64})")

SCHEMA = """
CREATE TABLE IF NOT EXISTS beslut_bilder (
    vy_id INTEGER NOT NULL REFERENCES beslut_vyer(id) ON DELETE CASCADE,
    bild_id TEXT NOT NULL,
    mediatyp TEXT NOT NULL,
    data BLOB NOT NULL,
    PRIMARY KEY (vy_id, bild_id)
);
"""


class OgiltigBild(ValueError):
    pass


@dataclass(frozen=True)
class Bild:
    id: str
    plats: str
    innehall: tuple[str, bytes] | None


class _SvgTrad(ElementTree.TreeBuilder):
    def doctype(self, namn, pubid, system):
        raise OgiltigBild("SVG-filen innehåller en del som portalen inte tillåter.")


def _validera_raster(fmt: str, data: bytes) -> None:
    pillformat = RASTERFORMAT[fmt]
    try:
        with Image.open(BytesIO(data), formats=(pillformat,)) as raster:
            if raster.format != pillformat:
                raise OgiltigBild("Bildens innehåll stämmer inte med filformatet.")
            pixlar = raster.width * raster.height
            bildrutor = getattr(raster, "n_frames", 1)
            if pixlar > MAX_BILDPIXLAR:
                raise OgiltigBild("Bilden får ha högst 16 miljoner pixlar.")
            if bildrutor * pixlar > MAX_PIXLAR_MED_BILDRUTOR:
                raise OgiltigBild("Bilden får ha högst 64 miljoner pixlar sammanlagt i alla bildrutor.")
            raster.verify()
        with Image.open(BytesIO(data), formats=(pillformat,)) as raster:
            for ruta in range(bildrutor):
                raster.seek(ruta)
                raster.load()
    except OgiltigBild:
        raise
    except Image.DecompressionBombError as fel:
        raise OgiltigBild("Bilden får ha högst 16 miljoner pixlar.") from fel
    except (OSError, EOFError, SyntaxError, Strukturfel, ValueError) as fel:
        raise OgiltigBild("Kunde inte läsa bilden. Kontrollera filformatet och att bilden går att öppna.") from fel


def _validera_svg(data: bytes) -> None:
    try:
        rot = ElementTree.fromstring(data, parser=ElementTree.XMLParser(target=_SvgTrad()))
    except OgiltigBild:
        raise
    except (ElementTree.ParseError, LookupError, ValueError) as fel:
        raise OgiltigBild("Kunde inte läsa SVG-bilden.") from fel
    if rot.tag != "{http://www.w3.org/2000/svg}svg":
        raise OgiltigBild("Bildens innehåll stämmer inte med filformatet.")


def _avkoda(bild: object) -> tuple[str, bytes]:
    if not isinstance(bild, dict) or not isinstance(bild.get("data"), str):
        raise OgiltigBild("Skicka bildens innehåll. Använd en lokal bildfil i svc beslut.")
    fmt, kodad = bild.get("format"), bild["data"]
    if fmt == "jpeg":
        fmt = "jpg"
    if not isinstance(fmt, str) or fmt not in MIME:
        raise OgiltigBild("Bilden måste vara PNG, JPG, WebP eller SVG.")
    if len(kodad) > 4 * ((MAX_BYTES + 2) // 3):
        raise OgiltigBild("Bilden får vara högst 5 MiB.")
    try:
        data = base64.b64decode(kodad, validate=True)
    except ValueError as fel:
        raise OgiltigBild("Bildinnehållet kunde inte läsas.") from fel
    if len(data) > MAX_BYTES:
        raise OgiltigBild("Bilden får vara högst 5 MiB.")
    if fmt == "svg":
        _validera_svg(data)
    else:
        _validera_raster(fmt, data)
    return MIME[fmt], data


def forbered(slug: str, kort: list[dict]) -> list[Bild]:
    bilder = []
    for k in kort:
        if k.get("alternativ") and "bild" in k:
            raise OgiltigBild(f"Kort {k['id']}. Lägg bilden på alternativet i flervalskortet.")
        poster = k.get("alternativ") or [k]
        for post in poster:
            if "bild" not in post:
                continue
            plats = f"Kort {k['id']}, " + ("förslaget" if post is k else f"alternativ {post['id']}")
            bild = _forbered_bild(slug, plats, post["bild"])
            bilder.append(bild)
            post["bild"] = f"/api/beslut/{slug}/bilder/{bild.id}"
    return bilder


def _forbered_bild(slug: str, plats: str, varde: object) -> Bild:
    if isinstance(varde, str) and varde.startswith("/api/beslut/"):
        lank = BILDLANK.fullmatch(varde)
        if lank is None or lank[1] != slug:
            raise OgiltigBild(f"{plats}. Bildlänken måste peka på en bild i den här vyn.")
        return Bild(lank[2], plats, None)
    try:
        innehall = _avkoda(varde)
    except OgiltigBild as fel:
        raise OgiltigBild(f"{plats}. {fel}") from fel
    return Bild(sha256(innehall[1]).hexdigest(), plats, innehall)


def ersatt(conn, vy_id: int, bilder: list[Bild]) -> None:
    rader = {}
    storlek = 0
    for bild in bilder:
        innehall = bild.innehall
        if innehall is None:
            rad = conn.execute(
                "SELECT mediatyp, data FROM beslut_bilder WHERE vy_id = ? AND bild_id = ?", (vy_id, bild.id),
            ).fetchone()
            if rad is None:
                raise OgiltigBild(f"{bild.plats}. Bilden i länken finns inte kvar i vyn.")
            innehall = (rad["mediatyp"], rad["data"])
        if bild.id not in rader:
            storlek += len(innehall[1])
            if storlek > MAX_VY_BYTES:
                raise OgiltigBild(f"{bild.plats}. Bilderna i vyn får tillsammans vara högst 20 MiB.")
            rader[bild.id] = innehall
    conn.execute("DELETE FROM beslut_bilder WHERE vy_id = ?", (vy_id,))
    conn.executemany(
        "INSERT INTO beslut_bilder (vy_id, bild_id, mediatyp, data) VALUES (?, ?, ?, ?)",
        ((vy_id, bild_id, mediatyp, data) for bild_id, (mediatyp, data) in rader.items()),
    )


def hamta(slug: str, bild_id: str) -> tuple[str, bytes] | None:
    conn = get_conn()
    try:
        rad = conn.execute(
            """SELECT b.mediatyp, b.data FROM beslut_bilder b
               JOIN beslut_vyer v ON v.id = b.vy_id WHERE v.slug = ? AND b.bild_id = ?""",
            (slug, bild_id),
        ).fetchone()
        return (rad["mediatyp"], rad["data"]) if rad else None
    finally:
        conn.close()
