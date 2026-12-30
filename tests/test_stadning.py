"""Routeprov för städförslag med eget register och styrt driftläge."""

import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import database as db
from app import ledger, ports, stadning
from app.main import app


class Klocka(datetime):
    tid = datetime(2026, 12, 30, 18, tzinfo=timezone.utc)

    @classmethod
    def now(cls, tz=None):
        return cls.tid.astimezone(tz)


class StadningTest(unittest.TestCase):
    def setUp(self):
        katalog = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(db, "DB_PATH", katalog / "portal.db"))
        self.enterContext(patch.object(ledger, "LEDGER_PATH", katalog / "liggare.md"))
        self.enterContext(patch.object(stadning, "datetime", Klocka))
        Klocka.tid = datetime(2026, 12, 30, 18, tzinfo=timezone.utc)
        self.portar = ports._ListeningPorts()
        self.enterContext(patch.object(ports, "scan_listening_ports", side_effect=lambda: self.portar))
        self.aldersprov = self.enterContext(patch.object(stadning, "_lyssnaralder", return_value=None))
        self.enhetssvar = {}
        self.installerade_timers = {}
        self.docker_svar = ""
        self.systemd_fel = False
        self.enterContext(patch.object(stadning, "_kor", side_effect=self._svar))
        self.client = TestClient(app, base_url="http://ubuntu-ai:8888")
        self.addCleanup(self.client.close)
        db.init_db()

    def _svar(self, *kommando):
        if kommando[0] == "docker":
            return self.docker_svar
        if self.systemd_fel:
            return None
        if kommando[-1] == "SystemState":
            return "SystemState=running\n"
        if "list-unit-files" in kommando:
            return "\n".join(f"{timer} disabled enabled" for timer in self.installerade_timers)
        svar = []
        for enhet in kommando[kommando.index("--") + 1:]:
            status, state, timer = self.enhetssvar.get(enhet, ("not-found", "inactive", ""))
            svar.append(
                f"Id={enhet}\nNames={enhet}\n"
                f"LoadState={status}\nActiveState={state}\nTriggeredBy={timer}\n"
                f"Unit={self.installerade_timers.get(enhet, '')}"
            )
        return "\n\n".join(svar)

    def post(self, name, port, **extra):
        return db.create_service({"name": name, "project": "prov", "port": port, **extra})

    def lista(self):
        svar = self.client.get("/api/stadning")
        self.assertEqual(svar.status_code, 200)
        return svar.json()

    def andra(self, atgard, *poster, origin="http://ubuntu-ai:8888"):
        return self.client.post(
            "/api/stadning", headers={"Origin": origin},
            json={"atgard": atgard, "poster": poster},
        )

    def dygn(self, antal):
        Klocka.tid += timedelta(days=antal)

    def provfil(self, namn):
        fil = ledger.LEDGER_PATH.parent / namn
        fil.write_text("Exempel", encoding="utf-8")
        return fil

    def test_sida_och_tom_lista(self):
        svar = self.client.get("/stadning")
        self.assertEqual(svar.status_code, 200)
        self.assertIn("Städförslag", svar.text)
        self.assertIn("Döda poster", svar.text)
        self.assertEqual(svar.headers["cache-control"], "no-store")
        self.assertEqual(self.lista(), {"forslag": [], "behallda": [], "fel": None})

    def test_sju_dygn_från_forsta_observation_och_nollstallning_nar_den_kommer_upp(self):
        self.post("nere", 62001, created_at="2025-01-01T00:00:00")
        self.assertEqual(self.lista()["forslag"], [])
        self.assertEqual(db.get_service("nere")["nere_sedan"], Klocka.tid.isoformat())
        Klocka.tid += timedelta(days=7, seconds=-1)
        self.assertEqual(self.lista()["forslag"], [])
        Klocka.tid += timedelta(seconds=1)
        forslag, = self.lista()["forslag"]
        self.assertEqual((forslag["name"], forslag["tid"]), ("nere", "i 7 dygn"))
        self.portar[62001] = {"pids": []}
        self.assertEqual(self.lista()["forslag"], [])
        self.assertIsNone(db.get_service("nere")["nere_sedan"])
        self.portar.clear()
        self.assertEqual(self.lista()["forslag"], [])
        self.assertEqual(db.get_service("nere")["nere_sedan"], Klocka.tid.isoformat())

    def test_unit_container_timer_och_dokumentation(self):
        self.enhetssvar = {
            "still.service": ("loaded", "inactive", ""),
            "aktiv.service": ("loaded", "active", ""),
            "annan.service": ("loaded", "inactive", "annan-start.timer extra.socket"),
            "planerad.service": ("loaded", "inactive", ""),
        }
        self.installerade_timers = {"pausad.timer": "planerad.service"}
        stoppat_id = "aabb12345678" + "0" * 52
        aktivt_id = "ccee12345678" + "0" * 52
        self.docker_svar = f"stoppad\t{stoppat_id}\texited\nkorer\t{aktivt_id}\trunning\n"
        for namn, port, unit in (
            ("borta", None, "borta.service"), ("still", 62021, "still.service"),
            ("aktiv", 62022, "aktiv.service"), ("annan", None, "annan.service"),
            ("agentverkstad-synk", 62023, "saknas.service"),
            ("planerad", None, "planerad.service"),
        ):
            self.post(namn, port, kind="systemd", unit=unit)
        self.post("docs", None, docs_md="Exempel")
        self.post("container-borta", 62024, kind="docker", unit="finns-inte")
        self.post("container-stoppad", 62025, kind="docker", unit="aabb12345678")
        self.post("container-aktiv", 62026, kind="docker", unit=aktivt_id)
        self.post("container-utan-port", None, kind="docker")
        self.assertEqual(
            [post["name"] for post in self.lista()["forslag"]], ["borta", "container-borta"],
        )
        self.dygn(7)
        self.assertEqual([post["name"] for post in self.lista()["forslag"]], [
            "borta", "container-borta", "container-stoppad", "still",
        ])
        for namn in ("aktiv", "annan", "agentverkstad-synk", "planerad", "docs", "container-aktiv"):
            self.assertIsNone(db.get_service(namn)["nere_sedan"], namn)

    def test_testserver_kraver_sju_dygn_med_verifierad_lyssnare_och_kan_inte_tas_bort(self):
        self.post("testserver", 62011, pid=123, created_at="2026-01-01T01:02:03+00:00")
        self.portar[62011] = {"pids": [123]}
        self.aldersprov.return_value = timedelta(days=7, seconds=-1)
        self.assertEqual(self.lista()["forslag"], [])
        self.aldersprov.return_value = timedelta(days=7)
        post, = self.lista()["forslag"]
        self.assertEqual(post["grupp"], "testserver")
        self.assertIn("Stoppa servern", post["stopp"])
        self.assertEqual(post["pids"], [123])
        self.assertEqual(self.andra("ta-bort", post).status_code, 409)
        self.assertEqual(self.andra("behall", post).status_code, 200)
        self.assertIsNotNone(db.get_service("testserver"))
        self.portar[62011] = {"pids": [456]}
        self.assertEqual(self.lista()["forslag"], [])
        self.assertIsNone(db.get_service("testserver")["nere_sedan"])

    def test_opalitlig_avlasning_doljer_forslag_och_nekar_andringar(self):
        self.post("saknas", 62030, kind="systemd", unit="saknas.service")
        post, = self.lista()["forslag"]
        for kalla in ("portar", "systemd", "docker"):
            self.portar.reliable = kalla != "portar"
            self.systemd_fel = kalla == "systemd"
            self.docker_svar = None if kalla == "docker" else ""
            with self.subTest(kalla=kalla):
                lista = self.lista()
                self.assertEqual(lista["forslag"], [])
                self.assertEqual(lista["fel"], stadning.OTILLGANGLIGT)
                self.assertEqual(self.andra("ta-bort", post).status_code, 503)
                self.assertIsNotNone(db.get_service("saknas"))

    def test_behall_och_angra_mellan_anrop(self):
        self.post("behall", 62041)
        self.lista()
        self.dygn(7)
        post, = self.lista()["forslag"]
        svar = self.andra("behall", post)
        self.assertEqual(svar.status_code, 200)
        self.assertEqual(svar.json()["forslag"], [])
        behallen, = self.lista()["behallda"]
        self.assertEqual(behallen["name"], "behall")
        self.assertEqual(self.andra("ta-bort", post).status_code, 409)
        self.assertEqual(self.andra("angra", behallen).status_code, 200)
        self.assertEqual(self.lista()["behallda"], [])
        self.assertEqual(self.lista()["forslag"][0]["name"], "behall")

    def test_massborttagning_ar_atomisk_och_verifierar_drift_igen(self):
        docs = self.provfil("dokumentation.md")
        logg = self.provfil("tjanst.log")
        self.post("a", 62051, docs_path=str(docs), log_path=str(logg))
        self.post("b", 62052)
        self.lista()
        self.dygn(7)
        a, b = self.lista()["forslag"]
        self.portar[62052] = {"pids": [123]}
        svar = self.andra("ta-bort", a, b)
        self.assertEqual(svar.status_code, 409)
        self.assertEqual([post["name"] for post in svar.json()["forslag"]], ["a"])
        self.assertIsNotNone(db.get_service("a"))
        self.assertIsNone(db.get_service("b")["nere_sedan"])
        self.portar.clear()
        self.lista()
        self.dygn(7)
        self.assertEqual(self.andra("ta-bort", *self.lista()["forslag"]).status_code, 200)
        self.assertEqual(db.list_services(), [])
        self.assertEqual(docs.read_text(), "Exempel")
        self.assertEqual(logg.read_text(), "Exempel")
        self.assertIn("Port | PID", ledger.LEDGER_PATH.read_text())

    def test_andrad_post_avvisas_aven_om_den_fortfarande_ar_ett_forslag(self):
        self.enterContext(patch.object(db, "now_iso", return_value=Klocka.tid.isoformat()))
        self.post("namn", 62060, kind="systemd", unit="gammal.service")
        gammal, = self.lista()["forslag"]
        db.update_service("namn", {"unit": "ny.service"})
        self.assertIsNone(db.get_service("namn")["nere_sedan"])
        self.assertEqual(self.andra("ta-bort", gammal).status_code, 409)
        self.assertEqual(db.get_service("namn")["unit"], "ny.service")
        db.delete_service("namn")
        self.post("namn", 62060, kind="systemd", unit="gammal.service")
        ny, = self.lista()["forslag"]
        self.assertEqual(ny["id"], gammal["id"])
        self.assertNotEqual(ny["version"], gammal["version"])
        self.assertEqual(self.andra("ta-bort", gammal).status_code, 409)

    def test_annat_ursprung_nekas(self):
        self.post("ursprung", 62063, kind="systemd", unit="saknas.service")
        post, = self.lista()["forslag"]
        for origin in ("http://ubuntu-ai:8889", "https://ubuntu-ai:8888", "http://["):
            with self.subTest(origin=origin):
                self.assertEqual(self.andra("ta-bort", post, origin=origin).status_code, 403)
        self.assertIsNotNone(db.get_service("ursprung"))

    def test_additiv_migrering_av_schema_fore_stadning(self):
        with closing(sqlite3.connect(db.DB_PATH)) as conn, conn:
            conn.execute("ALTER TABLE services DROP COLUMN nere_sedan")
            conn.execute("ALTER TABLE services DROP COLUMN stadning_behall")
            conn.execute("ALTER TABLE services DROP COLUMN stadning_version")
            conn.execute(
                "INSERT INTO services (name, project, port, pid) VALUES ('gammal', 'prov', 62101, 123)",
            )
        db.init_db()
        db.init_db()
        post = db.get_service("gammal")
        self.assertEqual((post["project"], post["port"], post["pid"]), ("prov", 62101, 123))
        self.assertIsNone(post["nere_sedan"])
        self.assertEqual(post["stadning_behall"], 0)
        self.assertTrue(post["stadning_version"])
        self.assertEqual(self.lista()["forslag"], [])
        self.assertIsNotNone(db.get_service("gammal")["nere_sedan"])
