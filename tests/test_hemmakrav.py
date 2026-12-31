"""Laptopen får bara lån när den är hemma, laddar och inte är i vänteläge.

Proven går via routerna. tailscale och ssh är utbytta, allt annat är portalens egen kod.
"""

import subprocess
import unittest
from unittest.mock import patch

from app import datorer, hemmakrav
from tests import test_val
from tests.test_val import D3, UB

LT = "rasmus-laptop3"
HEMMA = "pong from rasmus-laptop3 (100.100.2.69) via 192.168.1.72:41641 in 3ms\n"
RELA = "pong from rasmus-laptop3 (100.100.2.69) via DERP(hel) in 40ms\n"


class HemmakravTest(unittest.TestCase):
    ping = HEMMA
    strom, vila, extra = 1, 507, ""

    tearDown = test_val.ValTest.tearDown
    _brytare = test_val.ValTest._brytare
    _put = test_val.ValTest._put
    _lan = test_val.ValTest._lan
    _sql = test_val.ValTest._sql
    _lanen = test_val.ValTest._lanen
    _vantat = test_val.ValTest._vantat

    def setUp(self):
        self.fragor, self.klocka = [], 1000.0
        hemmakrav.glom()
        self.addCleanup(hemmakrav.glom)
        for koppling in (
            patch.object(datorer, "URKOPPLADE", set()),
            patch.object(hemmakrav.subprocess, "run", self._kor),
            patch.object(hemmakrav, "_i_bakgrunden", lambda fn, *a: fn(*a)),
            patch.object(hemmakrav.time, "monotonic", lambda: self.klocka),
        ):
            koppling.start()
            self.addCleanup(koppling.stop)
        self.inkopplad = True
        test_val.ValTest.setUp(self)
        datorer_ = patch.object(datorer, "URKOPPLADE", set())
        datorer_.start()
        self.addCleanup(datorer_.stop)
        with test_val.db.get_conn() as conn:
            datorer.init_schema(conn)
        self._brytare(LT, True)

    def _kor(self, kommando, **k):
        self.fragor.append(kommando[0])
        if kommando[0] == "tailscale":
            return subprocess.CompletedProcess(kommando, 0, self.ping, "")
        ut = f"strom={self.strom}\nvila={self.vila}\n{self.extra}"
        return subprocess.CompletedProcess(kommando, 0, ut.encode(), b"")

    def _laptop(self, uuid="jobb-aaaa", **k):
        return self._lan(uuid, kan=[LT], **k)

    def _kort(self):
        svar = self.client.get("/api/datorkraft/datorer")
        self.assertEqual(svar.status_code, 200, svar.text)
        return {d["namn"]: d for d in svar.json()}

    def test_alla_krav_uppfyllda_ger_lan(self):
        svar = self._laptop()
        self.assertEqual((svar["beviljat"], svar["dator"]), (True, LT))
        self.assertIsNone(self._kort()[LT]["lan"]["hoppas_over"])

    def _nekas(self, skal):
        svar = self._laptop()
        self.assertFalse(svar["beviljat"])
        self.assertEqual(svar["vantar_pa"], f"{LT}: {skal}")
        self.assertEqual(self._kort()[LT]["lan"]["hoppas_over"], skal)
        self.assertEqual(self._lanen(), {})

    def test_over_rela(self):
        self.ping = RELA
        self._nekas("den är inte hemma")
        self.assertNotIn("ssh", self.fragor)

    def test_annan_adress_an_hemnatet(self):
        self.ping = HEMMA.replace("192.168.1.72", "81.2.3.4")
        self._nekas("den är inte hemma")

    def test_svarar_inte(self):
        self.ping = ""
        self._nekas("den svarar inte")

    def test_utan_laddare(self):
        self.strom = 0
        self._nekas("laddaren är inte i")

    def test_i_vantelage(self):
        self.vila = 506
        self._nekas("den är i vänteläge")

    def test_upplast_dator_ger_lan(self):
        # Så svarar en upplåst laptop som används. Frågan får inte ens titta på lås.
        self.extra = "session=1 las=1 minuter=-1\n"
        self.assertTrue(self._laptop()["beviljat"])
        self.assertIsNone(self._kort()[LT]["lan"]["hoppas_over"])
        for ord_ in ("WTS", "LogonUI", "explorer"):
            self.assertNotIn(ord_, hemmakrav.PS)

    def test_olasligt_svar(self):
        self.strom = ""
        self.vila = ""
        self._nekas("det går inte att se hur den mår")

    def test_ssh_som_hanger(self):
        def hang(kommando, **k):
            if kommando[0] == "ssh":
                raise subprocess.TimeoutExpired(kommando, 20)
            return self._kor(kommando, **k)
        with patch.object(hemmakrav.subprocess, "run", hang):
            self._nekas("den svarar inte")

    def test_hoppas_over_och_jobbet_gar_till_en_annan(self):
        self.strom = 0
        svar = self._lan("jobb-aaaa", kan=[LT, UB])
        self.assertEqual(svar["dator"], UB)

    def test_nar_dator3_ar_upptagen_valjs_laptopen_fore_ubuntu(self):
        self._lan("fyll-aaaa", karnor=6, kan=[D3])
        self.assertEqual(self._lan("jobb-bbbb", kan=[D3, LT, UB])["dator"], LT)

    def test_brutet_krav_tar_tillbaka_ett_lan_som_inte_borjat(self):
        self.assertTrue(self._laptop()["beviljat"])
        self.strom, self.klocka = 0, self.klocka + hemmakrav.JA_SEKUNDER
        self.assertFalse(self._laptop()["beviljat"])
        self.assertEqual(self._lanen(), {})

    def test_brutet_krav_under_jobbet_flyttar_jobbet(self):
        self._laptop()
        self._put("jobb-aaaa", kan=[LT, UB], lage="kor", dator=LT)
        self.strom, self.klocka = 0, self.klocka + hemmakrav.JA_SEKUNDER
        # Klienten har avbrutit och ställt jobbet i kön igen.
        self.assertEqual(self._lan("jobb-aaaa", kan=[LT, UB], utom=[LT])["dator"], UB)
        self.assertEqual(self._lanen(), {"jobb-aaaa": UB})

    def test_aldre_jobb_far_ingen_plats_sparad_pa_en_overhoppad(self):
        self.strom = 0
        self._lan("fyll-aaaa", karnor=4, kan=[D3])
        self.assertFalse(self._lan("aldre-aaaa", kan=[D3, LT])["beviljat"])
        self._vantat("aldre-aaaa", 600)
        # Platsen sparas på dator3, så ett yngre litet jobb får inte gå förbi.
        yngre = self._lan("yngre-bbbb", karnor=2, kan=[D3])
        self.assertIn("aldre-aaaa står före i kön", yngre["vantar_pa"])

    def test_fragar_inte_oftare_an_svaret_galler(self):
        for _ in range(5):
            self._laptop()
        self.assertEqual(self.fragor, ["tailscale", "ssh"])
        self.klocka += hemmakrav.JA_SEKUNDER
        self._laptop()
        self.assertEqual(len(self.fragor), 4)

    def test_ett_nej_haller_langre_an_vilotiden(self):
        self.strom = 0
        self._laptop()
        self.klocka += 180
        self._laptop()
        self.assertEqual(len(self.fragor), 2)
        self.assertGreater(hemmakrav.NEJ_SEKUNDER, 180)

    def test_fragar_inte_nar_brytaren_ar_av(self):
        self._brytare(LT, False)
        self._lan("jobb-aaaa", kan=[LT, UB])
        self.assertIsNone(self._kort()[LT]["lan"]["hoppas_over"])
        self.assertEqual(self.fragor, [])

    def test_fragar_inte_for_ett_jobb_som_inte_kan_kora_dar(self):
        # Grafikjobb tar laptopen aldrig, så den frågas inte för dem.
        self._lan("jobb-aaaa", kan=[D3, LT], gpu=True)
        self.assertEqual(self.fragor, [])

    def test_innan_forsta_svaret_hoppas_den_over(self):
        with patch.object(hemmakrav, "_i_bakgrunden", lambda fn, *a: None):
            self._nekas("portalen kontrollerar den")

    def test_inkopplad_i_registret(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location("ny_datorer", datorer.__file__)
        ny = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(ny)
        self.assertNotIn(LT, ny.URKOPPLADE)

    def test_bara_processorjobb_och_ingen_ssh_fran_sidan(self):
        kort = self._kort()[LT]
        self.assertFalse(kort["har_lage"])
        self.assertEqual(kort["lan"]["tak"], {"karnor": 6, "minne_gb": 10, "grafikminne_mb": 0})
