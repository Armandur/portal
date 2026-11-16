import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import database as db
from app import ollama
from app.main import app


class _VaxlarTest(unittest.TestCase):
    """Egen databas per prov, seedad med tervo2."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.original_db_path = db.DB_PATH
        db.DB_PATH = Path(self.tmp.name) / "portal.db"
        db.init_db()
        ollama.ensure_seed()
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        db.DB_PATH = self.original_db_path
        self.tmp.cleanup()


class OllamaRouteTest(_VaxlarTest):
    """Proven går via routen, inte via lagringsfunktionerna direkt."""

    def test_active_ger_seedad_endpoint(self):
        svar = self.client.get("/api/ollama/active")
        self.assertEqual(svar.status_code, 200)
        self.assertEqual(svar.json()["name"], "tervo2")
        self.assertEqual(svar.json()["url"], "http://192.168.1.2:11434")

    def test_vaxling_andrar_vad_active_svarar(self):
        self.client.post(
            "/api/ollama/endpoints",
            json={"name": "windows", "url": "http://192.168.1.50:11434/"},
        )
        # Avslutande snedstreck ska vara bortklippt när klienten läser URL:en
        self.assertEqual(
            self.client.get("/api/ollama/active").json()["url"],
            "http://192.168.1.2:11434",
        )

        bytt = self.client.post("/api/ollama/active", json={"name": "windows"})
        self.assertEqual(bytt.status_code, 200)

        efter = self.client.get("/api/ollama/active").json()
        self.assertEqual(efter["name"], "windows")
        self.assertEqual(efter["url"], "http://192.168.1.50:11434")

    def test_active_rors_inte_av_natverket(self):
        """Läsvägen får aldrig sondera - varje LLM-anrop passerar den."""
        with patch.object(ollama, "probe", side_effect=AssertionError("sonderade")):
            svar = self.client.get("/api/ollama/active")
        self.assertEqual(svar.status_code, 200)

    def test_probe_flaggan_markerar_nere(self):
        with patch.object(ollama, "probe", return_value={"up": False, "models": []}):
            rader = self.client.get("/api/ollama/endpoints?probe=1").json()
        self.assertEqual(len(rader), 1)
        self.assertFalse(rader[0]["up"])

    def test_probe_ger_laddad_modell_och_version(self):
        laddad = {
            "up": True, "models": ["qwen3.6:35b-a3b"], "version": "0.16.2",
            "laddade": [{"namn": "qwen3.6:35b-a3b", "storlek_gb": 22.5,
                         "gpu_procent": 39, "context": 32768, "minuter_kvar": 47}],
        }
        with patch.object(ollama, "probe", return_value=laddad):
            rad = self.client.get("/api/ollama/endpoints?probe=1").json()[0]
        self.assertEqual(rad["version"], "0.16.2")
        self.assertEqual(rad["laddade"][0]["gpu_procent"], 39)
        self.assertEqual(rad["laddade"][0]["minuter_kvar"], 47)

    def test_dod_endpoint_kostar_ett_anrop_inte_tre(self):
        """tags avgör liveness - svarar den inte hoppas ps och version över."""
        besokta = []

        def falsk_hamta(url, timeout):
            besokta.append(url)
            return None

        with patch.object(ollama, "_hamta", side_effect=falsk_hamta):
            resultat = ollama.probe("http://nere:11434")
        self.assertFalse(resultat["up"])
        self.assertEqual(besokta, ["http://nere:11434/api/tags"])

    def test_minuter_kvar_tal_skrap(self):
        self.assertIsNone(ollama._minuter_kvar(None))
        self.assertIsNone(ollama._minuter_kvar("inte en tid"))
        # Tid utan tidszon går inte att jämföra säkert mot UTC
        self.assertIsNone(ollama._minuter_kvar("2026-09-21T20:00:00"))

    def test_ansprak_tas_lases_och_slapps_via_routen(self):
        tomt = self.client.get("/api/ollama/endpoints/tervo2/claim").json()
        self.assertIsNone(tomt["ansprak"])

        tagit = self.client.post(
            "/api/ollama/endpoints/tervo2/claim",
            json={"agare": "seriedatabas", "minuter": 90, "notis": "8000 sidor"},
        )
        self.assertEqual(tagit.status_code, 200)
        a = tagit.json()["ansprak"]
        self.assertEqual(a["agare"], "seriedatabas")
        self.assertEqual(a["notis"], "8000 sidor")
        self.assertAlmostEqual(a["minuter_kvar"], 90, delta=1)

        self.assertEqual(
            self.client.get("/api/ollama/endpoints/tervo2/claim").json()["ansprak"]["agare"],
            "seriedatabas",
        )

        slappt = self.client.delete("/api/ollama/endpoints/tervo2/claim")
        self.assertTrue(slappt.json()["slapptes"])
        self.assertIsNone(
            self.client.get("/api/ollama/endpoints/tervo2/claim").json()["ansprak"]
        )

    def test_annans_levande_ansprak_ger_409(self):
        self.client.post(
            "/api/ollama/endpoints/tervo2/claim", json={"agare": "seriedatabas"}
        )
        krock = self.client.post(
            "/api/ollama/endpoints/tervo2/claim", json={"agare": "annan-session"}
        )
        self.assertEqual(krock.status_code, 409)
        self.assertIn("seriedatabas", krock.json()["detail"])

    def test_eget_ansprak_gar_att_forlanga(self):
        self.client.post(
            "/api/ollama/endpoints/tervo2/claim",
            json={"agare": "seriedatabas", "minuter": 10},
        )
        om = self.client.post(
            "/api/ollama/endpoints/tervo2/claim",
            json={"agare": "seriedatabas", "minuter": 120},
        )
        self.assertEqual(om.status_code, 200)
        self.assertAlmostEqual(om.json()["ansprak"]["minuter_kvar"], 120, delta=1)

    def test_utgatt_ansprak_raknas_som_ledigt(self):
        forflutet = (datetime.now(timezone.utc) - timedelta(minutes=5)).isoformat()
        with db.get_conn() as conn:
            conn.execute(
                "INSERT INTO ollama_vardar (name, claimed_by, claimed_until, updated_at)"
                " VALUES ('tervo2', 'gammal', ?, ?)",
                (forflutet, forflutet),
            )
        self.assertIsNone(
            self.client.get("/api/ollama/endpoints/tervo2/claim").json()["ansprak"]
        )
        # ... och någon annan får ta det utan konflikt
        ny = self.client.post(
            "/api/ollama/endpoints/tervo2/claim", json={"agare": "ny-session"}
        )
        self.assertEqual(ny.status_code, 200)

    def test_ansprak_ror_inte_natverket(self):
        with patch.object(ollama, "probe", side_effect=AssertionError("sonderade")):
            self.client.post(
                "/api/ollama/endpoints/tervo2/claim", json={"agare": "x"}
            )
            svar = self.client.get("/api/ollama/endpoints/tervo2/claim")
        self.assertEqual(svar.status_code, 200)

    def test_ansprak_pa_okand_endpoint_ger_404(self):
        self.assertEqual(
            self.client.get("/api/ollama/endpoints/finns-inte/claim").status_code, 404
        )
        self.assertEqual(
            self.client.post(
                "/api/ollama/endpoints/finns-inte/claim", json={"agare": "x"}
            ).status_code,
            404,
        )

    def test_stopgap_flaggan_folger_med(self):
        self.client.post(
            "/api/ollama/endpoints",
            json={"name": "tillfallig", "url": "http://x:11434", "stopgap": True},
        )
        rader = {r["name"]: r for r in self.client.get("/api/ollama/endpoints").json()}
        self.assertTrue(rader["tillfallig"]["stopgap"])
        self.assertFalse(rader["tervo2"]["stopgap"])

    def test_active_har_samma_form_som_forut(self):
        """Kontraktet projekten kodar mot får inte växa av misstag."""
        self.client.post(
            "/api/ollama/endpoints/tervo2/claim", json={"agare": "seriedatabas"}
        )
        self.assertEqual(
            set(self.client.get("/api/ollama/active").json()), {"name", "url"}
        )

    def test_aktiv_endpoint_gar_inte_att_ta_bort(self):
        svar = self.client.delete("/api/ollama/endpoints/tervo2")
        self.assertEqual(svar.status_code, 409)
        self.assertEqual(self.client.get("/api/ollama/active").json()["name"], "tervo2")

    def test_okant_namn_ger_404(self):
        svar = self.client.post("/api/ollama/active", json={"name": "finns-inte"})
        self.assertEqual(svar.status_code, 404)

    def test_adress_utan_schema_avvisas(self):
        svar = self.client.post(
            "/api/ollama/endpoints", json={"name": "trasig", "url": "192.168.1.50:11434"}
        )
        self.assertEqual(svar.status_code, 400)
        self.assertIn("http://", svar.json()["detail"])


class TjansttypRouteTest(_VaxlarTest):
    """Whisper bredvid ollama, via routerna."""

    def _whisper(self, name="dator3-whisper", url="http://whisper.test:9000"):
        return self.client.post(
            "/api/ollama/endpoints", json={"name": name, "url": url, "typ": "whisper"}
        )

    def test_befintliga_rader_ar_ollama(self):
        rader = self.client.get("/api/ollama/endpoints").json()
        self.assertEqual([r["typ"] for r in rader], ["ollama"])

    def test_aktiv_whisper_andrar_inte_active(self):
        fore = self.client.get("/api/ollama/active").json()
        self.assertEqual(self._whisper().status_code, 200)
        self.assertEqual(
            self.client.post("/api/ollama/active", json={"name": "dator3-whisper"}).status_code,
            200,
        )
        self.assertEqual(self.client.get("/api/ollama/active").json(), fore)

    def test_ny_lasvag_ger_aktiv_whisper(self):
        self._whisper()
        svar = self.client.get("/api/ollama/active/whisper")
        self.assertEqual(svar.status_code, 200)
        self.assertEqual(
            svar.json(), {"name": "dator3-whisper", "url": "http://whisper.test:9000"}
        )
        self.assertEqual(
            self.client.get("/api/ollama/active/ollama").json()["name"], "tervo2"
        )

    def test_forsta_raden_av_en_typ_blir_aktiv(self):
        self._whisper()
        self._whisper("annan-whisper", "http://annan.test:9000")
        rader = {r["name"]: r for r in self.client.get("/api/ollama/endpoints").json()}
        self.assertTrue(rader["dator3-whisper"]["is_active"])
        self.assertFalse(rader["annan-whisper"]["is_active"])
        self.assertTrue(rader["tervo2"]["is_active"])

    def test_vaxling_sker_inom_typen(self):
        self._whisper()
        self._whisper("annan-whisper", "http://annan.test:9000")
        self.client.post(
            "/api/ollama/endpoints", json={"name": "windows", "url": "http://win.test:11434"}
        )
        self.client.post("/api/ollama/active", json={"name": "annan-whisper"})
        self.assertEqual(self.client.get("/api/ollama/active").json()["name"], "tervo2")

        self.client.post("/api/ollama/active", json={"name": "windows"})
        self.assertEqual(
            self.client.get("/api/ollama/active/whisper").json()["name"], "annan-whisper"
        )
        aktiva = [r["name"] for r in self.client.get("/api/ollama/endpoints").json()
                  if r["is_active"]]
        self.assertCountEqual(aktiva, ["windows", "annan-whisper"])

    def test_ny_lasvag_ror_inte_natverket(self):
        self._whisper()
        with patch.object(ollama, "probe", side_effect=AssertionError("sonderade")):
            svar = self.client.get("/api/ollama/active/whisper")
        self.assertEqual(svar.status_code, 200)

    def test_okand_typ_ger_404_och_saknad_aktiv_ger_503(self):
        self.assertEqual(self.client.get("/api/ollama/active/bild").status_code, 404)
        self.assertEqual(self.client.get("/api/ollama/active/whisper").status_code, 503)
        self.assertEqual(
            self.client.post(
                "/api/ollama/endpoints",
                json={"name": "x", "url": "http://x.test", "typ": "bild"},
            ).status_code,
            400,
        )

    def test_aktiv_rad_kan_inte_byta_typ(self):
        svar = self.client.post(
            "/api/ollama/endpoints",
            json={"name": "tervo2", "url": "http://192.168.1.2:11434", "typ": "whisper"},
        )
        self.assertEqual(svar.status_code, 400)
        self.assertEqual(self.client.get("/api/ollama/active").json()["name"], "tervo2")

    def test_inaktiv_rad_kan_inte_byta_typ(self):
        self._whisper()
        self._whisper("annan-whisper", "http://annan.test:9000")
        svar = self.client.post(
            "/api/ollama/endpoints",
            json={"name": "annan-whisper", "url": "http://annan.test:9000", "typ": "ollama"},
        )
        self.assertEqual(svar.status_code, 400)
        rader = {r["name"]: r for r in self.client.get("/api/ollama/endpoints").json()}
        self.assertEqual(rader["annan-whisper"]["typ"], "whisper")

    def test_uppdatering_utan_typ_behaller_typen(self):
        self._whisper()
        self.client.post(
            "/api/ollama/endpoints",
            json={"name": "dator3-whisper", "url": "http://whisper.test:9001"},
        )
        rad = {r["name"]: r for r in self.client.get("/api/ollama/endpoints").json()}
        self.assertEqual(rad["dator3-whisper"]["typ"], "whisper")
        self.assertEqual(self.client.get("/api/ollama/active").json()["name"], "tervo2")

    def test_aktiv_whisper_med_syskon_gar_inte_att_ta_bort(self):
        self._whisper()
        self._whisper("annan-whisper", "http://annan.test:9000")
        self.assertEqual(
            self.client.delete("/api/ollama/endpoints/dator3-whisper").status_code, 409
        )
        self.assertEqual(
            self.client.delete("/api/ollama/endpoints/annan-whisper").status_code, 200
        )

    def test_ensam_whisper_gar_att_ta_bort_och_ger_503(self):
        self._whisper()
        svar = self.client.delete("/api/ollama/endpoints/dator3-whisper")
        self.assertEqual(svar.status_code, 200)
        self.assertEqual(self.client.get("/api/ollama/active/whisper").status_code, 503)
        self.assertEqual(self.client.get("/api/ollama/active").json()["name"], "tervo2")

    def test_ensam_ollama_gar_inte_att_ta_bort(self):
        # Seeden tervo2 är den enda ollama-raden
        self.assertEqual(self.client.delete("/api/ollama/endpoints/tervo2").status_code, 409)
        self.assertEqual(self.client.get("/api/ollama/active").status_code, 200)

    def test_probe_hoppar_over_andra_typer(self):
        self._whisper()
        sonderade = []

        def falsk_probe(url, timeout=None):
            sonderade.append(url)
            return {"up": True, "models": [], "laddade": [], "version": None}

        with patch.object(ollama, "probe", side_effect=falsk_probe):
            rader = {r["name"]: r for r in
                     self.client.get("/api/ollama/endpoints?probe=1").json()}
        self.assertEqual(sonderade, ["http://192.168.1.2:11434"])
        self.assertNotIn("up", rader["dator3-whisper"])
        self.assertTrue(rader["tervo2"]["up"])


class VardRouteTest(_VaxlarTest):
    """Anspråk per värd, via routerna."""

    def setUp(self):
        super().setUp()
        self.client.post("/api/ollama/endpoints", json={
            "name": "dator3", "url": "http://dator3.test:11434",
        })
        self.client.post("/api/ollama/endpoints", json={
            "name": "dator3-whisper", "url": "http://dator3.test:9000",
            "typ": "whisper", "vard": "dator3",
        })

    def _ta(self, endpoint, agare, **extra):
        return self.client.post(
            f"/api/ollama/endpoints/{endpoint}/claim", json={"agare": agare, **extra}
        )

    def test_vard_ar_namnet_som_default(self):
        rader = {r["name"]: r for r in self.client.get("/api/ollama/endpoints").json()}
        self.assertEqual(rader["tervo2"]["vard"], "tervo2")
        self.assertEqual(rader["dator3"]["vard"], "dator3")
        self.assertEqual(rader["dator3-whisper"]["vard"], "dator3")

    def test_whisper_ansprak_ger_409_via_ollama_pa_samma_vard(self):
        self.assertEqual(self._ta("dator3-whisper", "kyrkomotet").status_code, 200)
        krock = self._ta("dator3", "seriedatabas")
        self.assertEqual(krock.status_code, 409)
        self.assertIn("kyrkomotet", krock.json()["detail"])
        self.assertIn("dator3", krock.json()["detail"])

    def test_ansprak_syns_via_bada_endpoints(self):
        self._ta("dator3", "seriedatabas", notis="8000 sidor")
        via_whisper = self.client.get("/api/ollama/endpoints/dator3-whisper/claim").json()
        self.assertEqual(via_whisper["vard"], "dator3")
        self.assertEqual(via_whisper["ansprak"]["agare"], "seriedatabas")
        rader = {r["name"]: r for r in self.client.get("/api/ollama/endpoints").json()}
        self.assertEqual(rader["dator3-whisper"]["ansprak"]["agare"], "seriedatabas")
        self.assertIsNone(rader["tervo2"]["ansprak"])

    def test_slapp_via_ena_endpointen_slapper_for_bada(self):
        self._ta("dator3-whisper", "kyrkomotet")
        slappt = self.client.delete("/api/ollama/endpoints/dator3/claim")
        self.assertTrue(slappt.json()["slapptes"])
        self.assertIsNone(
            self.client.get("/api/ollama/endpoints/dator3-whisper/claim").json()["ansprak"]
        )

    def test_fel_agare_far_inte_slappa_via_annan_endpoint(self):
        self._ta("dator3-whisper", "kyrkomotet")
        svar = self.client.delete("/api/ollama/endpoints/dator3/claim?agare=annan")
        self.assertEqual(svar.status_code, 409)

    def test_olika_vardar_krockar_inte(self):
        self._ta("dator3", "seriedatabas")
        self.assertEqual(self._ta("tervo2", "annan-session").status_code, 200)

    def test_uppdatering_utan_vard_behaller_varden(self):
        self.client.post("/api/ollama/endpoints", json={
            "name": "dator3-whisper", "url": "http://dator3.test:9001",
        })
        rader = {r["name"]: r for r in self.client.get("/api/ollama/endpoints").json()}
        self.assertEqual(rader["dator3-whisper"]["vard"], "dator3")

    def test_ogiltig_vard_avvisas(self):
        svar = self.client.post("/api/ollama/endpoints", json={
            "name": "x", "url": "http://x.test", "vard": "Inte Giltig",
        })
        self.assertEqual(svar.status_code, 400)


class VardMigreringTest(unittest.TestCase):
    """Anspråk på endpointraden i en gammal databas flyttar till värden."""

    def test_levande_ansprak_overlever_flytten(self):
        with tempfile.TemporaryDirectory() as tmp:
            original = db.DB_PATH
            db.DB_PATH = Path(tmp) / "gammal.db"
            try:
                till = (datetime.now(timezone.utc) + timedelta(minutes=30)).isoformat()
                with db.get_conn() as conn:
                    conn.execute(
                        "CREATE TABLE ollama_endpoints (id INTEGER PRIMARY KEY,"
                        " name TEXT UNIQUE NOT NULL, url TEXT NOT NULL, description TEXT,"
                        " is_active INTEGER NOT NULL DEFAULT 0, claimed_by TEXT,"
                        " claimed_until TEXT, claim_note TEXT, created_at TEXT NOT NULL,"
                        " updated_at TEXT NOT NULL)"
                    )
                    conn.execute(
                        "INSERT INTO ollama_endpoints VALUES (1, 'rasmus-dator3',"
                        " 'http://d3:11434', NULL, 1, 'seriedatabas', ?, 'sidor', 'x', 'x')",
                        (till,),
                    )
                db.init_db()
                db.init_db()
                ansprak = ollama.las_ansprak("rasmus-dator3")
                aktiv = ollama.get_active()
            finally:
                db.DB_PATH = original
        self.assertEqual(ansprak["agare"], "seriedatabas")
        self.assertEqual(ansprak["notis"], "sidor")
        self.assertEqual(aktiv["vard"], "rasmus-dator3")
        self.assertEqual(aktiv["typ"], "ollama")


if __name__ == "__main__":
    unittest.main()
