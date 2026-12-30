"""Routeprov för städförslag med eget register och styrt driftläge."""

import asyncio
import os
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import database as db
from app import ledger, modelljobb_notis, ports, stadning, stadning_process
from app.routes import api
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
        self.proc = katalog / "proc"
        self.proc.mkdir()
        (self.proc / "uptime").write_text("1000000.00 3000000.00")
        self.enterContext(patch.object(stadning_process, "PROC", self.proc))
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
            if enhet.endswith("@.service"):
                return None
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

    def _process(self, pid, ppid, alder, cgroup="", args=b"/usr/bin/python3\0--token=hemlig\0"):
        katalog = self.proc / str(pid)
        katalog.mkdir(exist_ok=True)
        falt = ["S", str(ppid)] + ["0"] * 17 + [str((1000000 - alder) * os.sysconf("SC_CLK_TCK"))]
        (katalog / "stat").write_text(f"{pid} (namn med ) tecken) " + " ".join(falt))
        (katalog / "cgroup").write_text(cgroup)
        (katalog / "cmdline").write_bytes(args)

    def test_testserver_kraver_sju_dygn_med_verifierad_lyssnare_och_kan_inte_tas_bort(self):
        registrerad = 123
        self.post("testserver", 62011, pid=registrerad, created_at="2026-01-01T01:02:03+00:00")
        self.portar[62011] = {"pids": [123, 456]}
        self._process(123, 1, 7 * 86400 + 10)
        self._process(456, 123, 7 * 86400 - 1)
        self.assertEqual(self.lista()["forslag"], [])
        self._process(456, 123, 7 * 86400)
        self.portar[62011]["has_unidentified_listener"] = True
        self.assertEqual(self.lista()["forslag"], [])
        del self.portar[62011]["has_unidentified_listener"]
        post, = self.lista()["forslag"]
        self.assertEqual(post["grupp"], "testserver")
        self.assertEqual(post["stoppuppgifter"], [
            {"pid": 123, "program": "python3"},
            {"pid": 456, "program": "python3"},
        ])
        self.assertNotIn("hemlig", str(post))
        self.assertEqual(self.andra("ta-bort", post).status_code, 409)
        self.portar[62011] = {"pids": [999]}
        self._process(999, 1, 7 * 86400 + 5)
        self.assertEqual(self.lista()["forslag"], [])
        self.assertIsNone(db.get_service("testserver")["nere_sedan"])
        self.portar[62011] = {"pids": [456]}
        self.assertEqual(self.andra("behall", post).status_code, 200)
        self.assertIsNotNone(db.get_service("testserver"))

    def test_ogiltigt_registrerat_pid_ger_inget_forslag(self):
        for registrerad in (0, 1):
            with self.subTest(pid=registrerad):
                self.post("ogiltig", 62019, pid=registrerad, created_at="2025-01-01T00:00:00")
                self._process(900, registrerad, 8 * 86400)
                self.portar[62019] = {"pids": [900]}
                self.assertEqual(self.lista()["forslag"], [])
                db.delete_service("ogiltig")

    def test_registreringen_maste_ocksa_vara_sju_dygn_gammal(self):
        self._process(123, 1, 8 * 86400)
        self.portar[62010] = {"pids": [123]}
        self.post("ny-post", 62010, created_at=(Klocka.tid - timedelta(days=6)).isoformat())
        self.assertEqual(self.lista()["forslag"], [])
        self.dygn(1)
        self.assertEqual(self.lista()["forslag"][0]["name"], "ny-post")

    def test_riktig_procfs_stat(self):
        rot = Path("/proc")
        with patch.object(stadning_process, "PROC", rot):
            start = float((rot / "uptime").read_text().split()[0])
            alder = stadning_process.lyssnaralder({"pids": [os.getpid()]}, start, os.getppid())
        self.assertGreaterEqual(alder.total_seconds(), 0)
        self.assertLess(alder.total_seconds(), start)

    def test_behallen_testserver_foreslas_efter_nedtid(self):
        self._process(123, 1, 8 * 86400)
        self.portar[62012] = {"pids": [123]}
        self.post("live", 62012, created_at="2025-01-01T00:00:00")
        post, = self.lista()["forslag"]
        self.assertEqual(self.andra("behall", post).status_code, 200)
        self.assertEqual(self.lista()["behallda"][0]["grupp"], "testserver")
        self.portar.clear()
        self.assertEqual(self.lista()["forslag"], [])
        self.dygn(7)
        self.assertEqual(self.lista()["forslag"][0]["grupp"], "dod")
        self.assertEqual(self.lista()["behallda"], [])
        self.assertEqual(self.andra("behall", post).status_code, 409)

    def test_mallenhet_far_inte_blockera_ovriga_forslag(self):
        self.post("mall", None, kind="systemd", unit="exempel@.service")
        self.post("saknas", None, kind="systemd", unit="saknas.service")
        svar = self.lista()
        self.assertIsNone(svar["fel"])
        self.assertEqual([post["name"] for post in svar["forslag"]], ["saknas"])

    def test_lyssnande_port_skyddar_docker_och_saknad_systemd(self):
        for kind, port in (("docker", 62014), ("systemd", 62015)):
            self.post(kind, port, kind=kind, unit="saknas.service")
            self.portar[port] = {"pids": []}
        self.assertEqual(self.lista()["forslag"], [])
        self.assertTrue(all(post["nere_sedan"] is None for post in db.list_services()))
        self.portar.clear()
        self.assertEqual(len(self.lista()["forslag"]), 2)

    def test_upptackt_raknas_fran_nar_enheten_forsvann(self):
        self.post("enhet", None, kind="systemd", unit="prov.service")
        self.enhetssvar["prov.service"] = ("loaded", "inactive", "")
        self.lista()
        self.dygn(3)
        del self.enhetssvar["prov.service"]
        post, = self.lista()["forslag"]
        self.assertEqual(post["upptackt"], "i dag")
        self.assertNotIn("tid", post)
        self.dygn(1)
        self.assertEqual(self.lista()["forslag"][0]["upptackt"], "2027-01-02")

    def test_api_doljer_interna_stadfalt(self):
        self.post("publik", 62016)
        self.lista()
        self.enterContext(patch.object(api, "scan_listening_ports", return_value=self.portar))
        publikt = [
            self.client.get("/api/services/publik").json(),
            self.client.get("/api/services").json()[0],
            self.client.get("/api/ports").json()["services"][0],
        ]
        for post in publikt:
            self.assertEqual(post["name"], "publik")
            self.assertFalse({"nere_sedan", "stadning_saknas_sedan", "stadning_behall", "stadning_version"} & post.keys())

    def test_ingen_skrivlasning_vid_oforandrad_get(self):
        self.post("nere", 62017)
        self.lista()
        med_timeout = db.get_conn

        def anslut():
            conn = med_timeout()
            conn.execute("PRAGMA busy_timeout = 0")
            return conn

        with closing(anslut()) as annan, annan, patch.object(db, "get_conn", side_effect=anslut):
            annan.execute("BEGIN IMMEDIATE")
            self.assertEqual(self.lista()["forslag"], [])

    def test_atgard_laser_drift_utan_skrivlas_och_jamfor_versioner_i_laset(self):
        self.post("samtidigt", None, kind="systemd", unit="gammal.service")
        post, = self.lista()["forslag"]
        original_anslut = db.get_conn
        faser = []

        def konkurrerande_skrivare():
            with closing(original_anslut()) as annan, annan:
                annan.execute("PRAGMA busy_timeout = 0")
                annan.execute("BEGIN IMMEDIATE")

        def systemprov(*kommando):
            konkurrerande_skrivare()
            faser.append(kommando[0])
            return self._svar(*kommando)

        def portprov():
            konkurrerande_skrivare()
            faser.append("ss")
            db.update_service("samtidigt", {"unit": "ny.service"})
            return self.portar

        def anslut():
            conn = original_anslut()

            def sql(rad):
                if rad == "SELECT * FROM services ORDER BY name":
                    try:
                        konkurrerande_skrivare()
                    except sqlite3.OperationalError as exc:
                        faser.append(str(exc))
                    else:
                        faser.append("olåst registerläsning")

            conn.set_trace_callback(sql)
            return conn

        with (
            patch.object(stadning, "_kor", side_effect=systemprov),
            patch.object(ports, "scan_listening_ports", side_effect=portprov),
            patch.object(db, "get_conn", side_effect=anslut),
        ):
            self.assertEqual(self.andra("ta-bort", post).status_code, 409)
        self.assertEqual(faser, ["systemctl", "systemctl", "docker", "ss", "database is locked"])
        self.assertEqual(db.get_service("samtidigt")["unit"], "ny.service")

    def test_lifespan_vakten_overlever_fel_och_sparar_utan_sidbesok(self):
        self.post("bakgrund", 62018)
        klar = Event()
        riktig_granska = stadning.granska
        antal = 0

        async def minut(sekunder):
            await asyncio.sleep(0)
            self.assertEqual(sekunder, 60)
            if klar.is_set():
                await asyncio.Future()

        def granska():
            nonlocal antal
            antal += 1
            if antal == 1:
                raise RuntimeError("provfel")
            riktig_granska()
            klar.set()

        with (
            patch.object(stadning, "asyncio", SimpleNamespace(sleep=minut, to_thread=asyncio.to_thread)),
            patch.object(stadning, "granska", side_effect=granska),
            patch.object(modelljobb_notis, "starta_vakt"),
            self.assertLogs(stadning.logger, level="ERROR") as logg,
            TestClient(app),
        ):
            self.assertTrue(klar.wait(2), "Vakten sparade inget driftläge")
            self.assertEqual(db.get_service("bakgrund")["nere_sedan"], Klocka.tid.isoformat())
        self.assertEqual(antal, 2)
        self.assertIn("provfel", logg.output[0])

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

    def test_borttagning_nekar_nar_driftprovet_ar_mer_an_en_sekund_gammalt(self):
        self.post("sen", None, kind="systemd", unit="sen.service")
        post, = self.lista()["forslag"]
        anslut = db.get_conn
        for vantan, status in ((1.001, 409), (1.0, 200)):
            with self.subTest(vantan=vantan):
                tid = 10.0

                def skrivlas(sql):
                    nonlocal tid
                    if sql == "BEGIN IMMEDIATE":
                        tid += vantan

                def anslut_med_vantan():
                    conn = anslut()
                    conn.set_trace_callback(skrivlas)
                    return conn

                with (
                    patch.object(db, "get_conn", side_effect=anslut_med_vantan),
                    patch.object(stadning, "time", SimpleNamespace(monotonic=lambda: tid)),
                ):
                    self.assertEqual(self.andra("ta-bort", post).status_code, status)
                self.assertEqual(db.get_service("sen") is None, status == 200)
        self.assertIsNone(db.get_service("sen"))

    def test_troga_stoppuppgifter_nar_borttagningen_redan_ar_klar(self):
        self.post("dod", None, kind="systemd", unit="dod.service")
        for namn, port, pid in (("visas", 62072, 72), ("behallen", 62073, 73)):
            self.post(namn, port, pid=pid, created_at="2025-01-01T00:00:00")
            self._process(pid, 1, 8 * 86400)
            self.portar[port] = {"pids": [pid]}
        forslag = {post["name"]: post for post in self.lista()["forslag"]}
        self.assertEqual(self.andra("behall", forslag["behallen"]).status_code, 200)
        tid = 10.0
        lassvar = []

        def troga_uppgifter(post, *_):
            nonlocal tid
            tid += 2
            lassvar.append((post["name"], db.get_service("dod") is None))
            return [{"pid": post["pid"], "program": "server"}]

        with (
            patch.object(stadning, "time", SimpleNamespace(monotonic=lambda: tid)),
            patch.object(stadning_process, "stoppuppgifter", side_effect=troga_uppgifter),
        ):
            svar = self.andra("ta-bort", forslag["dod"])
        self.assertEqual(svar.status_code, 200)
        self.assertEqual(lassvar, [("visas", True)])
        self.assertEqual(svar.json()["forslag"][0]["stoppuppgifter"], [{"pid": 72, "program": "server"}])
        self.assertNotIn("stoppuppgifter", svar.json()["behallda"][0])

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
            conn.execute("ALTER TABLE services DROP COLUMN stadning_saknas_sedan")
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
