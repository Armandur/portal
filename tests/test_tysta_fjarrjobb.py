"""Ett fjärrjobb som tystnat räknas som avslutat efter några minuter."""

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import config, modelljobb, modelljobb_notis, ollama
from app import database as db
from app.main import app


class TystaFjarrjobbTest(unittest.TestCase):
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

    def _put(self, uuid, fjarr=True):
        data = {"beskrivning": "Rendera", "spar": [{"modell": "m", "klara": 1, "totalt": 10}]}
        if fjarr:
            data["fjarr"] = {"dator": "rasmus-dator3", "lage": "kor"}
        svar = self.client.put(f"/api/modelljobb/{uuid}", json=data)
        self.assertEqual(svar.status_code, 200, svar.text)

    def _tysta(self, uuid, sekunder):
        with db.get_conn() as conn:
            conn.execute("UPDATE modelljobb SET senast = ? WHERE uuid = ?", (time.time() - sekunder, uuid))

    def _lista(self, del_):
        return {j["uuid"]: j for j in self.client.get("/api/modelljobb").json()[del_]}

    def test_tyst_fjarrjobb_avslutas_och_aterkommer(self):
        self._put("jobb-fjarr")
        self._tysta("jobb-fjarr", 4 * 60)
        self.assertTrue(self._lista("pagaende")["jobb-fjarr"]["tyst"])
        self._tysta("jobb-fjarr", 6 * 60)
        self.assertTrue(self._lista("avslutade")["jobb-fjarr"]["overgivet"])
        self.assertNotIn("jobb-fjarr", self._lista("pagaende"))
        self._put("jobb-fjarr")
        self.assertFalse(self._lista("pagaende")["jobb-fjarr"]["overgivet"])
        self.assertNotIn("jobb-fjarr", self._lista("avslutade"))

    def test_tyst_vanligt_jobb_ar_kvar_som_pagaende(self):
        self._put("jobb-vanligt", fjarr=False)
        self._tysta("jobb-vanligt", 60 * 60)
        jobb = self._lista("pagaende")["jobb-vanligt"]
        self.assertEqual((jobb["tyst"], jobb["overgivet"]), (True, False))
        self._tysta("jobb-vanligt", modelljobb.OVERGIVET_SEKUNDER + 60)
        self.assertIn("jobb-vanligt", self._lista("avslutade"))

    def test_notis_nar_fjarrjobbet_overges(self):
        self._put("jobb-fjarr")
        with db.get_conn() as conn:
            conn.execute("UPDATE modelljobb SET start = ?", (time.time() - 900,))
        self._tysta("jobb-fjarr", 6 * 60)
        with patch.object(modelljobb_notis, "_skicka") as skicka:
            self.assertEqual(modelljobb_notis.kontrollera(), 1)
        self.assertEqual(skicka.call_args.args[1], "overgivet")


if __name__ == "__main__":
    unittest.main()
