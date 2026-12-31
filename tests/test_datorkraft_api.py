"""De nya adresserna under /api/datorkraft och räkningen av de gamla."""

import base64
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import datorer, anropsraknare, config, modelljobb, ollama
from app import database as db
from app.main import app

FRAMMANDE = ("http://ond.example", "http://testserver:8004", "null")
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
D3 = "rasmus-dator3"


class _Bas(unittest.TestCase):
    def setUp(self):
        koppla = patch.object(datorer, "URKOPPLADE", {datorer.RESERV, "rasmus-laptop3"})
        koppla.start()
        self.addCleanup(koppla.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.original = (db.DB_PATH, config.MODELLJOBB_DIR)
        db.DB_PATH = Path(self.tmp.name) / "portal.db"
        config.MODELLJOBB_DIR = Path(self.tmp.name) / "modelljobb"
        db.init_db()
        ollama.ensure_seed()
        modelljobb.init_schema()
        anropsraknare._raknat.clear()
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        db.DB_PATH, config.MODELLJOBB_DIR = self.original
        self.tmp.cleanup()

    def _ok(self, metod, adress, kod=200, **kw):
        svar = self.client.request(metod, adress, **kw)
        self.assertEqual(svar.status_code, kod, f"{metod} {adress}: {svar.text}")
        return svar.json()

    def _jobb(self, uuid, **fjarr):
        data = {"beskrivning": uuid, "spar": [{"modell": "m"}]}
        if fjarr:
            data["fjarr"] = {"dator": D3, "lage": "kor", **fjarr}
        return self._ok("PUT", f"/api/datorkraft/jobb/{uuid}", json=data)


class DatorkraftApiTest(_Bas):
    def test_datorer_med_tjanster_och_okand_vard(self):
        self._ok("POST", "/api/datorkraft/tjanster", json={
            "name": "okand", "url": "http://10.0.0.1:11434"})
        lista = self._ok("GET", "/api/datorkraft/datorer")
        per_namn = {d["namn"]: d for d in lista}
        self.assertEqual([d["namn"] for d in lista], [D3, "tervo2", "okand"])
        self.assertEqual(per_namn["tervo2"]["tjanster"][0]["name"], "tervo2")
        self.assertIsNone(per_namn["tervo2"]["brytare"])
        self.assertFalse(per_namn["tervo2"]["har_lage"])
        self.assertFalse(per_namn["okand"]["registrerad"])
        self.assertEqual(per_namn[D3]["brytare"], {"pa": False, "andrad": None})
        self.assertNotIn("ssh_alias", per_namn[D3])

    def test_tervo2_visar_bara_det_ollama_ger(self):
        sond = {"up": True, "models": [], "version": "1",
                "laddade": [{"namn": "m", "storlek_gb": 2.0, "gpu_procent": 50,
                             "context": None, "minuter_kvar": 1}]}
        with patch.object(ollama, "probe", return_value=sond):
            lista = self._ok("GET", "/api/datorkraft/datorer?probe=1")
        tervo = next(d for d in lista if d["namn"] == "tervo2")
        self.assertEqual(tervo["ollama_minne_mb"], 954)
        self._ok("GET", "/api/datorkraft/datorer/tervo2/lage", kod=404)

    def test_ingen_vag_andrar_datorregistret(self):
        for metod in ("POST", "PUT", "PATCH", "DELETE"):
            for adress in ("/api/datorkraft/datorer", "/api/datorkraft/datorer/tervo2"):
                self.assertIn(self.client.request(metod, adress, json={}).status_code, (404, 405))

    def test_brytaren(self):
        brytare = f"/api/datorkraft/datorer/{D3}/brytare"
        self.assertTrue(self._ok("PUT", brytare, json={"pa": True})["pa"])
        self.assertTrue(self._ok("GET", "/api/fjarrjobb/brytare")["pa"])
        self._ok("PUT", "/api/datorkraft/datorer/tervo2/brytare", kod=409, json={"pa": True})
        self._ok("PUT", "/api/datorkraft/datorer/finns-inte/brytare", kod=404, json={"pa": True})

    def test_tjanster_och_ansprak_delar_data_med_vaxlaren(self):
        self._ok("POST", "/api/datorkraft/tjanster", json={"name": "ny", "url": "http://10.0.0.2:1"})
        self._ok("POST", "/api/datorkraft/tjanster/aktiv", json={"name": "ny"})
        self.assertEqual(self._ok("GET", "/api/ollama/active")["name"], "ny")
        self.assertEqual(self._ok("GET", "/api/datorkraft/tjanster/aktiv/ollama")["name"], "ny")
        self._ok("POST", "/api/datorkraft/tjanster/ny/ansprak", json={"agare": "a"})
        self.assertEqual(self._ok("GET", "/api/ollama/endpoints/ny/claim")["ansprak"]["agare"], "a")
        self._ok("DELETE", "/api/datorkraft/tjanster/ny/ansprak")
        self._ok("POST", "/api/datorkraft/tjanster/aktiv", json={"name": "tervo2"})
        self._ok("DELETE", "/api/datorkraft/tjanster/ny")

    def test_jobben_bar_slag_och_nya_bildlankar(self):
        self._jobb("jobb-cpu1", kraver_gpu=False)
        self._jobb("jobb-gpu1", kraver_gpu=True)
        self._jobb("jobb-llm1")
        self._ok("POST", "/api/datorkraft/jobb/jobb-llm1/preview", json={
            "spar": "m", "rubrik": "r",
            "indata": {"bild_base64": base64.b64encode(JPEG).decode()}})
        jobb = {j["uuid"]: j for j in self._ok("GET", "/api/datorkraft/jobb")["pagaende"]}
        self.assertEqual([jobb[u]["slag"] for u in ("jobb-cpu1", "jobb-gpu1", "jobb-llm1")],
                         ["processor", "grafikkort", "sprakmodell"])
        bild = jobb["jobb-llm1"]["previews"][0]["indata"]["bild"]
        self.assertTrue(bild.startswith("/api/datorkraft/jobb/"), bild)
        self.assertEqual(self.client.get(bild).content, JPEG)
        gammal = self._ok("GET", "/api/modelljobb/jobb-llm1")
        self.assertNotIn("slag", gammal)
        self.assertTrue(gammal["previews"][0]["indata"]["bild"].startswith("/api/modelljobb/"))
        self.assertTrue(self._ok("POST", "/api/datorkraft/jobb/jobb-gpu1/avbryt")["avbryt_begard"])
        self._ok("DELETE", "/api/datorkraft/jobb/jobb-cpu1")

    def test_frammande_ursprung_nekas_pa_varje_andrande_vag(self):
        self._jobb("jobb-gpu1", kraver_gpu=True)
        self._ok("POST", "/api/datorkraft/tjanster", json={"name": "ny", "url": "http://10.0.0.2:1"})
        vagar = [(m.upper(), adress) for adress, metoder in app.openapi()["paths"].items()
                 if adress.startswith("/api/datorkraft") for m in metoder if m != "get"]
        self.assertGreaterEqual(len(vagar), 10)
        fyll = {"{namn}": D3, "{name}": "ny", "{uuid}": "jobb-gpu1"}
        for metod, adress in vagar:
            for nyckel, varde in fyll.items():
                adress = adress.replace(nyckel, varde)
            for ursprung in FRAMMANDE:
                with self.subTest(f"{metod} {adress} {ursprung}"):
                    svar = self.client.request(metod, adress, json={"pa": True, "name": "ny"},
                                               headers={"origin": ursprung})
                    self.assertEqual(svar.status_code, 403, svar.text)
        self.assertFalse(self._ok("GET", "/api/fjarrjobb/brytare")["pa"])
        self.assertIsNone(self._ok("GET", "/api/modelljobb/jobb-gpu1")["avbryt_begard"])
        self.assertEqual(self._ok("GET", "/api/ollama/active")["name"], "tervo2")
        self._ok("PUT", f"/api/datorkraft/datorer/{D3}/brytare", json={"pa": True},
                 headers={"origin": "http://testserver"})


class RaknarenTest(_Bas):
    def test_raknar_gamla_per_monster_dag_och_klient(self):
        for _ in range(3):
            self._ok("GET", "/api/ollama/active", headers={"user-agent": "curl/8.5.0"})
        self._ok("GET", "/api/ollama/active", headers={"x-klient": "seriedatabas"})
        self._ok("GET", "/api/modelljobb/okant-jobb-1", kod=404, headers={"user-agent": "curl/8"})
        self._ok("GET", "/api/datorkraft/datorer")
        rader = {(r["metod"], r["monster"], r["klient"]): r["antal"]
                 for r in self._ok("GET", "/api/datorkraft/anrop")}
        self.assertEqual(rader, {
            ("GET", "/api/ollama/active", "curl"): 3,
            ("GET", "/api/ollama/active", "seriedatabas"): 1,
            ("GET", "/api/modelljobb/{uuid}", "curl"): 1,
        })

    def test_ett_anrop_skriver_inte_till_databasen(self):
        with patch.object(anropsraknare, "get_conn", side_effect=AssertionError("skrev")):
            self._ok("GET", "/api/ollama/active")
        self.assertEqual(sum(anropsraknare._raknat.values()), 1)

    def test_ingen_ip_adress_i_tabellen(self):
        self._ok("GET", "/api/ollama/active")
        anropsraknare.spola()
        with db.get_conn() as conn:
            kolumner = [r["name"] for r in conn.execute("PRAGMA table_info(anrop_gamla)")]
        self.assertEqual(kolumner, ["dag", "metod", "monster", "klient", "antal"])

    def test_tak_for_klientnamn(self):
        for i in range(anropsraknare.MAX_KLIENTER + 5):
            self._ok("GET", "/api/ollama/active", headers={"x-klient": f"k{i}"})
        namn = {k[3] for k in anropsraknare._raknat}
        self.assertEqual(len(namn), anropsraknare.MAX_KLIENTER + 1)
        self.assertIn("övriga", namn)


if __name__ == "__main__":
    unittest.main()
