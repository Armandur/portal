import base64
import copy
import tempfile
import unittest
import zlib
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient
from PIL import Image

from app import beslut, beslutsbilder
from app import database as db
from app import testruns
from app.main import app

DEF = {
    "titel": "Beslutsvyn i portalen",
    "underlag": {"text": "Utredningen", "url": "http://ubuntu-ai:8890/share/x/doc.md"},
    "agentnamn": "Claude",
    "beslut": [
        {"id": "1", "titel": "1. Bygg det", "forslag": "Bygg sidorna.", "foljd": "En arbetsdag."},
        {
            "id": "2",
            "titel": "2. Vilken stil?",
            "alternativ": [
                {"id": "portal", "text": "Portalens stil", "rekommenderat": True},
                {"id": "egen", "text": "Dagens egna stil", "foljd": "Snabbare."},
            ],
        },
    ],
}


def _rasterbild(fmt):
    with BytesIO() as data:
        Image.new("RGB", (12, 8), "blue").save(data, format=fmt)
        return data.getvalue()


PNG = _rasterbild("PNG")
JPG = _rasterbild("JPEG")
WEBP = _rasterbild("WEBP")
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><script>void 0</script></svg>'


def _bild(fmt, data):
    return {"format": fmt, "data": base64.b64encode(data).decode("ascii")}


class _BeslutTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.original_db_path = db.DB_PATH
        db.DB_PATH = Path(self.tmp.name) / "portal.db"
        db.init_db()
        beslut.init_schema()
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        db.DB_PATH = self.original_db_path
        self.tmp.cleanup()

    def skapa(self, slug="vy", definition=None, **meta):
        svar = self.client.post("/api/beslut", json={
            "slug": slug, "definition": definition or DEF, **meta})
        self.assertEqual(svar.status_code, 200, svar.text)
        return svar.json()

    def svara(self, kort, val="", kommentar="", slug="vy"):
        return self.client.post(f"/api/beslut/{slug}/svar",
                                json={"kort": kort, "val": val, "kommentar": kommentar})

    def kort(self, vy, kort_id):
        return next(k for k in vy["beslut"] if k["id"] == kort_id)


class SkapaTest(_BeslutTest):
    def test_skapa_och_las(self):
        vy = self.skapa(task_ref="TASK-1", project="portal")
        self.assertEqual(vy["url"], beslut.vy_url("vy"))
        las = self.client.get("/api/beslut/vy").json()
        self.assertEqual([k["id"] for k in las["beslut"]], ["1", "2"])
        self.assertEqual(las["titel"], "Beslutsvyn i portalen")
        self.assertEqual(las["task_ref"], "TASK-1")
        self.assertEqual(las["summary"]["obesvarade"], 2)
        self.assertEqual(self.client.get("/api/beslut").json()["vyer"][0]["slug"], "vy")

    def test_samma_namn_ger_409(self):
        self.skapa()
        svar = self.client.post("/api/beslut", json={"slug": "vy", "definition": DEF})
        self.assertEqual(svar.status_code, 409)

    def test_id_som_tal_blir_text(self):
        d = copy.deepcopy(DEF)
        d["beslut"][0]["id"] = 1
        vy = self.skapa(definition=d)
        self.assertEqual(vy["beslut"][0]["id"], "1")

    def test_ogiltiga_definitioner_ger_422(self):
        def med(andring):
            d = copy.deepcopy(DEF)
            andring(d)
            return self.client.post("/api/beslut", json={"slug": "fel", "definition": d}).status_code

        alt = lambda d: d["beslut"][1]["alternativ"]  # noqa: E731
        fall = {
            "ja/nej utan förslag": lambda d: d["beslut"][0].pop("forslag"),
            "inget rekommenderat": lambda d: alt(d)[0].update(rekommenderat=False),
            "två rekommenderade": lambda d: alt(d)[1].update(rekommenderat=True),
            "ett alternativ": lambda d: alt(d).pop(),
            "dubbla alternativ-id": lambda d: alt(d)[1].update(id="portal"),
            "upptaget alternativ-id": lambda d: alt(d)[1].update(id="vet-ej"),
            "dubbla kort-id": lambda d: d["beslut"][1].update(id="1"),
            "inga kort": lambda d: d.update(beslut=[]),
        }
        for namn, andring in fall.items():
            with self.subTest(namn):
                self.assertEqual(med(andring), 422)
        self.assertEqual(self.client.get("/api/beslut").json()["vyer"], [])

    def test_ogiltigt_namn_ger_422(self):
        svar = self.client.post("/api/beslut", json={"slug": "Stora/Bokstäver", "definition": DEF})
        self.assertEqual(svar.status_code, 422)


class BildTest(_BeslutTest):
    def setUp(self):
        super().setUp()
        self.definition = copy.deepcopy(DEF)
        self.forslag, self.flerval = self.definition["beslut"]
        self.forslag.update(bild=_bild("png", PNG), bildtext="En provbild")
        self.flerval["alternativ"][0]["bild"] = _bild("svg", SVG)

    def test_skapa_hamta_och_svara_med_bild(self):
        self.skapa(definition=self.definition)
        vy = self.client.get("/api/beslut/vy").json()
        forslag, flerval = vy["beslut"]
        self.assertEqual(forslag["bildtext"], "En provbild")
        png = self.client.get(forslag["bild"])
        self.assertEqual(png.status_code, 200)
        self.assertEqual(png.headers["content-type"], "image/png")
        self.assertEqual(png.content, PNG)
        svg_url = flerval["alternativ"][0]["bild"]
        svg = self.client.get(svg_url)
        self.assertEqual(svg.status_code, 200)
        self.assertEqual(svg.content, SVG)
        self.assertEqual(svg.headers["content-type"], "image/svg+xml")
        self.assertEqual(svg.headers["x-content-type-options"], "nosniff")
        csp = svg.headers["content-security-policy"]
        self.assertIn("sandbox", csp.split("; "))
        self.assertIn("default-src 'none'", csp.split("; "))
        self.skapa(slug="annan")
        self.assertEqual(self.client.get(svg_url.replace("/vy/", "/annan/")).status_code, 404)
        svar = self.svara("2", "portal")
        self.assertEqual(svar.status_code, 200)
        self.assertEqual(svar.json()["svar"]["val"], "portal")
        self.assertEqual(svar.json()["alternativ"][0]["bild"], svg_url)

    def test_skapa_avvisar_ogiltiga_bilder(self):
        for bild in (
            "https://example.invalid/bild.png", "/tmp/bild.png", _bild("gif", PNG),
            _bild("png", b"Inte en PNG-bild"), _bild("svg", b"<html/>"),
            _bild("svg", b'<!DOCTYPE svg>' + SVG), {"format": "png", "data": "!!"},
            _bild("png", b"0" * (5 * 1024 * 1024 + 1)), _bild("png", b"\x89PNG\r\n\x1a\n"),
            _bild("jpg", b"\xff\xd8\xff"), _bild("webp", b"RIFF\x04\x00\x00\x00WEBP"),
        ):
            with self.subTest(format=bild.get("format") if isinstance(bild, dict) else bild):
                self.flerval["alternativ"][1]["bild"] = bild
                svar = self.client.post("/api/beslut", json={"slug": "vy", "definition": self.definition})
                self.assertEqual(svar.status_code, 422)
                self.assertIn("Kort 2, alternativ egen", svar.json()["detail"])
        self.assertEqual(self.client.get("/api/beslut/vy").status_code, 404)

    def test_rasterformat_avkodas_vid_create_och_update(self):
        start = PNG.index(b"IDAT")
        slut = start + 8 + int.from_bytes(PNG[start - 4:start], "big")
        block = PNG[start:start + 6]
        avbruten_png = PNG[:start - 4] + b"\x00\x00\x00\x02" + block
        avbruten_png += zlib.crc32(block).to_bytes(4, "big") + PNG[slut:]
        riff_innehall = WEBP[8:16] + b"\x0c\x00\x00\x00" + WEBP[20:32]
        avbruten_webp = b"RIFF" + len(riff_innehall).to_bytes(4, "little") + riff_innehall
        tom_jpg = b"\xff\xd8" + JPG[2:20] + b"\xff\xd9"
        for fmt, riktig, trasig, mediatyp in (
            ("png", PNG, avbruten_png, "image/png"),
            ("jpg", JPG, tom_jpg, "image/jpeg"),
            ("webp", WEBP, avbruten_webp, "image/webp"),
        ):
            with self.subTest(format=fmt):
                self.forslag["bild"] = _bild(fmt, trasig)
                fel = self.client.post("/api/beslut", json={"slug": fmt, "definition": self.definition})
                self.assertEqual(fel.status_code, 422, fel.text)
                self.assertIn("Kort 1, förslaget", fel.json()["detail"])
                self.forslag["bild"] = _bild(fmt, riktig)
                vy = self.skapa(slug=fmt, definition=self.definition)
                lank = vy["beslut"][0]["bild"]
                self.assertEqual(self.client.get(lank).headers["content-type"], mediatyp)
                self.forslag["bild"] = _bild(fmt, trasig)
                fel = self.client.patch(f"/api/beslut/{fmt}", json={"definition": self.definition})
                self.assertEqual(fel.status_code, 422, fel.text)
                self.assertEqual(self.client.get(lank).content, riktig)

    def test_rasterbildens_format_och_pixelyta_kontrolleras(self):
        self.forslag["bild"] = _bild("jpg", PNG)
        svar = self.client.post("/api/beslut", json={"slug": "vy", "definition": self.definition})
        self.assertEqual(svar.status_code, 422)
        self.forslag["bild"] = _bild("png", PNG)
        with patch.object(beslutsbilder, "MAX_BILDPIXLAR", 80):
            svar = self.client.post("/api/beslut", json={"slug": "vy", "definition": self.definition})
        self.assertEqual(svar.status_code, 422)
        self.assertIn("högst 16 miljoner pixlar", svar.json()["detail"])

    def test_patch_med_aterlasta_bildlankar_behaller_bilder_och_tider(self):
        self.skapa(definition=self.definition)
        self.svara("1", "ja")
        hamtad = self.client.get("/api/beslut/vy").json()
        svar = self.client.patch("/api/beslut/vy", json={"definition": hamtad})
        self.assertEqual(svar.status_code, 200, svar.text)
        self.assertEqual(svar.json()["beslut"], hamtad["beslut"])
        self.assertEqual(self.client.get(hamtad["beslut"][0]["bild"]).content, PNG)
        self.assertEqual(self.client.get(hamtad["beslut"][1]["alternativ"][0]["bild"]).content, SVG)

    def test_patch_avvisar_frammande_och_okanda_bildlankar(self):
        vy = self.skapa(definition=self.definition)
        annan = self.skapa(slug="annan", definition=self.definition)
        tidigare = vy["beslut"][0]["bild"]
        for lank, fel in (
            (annan["beslut"][0]["bild"], "måste peka på en bild i den här vyn"),
            ("/api/beslut/vy/bilder/" + "0" * 64, "finns inte kvar i vyn"),
        ):
            with self.subTest(lank=lank):
                vy["beslut"][0]["bild"] = lank
                svar = self.client.patch("/api/beslut/vy", json={"definition": vy})
                self.assertEqual(svar.status_code, 422)
                self.assertIn("Kort 1, förslaget", svar.json()["detail"])
                self.assertIn(fel, svar.json()["detail"])
                self.assertEqual(self.client.get("/api/beslut/vy").json()["beslut"][0]["bild"], tidigare)
                self.assertEqual(self.client.get(tidigare).content, PNG)

    def test_uppdatera_och_ta_bort_bilder(self):
        fran = self.skapa(definition=self.definition)["beslut"][0]["bild"]
        self.svara("1", "ja")
        patch = self.client.patch
        lika = patch("/api/beslut/vy", json={"definition": self.definition})
        self.assertFalse(lika.json()["beslut"][0]["andrat_efter_svar"])
        patch("/api/beslut/vy", json={"project": "portal"})
        self.assertEqual(self.client.get(fran).content, PNG)
        self.forslag["bild"] = _bild("png", b"Ogiltig bild")
        fel = patch("/api/beslut/vy", json={"definition": self.definition})
        self.assertEqual(fel.status_code, 422)
        self.assertIn("Kort 1, förslaget", fel.json()["detail"])
        self.assertEqual(self.client.get(fran).content, PNG)
        self.forslag["bild"] = _bild("svg", SVG)
        ok = patch("/api/beslut/vy", json={"definition": self.definition})
        self.assertEqual(ok.status_code, 200, ok.text)
        kort = ok.json()["beslut"][0]
        self.assertTrue(kort["andrat_efter_svar"])
        self.assertEqual(kort["svar"]["val"], "ja")
        self.assertEqual(self.client.get(kort["bild"]).content, SVG)
        self.assertEqual(self.client.get(fran).status_code, 404)
        self.assertEqual(self.client.delete("/api/beslut/vy").status_code, 200)
        self.skapa()
        self.assertEqual(self.client.get(kort["bild"]).status_code, 404)


class SvarTest(_BeslutTest):
    def setUp(self):
        super().setUp()
        self.skapa()

    def test_ja_med_kommentar(self):
        svar = self.svara("1", "ja", "Kör.")
        self.assertEqual(svar.status_code, 200)
        self.assertEqual(svar.json()["svar"]["val"], "ja")
        vy = self.client.get("/api/beslut/vy").json()
        self.assertEqual(self.kort(vy, "1")["svar"]["kommentar"], "Kör.")
        self.assertEqual(vy["summary"]["ja"], 1)

    def test_bara_skickade_falt_andras(self):
        """Sidan skickar val och kommentar var för sig. Ett anrop med bara det
        ena fältet får inte nolla det andra."""
        self.svara("1", "ja", "Första.")
        self.client.post("/api/beslut/vy/svar", json={"kort": "1", "kommentar": "Ny text."})
        k = self.kort(self.client.get("/api/beslut/vy").json(), "1")["svar"]
        self.assertEqual((k["val"], k["kommentar"]), ("ja", "Ny text."))
        self.client.post("/api/beslut/vy/svar", json={"kort": "1", "val": "nej"})
        k = self.kort(self.client.get("/api/beslut/vy").json(), "1")["svar"]
        self.assertEqual((k["val"], k["kommentar"]), ("nej", "Ny text."))
        # Tom sträng avmarkerar valet, till skillnad från ett utelämnat fält.
        self.client.post("/api/beslut/vy/svar", json={"kort": "1", "val": ""})
        k = self.kort(self.client.get("/api/beslut/vy").json(), "1")["svar"]
        self.assertEqual((k["val"], k["kommentar"]), ("", "Ny text."))

    def test_flerval_tar_alternativ_och_vet_ej_men_inte_ja(self):
        self.assertEqual(self.svara("2", "egen", "Hellre snabbt").status_code, 200)
        self.assertEqual(self.client.get("/api/beslut/vy").json()["summary"]["valt"], 1)
        self.assertEqual(self.svara("2", "vet-ej").status_code, 200)
        self.assertEqual(self.svara("2", "ja").status_code, 400)

    def test_ja_nej_kort_tar_inte_alternativ(self):
        self.assertEqual(self.svara("1", "portal").status_code, 400)

    def test_okant_kort_och_okand_vy_ger_404(self):
        self.assertEqual(self.svara("9", "ja").status_code, 404)
        self.assertEqual(self.svara("1", "ja", slug="finns-ej").status_code, 404)

    def test_kommentar_till_hela_vyn(self):
        svar = self.client.post("/api/beslut/vy/kommentar", json={"kommentar": "Övrigt."})
        self.assertEqual(svar.status_code, 200)
        self.assertEqual(self.client.get("/api/beslut/vy").json()["kommentar"], "Övrigt.")

    def test_agenten_svarar_under_kort_och_hela_vyn(self):
        self.assertEqual(self.client.post("/api/beslut/vy/agent", json={"kort": "1", "text": "Noterat."}).status_code, 200)
        self.assertEqual(self.client.post("/api/beslut/vy/agent", json={"text": "Tack."}).status_code, 200)
        self.assertEqual(self.client.post("/api/beslut/vy/agent", json={"kort": "9", "text": "x"}).status_code, 404)
        vy = self.client.get("/api/beslut/vy").json()
        self.assertEqual(self.kort(vy, "1")["svar"]["agent"], "Noterat.")
        self.assertEqual(vy["agent"], "Tack.")
        # Agentens svar är inget svar från Rasmus.
        self.assertEqual(vy["summary"]["obesvarade"], 2)


class UppdateraTest(_BeslutTest):
    def setUp(self):
        super().setUp()
        self.skapa(task_ref="TASK-1")
        self.svara("1", "ja", "Kör.")
        self.svara("2", "portal")

    def test_svaret_foljer_id_och_omskrivet_kort_flaggas(self):
        d = copy.deepcopy(DEF)
        d["beslut"][0]["forslag"] = "Bygg sidorna, med flerval."
        svar = self.client.patch("/api/beslut/vy", json={"definition": d})
        self.assertEqual(svar.status_code, 200)
        vy = svar.json()
        ett, tva = self.kort(vy, "1"), self.kort(vy, "2")
        self.assertEqual(ett["svar"]["val"], "ja")
        self.assertEqual(ett["svar"]["kommentar"], "Kör.")
        self.assertTrue(ett["andrat_efter_svar"])
        self.assertFalse(tva["andrat_efter_svar"])
        # Ett nytt svar betyder att kortet är läst igen.
        self.assertFalse(self.svara("1", "ja", "Kör.").json()["andrat_efter_svar"])

    def test_borttaget_kort_far_tillbaka_sitt_svar(self):
        d = copy.deepcopy(DEF)
        d["beslut"] = d["beslut"][1:]
        self.client.patch("/api/beslut/vy", json={"definition": d})
        self.assertEqual(self.client.get("/api/beslut/vy").json()["summary"]["total"], 1)
        self.client.patch("/api/beslut/vy", json={"definition": DEF})
        vy = self.client.get("/api/beslut/vy").json()
        self.assertEqual(self.kort(vy, "1")["svar"]["val"], "ja")

    def test_utelamnad_task_star_kvar_och_null_tar_bort(self):
        self.client.patch("/api/beslut/vy", json={"project": "portal"})
        self.assertEqual(self.client.get("/api/beslut/vy").json()["task_ref"], "TASK-1")
        self.client.patch("/api/beslut/vy", json={"task_ref": None})
        self.assertIsNone(self.client.get("/api/beslut/vy").json()["task_ref"])

    def test_okand_vy_ger_404(self):
        self.assertEqual(self.client.patch("/api/beslut/finns-ej", json={"project": "x"}).status_code, 404)


class StangTest(_BeslutTest):
    def setUp(self):
        super().setUp()
        self.skapa(task_ref="TASK-1")
        self.svara("1", "nej", "Inte nu.")
        self.svara("2", "egen")
        self.client.post("/api/beslut/vy/kommentar", json={"kommentar": "Ett medskick."})

    def test_stangning_kommenterar_tasken(self):
        with patch.object(testruns, "kommentera_task", return_value=(True, None)) as kommentera:
            svar = self.client.post("/api/beslut/vy/close")
        self.assertEqual(svar.status_code, 200)
        self.assertTrue(svar.json()["skriven_till_backlog"])
        task, text = kommentera.call_args.args
        self.assertEqual(task, "TASK-1")
        self.assertIn("Svar: Nej", text)
        self.assertIn("Kommentar: Inte nu.", text)
        self.assertIn("Svar: Dagens egna stil", text)
        self.assertIn("Kommentar till hela vyn: Ett medskick.", text)

    def test_misslyckad_skrivning_ger_texten_tillbaka(self):
        with patch.object(testruns, "kommentera_task", return_value=(False, "nere")):
            data = self.client.post("/api/beslut/vy/close").json()
        self.assertFalse(data["skriven_till_backlog"])
        self.assertEqual(data["fel"], "nere")
        self.assertIn("Beslut via portalen", data["kommentar"])

    def test_stangd_vy_tar_inte_svar_men_agenten_kan_svara(self):
        with patch.object(testruns, "kommentera_task", return_value=(True, None)):
            self.client.post("/api/beslut/vy/close")
        self.assertEqual(self.svara("1", "ja").status_code, 409)
        self.assertEqual(self.client.post("/api/beslut/vy/kommentar", json={"kommentar": "x"}).status_code, 409)
        self.assertEqual(self.client.post("/api/beslut/vy/agent", json={"kort": "1", "text": "Sent svar."}).status_code, 200)

    def test_uppdatering_oppnar_igen(self):
        with patch.object(testruns, "kommentera_task", return_value=(True, None)):
            self.client.post("/api/beslut/vy/close")
        self.client.patch("/api/beslut/vy", json={"definition": DEF})
        self.assertIsNone(self.client.get("/api/beslut/vy").json()["closed_at"])
        self.assertEqual(self.svara("1", "ja").status_code, 200)

    def test_ta_bort(self):
        self.assertEqual(self.client.delete("/api/beslut/vy").status_code, 200)
        self.assertEqual(self.client.get("/api/beslut/vy").status_code, 404)
        self.assertEqual(self.client.delete("/api/beslut/vy").status_code, 404)


class SkickaTest(_BeslutTest):
    def setUp(self):
        super().setUp()
        self.skapa()

    def test_ingen_lyssnar_fran_borjan(self):
        vy = self.client.get("/api/beslut/vy").json()
        self.assertFalse(vy["lyssnar"])
        self.assertIsNone(vy["skickad_at"])

    def test_lyssnaren_ser_trycket(self):
        forst = self.client.post("/api/beslut/vy/lyssnar", json={"namn": "Claude"})
        self.assertEqual(forst.status_code, 200)
        self.assertIsNone(forst.json()["skickad_at"])
        vy = self.client.get("/api/beslut/vy").json()
        self.assertTrue(vy["lyssnar"])
        self.assertEqual(vy["lyssnar_namn"], "Claude")

        tryck = self.client.post("/api/beslut/vy/skicka")
        self.assertEqual(tryck.status_code, 200)
        self.assertTrue(tryck.json()["lyssnar"])
        efter = self.client.post("/api/beslut/vy/lyssnar", json={"namn": "Claude"}).json()
        self.assertEqual(efter["skickad_at"], tryck.json()["skickad_at"])

    def test_tyst_lyssnare_raknas_inte(self):
        self.client.post("/api/beslut/vy/lyssnar", json={"namn": "Claude"})
        gammal = (datetime.now() - timedelta(seconds=beslut.LYSSNAR_SEKUNDER + 5)).isoformat()
        conn = db.get_conn()
        conn.execute("UPDATE beslut_vyer SET lyssnar_at = ?", (gammal,))
        conn.commit()
        conn.close()
        self.assertFalse(self.client.get("/api/beslut/vy").json()["lyssnar"])

    def test_stangd_och_okand_vy(self):
        self.assertEqual(self.client.post("/api/beslut/finns-ej/skicka").status_code, 404)
        self.assertEqual(self.client.post("/api/beslut/finns-ej/lyssnar", json={}).status_code, 404)
        with patch.object(testruns, "kommentera_task", return_value=(True, None)):
            self.client.post("/api/beslut/vy/close")
        self.assertEqual(self.client.post("/api/beslut/vy/skicka").status_code, 409)
        self.assertIsNotNone(self.client.post("/api/beslut/vy/lyssnar", json={}).json()["closed_at"])


class SidorTest(_BeslutTest):
    def test_vyn_och_listan_renderas(self):
        d = copy.deepcopy(DEF)
        d["titel"] = "<script>alert(1)</script>"
        self.skapa(definition=d)
        sida = self.client.get("/beslut/vy")
        self.assertEqual(sida.status_code, 200)
        self.assertIn('data-slug="vy"', sida.text)
        self.assertIn('<script src="/static/beslut.js">', sida.text)
        self.assertIn('id="skicka"', sida.text)
        lista = self.client.get("/beslut")
        self.assertEqual(lista.status_code, 200)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", lista.text)
        self.assertNotIn("<script>alert(1)", lista.text)

    def test_okand_vy_ger_404(self):
        self.assertEqual(self.client.get("/beslut/finns-ej").status_code, 404)

    def test_klienten_ritar_utan_innerhtml(self):
        js = (Path(__file__).resolve().parent.parent / "app" / "static" / "beslut.js").read_text()
        self.assertNotIn("innerHTML", js)


if __name__ == "__main__":
    unittest.main()
