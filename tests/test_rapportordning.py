"""Sena rapporter får inte skriva över nyare. Proven går via routerna."""

import sqlite3
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import config, modelljobb, modelljobb_notis, ollama
from app import database as db
from app.main import app


class RapportordningTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.original = (db.DB_PATH, config.MODELLJOBB_DIR)
        db.DB_PATH = Path(self.tmp.name) / "portal.db"
        config.MODELLJOBB_DIR = Path(self.tmp.name) / "modelljobb"
        db.init_db()
        ollama.ensure_seed()
        modelljobb.init_schema()
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        db.DB_PATH, config.MODELLJOBB_DIR = self.original
        self.tmp.cleanup()

    def _put(self, skickad=None, klara=0, klar=False, **over):
        data = {"beskrivning": "Rendera", "agare": "gpu-jobb-1", "endpoint": "tervo2",
                "skickad": skickad, "klar": klar,
                "spar": [{"modell": "m", "klara": klara, "totalt": 10}], **over}
        svar = self.client.put("/api/modelljobb/jobb-0001", json=data)
        self.assertEqual(svar.status_code, 200, svar.text)
        return svar.json()

    def _sparat(self):
        return self.client.get("/api/modelljobb/jobb-0001").json()

    def test_sen_rapport_efter_slutrapporten(self):
        nu = time.time()
        self._put(nu, klara=10, klar=True)
        svar = self._put(nu - 3, klara=7)
        self.assertEqual((svar["klar"], svar["spar"][0]["klara"]), (True, 10))
        self.assertEqual(self._sparat()["spar"][0]["klara"], 10)
        self.assertIsNone(ollama.las_ansprak("tervo2"))

    def test_aldre_rapport_skriver_inte_over_nyare(self):
        nu = time.time()
        self._put(nu, klara=7)
        self.assertEqual(self._put(nu - 3, klara=5)["spar"][0]["klara"], 7)
        self.assertEqual(self._put(nu + 3, klara=8)["spar"][0]["klara"], 8)

    def test_klient_utan_skickad_senast_vinner(self):
        self._put(klara=7)
        self.assertEqual(self._put(klara=5)["spar"][0]["klara"], 5)
        self.assertTrue(self._put(klara=10, klar=True)["klar"])
        # Klar går aldrig tillbaka, inte heller utan skickad.
        self.assertTrue(self._put(klara=3)["klar"])
        self.assertEqual(self._sparat()["spar"][0]["klara"], 10)

    def test_utan_skickad_nollar_inte_den_sparade(self):
        nu = time.time()
        self._put(nu, klara=7)
        self._put(klara=8)
        self.assertEqual(self._put(nu - 3, klara=1)["spar"][0]["klara"], 8)

    def test_avvisad_rapport_ger_styr_men_ror_varken_ansprak_eller_notis(self):
        nu = time.time()
        fjarr = {"dator": "rasmus-dator3", "lage": "kor"}
        self._put(nu, fjarr={**fjarr, "lage": "vantar"})
        senast = self._sparat()["senast"]
        with patch.object(modelljobb_notis, "efter_rapport") as notis:
            svar = self._put(nu - 3, fjarr=fjarr)
        self.assertEqual(svar["styr"], {"avbryt": False, "brytare_pa": False, "forst_i_kon": True})
        self.assertEqual(svar["fjarr"]["lage"], "vantar")
        self.assertEqual(svar["senast"], senast)
        self.assertIsNone(ollama.las_ansprak("tervo2"))
        notis.assert_not_called()

    def test_samtidiga_rapporter_kan_inte_ga_om_varandra(self):
        """Slutrapporten kommer medan en äldre rapport hanteras."""
        nu = time.time()
        self._put(nu - 10, klara=1)
        inne, fortsatt = threading.Event(), threading.Event()
        riktig = modelljobb._hantera_ansprak

        def stanna(data, *args):
            if not data["klar"]:
                inne.set()
                fortsatt.wait(1)  # Med transaktionen får den andra vänta på den här.
            return riktig(data, *args)

        with patch.object(modelljobb, "_hantera_ansprak", stanna):
            aldre = threading.Thread(target=self._put, args=(nu - 5,), kwargs={"klara": 5})
            aldre.start()
            self.assertTrue(inne.wait(5))
            self._put(nu, klara=10, klar=True)
            aldre.join()
        jobb = self._sparat()
        self.assertEqual((jobb["klar"], jobb["spar"][0]["klara"]), (True, 10))
        self.assertIsNone(ollama.las_ansprak("tervo2"))

    def test_databas_fran_fore_kolumnen(self):
        with db.get_conn() as conn:
            conn.execute("ALTER TABLE modelljobb DROP COLUMN skickad")
        modelljobb.init_schema()
        self.assertEqual(self._put(time.time(), klara=2)["spar"][0]["klara"], 2)


if __name__ == "__main__":
    unittest.main()
