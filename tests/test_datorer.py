import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from app import database as db
from app import datorer, modelljobb


class DatorregisterTest(unittest.TestCase):
    def setUp(self):
        koppla = patch.object(datorer, "URKOPPLADE", {datorer.RESERV, "rasmus-laptop3"})
        koppla.start()
        self.addCleanup(koppla.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.original = db.DB_PATH
        db.DB_PATH = Path(self.tmp.name) / "portal.db"
        db.init_db()
        modelljobb.init_schema()

    def tearDown(self):
        db.DB_PATH = self.original
        self.tmp.cleanup()

    def test_startinnehallet(self):
        alla = {d["namn"]: d for d in datorer.lista()}
        self.assertEqual(sorted(alla), ["rasmus-dator3", "tervo2"])
        d3 = alla["rasmus-dator3"]
        self.assertEqual((d3["karnor"], d3["tradar"], d3["minne_gb"], d3["grafikminne_mb"]),
                         (8, 16, 61.5, 12288))
        self.assertTrue(d3["tar_fjarrjobb"])
        self.assertFalse(alla["tervo2"]["tar_fjarrjobb"])
        self.assertIsNone(alla["tervo2"]["ssh_alias"])

    def test_omstart_aterstaller_koden_och_ror_inte_andra_rader(self):
        with db.get_conn() as conn:
            conn.execute("UPDATE datorer SET ssh_alias = 'ond', tar_fjarrjobb = 1 WHERE namn = 'tervo2'")
            conn.execute("INSERT INTO datorer (namn, maskinvara, tar_fjarrjobb) VALUES ('prov', 'x', 1)")
        modelljobb.init_schema()
        modelljobb.init_schema()
        self.assertIsNone(datorer.hamta("tervo2")["ssh_alias"])
        self.assertFalse(datorer.hamta("tervo2")["tar_fjarrjobb"])
        self.assertTrue(datorer.hamta("prov")["tar_fjarrjobb"])
        self.assertEqual(len(datorer.lista()), 3)

    def test_reservdatorn_far_rapportera_men_ar_ingen_dator(self):
        self.assertTrue(datorer.giltig_i_rapport("ubuntu-ai"))
        self.assertIsNone(datorer.hamta("ubuntu-ai"))
        self.assertFalse(datorer.giltig_i_rapport("rasmus-laptop3"))


if __name__ == "__main__":
    unittest.main()
