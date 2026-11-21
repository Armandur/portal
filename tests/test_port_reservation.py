import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import database as db
from app import ports
from app.main import app

ANTAL = 8


class SamtidigReservationTest(unittest.TestCase):
    """Friction TASK-2857: svc port gav HTTP 500 vid samtidiga anrop.

    find_free_port läste registret och skrev reservationen utan lås, så två
    anrop valde samma port och den andra INSERT krockade med PRIMARY KEY.
    Provet lägger en paus mellan läsningen och skrivningen (now_iso anropas
    bara i INSERT-raden) så att krocken händer varje gång utan lås.
    """

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.original_db_path = db.DB_PATH
        db.DB_PATH = Path(self.tmp.name) / "portal.db"
        db.init_db()

    def tearDown(self):
        db.DB_PATH = self.original_db_path
        self.tmp.cleanup()

    def _langsam_now_iso(self):
        time.sleep(0.05)
        return db.now_iso()

    def test_samtidiga_anrop_far_olika_portar(self):
        start = threading.Barrier(ANTAL)
        svar = []
        lock = threading.Lock()

        def anropa():
            klient = TestClient(app, raise_server_exceptions=False)
            start.wait()
            r = klient.post("/api/ports/reserve", json={"range_start": 9100, "range_end": 9199})
            with lock:
                svar.append(r)

        with (
            patch.object(ports, "scan_listening_ports", return_value={}),
            patch.object(ports, "now_iso", self._langsam_now_iso),
        ):
            tradar = [threading.Thread(target=anropa) for _ in range(ANTAL)]
            for t in tradar:
                t.start()
            for t in tradar:
                t.join(timeout=30)

        self.assertEqual(len(svar), ANTAL)
        koder = sorted(r.status_code for r in svar)
        self.assertEqual(koder, [200] * ANTAL, f"statuskoder: {koder}")
        utdelade = [r.json()["port"] for r in svar]
        self.assertEqual(len(set(utdelade)), ANTAL, f"portar: {sorted(utdelade)}")


if __name__ == "__main__":
    unittest.main()
