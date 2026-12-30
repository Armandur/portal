"""Databasen ska tåla en hängande skrivning. Proven går via routerna."""

import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import config, modelljobb, ollama
from app import database as db
from app.main import app


class DatabaslasTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.original = (db.DB_PATH, config.MODELLJOBB_DIR)
        db.DB_PATH = Path(self.tmp.name) / "portal.db"
        config.MODELLJOBB_DIR = Path(self.tmp.name) / "modelljobb"
        db.init_db()
        ollama.ensure_seed()
        modelljobb.init_schema()
        self.client = TestClient(app)
        # En annan skrivare, som en hängande process. check_same_thread av,
        # eftersom en timer släpper låset.
        self.annan = sqlite3.connect(db.DB_PATH, check_same_thread=False, isolation_level=None)

    def tearDown(self):
        self.annan.close()
        self.client.close()
        db.DB_PATH, config.MODELLJOBB_DIR = self.original
        self.tmp.cleanup()

    def test_brytaren_lases_medan_en_skrivning_hanger(self):
        self.annan.execute("BEGIN EXCLUSIVE")
        self.annan.execute("INSERT INTO fjarrjobb_brytare VALUES ('rasmus-dator3', 1, 1)")
        svar = self.client.get("/api/fjarrjobb/brytare")
        self.assertEqual(svar.status_code, 200, svar.text)
        self.assertFalse(svar.json()["pa"])  # Det ocommittade syns inte.

    def test_andra_skrivaren_vantar_ut_den_forsta(self):
        self.annan.execute("BEGIN IMMEDIATE")
        # Längre än Pythons standardväntan på 5 s.
        slapp = threading.Timer(6.5, lambda: self.annan.execute("COMMIT"))
        slapp.start()
        try:
            svar = self.client.put("/api/fjarrjobb/brytare", json={"pa": True})
        finally:
            slapp.join()
        self.assertEqual(svar.status_code, 200, svar.text)
        self.assertTrue(svar.json()["pa"])


class LagesbyteTest(unittest.TestCase):
    def test_upptagen_databas_faller_inte_starten(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(db, "DB_PATH", Path(tmp) / "portal.db"), \
                patch.object(db, "BUSY_TIMEOUT", 0.2):
            db.init_db()
            lasare = sqlite3.connect(db.DB_PATH, isolation_level=None)
            lasare.execute("PRAGMA journal_mode=DELETE")
            lasare.execute("BEGIN")
            lasare.execute("SELECT * FROM services").fetchall()
            with self.assertLogs("app.database", "WARNING"):
                db.init_db()
            self.assertEqual(lasare.execute("PRAGMA journal_mode").fetchone()[0], "delete")
            lasare.execute("COMMIT")
            lasare.close()
            db.init_db()  # Nästa start byter läget.
            ny = sqlite3.connect(db.DB_PATH)
            self.assertEqual(ny.execute("PRAGMA journal_mode").fetchone()[0], "wal")
            ny.close()


if __name__ == "__main__":
    unittest.main()
