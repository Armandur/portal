"""Bildvalidering och lagring för beslutsvyer."""

import base64
from hashlib import sha256
from xml.etree import ElementTree

from app.database import get_conn

MAX_BYTES = 5 * 1024 * 1024  # Samma gräns som i cli/svc.
MAX_VY_BYTES = 20 * 1024 * 1024
MIME = {"png": "image/png", "jpg": "image/jpeg", "webp": "image/webp", "svg": "image/svg+xml"}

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


class _SvgTrad(ElementTree.TreeBuilder):
    def doctype(self, namn, pubid, system):
        raise OgiltigBild("SVG-bilden får inte innehålla en dokumenttypsdeklaration.")


def _ratt_format(fmt: str, data: bytes) -> bool:
    if fmt == "png":
        return data.startswith(b"\x89PNG\r\n\x1a\n")
    if fmt == "jpg":
        return data.startswith(b"\xff\xd8\xff")
    if fmt == "webp":
        return data.startswith(b"RIFF") and data[8:12] == b"WEBP"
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


def forbered(slug: str, kort: list[dict]) -> dict[str, tuple[str, bytes]]:
    bilder = {}
    storlek = 0
    for k in kort:
        if k.get("alternativ") and "bild" in k:
            raise OgiltigBild(f"Kort {k['id']}. Lägg bilden på alternativet i flervalskortet.")
        poster = k.get("alternativ") or [k]
        for post in poster:
            if "bild" not in post:
                continue
            etikett = f"Kort {k['id']}, " + ("förslaget" if post is k else f"alternativ {post['id']}")
            try:
                mediatyp, data = _avkoda(post["bild"])
                bild_id = sha256(data).hexdigest()
                if bild_id not in bilder:
                    storlek += len(data)
                if storlek > MAX_VY_BYTES:
                    raise OgiltigBild("Bilderna i vyn får tillsammans vara högst 20 MiB.")
            except OgiltigBild as fel:
                raise OgiltigBild(f"{etikett}. {fel}") from fel
            bilder[bild_id] = (mediatyp, data)
            post["bild"] = f"/api/beslut/{slug}/bilder/{bild_id}"
    return bilder


def ersatt(conn, vy_id: int, bilder: dict[str, tuple[str, bytes]]) -> None:
    conn.execute("DELETE FROM beslut_bilder WHERE vy_id = ?", (vy_id,))
    conn.executemany(
        "INSERT INTO beslut_bilder (vy_id, bild_id, mediatyp, data) VALUES (?, ?, ?, ?)",
        ((vy_id, bild_id, mediatyp, data) for bild_id, (mediatyp, data) in bilder.items()),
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
