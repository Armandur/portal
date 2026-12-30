import base64
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlsplit

from fastapi.testclient import TestClient

from app import database as db, delningar
from app.main import app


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
        return self.client.post("/api/shares", json={**body, **options})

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
