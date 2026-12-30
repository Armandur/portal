import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import config, datorlage, fjarrjobb, modelljobb, modelljobb_notis, ollama
from app import database as db
from app.main import app

FRAMMANDE = ("http://ond.example", "http://testserver:8004", "null")


def _fjarr(**over):
    return {"dator": "rasmus-dator3", "lage": "vantar", "kraver_gpu": True, **over}


class FjarrjobbRouteTest(unittest.TestCase):
    """Proven går via routerna. Bara ssh-anropet byts ut."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.original = (db.DB_PATH, config.MODELLJOBB_DIR)
        db.DB_PATH = Path(self.tmp.name) / "portal.db"
        config.MODELLJOBB_DIR = Path(self.tmp.name) / "modelljobb"
        db.init_db()
        ollama.ensure_seed()
        modelljobb.init_schema()
        datorlage._lagen.clear()
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        db.DB_PATH, config.MODELLJOBB_DIR = self.original
        self.tmp.cleanup()

    def _put(self, uuid="jobb-0001", fjarr=None, kod=200, **over):
        data = {"beskrivning": "Rendera", "agare": "gpu-jobb-1", "endpoint": "tervo2",
                "spar": [{"modell": "grafikkort", "klara": 0, "totalt": 10}], "fjarr": fjarr, **over}
        svar = self.client.put(f"/api/modelljobb/{uuid}", json=data)
        self.assertEqual(svar.status_code, kod, svar.text)
        return svar.json()

    def _styr(self, uuid, **fjarr):
        return self._put(uuid, _fjarr(**fjarr))["styr"]

    def _brytare(self, kod=200, headers=None, **data):
        svar = self.client.put("/api/fjarrjobb/brytare", json=data, headers=headers)
        self.assertEqual(svar.status_code, kod, svar.text)
        return svar.json()

    def _avbryt(self, uuid="jobb-0001", kod=200, headers=None):
        svar = self.client.post(f"/api/modelljobb/{uuid}/avbryt", headers=headers)
        self.assertEqual(svar.status_code, kod, svar.text)
        return svar.json()

    def _tysta(self, uuid, sekunder):
        with db.get_conn() as conn:
            conn.execute("UPDATE modelljobb SET senast = ? WHERE uuid = ?", (time.time() - sekunder, uuid))

    # --- rapporten ---

    def test_klient_utan_fjarr_far_samma_falt_som_forut(self):
        j = self._put()
        self.assertFalse({"styr", "fjarr", "avbryt_begard", "konr"} & j.keys())

    def test_fjarr_sparas_och_listas(self):
        fjarr = _fjarr(lage="kor", vantar_pa=None, logg=["rad 1", "rad 2"],
                       resultat="https://ubuntu-ai/x", gpu={"anvant_mb": 1, "fritt_mb": 2, "belastning": 3})
        j = self._put(fjarr=fjarr)
        self.assertEqual(j["styr"], {"avbryt": False, "brytare_pa": False, "forst_i_kon": True})
        self.assertEqual(self.client.get("/api/modelljobb").json()["pagaende"][0]["fjarr"], fjarr)

    def test_ogiltig_fjarr_avvisas(self):
        for fel in ({"dator": "rasmus-laptop3"}, {"lage": "sover"}, {"logg": ["x"] * 31}, {"logg": ["x" * 301]},
                    {"resultat": "javascript:alert(1)"}, {"resultat": "file:///etc/passwd"},
                    {"gpu": {"belastning": 101}}):
            with self.subTest(fel=fel):
                self._put(fjarr=_fjarr(**fel), kod=422)
        self._put(fjarr=_fjarr(logg=["x" * 300] * 30))

    def test_orimliga_tal_avvisas_och_faller_inte_listan(self):
        self._put("jobb-frisk", _fjarr())
        spar = '"spar": [{"modell": "m", "klara": 1, "totalt": 2, %s}]'
        for falt in ('"fjarr": {"dator": "ubuntu-ai", "lage": "kor", "gpu": {"anvant_mb": 1e400}}',
                     '"fjarr": {"dator": "ubuntu-ai", "lage": "kor", "gpu": {"fritt_mb": NaN}}',
                     '"start": 1e400', '"start": -1e400', '"start": NaN', '"skickad": 1e400',
                     '"skickad": 1e308, "start": 1e308', spar % '"start": 1e400', spar % '"eval_s": 1e400',
                     spar % f'"fran": 1{"0" * 400}'):
            with self.subTest(falt=falt[:60]):
                svar = self.client.put("/api/modelljobb/jobb-trasig", headers={"Content-Type": "application/json"},
                                       content='{"beskrivning": "x", %s}' % falt)
                self.assertEqual(svar.status_code, 422, svar.text)
        svar = self.client.post("/api/modelljobb/jobb-frisk/preview", headers={"Content-Type": "application/json"},
                                content='{"spar": "m", "rubrik": "r", "meta": {"tok_per_s": 1e400}}')
        self.assertEqual(svar.status_code, 422, svar.text)
        svar = self.client.get("/api/modelljobb")
        self.assertEqual(svar.status_code, 200)
        self.assertEqual([j["uuid"] for j in svar.json()["pagaende"]], ["jobb-frisk"])

    # --- kön ---

    def test_aldst_i_kon_ar_forst(self):
        self.assertTrue(self._styr("jobb-aaaa")["forst_i_kon"])
        self.assertFalse(self._styr("jobb-bbbb")["forst_i_kon"])
        # Ny rapport från det första flyttar det inte bakåt.
        self.assertTrue(self._styr("jobb-aaaa")["forst_i_kon"])
        self.assertFalse(self._styr("jobb-bbbb")["forst_i_kon"])

    def test_koplatsen_foljer_inte_klientens_starttid(self):
        self._styr("jobb-aaaa")
        svar = self._put("jobb-bbbb", _fjarr(), start=time.time() - 9999)
        self.assertFalse(svar["styr"]["forst_i_kon"])

    def test_jobb_fran_fore_migrationen_far_koplats(self):
        # Rader som fanns när kolumnen kom till har inget konr.
        for uuid in ("jobb-gam1", "jobb-gam2"):
            self._put(uuid)
        with db.get_conn() as conn:
            conn.execute("UPDATE modelljobb SET konr = NULL")
        self.assertTrue(self._styr("jobb-gam1")["forst_i_kon"])
        self.assertFalse(self._styr("jobb-gam2")["forst_i_kon"])
        self.assertFalse(self._styr("jobb-nytt")["forst_i_kon"])
        self.assertTrue(self._styr("jobb-gam1")["forst_i_kon"])
        self.assertFalse(self._styr("jobb-gam2")["forst_i_kon"])

    def test_kon_ar_per_dator(self):
        self._styr("jobb-aaaa")
        self.assertTrue(self._styr("jobb-bbbb", dator="ubuntu-ai")["forst_i_kon"])

    def test_bara_vantande_jobb_haller_plats(self):
        for lage in ("kor", *fjarrjobb.SLUTLAGEN):
            with self.subTest(lage=lage):
                self._styr("jobb-aaaa", lage=lage)
                self.assertTrue(self._styr("jobb-bbbb")["forst_i_kon"])
        self._put("jobb-aaaa", _fjarr(), klar=True)
        self.assertTrue(self._styr("jobb-bbbb")["forst_i_kon"])

    def test_tystnat_jobb_haller_inte_plats(self):
        self._styr("jobb-aaaa")
        self._tysta("jobb-aaaa", fjarrjobb.KO_TYST_SEKUNDER - 20)
        self.assertFalse(self._styr("jobb-bbbb")["forst_i_kon"])
        self._tysta("jobb-aaaa", fjarrjobb.KO_TYST_SEKUNDER + 5)
        self.assertTrue(self._styr("jobb-bbbb")["forst_i_kon"])

    def test_vantande_jobb_tar_inget_ansprak(self):
        self._styr("jobb-0001")
        self.assertIsNone(ollama.las_ansprak("tervo2"))
        self._styr("jobb-0001", lage="kor")
        self.assertEqual(ollama.las_ansprak("tervo2")["agare"], "gpu-jobb-1")
        self._put(fjarr=_fjarr(lage="klart"), klar=True)
        self.assertIsNone(ollama.las_ansprak("tervo2"))

    # --- brytaren ---

    def test_brytaren_startar_av_och_overlever_omstart(self):
        self.assertEqual(self.client.get("/api/fjarrjobb/brytare").json(), {"pa": False, "andrad": None})
        self.assertTrue(self._brytare(pa=True)["pa"])
        modelljobb.init_schema()  # Körs vid varje start.
        svar = self.client.get("/api/fjarrjobb/brytare").json()
        self.assertTrue(svar["pa"])
        self.assertAlmostEqual(svar["andrad"], time.time(), delta=5)
        self.assertTrue(self._styr("jobb-0001")["brytare_pa"])

    def test_av_med_klart_later_jobben_ga(self):
        self._brytare(pa=True)
        self._styr("jobb-aaaa", lage="kor")
        self.assertFalse(self._brytare(pa=False, pagaende="klart")["pa"])
        self.assertEqual(self._styr("jobb-aaaa", lage="kor"),
                         {"avbryt": False, "brytare_pa": False, "forst_i_kon": True})

    def test_av_med_avbryt_galler_bara_korande_jobb_pa_dator3(self):
        self._brytare(pa=True)
        self._styr("jobb-aaaa", lage="kor")
        self._styr("jobb-bbbb", lage="kor", dator="ubuntu-ai")
        self._styr("jobb-cccc")
        self._put("jobb-dddd")
        self._brytare(pa=False, pagaende="avbryt")
        self.assertTrue(self._styr("jobb-aaaa", lage="kor")["avbryt"])
        self.assertFalse(self._styr("jobb-bbbb", lage="kor", dator="ubuntu-ai")["avbryt"])
        self.assertFalse(self._styr("jobb-cccc")["avbryt"])
        self.assertNotIn("avbryt_begard", self._put("jobb-dddd"))

    def test_pa_med_avbryt_avbryter_inget(self):
        self._styr("jobb-aaaa", lage="kor")
        self._brytare(pa=True, pagaende="avbryt")
        self.assertFalse(self._styr("jobb-aaaa", lage="kor")["avbryt"])

    def test_brytaren_avvisar_frammande_ursprung_och_skrap(self):
        for origin in FRAMMANDE:
            with self.subTest(origin=origin):
                self._brytare(kod=403, headers={"Origin": origin}, pa=True)
        self._brytare(kod=422, pa=True, pagaende="kanske")
        self.assertFalse(self.client.get("/api/fjarrjobb/brytare").json()["pa"])
        self.assertTrue(self._brytare(headers={"Origin": "http://testserver"}, pa=True)["pa"])

    # --- avbrott ---

    def test_avbrott_nar_klienten_och_ligger_kvar(self):
        for uuid, lage in (("jobb-aaaa", "kor"), ("jobb-bbbb", "vantar")):
            self._styr(uuid, lage=lage)
            self.assertIsNotNone(self._avbryt(uuid, headers={"Origin": "http://testserver"})["avbryt_begard"])
            self.assertTrue(self._styr(uuid, lage=lage)["avbryt"])
            self.assertTrue(self._styr(uuid, lage=lage)["avbryt"])

    def test_avbrott_avvisas(self):
        self._avbryt("finns-inte", kod=404)
        self._avbryt("x", kod=400)
        self._put("jobb-utan")
        self._avbryt("jobb-utan", kod=409)
        self._put("jobb-klar", _fjarr(lage="kor"), klar=True)
        self._avbryt("jobb-klar", kod=409)
        for lage in fjarrjobb.SLUTLAGEN:
            self._styr("jobb-slut", lage=lage)
            self._avbryt("jobb-slut", kod=409)
        self._styr("jobb-kor", lage="kor")
        for origin in FRAMMANDE:
            self._avbryt("jobb-kor", kod=403, headers={"Origin": origin})
        self.assertFalse(self._styr("jobb-kor", lage="kor")["avbryt"])

    def test_avbrutet_jobb_ger_inte_notisen_klart(self):
        nu = time.time()
        with patch.object(modelljobb_notis, "_skicka") as skicka:
            self._put(fjarr=_fjarr(lage="avbrutet"), klar=True, start=nu - 600, skickad=nu)
        self.assertEqual(skicka.call_args.args[1], "fel")

    # --- datorns läge ---

    def _dator(self, kod=0, ut="6790, 5295, 13\r\n", fel=None):
        svar = subprocess.CompletedProcess([], kod, ut, "fel från ssh")
        with patch.object(datorlage.subprocess, "run", side_effect=fel, return_value=svar) as run:
            r = self.client.get("/api/fjarrjobb/dator")
        self.assertEqual(r.status_code, 200, r.text)
        return r.json(), run

    def test_datorn_svarar_och_cachas(self):
        svar, run = self._dator()
        self.assertTrue(svar["svarar"])
        self.assertEqual(svar["gpu"], {"anvant_mb": 6790, "fritt_mb": 5295, "belastning": 13})
        argv = run.call_args.args[0]
        self.assertEqual((argv[0], argv[-2]), ("ssh", "rasmus-dator3"))
        self.assertTrue(argv[-1].startswith("nvidia-smi --query-gpu="))
        self.assertLessEqual(run.call_args.kwargs["timeout"], 10)
        self.assertGreaterEqual(datorlage.CACHE_SEKUNDER, 10)
        self.assertFalse(self._dator()[1].called)
        datorlage._lagen["rasmus-dator3"]["svar"]["kontrollerad"] -= datorlage.CACHE_SEKUNDER
        self.assertTrue(self._dator()[1].called)

    def test_datorn_ar_avstangd(self):
        for fel in ({"kod": 255}, {"fel": subprocess.TimeoutExpired("ssh", 8)}, {"fel": OSError("ssh saknas")}):
            with self.subTest(fel=fel):
                datorlage._lagen.clear()
                svar, _ = self._dator(**fel)
                self.assertFalse(svar["svarar"])
                self.assertIsNone(svar["gpu"])
                self.assertTrue(svar["fel"])
                self.assertFalse(self._dator()[1].called, "även ett misslyckat svar cachas")

    def test_datorn_svarar_utan_lasbart_grafikkort(self):
        svar, _ = self._dator(kod=1, ut="nvidia-smi: not recognized")
        self.assertEqual((svar["svarar"], svar["gpu"]), (True, None))
        datorlage._lagen.clear()
        svar, _ = self._dator(ut="100, 200, [N/A]\n")
        self.assertEqual(svar["gpu"], {"anvant_mb": 100, "fritt_mb": 200, "belastning": None})

    def test_samtidig_fraga_vantar_inte(self):
        self._dator()
        post = datorlage._lagen["rasmus-dator3"]
        post["svar"] = None
        with post["las"]:
            svar, run = self._dator()
        self.assertIsNone(svar["svarar"])
        self.assertFalse(run.called)


class MigreringTest(unittest.TestCase):
    def test_befintlig_databas_far_kolumnerna(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(db, "DB_PATH", Path(tmp) / "portal.db"):
            conn = db.get_conn()
            conn.executescript(modelljobb._SCHEMA)
            conn.execute("INSERT INTO modelljobb (uuid, beskrivning, start, senast, spar, fel)"
                         " VALUES ('gammal-01', 'x', 1, ?, '[]', '[]')", (time.time(),))
            conn.commit()
            conn.close()
            db.init_db()
            modelljobb.init_schema()
            self.assertNotIn("fjarr", modelljobb.hamta("gammal-01"))
            self.assertFalse(fjarrjobb.brytare()["pa"])


if __name__ == "__main__":
    unittest.main()
