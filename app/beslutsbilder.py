"""Bildvalidering och lagring för beslutsvyer."""

import base64
import re
from dataclasses import dataclass
from hashlib import sha256
from xml.etree import ElementTree

from app.database import get_conn

MAX_BYTES = 5 * 1024 * 1024  # Samma gräns som i cli/svc.
MAX_VY_BYTES = 20 * 1024 * 1024
MIME = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp", "svg": "image/svg+xml"}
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


def _giltig_png(data: bytes) -> bool:
    if not data.startswith(b"\x89PNG\r\n\x1a\n\0\0\0\rIHDR") or len(data) < 33:
        return False
    if not int.from_bytes(data[16:20], "big") or not int.from_bytes(data[20:24], "big"):
        return False
    position = 33
    har_bilddata = False
    while position + 12 <= len(data):
        storlek = int.from_bytes(data[position:position + 4], "big")
        typ = data[position + 4:position + 8]
        position += 12 + storlek
        if typ == b"IEND":
            return har_bilddata and storlek == 0 and position == len(data)
        if typ == b"IDAT" and storlek > 0:
            har_bilddata = True
    return False


def _giltig_webp(data: bytes) -> bool:
    if len(data) < 20 or not data.startswith(b"RIFF") or data[8:12] != b"WEBP":
        return False
    if int.from_bytes(data[4:8], "little") + 8 != len(data):
        return False
    position = 12
    har_bilddata = False
    while position + 8 <= len(data):
        typ = data[position:position + 4]
        storlek = int.from_bytes(data[position + 4:position + 8], "little")
        position += 8 + storlek + (storlek % 2)
        if (typ == b"VP8 " and storlek >= 10) or (typ == b"VP8L" and storlek >= 5):
            har_bilddata = True
        if typ == b"ANMF" and storlek >= 24:
            har_bilddata = True
    return har_bilddata and position == len(data)


def _ratt_format(fmt: str, data: bytes) -> bool:
    if fmt == "png":
        return _giltig_png(data)
    if fmt == "jpg":
        return len(data) >= 14 and data.startswith(b"\xff\xd8\xff") and data.endswith(b"\xff\xd9")
    if fmt == "webp":
        return _giltig_webp(data)
    try:
        rot = ElementTree.fromstring(data, parser=ElementTree.XMLParser(target=_SvgTrad()))
    except OgiltigBild:
        raise
    except (ElementTree.ParseError, LookupError, ValueError):
        return False
    return rot.tag == "{http://www.w3.org/2000/svg}svg"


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
    if not _ratt_format(fmt, data):
        raise OgiltigBild("Bildens innehåll stämmer inte med filformatet.")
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
