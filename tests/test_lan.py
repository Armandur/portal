"""Utlåningen av kärnor, minne och grafikminne. Proven går via routerna."""

import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient

from app import config, lan, modelljobb, ollama
from app import database as db
from app.main import app

D3 = "rasmus-dator3"


class LanTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.original = (db.DB_PATH, config.MODELLJOBB_DIR)
        db.DB_PATH = Path(self.tmp.name) / "portal.db"
        config.MODELLJOBB_DIR = Path(self.tmp.name) / "modelljobb"
        db.init_db()
        ollama.ensure_seed()
        modelljobb.init_schema()
        self.client = TestClient(app)
        self.client.post("/api/ollama/endpoints", json={"name": D3, "url": "http://d3:11434"})
        self.assertEqual(self.client.put("/api/fjarrjobb/brytare", json={"pa": True}).status_code, 200)

    def tearDown(self):
        self.client.close()
        db.DB_PATH, config.MODELLJOBB_DIR = self.original
        self.tmp.cleanup()

    def _put(self, uuid, lage="vantar", behov=None, klar=False, **fjarr):
        data = {"beskrivning": uuid, "agare": uuid, "klar": klar,
                "fjarr": {"dator": D3, "lage": lage, **fjarr}}
        if behov is not None:
            data["fjarr"]["behov"] = behov
        svar = self.client.put(f"/api/modelljobb/{uuid}", json=data)
        self.assertEqual(svar.status_code, 200, svar.text)
        return svar.json()

    def _lan(self, uuid, **k):
        k.setdefault("behov", {})
        return self._put(uuid, **k)["styr"]["lan"]

    def _fick(self, uuid, karnor=3, **k):
        return self._lan(uuid, behov={"karnor": karnor, **k.pop("extra", {})}, **k)["beviljat"]

    def _lantagare(self):
        kort = self.client.get("/api/datorkraft/datorer").json()[0]
        return [x["beskrivning"] for x in kort["lan"]["lantagare"]]

    def _sql(self, sql, *arg):
        with db.get_conn() as conn:
            conn.execute(sql, arg)

    def _vantat(self, uuid, sekunder):
        self._sql("UPDATE modelljobb SET vantat_fran = ? WHERE uuid = ?", time.time() - sekunder, uuid)

    def _ansprak(self):
        return self.client.get(f"/api/ollama/endpoints/{D3}/claim").json()["ansprak"]

    # --- beviljandet ---

    def test_samtidiga_fragor_far_aldrig_mer_an_taket(self):
        for i in range(12):
            self._put(f"jobb-{i:04d}", behov={"karnor": 3}, lan_onskas=False)
        with ThreadPoolExecutor(12) as pool:
            svar = list(pool.map(lambda i: self._fick(f"jobb-{i:04d}"), range(12)))
        self.assertEqual(sum(svar), 2)
        self.assertEqual(len(self._lantagare()), 2)

    def test_minnet_raknas_ocksa(self):
        self.assertTrue(self._fick("jobb-aaaa", karnor=1, extra={"minne_gb": 20}))
        self.assertFalse(self._fick("jobb-bbbb", karnor=1, extra={"minne_gb": 5}))
        self.assertTrue(self._fick("jobb-cccc", karnor=1, extra={"minne_gb": 4}))

    def test_jobb_utan_uppgivet_behov_far_standardvarden(self):
        svar = self._lan("jobb-aaaa")
        self.assertEqual((svar["karnor"], svar["minne_gb"], svar["grafikminne_mb"]), (3, 8, 0))
        gpu = self._lan("jobb-bbbb", kraver_gpu=True)
        self.assertEqual((gpu["beviljat"], gpu["grafikminne_mb"]), (True, 4000))

    def test_for_stort_behov_far_besked_direkt(self):
        for behov, ord_ in (({"karnor": 7}, "kärnor"), ({"minne_gb": 40}, "GB minne")):
            svar = self._lan("jobb-stor", behov=behov)
            self.assertFalse(svar["beviljat"])
            self.assertIn(ord_, svar["nekad"])
        svar = self._lan("jobb-stor", behov={"grafikminne_mb": 20000}, kraver_gpu=True)
        self.assertIn("grafikminne", svar["nekad"])
        self.assertEqual(self._lantagare(), [])

    def test_brytaren_av_ger_inga_nya_lan(self):
        self.client.put("/api/fjarrjobb/brytare", json={"pa": False})
        self.assertFalse(self._fick("jobb-aaaa"))
        self.assertEqual(self._lantagare(), [])

    def test_kommande_jobb_kan_avbrytas_och_slapper_lanet(self):
        self.assertTrue(self._fick("jobb-aaaa"))
        self._put("jobb-aaaa", "kor", behov={"karnor": 3})
        self.assertEqual(self.client.post("/api/modelljobb/jobb-aaaa/avbryt").status_code, 200)
        self.assertTrue(self._put("jobb-aaaa", "kor", behov={"karnor": 3})["styr"]["avbryt"])
        self._put("jobb-aaaa", "avbrutet", behov={"karnor": 3})
        self.assertEqual(self._lantagare(), [])

    def test_borttaget_jobb_slapper_lanet(self):
        self._fick("jobb-aaaa")
        self.client.delete("/api/modelljobb/jobb-aaaa")
        self.assertTrue(self._fick("jobb-bbbb", karnor=6))

    def test_nej_fran_datorn_slapper_lanet(self):
        self.assertTrue(self._fick("jobb-aaaa", karnor=6))
        self.assertFalse(self._lan("jobb-aaaa", behov={"karnor": 6}, lan_onskas=False)["beviljat"])
        self.assertEqual(self._lantagare(), [])

    # --- utgång och sena rapporter ---

    def test_tyst_lan_gar_ut_och_kommer_tillbaka(self):
        self._fick("jobb-aaaa", karnor=6)
        self._put("jobb-aaaa", "kor", behov={"karnor": 6})
        self.assertFalse(self._fick("jobb-bbbb"))
        self._sql("UPDATE lan SET utgar = ? WHERE uuid = 'jobb-aaaa'", time.time() - 1)
        self.assertTrue(self._fick("jobb-bbbb"))
        # Jobbet hörs av igen och kör fortfarande. Då räknas det.
        self.assertTrue(self._lan("jobb-aaaa", lage="kor", behov={"karnor": 6})["beviljat"])
        self.assertEqual(sorted(self._lantagare()), ["jobb-aaaa", "jobb-bbbb"])

    def test_sen_eller_dubbel_slutrapport_slapper_bara_sitt_eget(self):
        self._fick("jobb-aaaa", karnor=6)
        self._put("jobb-aaaa", "klart", behov={"karnor": 6}, klar=True)
        self.assertTrue(self._fick("jobb-bbbb", karnor=6))
        self._put("jobb-aaaa", "klart", behov={"karnor": 6}, klar=True)
        self._put("jobb-aaaa", "kor", behov={"karnor": 6})   # sen rapport efter slutet
        self.assertEqual(self._lantagare(), ["jobb-bbbb"])

    # --- turordning ---

    def test_litet_jobb_gar_forbi_men_det_stora_svalter_inte(self):
        self._fick("jobb-kor1", karnor=3)
        self.assertFalse(self._fick("jobb-stor", karnor=6))
        self.assertTrue(self._fick("jobb-lit1", karnor=1))
        self._vantat("jobb-stor", lan.FORBIGANG_SEKUNDER + 1)
        nej = self._lan("jobb-lit2", behov={"karnor": 1})
        self.assertFalse(nej["beviljat"])
        self.assertIn("jobb-stor", nej["vantar_pa"])
        for uuid in ("jobb-kor1", "jobb-lit1"):
            self._put(uuid, "klart", behov={})
        self.assertFalse(self._fick("jobb-lit2", karnor=1))
        self.assertTrue(self._fick("jobb-stor", karnor=6))

    def test_aldre_jobb_som_ryms_gar_fore(self):
        self._fick("jobb-kor1", karnor=3)
        self._put("jobb-gam1", behov={"karnor": 3}, lan_onskas=False)
        self.assertFalse(self._fick("jobb-ny01", karnor=3))
        self.assertTrue(self._fick("jobb-gam1", karnor=3))

    def test_tyst_koande_jobb_haller_ingen_plats(self):
        self._put("jobb-gam1", behov={"karnor": 6}, lan_onskas=False)
        self._sql("UPDATE modelljobb SET senast = ? WHERE uuid = 'jobb-gam1'", time.time() - 130)
        self.assertTrue(self._fick("jobb-ny01"))

    # --- grafikkortet och anspråket ---

    def test_grafikjobb_delar_kortet_och_anspraket_slapps_av_det_sista(self):
        gpu = {"extra": {"grafikminne_mb": 4000}, "kraver_gpu": True, "karnor": 2}
        self.assertTrue(self._fick("jobb-gpu1", **dict(gpu)))
        gpu["extra"] = {"grafikminne_mb": 4000}
        self.assertTrue(self._fick("jobb-gpu2", **dict(gpu)))
        self.assertEqual(self._ansprak()["agare"], lan.ANSPRAKSAGARE)
        self.assertFalse(self._fick("jobb-gpu3", karnor=1, extra={"grafikminne_mb": 4000}, kraver_gpu=True))
        self._put("jobb-gpu1", "klart", behov={})
        self.assertEqual(self._ansprak()["agare"], lan.ANSPRAKSAGARE)
        self._put("jobb-gpu2", "klart", behov={})
        self.assertIsNone(self._ansprak())

    def test_annans_ansprak_stoppar_grafikjobb_men_inte_ovriga(self):
        self.client.post(f"/api/ollama/endpoints/{D3}/claim", json={"agare": "ollama-ask", "minuter": 60})
        nej = self._lan("jobb-gpu1", kraver_gpu=True)
        self.assertIn("ollama-ask", nej["vantar_pa"])
        self._vantat("jobb-gpu1", 600)
        self.assertTrue(self._fick("jobb-cpu1", karnor=6))
        self.assertEqual(self._ansprak()["agare"], "ollama-ask")

    # --- äldre klienter ---

    def test_aldre_klient_far_inga_nya_falt(self):
        svar = self._put("jobb-gam1")
        self.assertNotIn("lan", svar["styr"])
        self.assertEqual(sorted(svar["styr"]), ["avbryt", "brytare_pa", "forst_i_kon"])
        self.assertNotIn("behov", svar["fjarr"])

    def test_aldre_korande_jobb_tar_hela_taket(self):
        self._put("jobb-gam1", "kor")
        self.assertFalse(self._fick("jobb-ny01", karnor=1))
        self.assertEqual(self._lantagare(), ["jobb-gam1"])
        self._put("jobb-gam1", "klart")
        self.assertTrue(self._fick("jobb-ny01", karnor=1))

    def test_aldre_vantande_jobb_vantar_pa_lanen(self):
        self.assertTrue(self._put("jobb-gam1")["styr"]["forst_i_kon"])
        self._put("jobb-gam1", "klart")
        self._fick("jobb-ny01", karnor=1)
        self.assertFalse(self._put("jobb-gam2")["styr"]["forst_i_kon"])
        self._vantat("jobb-gam2", lan.FORBIGANG_SEKUNDER + 1)
        self.assertFalse(self._fick("jobb-ny02", karnor=1))  # den gamla svälter inte
        self._put("jobb-ny01", "klart", behov={})
        self.assertTrue(self._put("jobb-gam2")["styr"]["forst_i_kon"])

    def test_sidan_far_lanen(self):
        self._fick("jobb-aaaa", karnor=3)
        kort = self.client.get("/api/datorkraft/datorer").json()[0]
        self.assertEqual(kort["lan"]["tak"]["karnor"], 6)
        self.assertEqual(kort["lan"]["lanat"]["karnor"], 3)
        self.assertEqual(kort["lan"]["fria_karnor"], 2)


if __name__ == "__main__":
    unittest.main()
