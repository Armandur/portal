"""Uppstart mot en databas från före Datorkraft behåller brytare, växlare och anspråk."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import datorer, config, delningar, ledger, modelljobb_notis
from app import database as db
from app.main import app


class UppgraderingTest(unittest.TestCase):
    def setUp(self):
        koppla = patch.object(datorer, "URKOPPLADE", {datorer.RESERV, "rasmus-laptop3"})
        koppla.start()
        self.addCleanup(koppla.stop)
        self.tmp = tempfile.TemporaryDirectory()
        rot = Path(self.tmp.name)
        for patchning in (
            patch.object(db, "DB_PATH", rot / "portal.db"),
            patch.object(delningar, "SHARE_DIR", rot / "shares"),
            patch.object(config, "MODELLJOBB_DIR", rot / "modelljobb"),
            patch.object(ledger, "LEDGER_PATH", rot / "ledger.md"),
            patch.object(modelljobb_notis, "starta_vakt"),
        ):
            patchning.start()
            self.addCleanup(patchning.stop)
        self.addCleanup(self.tmp.cleanup)

    def test_brytare_vaxlare_och_ansprak_overlever(self):
        with TestClient(app) as c:
            c.post("/api/ollama/endpoints", json={"name": "dator3", "url": "http://d3:11434"})
            c.post("/api/ollama/active", json={"name": "dator3"})
            c.post("/api/ollama/endpoints/dator3/claim", json={"agare": "före", "minuter": 60})
            c.put("/api/fjarrjobb/brytare", json={"pa": True})
            c.put("/api/modelljobb/gammalt-jobb",
                  json={"beskrivning": "före", "fjarr": {"dator": "rasmus-dator3", "lage": "vantar"}})
            adresser = ("/api/fjarrjobb/brytare", "/api/ollama/active",
                        "/api/ollama/endpoints/dator3/claim")
            fore = [c.get(a).json() for a in adresser]
        # Så här såg databasen ut före Datorkraft: de två nya tabellerna saknas.
        with db.get_conn() as conn:
            conn.execute("DROP TABLE datorer")
            conn.execute("DROP TABLE IF EXISTS anrop_gamla")

        with TestClient(app) as c:
            self.assertEqual([c.get(a).json() for a in adresser], fore)
            self.assertTrue(fore[0]["pa"])
            self.assertEqual(c.get("/api/modelljobb/gammalt-jobb").json()["beskrivning"], "före")
            datorer = [d["namn"] for d in c.get("/api/datorkraft/datorer").json()]
            self.assertEqual(datorer[:2], ["rasmus-dator3", "tervo2"])


if __name__ == "__main__":
    unittest.main()
