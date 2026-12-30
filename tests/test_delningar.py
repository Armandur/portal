import base64
import json
import os
import sqlite3
import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from app import database as db, delningar
from app.main import app
from app.routes import delningar as share_routes


class TimeLeftTest(unittest.TestCase):
    def test_hela_tider_visas_efter_nagra_minuter(self):
        started = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)
        for minutes in (0, 1, 5):
            for duration, label in ((4320, "3 dagar"), (120, "2 timmar")):
                with self.subTest(age_minutes=minutes, ttl=duration):
                    with patch.object(share_routes, "datetime", wraps=datetime) as clock:
                        clock.now.return_value = started + timedelta(minutes=minutes)
                        expires = (started + timedelta(minutes=duration)).isoformat()
                        self.assertEqual(share_routes._time_left(expires), f"går ut om {label}")

    def test_avrundning_kring_enhetsgranser(self):
        now = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)
        cases = (
            (0, "har gått ut"),
            (1, "går ut om 1 minut"),
            (89, "går ut om 1 minut"),
            (90, "går ut om 2 minuter"),
            (59 * 60 + 29, "går ut om 59 minuter"),
            (59 * 60 + 30, "går ut om 1 timme"),
            (23 * 3600 + 29 * 60 + 59, "går ut om 23 timmar"),
            (23 * 3600 + 30 * 60, "går ut om 1 dag"),
            (36 * 3600 - 1, "går ut om 1 dag"),
            (36 * 3600, "går ut om 2 dagar"),
        )
        with patch.object(share_routes, "datetime", wraps=datetime) as clock:
            clock.now.return_value = now
            for seconds, label in cases:
                with self.subTest(seconds=seconds):
                    expires = (now + timedelta(seconds=seconds)).isoformat()
                    self.assertEqual(share_routes._time_left(expires), label)


class DelningarTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        for module, name, value in (
            (db, "DB_PATH", root / "portal.db"),
            (delningar, "SHARE_DIR", root / "shares"),
        ):
            patcher = patch.object(module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = TestClient(app, raise_server_exceptions=False)
        self.addCleanup(self.client.close)

    def upload(self, content=b"Rapport", **options):
        body = {"filename": "rapport.html", "content_b64": base64.b64encode(content).decode()}
        return self.client.post(
            "/api/shares", content=json.dumps({**body, **options}),
            headers={"content-type": "application/json"},
        )

    def create(self, content=b"Rapport", **options):
        response = self.upload(content, **options)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def read(self, share):
        return self.client.get(urlsplit(share["url"]).path)

    def test_sida_grupperar_och_visar_bara_giltiga_delningar(self):
        db.init_db()
        current = self.create(
            project="Provprojekt", description="Rapport från bygget",
            source_path="/hemlig/rapport.html", ttl_minutes=0,
        )
        self.create(filename="aldre.html")
        expired = self.create(description="UTGÅNGEN")
        missing = self.create(description="SAKNAS")
        self.expire(expired)
        delningar.share_path(missing).unlink()

        response = self.client.get("/delningar")
        self.assertEqual(response.status_code, 200)
        for label in ("Provprojekt", "Rapport från bygget", "rapport.html", "Utan projekt",
                      "aldre.html", "utan slutdatum", "7 B"):
            self.assertIn(label, response.text)
        for label in ("UTGÅNGEN", "SAKNAS", "/hemlig/rapport.html", "source_path"):
            self.assertNotIn(label, response.text)
        result = self.client.get("/api/shares").json()
        self.assertEqual(len(result), 2)
        self.assertEqual(result[1]["uid"], current["uid"])
        self.assertNotIn("source_path", current)
        self.assertNotIn("source_path", result[1])

    def expire(self, share):
        past = (datetime.now(timezone.utc) - timedelta(days=1)).isoformat()
        with closing(db.get_conn()) as conn, conn:
            conn.execute("UPDATE shares SET expires_at = ? WHERE uid = ?", (past, share["uid"]))

    def test_version_byter_innehall_och_bevarar_lank_och_slutdatum(self):
        db.init_db()
        identity = {"project": "prov", "source_path": "/repo/rapport.html"}
        first = self.create(b"Version ett", ttl_minutes=0, description="Min rapport", **identity)
        latest = self.create("Version två".encode(), **identity)
        self.assertEqual(latest["url"], first["url"])
        self.assertIsNone(latest["expires_at"])
        self.assertEqual(latest["description"], "Min rapport")
        self.assertEqual(self.read(first).content, "Version två".encode())
        self.assertEqual(len(self.client.get("/api/shares").json()), 1)
        timed = self.create(ttl_minutes=30, **identity)
        self.assertEqual(timed["url"], first["url"])
        self.assertIsNotNone(timed["expires_at"])

    def test_samma_filnamn_med_annan_sokvag_eller_annat_projekt(self):
        db.init_db()
        first = self.create(b"original", project="prov", source_path="/a/rapport.html")
        other_path = self.create(b"annat innehall", project="prov", source_path="/b/rapport.html")
        other_project = self.create(b"annat projekt", project="annat", source_path="/a/rapport.html")

        self.assertEqual(len({first["uid"], other_path["uid"], other_project["uid"]}), 3)
        self.assertEqual(self.read(first).content, b"original")
        self.assertEqual(self.read(other_path).content, b"annat innehall")
        self.assertEqual(self.read(other_project).content, b"annat projekt")

    def test_ny_lank_och_utgangen_lank(self):
        db.init_db()
        identity = {"project": "prov", "source_path": "/repo/rapport.html"}
        first = self.create(b"original", **identity)
        forced = self.create(b"ny", new_link=True, **identity)
        self.assertNotEqual(forced["uid"], first["uid"])
        self.assertEqual(self.read(first).content, b"original")
        self.expire(first)
        self.expire(forced)
        fresh = self.create(b"tredje", **identity)
        self.assertNotIn(fresh["uid"], {first["uid"], forced["uid"]})
        self.assertEqual(self.read(first).status_code, 404)
        self.assertEqual(self.read(fresh).content, b"tredje")

    def test_misslyckat_filbyte_bevarar_innehall_och_metadata(self):
        db.init_db()
        identity = {"source_path": "/repo/rapport.html"}
        first = self.create(b"original", ttl_minutes=0, description="Första", **identity)
        with self.assertLogs("app.routes.delningar", level="ERROR"):
            with patch("app.delningar.os.replace", side_effect=OSError("diskfel")):
                failed = self.upload(b"ny", description="Andra", ttl_minutes=4, **identity)

        self.assertEqual(failed.status_code, 500)
        self.assertIn("detail", failed.json())
        self.assertEqual(self.read(first).content, b"original")
        self.assertEqual(self.client.get("/api/shares").json(), [first])

    def test_commitfel_aterstaller_gammal_fil_och_databasrad(self):
        db.init_db()
        identity = {"source_path": "/repo/rapport.html"}
        first = self.create(b"original", description="Första", ttl_minutes=0, **identity)
        path = delningar.share_path(first)

        class FailedCommit(sqlite3.Connection):
            def commit(connection):
                self.assertEqual(path.read_bytes(), b"ny")
                raise sqlite3.OperationalError("simulerat commitfel")

        conn = sqlite3.connect(db.DB_PATH, factory=FailedCommit, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        with patch.object(delningar, "get_conn", return_value=conn):
            with self.assertLogs("app.routes.delningar", level="ERROR"):
                failed = self.upload(b"ny", description="Andra", ttl_minutes=30, **identity)

        self.assertEqual(failed.status_code, 500)
        self.assertEqual(self.read(first).content, b"original")
        self.assertEqual(self.client.get("/api/shares").json(), [first])

    def test_ny_version_utan_ttl_bevarar_langre_tid_och_forlanger_kortare_tid(self):
        db.init_db()
        identity = {"source_path": "/repo/rapport.html"}
        first = self.create(ttl_minutes=43200, **identity)
        self.assertEqual(self.create(**identity)["expires_at"], first["expires_at"])
        short = self.create(ttl_minutes=1, **identity)
        self.assertLess(datetime.fromisoformat(short["expires_at"]), datetime.fromisoformat(first["expires_at"]))
        default = self.create(**identity)
        remaining = datetime.fromisoformat(default["expires_at"]) - datetime.now(timezone.utc)
        self.assertGreater(remaining, timedelta(minutes=delningar.SHARE_TTL_MINUTES - 1))

    def test_ny_version_sorteras_forst_och_bevarar_created_at(self):
        db.init_db()
        identity = {"source_path": "/repo/rapport.html", "description": "Senast version"}
        first = self.create(**identity)
        with closing(db.get_conn()) as conn, conn:
            conn.execute(
                "UPDATE shares SET created_at = ?, last_shared_at = NULL WHERE uid = ?",
                ("2020-01-01T10:00:00+01:00", first["uid"]),
            )
        legacy = self.create(description="Annat dokument")
        self.assertEqual(self.client.get("/api/shares").json()[0]["uid"], legacy["uid"])
        updated = self.create(**identity)

        self.assertEqual(updated["uid"], first["uid"])
        self.assertEqual(updated["created_at"], "2020-01-01T10:00:00+01:00")
        self.assertIsNotNone(updated["last_shared_at"])
        self.assertEqual(self.client.get("/api/shares").json()[0]["uid"], first["uid"])
        page = self.client.get("/delningar").text
        self.assertLess(page.index("Senast version"), page.index("Annat dokument"))
        self.assertIn('datetime="' + datetime.fromisoformat(updated["last_shared_at"])
                      .astimezone().isoformat(timespec="minutes") + '"', page)

    def test_kallsokvag_med_rabajter_bevarar_filens_identitet(self):
        db.init_db()
        first = self.create(b"ursprung", source_path="/repo/m\udce5ndag/rapport.html")
        other = self.create(b"annat", source_path="/repo/måndag/rapport.html")
        latest = self.create(b"ny", source_path="/repo/m\udce5ndag/rapport.html")
        self.assertNotEqual(first["uid"], other["uid"])
        self.assertEqual(first["uid"], latest["uid"])
        self.assertEqual(self.read(first).content, b"ny")
        self.assertNotIn("source_path", latest)

    def test_slutdatum_har_lokal_offset_och_visar_heltidsgransen(self):
        db.init_db()
        old_zone = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "Europe/Stockholm"
            time.tzset()
            offset = datetime.now(ZoneInfo("Europe/Stockholm")).utcoffset()
            default = self.create(description="Standardtid")
            three = self.create(description="Tre dagar", ttl_minutes=4320)
            route = f"/api/shares/{three['uid']}"
            extended = self.client.patch(route, json={"extra_days": 3}).json()
            for share in (default, three, extended, *self.client.get("/api/shares").json()):
                self.assertEqual(datetime.fromisoformat(share["expires_at"]).utcoffset(), offset)
            self.assertEqual(extended["time_left"], "går ut om 6 dagar")
            one_day = self.create(description="En dag", ttl_minutes=1440)
            self.assertIsNotNone(one_day["expires_at"])
            page = self.client.get("/delningar").text
            self.assertIn("går ut om 2 timmar", page)
            self.assertIn("går ut om 6 dagar", page)
            self.assertIn("går ut om 1 dag", page)
            self.create(ttl_minutes=4320)
            self.assertIn("går ut om 3 dagar", self.client.get("/delningar").text)
        finally:
            if old_zone is None:
                os.environ.pop("TZ")
            else:
                os.environ["TZ"] = old_zone
            time.tzset()

    def test_samtidiga_uppladdningar_far_samma_lank(self):
        db.init_db()
        with ThreadPoolExecutor(max_workers=2) as pool:
            shares = list(pool.map(
                lambda content: self.create(content, source_path="/repo/rapport.html"),
                [b"en", b"tre"],
            ))

        self.assertEqual(shares[0]["uid"], shares[1]["uid"])
        listed, = self.client.get("/api/shares").json()
        self.assertEqual(listed["size"], len(self.read(listed).content))

    def test_forlang_och_behall_via_api(self):
        db.init_db()
        share = self.create(ttl_minutes=60)
        route = f"/api/shares/{share['uid']}"
        extended = self.client.patch(route, json={"extra_days": 3})
        self.assertEqual(extended.status_code, 200)
        self.assertEqual(
            datetime.fromisoformat(extended.json()["expires_at"]),
            datetime.fromisoformat(share["expires_at"]) + timedelta(days=3),
        )
        kept = self.client.patch(route, json={"extra_days": None})
        self.assertEqual(kept.status_code, 200)
        self.assertIsNone(kept.json()["expires_at"])
        self.assertEqual(self.read(share).status_code, 200)
        self.assertEqual(self.client.patch(route, json={"extra_days": 0}).status_code, 422)
        self.assertEqual(
            self.client.patch("/api/shares/saknas", json={"extra_days": 1}).status_code, 404,
        )

    def test_raderar_flera_rader_och_filer(self):
        db.init_db()
        shares = [self.create(), self.create()]
        ids = [share["uid"] for share in shares]
        response = self.client.post("/api/shares/delete", json={"uids": [*ids, "saknas", ids[0]]})

        self.assertEqual(response.json(), {"deleted": 2})
        for share in shares:
            self.assertEqual(self.read(share).status_code, 404)
            self.assertFalse(delningar.share_path(share).parent.exists())
        self.assertEqual(self.client.get("/api/shares").json(), [])

    def test_frammande_ursprung_far_inte_andra_delningar(self):
        db.init_db()
        share = self.create()
        route = f"/api/shares/{share['uid']}"
        headers = {"origin": "http://testserver:8001"}
        self.assertEqual(
            self.client.patch(route, json={"extra_days": None}, headers=headers).status_code, 403,
        )
        self.assertEqual(self.client.delete(route, headers=headers).status_code, 403)
        self.assertEqual(self.client.post(
            "/api/shares/delete", json={"uids": [share["uid"]]}, headers=headers,
        ).status_code, 403)
        self.assertEqual(self.read(share).status_code, 200)

    def test_felsidan_tacker_saknad_utgangen_och_fel_fil(self):
        db.init_db()
        share = self.create()
        expired = self.create()
        self.expire(expired)
        for url in ("/share/saknas", "/share/saknas/rapport.html", urlsplit(expired["url"]).path,
                    f"/share/{expired['uid']}", f"/share/{share['uid']}/fel.html"):
            with self.subTest(url=url):
                response = self.client.get(url)
                self.assertEqual(response.status_code, 404)
                self.assertIn("text/html", response.headers["content-type"])
                self.assertIn("Delningen finns inte eller har gått ut.", response.text)
        response = self.client.delete("/api/shares/saknas")
        self.assertEqual(response.status_code, 404)
        self.assertIn("detail", response.json())

    def test_gammalt_schema_lank_och_klient(self):
        with closing(sqlite3.connect(db.DB_PATH)) as conn, conn:
            conn.executescript("""
                CREATE TABLE shares (
                    id INTEGER PRIMARY KEY, uid TEXT UNIQUE NOT NULL, filename TEXT NOT NULL,
                    content_type TEXT, size INTEGER, description TEXT, created_at TEXT NOT NULL,
                    expires_at TEXT
                );
                INSERT INTO shares VALUES
                    (1, 'gammal', 'rapport.html', 'text/html', 6, 'Förut', '2020-01-01', NULL);
            """)
        path = delningar.SHARE_DIR / "gammal" / "rapport.html"
        path.parent.mkdir(parents=True)
        path.write_bytes(b"gammal")

        db.init_db()
        db.init_db()
        legacy = self.client.get("/share/gammal/rapport.html")
        self.assertEqual(legacy.content, b"gammal")
        current = self.create()  # Äldre klient skickar varken källsökväg eller projekt.
        self.assertIsNone(current["project"])
        self.assertEqual(self.client.delete(f"/api/shares/{current['uid']}").status_code, 200)
        self.assertEqual(self.client.get("/share/gammal/rapport.html").content, b"gammal")


if __name__ == "__main__":
    unittest.main()
