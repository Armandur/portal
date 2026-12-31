"""Portalens val av dator. Proven går via routerna, med ubuntu-ai inkopplad."""

import tempfile
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import config, datorer, egenlast, lan, modelljobb, ollama
from app import database as db
from app.main import app

D3 = "rasmus-dator3"
UB = "ubuntu-ai"


class ValTest(unittest.TestCase):
    inkopplad = True

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.original = (db.DB_PATH, config.MODELLJOBB_DIR)
        db.DB_PATH = Path(self.tmp.name) / "portal.db"
        config.MODELLJOBB_DIR = Path(self.tmp.name) / "modelljobb"
        db.init_db()
        ollama.ensure_seed()
        koppla = patch.object(datorer, "URKOPPLADE", {"rasmus-laptop3"} if self.inkopplad else {UB, "rasmus-laptop3"})
        koppla.start()
        self.addCleanup(koppla.stop)
        # Proven får inte bero på hur belastad datorn är som kör dem.
        lugn = patch.object(egenlast, "las", lambda: (0.0, 64.0))
        lugn.start()
        self.addCleanup(lugn.stop)
        modelljobb.init_schema()
        self.client = TestClient(app)
        self._brytare(D3, True)
        if self.inkopplad:
            self._brytare(UB, True)

    def tearDown(self):
        self.client.close()
        db.DB_PATH, config.MODELLJOBB_DIR = self.original
        self.tmp.cleanup()

    def _brytare(self, dator, pa, avbryt=False):
        svar = self.client.put("/api/fjarrjobb/brytare",
                               json={"pa": pa, "dator": dator,
                                     "pagaende": "avbryt" if avbryt else "klart"})
        self.assertEqual(svar.status_code, 200, svar.text)

    def _put(self, uuid, lage="vantar", kan=(D3, UB), karnor=3, klar=False, dator=D3,
             gpu=False, minne=None, **val):
        val = {"kan": list(kan), "miljo": "webb", "data": "hemma", "sort": "svit", **val}
        svar = self.client.put(f"/api/modelljobb/{uuid}", json={
            "beskrivning": uuid, "agare": uuid, "klar": klar,
            "fjarr": {"dator": dator, "lage": lage, "kraver_gpu": gpu,
                      "behov": {"karnor": karnor, "minne_gb": minne}, "val": val}})
        self.assertEqual(svar.status_code, 200, svar.text)
        return svar.json()

    def _lan(self, uuid, **k):
        return self._put(uuid, **k)["styr"]["lan"]

    def _gammal(self, uuid, karnor=None, lage="vantar"):
        data = {"beskrivning": uuid, "fjarr": {"dator": D3, "lage": lage}}
        if karnor:
            data["fjarr"]["behov"] = {"karnor": karnor}
        return self.client.put(f"/api/modelljobb/{uuid}", json=data).json()

    def _sql(self, sql, *arg):
        with db.get_conn() as conn:
            return [dict(r) for r in conn.execute(sql, arg).fetchall()]

    def _lanen(self):
        return {r["uuid"]: r["dator"] for r in self._sql("SELECT uuid, dator FROM lan")}

    def _vantat(self, uuid, sekunder):
        self._sql("UPDATE modelljobb SET vantat_fran = ? WHERE uuid = ?", time.time() - sekunder, uuid)

    # --- valet ---

    def test_tva_jobb_hamnar_pa_var_sin_dator(self):
        a = self._lan("jobb-aaaa", karnor=4)
        b = self._lan("jobb-bbbb")
        self.assertEqual((a["dator"], b["dator"]), (D3, UB))
        self.assertIn("ledig nu", self._put("jobb-aaaa", karnor=4)["fjarr"]["skal"])
        self.assertEqual(self._lanen(), {"jobb-aaaa": D3, "jobb-bbbb": UB})

    def test_ledig_dator3_tar_tva_sviter(self):
        a, b = self._put("jobb-aaaa"), self._put("jobb-bbbb")
        self.assertEqual((a["fjarr"]["dator"], b["fjarr"]["dator"]), (D3, D3))
        self.assertIn("snabbast enligt registret", a["fjarr"]["skal"])

    def test_skalet_star_kvar_nar_jobbet_kor_och_ar_klart(self):
        self._put("jobb-aaaa")
        for lage in ("vantar", "kor", "klart"):
            jobb = self._put("jobb-aaaa", lage=lage, klar=lage == "klart")
            self.assertIn("rasmus-dator3: ledig", jobb["fjarr"]["skal"], lage)

    def test_skalet_star_kvar_nar_klienten_nasta_gang_namner_en_annan_dator(self):
        self._lan("jobb-aaaa", onskad=UB)
        self.assertIn("ubuntu-ai: ledig", self._put("jobb-aaaa", dator=D3)["fjarr"]["skal"])
        self.assertIn("ubuntu-ai: ledig", self._put("jobb-aaaa", dator=UB, lage="kor")["fjarr"]["skal"])
        self.assertIsNone(self._put("jobb-aaaa", utom=[D3, UB])["fjarr"]["skal"])

    def test_samtidiga_fragor_gar_aldrig_over_nagot_tak(self):
        uuid = [f"jobb-{i:04d}" for i in range(12)]
        for u in uuid:
            self._put(u, utom=[D3, UB])
        with ThreadPoolExecutor(12) as pool:
            svar = list(pool.map(self._lan, uuid))
        self.assertEqual(sorted(s["dator"] for s in svar if s["beviljat"]), [D3, D3, UB])

    def test_samma_jobb_far_aldrig_tva_lan(self):
        self._put("jobb-aaaa", utom=[D3, UB])
        with ThreadPoolExecutor(8) as pool:
            svar = list(pool.map(lambda _: self._lan("jobb-aaaa"), range(8)))
        self.assertEqual({s["dator"] for s in svar}, {D3})
        self.assertEqual(self._lanen(), {"jobb-aaaa": D3})

    def test_brytaren_av_pa_den_ena(self):
        self._brytare(D3, False)
        jobb = self._put("jobb-aaaa")
        self.assertEqual(jobb["styr"]["lan"]["dator"], UB)
        self.assertEqual((jobb["fjarr"]["dator"], jobb["styr"]["brytare_pa"]), (UB, True))
        self._brytare(UB, False)
        svar = self._put("jobb-bbbb")
        self.assertFalse(svar["styr"]["lan"]["beviljat"])
        self.assertFalse(svar["styr"]["brytare_pa"])
        self.assertIsNone(svar["styr"]["lan"]["nekad"])
        self.assertIn("avslagen", svar["styr"]["lan"]["vantar_pa"])

    def test_data_som_inte_far_finnas_dar(self):
        self._sql("UPDATE datorer SET data = '[\"oppet\"]' WHERE namn = ?", UB)
        self._brytare(D3, False)
        hemma = self._lan("jobb-aaaa")
        self.assertEqual((hemma["beviljat"], hemma["kan"]), (False, []))
        self.assertTrue(self._lan("jobb-bbbb", data="oppet")["beviljat"])
        nekad = self._lan("jobb-cccc", kan=[UB])["nekad"]
        self.assertIn("hemma-data får inte skickas till ubuntu-ai", nekad)

    def test_miljo_som_saknas(self):
        self.assertIn("miljön finns-inte finns inte",
                      self._lan("jobb-aaaa", kan=[D3], miljo="finns-inte")["nekad"])
        self.assertEqual(self._lan("jobb-bbbb", miljo="finns-inte")["dator"], UB)

    def test_grafikjobb_gar_aldrig_till_ubuntu(self):
        self._brytare(D3, False)
        svar = self._lan("jobb-aaaa", gpu=True)
        self.assertFalse(svar["beviljat"])
        self.assertIn("inga grafikjobb", self._lan("jobb-bbbb", gpu=True, kan=[UB])["nekad"])

    def test_for_stort_behov(self):
        self.assertEqual(self._lan("jobb-aaaa", karnor=5)["kan"], [D3])
        self.assertIn("ubuntu-ai lånar ut högst 3", self._lan("jobb-bbbb", karnor=5, kan=[UB])["nekad"])
        self.assertIsNotNone(self._lan("jobb-cccc", karnor=7)["nekad"])

    def test_onskad_dator(self):
        self.assertEqual(self._lan("jobb-aaaa", onskad=UB)["dator"], UB)
        self.assertFalse(self._lan("jobb-bbbb", onskad=UB)["beviljat"])

    # --- datorn nekar eller tystnar ---

    def test_nekat_jobb_flyttar_och_har_bara_ett_lan(self):
        self.assertEqual(self._lan("jobb-aaaa")["dator"], D3)
        self.assertEqual(self._lan("jobb-aaaa", utom=[D3])["dator"], UB)
        self.assertEqual(self._lanen(), {"jobb-aaaa": UB})

    def test_dator_som_tystnar_efter_valet(self):
        self.assertEqual(self._lan("jobb-aaaa")["dator"], D3)
        self._sql("UPDATE lan SET utgar = ?", time.time() - 1)
        self.assertEqual(self._lan("jobb-aaaa", utom=[D3])["dator"], UB)
        self.assertEqual(self._lanen(), {"jobb-aaaa": UB})

    def test_beviljat_jobb_byter_inte_dator_av_sig_sjalvt(self):
        self.assertEqual(self._lan("jobb-aaaa", onskad=UB)["dator"], UB)
        self.assertEqual(self._lan("jobb-aaaa")["dator"], UB)

    def test_avbryt_vid_avstangning_tar_bara_den_datorns_jobb(self):
        for uuid, dator in (("jobb-aaaa", D3), ("jobb-bbbb", UB)):
            self._put(uuid, onskad=dator)
            self._put(uuid, onskad=dator, lage="kor", dator=dator)
        self._brytare(UB, False, avbryt=True)
        self.assertFalse(self._put("jobb-aaaa", lage="kor")["styr"]["avbryt"])
        self.assertTrue(self._put("jobb-bbbb", lage="kor", dator=UB)["styr"]["avbryt"])

    # --- turordningen ---

    def test_lange_vantande_jobb_sparar_plats_pa_en_av_datorerna(self):
        self._lan("fyll-d3aa", karnor=4, kan=[D3])
        self._lan("fyll-ubaa", karnor=2, kan=[UB], minne=1)
        self.assertFalse(self._lan("stort-jobb")["beviljat"])
        self._vantat("stort-jobb", lan.FORBIGANG_SEKUNDER + 1)
        litet = self._lan("litet-d3aa", karnor=1, kan=[D3])
        self.assertFalse(litet["beviljat"])
        self.assertIn("stort-jobb står före i kön", litet["vantar_pa"])
        # Den andra datorn är inte sparad.
        self.assertTrue(self._lan("litet-ubaa", karnor=1, kan=[UB], minne=1)["beviljat"])

    def test_nyss_stort_jobb_far_passeras(self):
        self._lan("fyll-d3aa", karnor=4, kan=[D3])
        self._lan("fyll-ubaa", karnor=2, kan=[UB])
        self._lan("stort-jobb")
        self.assertTrue(self._lan("litet-d3aa", karnor=1, kan=[D3])["beviljat"])

    def test_aldre_jobb_som_far_plats_gar_fore(self):
        self._brytare(D3, False)
        self._lan("forsta-aaa", kan=[D3])
        self._brytare(D3, True)
        andra = self._lan("andra-bbbb", karnor=4, kan=[D3])
        self.assertFalse(andra["beviljat"])
        self.assertIn("forsta-aaa står före i kön", andra["vantar_pa"])
        self.assertEqual(self._lan("forsta-aaa", kan=[D3])["dator"], D3)

    # --- historiken ---

    def test_kortast_tidigare_korning_vinner(self):
        for uuid, dator, sekunder in (("hist-d3aa", D3, 200), ("hist-ubaa", UB, 50)):
            self.assertEqual(self._lan(uuid, onskad=dator)["dator"], dator)
            self._sql("UPDATE lan SET beviljat = ? WHERE uuid = ?", time.time() - sekunder, uuid)
            self._put(uuid, onskad=dator, lage="klart", klar=True, dator=dator)
        svar = self._put("jobb-aaaa")
        self.assertEqual(svar["styr"]["lan"]["dator"], UB)
        self.assertIn("kortast tidigare körtid", svar["fjarr"]["skal"])
        self.assertEqual(self._lan("annan-sort", sort="annat")["dator"], D3)

    def _historik(self, sort, dator, sekunder):
        self._sql("INSERT INTO kortid (sort, dator, sekunder, slut) VALUES (?, ?, ?, ?)",
                  sort, dator, sekunder, time.time())

    def test_vantar_hellre_pa_den_snabba_datorn(self):
        self._historik("svit", D3, 100)
        self._historik("svit", UB, 300)
        self._lan("fyll-d3aa", karnor=6, kan=[D3])
        svar = self._lan("jobb-aaaa")
        self.assertEqual((svar["beviljat"], svar["dator"]), (False, None))
        self.assertIn("rasmus-dator3 väntas bli ledig", svar["vantar_pa"])
        # Har jobbet framför dragit över sin tid går det inte att lita på.
        self._sql("UPDATE lan SET beviljat = ? WHERE uuid = 'fyll-d3aa'", time.time() - 101)
        self.assertEqual(self._lan("jobb-aaaa")["dator"], UB)

    def test_vantar_inte_nar_det_inte_lonar_sig(self):
        self._historik("svit", D3, 200)
        self._historik("svit", UB, 300)
        self._lan("fyll-d3aa", karnor=6, kan=[D3])
        self.assertEqual(self._lan("jobb-aaaa")["dator"], UB)

    # --- gamla klienter ---

    def test_gammal_klient_far_samma_svar_som_forr(self):
        svar = self._gammal("gammal-aaa", karnor=3)
        self.assertEqual(svar["fjarr"]["dator"], D3)
        self.assertNotIn("dator", svar["styr"]["lan"])
        self.assertNotIn("val", svar["fjarr"])

    def test_gammal_och_ny_delar_pa_dator3(self):
        self._gammal("gammal-aaa", karnor=4)
        self.assertEqual(self._lan("jobb-nytt")["dator"], UB)

    def test_klient_utan_behov_tar_hela_dator3_men_inte_ubuntu(self):
        self._gammal("urgammal-a", lage="kor")
        self.assertEqual(self._lan("jobb-nytt")["dator"], UB)


class UrkopplatTest(ValTest.__bases__[0]):
    """Så ser det ut i grenen: ubuntu-ai är inte inkopplad."""

    inkopplad = False
    setUp, tearDown = ValTest.setUp, ValTest.tearDown
    _brytare, _put, _lan = ValTest._brytare, ValTest._put, ValTest._lan

    def test_ubuntu_far_inga_jobb_och_har_ingen_brytare(self):
        self.assertEqual([d["namn"] for d in datorer.lista()], [D3, "tervo2"])
        self.assertEqual(self._lan("jobb-aaaa")["dator"], D3)
        self.assertEqual(self._lan("jobb-bbbb", karnor=4)["kan"], [D3])
        svar = self.client.put("/api/fjarrjobb/brytare", json={"pa": True, "dator": UB})
        self.assertGreaterEqual(svar.status_code, 400)


if __name__ == "__main__":
    unittest.main()
