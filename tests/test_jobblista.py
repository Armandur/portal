"""Jobblistan på /datorkraft: gräns, filter och äldre jobb."""

import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

from app import config, modelljobb, ollama
from app import database as db
from app.main import app

SLAG = {"processor": {"dator": "rasmus-dator3", "lage": "klart"},
        "grafikkort": {"dator": "rasmus-dator3", "lage": "klart", "kraver_gpu": True},
        "sprakmodell": None}


class JobblistaTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.original = (db.DB_PATH, config.MODELLJOBB_DIR)
        db.DB_PATH = Path(self.tmp.name) / "portal.db"
        config.MODELLJOBB_DIR = Path(self.tmp.name) / "modelljobb"
        db.init_db()
        ollama.ensure_seed()
        modelljobb.init_schema()
        self.client = TestClient(app)
        # 36 avslutade, tolv av varje slag. Lägre nummer är äldre.
        for i in range(36):
            self._put(f"klart-{i:03d}", list(SLAG)[i % 3], klar=True)
        self._put("pagar-proc", "processor", klar=False)

    def tearDown(self):
        self.client.close()
        db.DB_PATH, config.MODELLJOBB_DIR = self.original
        self.tmp.cleanup()

    def _put(self, uuid, slag, klar):
        fjarr = SLAG[slag] and {**SLAG[slag], **({} if klar else {"lage": "kor"})}
        svar = self.client.put(f"/api/modelljobb/{uuid}",
                               json={"beskrivning": uuid, "klar": klar, "fjarr": fjarr})
        self.assertEqual(svar.status_code, 200, svar.text)

    def _lista(self, **fraga):
        svar = self.client.get("/api/datorkraft/jobb", params=fraga)
        self.assertEqual(svar.status_code, 200, svar.text)
        return svar.json()

    def _aldre(self, sida, **fraga):
        sist = sida["avslutade"][-1]
        return self._lista(fore_senast=sist["senast"], fore_uuid=sist["uuid"], **fraga)

    def test_grans_och_pagaende(self):
        svar = self._lista()
        self.assertEqual([j["uuid"] for j in svar["avslutade"]],
                         [f"klart-{i:03d}" for i in range(35, 25, -1)])
        self.assertEqual((svar["avslutade_totalt"], svar["fler"]), (36, True))
        self.assertEqual([j["uuid"] for j in svar["pagaende"]], ["pagar-proc"])
        self.assertEqual(self._lista(antal=0)["avslutade"], [])

    def test_aldre_jobb_utan_luckor(self):
        sida = self._lista()
        sedda = [j["uuid"] for j in sida["avslutade"]]
        while sida["fler"]:
            sida = self._aldre(sida, antal=20)
            self.assertEqual(sida["pagaende"], [])
            sedda += [j["uuid"] for j in sida["avslutade"]]
        self.assertEqual(sedda, [f"klart-{i:03d}" for i in range(35, -1, -1)])

    def test_filter_galler_aven_aldre(self):
        for slag in SLAG:
            sida = self._lista(filter=slag, antal=5)
            jobb = list(sida["avslutade"])
            self.assertEqual(sida["avslutade_totalt"], 12)
            while sida["fler"]:
                sida = self._aldre(sida, filter=slag, antal=5)
                jobb += sida["avslutade"]
            self.assertEqual(len({j["uuid"] for j in jobb}), 12)
            self.assertEqual({j["slag"] for j in jobb}, {slag})
        # Sammanfattningen och kön behöver alla pågående, oavsett filter.
        self.assertEqual(len(self._lista(filter="sprakmodell")["pagaende"]), 1)

    def test_tyst_jobb_raknas_som_avslutat(self):
        with db.get_conn() as conn:
            conn.execute("UPDATE modelljobb SET senast = senast - 600 WHERE uuid = 'pagar-proc'")
        svar = self._lista()
        self.assertEqual(svar["pagaende"], [])
        self.assertEqual(svar["avslutade_totalt"], 37)

    def test_felaktiga_fragor_nekas(self):
        for fraga, kod in (({"filter": "x"}, 422), ({"antal": 101}, 422), ({"fore_uuid": "a"}, 400)):
            self.assertEqual(self.client.get("/api/datorkraft/jobb", params=fraga).status_code, kod, fraga)

    def test_gamla_adressen_ger_fortfarande_allt(self):
        svar = self.client.get("/api/modelljobb").json()
        self.assertEqual(sorted(svar), ["avslutade", "pagaende"])
        self.assertEqual(len(svar["avslutade"]), 36)


if __name__ == "__main__":
    unittest.main()
