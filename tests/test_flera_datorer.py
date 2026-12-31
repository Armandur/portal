"""Två datorer med var sin brytare och kö. Datorn `prov-gpu` är påhittad."""

import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import datorer, config, datorlage, modelljobb, ollama
from app import database as db
from app.main import app

D3 = "rasmus-dator3"
PROV = "prov-gpu"


class FleraDatorerTest(unittest.TestCase):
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
        with db.get_conn() as conn:
            conn.execute(
                "INSERT INTO datorer (namn, maskinvara, tar_fjarrjobb, ssh_alias)"
                " VALUES (?, 'Påhittad provdator', 1, ?)", (PROV, PROV))
        datorlage._lagen.clear()
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        db.DB_PATH, config.MODELLJOBB_DIR = self.original
        self.tmp.cleanup()

    def _put(self, uuid, dator, lage="vantar", kod=200):
        svar = self.client.put(f"/api/modelljobb/{uuid}", json={
            "beskrivning": uuid, "fjarr": {"dator": dator, "lage": lage, "kraver_gpu": True}})
        self.assertEqual(svar.status_code, kod, svar.text)
        return svar.json()

    def _satt(self, kod=200, **kropp):
        svar = self.client.put("/api/fjarrjobb/brytare", json=kropp)
        self.assertEqual(svar.status_code, kod, svar.text)
        return svar.json()

    def _las(self, dator):
        return self.client.get("/api/fjarrjobb/brytare", params={"dator": dator}).json()

    def test_var_sin_brytare_och_styr(self):
        self.assertFalse(self._las(PROV)["pa"])  # En ny dator börjar avslagen.
        self.assertEqual(self._satt(pa=True, dator=PROV)["dator"], PROV)
        self.assertTrue(self._las(PROV)["pa"])
        self.assertEqual(self._las(D3), {"dator": D3, "pa": False, "andrad": None})
        self.assertTrue(self._put("jobb-prov", PROV)["styr"]["brytare_pa"])
        self.assertFalse(self._put("jobb-d3aa", D3)["styr"]["brytare_pa"])

    def test_utan_dator_galler_dator3(self):
        self._satt(pa=True)
        self.assertEqual(sorted(self.client.get("/api/fjarrjobb/brytare").json()), ["andrad", "pa"])
        self.assertTrue(self._las(D3)["pa"])
        self.assertFalse(self._las(PROV)["pa"])

    def test_var_sin_ko(self):
        self.assertTrue(self._put("jobb-d3aa", D3)["styr"]["forst_i_kon"])
        self.assertTrue(self._put("jobb-prov", PROV)["styr"]["forst_i_kon"])
        self.assertFalse(self._put("jobb-d3bb", D3)["styr"]["forst_i_kon"])
        self.assertFalse(self._put("jobb-pro2", PROV)["styr"]["forst_i_kon"])

    def test_okand_dator_ar_av_och_gar_inte_att_sla_pa(self):
        for namn in ("rasmus-laptop3", "", "ubuntu-ai"):
            self.assertIs(self._las(namn)["pa"], False, namn)
            self._satt(pa=True, dator=namn, kod=404)
            self._satt(pa=False, dator=namn, kod=404)
        self._put("jobb-okand", "rasmus-laptop3", kod=422)

    def test_dator_utan_fjarrjobb(self):
        self._satt(pa=True, dator="tervo2", kod=409)
        self.assertFalse(self._las("tervo2")["pa"])
        # En gammal rad får inte slå på en dator som koden har stängt av.
        with db.get_conn() as conn:
            conn.execute("INSERT INTO fjarrjobb_brytare VALUES ('tervo2', 1, 1)")
        self.assertFalse(self._las("tervo2")["pa"])
        self.assertFalse(self._put("jobb-terv", "tervo2")["styr"]["brytare_pa"])

    def test_reservdatorn_far_rapportera(self):
        self.assertFalse(self._put("jobb-ubun", "ubuntu-ai", "kor")["styr"]["avbryt"])

    def test_avbryt_pagaende_bara_pa_den_datorn(self):
        for dator in (D3, PROV):
            self._satt(pa=True, dator=dator)
        self._put("jobb-d3kr", D3, "kor")
        self._put("jobb-prkr", PROV, "kor")
        self._put("jobb-prvn", PROV)
        self._satt(pa=False, pagaende="avbryt", dator=PROV)
        self.assertTrue(self._put("jobb-prkr", PROV, "kor")["styr"]["avbryt"])
        self.assertFalse(self._put("jobb-prvn", PROV)["styr"]["avbryt"])
        self.assertFalse(self._put("jobb-d3kr", D3, "kor")["styr"]["avbryt"])
        self.assertTrue(self._las(D3)["pa"])

    def test_lage_per_dator_med_egen_cache(self):
        svar = subprocess.CompletedProcess([], 0, "100, 200, 3\r\nCPU=4\r\nMEM=2048,1024\r\n", "")
        with patch.object(datorlage.subprocess, "run", return_value=svar) as run:
            d3 = self.client.get("/api/fjarrjobb/dator").json()
            prov = self.client.get("/api/fjarrjobb/dator", params={"dator": PROV}).json()
            self.client.get("/api/fjarrjobb/dator", params={"dator": PROV})
        self.assertEqual((d3["dator"], prov["dator"]), (D3, PROV))
        self.assertEqual([a.args[0][-2] for a in run.call_args_list], [D3, PROV])
        self.assertEqual(datorlage.las(PROV)["processor"], {"belastning": 4})
        self.assertEqual(datorlage.las(PROV)["minne"], {"totalt_mb": 2, "ledigt_mb": 1})

    def test_tervo2_och_okand_dator_fragas_aldrig(self):
        with patch.object(datorlage.subprocess, "run") as run:
            for namn in ("tervo2", "rasmus-laptop3", "ubuntu-ai", ""):
                svar = self.client.get("/api/fjarrjobb/dator", params={"dator": namn})
                self.assertEqual(svar.status_code, 404, namn)
        self.assertFalse(run.called)


if __name__ == "__main__":
    unittest.main()
