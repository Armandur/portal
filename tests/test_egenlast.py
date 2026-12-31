"""Ubuntu-ai får inga lån när portalens egen dator har för mycket att göra."""

from unittest.mock import patch

from app import egenlast
from tests import test_val
from tests.test_val import D3, UB


class EgenlastTest(test_val.ValTest):
    last, fritt = 1.0, 20.0

    def setUp(self):
        super().setUp()
        lasning = patch.object(egenlast, "las", lambda: (self.last, self.fritt))
        lasning.start()
        self.addCleanup(lasning.stop)

    def test_belastad_dator_far_inget_lan_och_texten_sager_varfor(self):
        self.last = 23.4
        svar = self._lan("jobb-aaaa", kan=[UB])
        self.assertFalse(svar["beviljat"])
        self.assertEqual(svar["vantar_pa"], "ubuntu-ai: belastningen är 23, jobb startar inte över 10")
        # Den står kvar bland dem jobbet väntar på, annars kör klienten utan kö.
        self.assertEqual(svar["kan"], [UB])

    def test_strax_over_gransen_skrivs_med_decimal(self):
        self.last = 10.3
        self.assertIn("är 10,3,", self._lan("jobb-aaaa", kan=[UB])["vantar_pa"])

    def test_for_lite_minne(self):
        self.fritt = 9.0
        svar = self._lan("jobb-aaaa", kan=[UB], minne=4)
        self.assertFalse(svar["beviljat"])
        self.assertIn("9 GB ledigt minne, jobbet behöver 4 och 8 GB", svar["vantar_pa"])
        self.assertTrue(self._lan("litet-aaaa", kan=[UB], minne=1)["beviljat"])

    def test_texten_om_belastningen_star_forst(self):
        self._lan("fyll-d3aa", karnor=6, kan=[D3])
        self.last = 23
        self.assertTrue(self._lan("jobb-aaaa")["vantar_pa"].startswith("ubuntu-ai: belastningen"))

    def test_ledigt_lan_lamnas_tillbaka_men_korande_jobb_behaller_sitt(self):
        for uuid in ("vant-aaaa", "kor-aaaaa"):
            self.assertTrue(self._lan(uuid, kan=[UB], karnor=1, minne=1)["beviljat"])
        self._put("kor-aaaaa", kan=[UB], karnor=1, minne=1, lage="kor", dator=UB)
        self.last = 23
        self.assertFalse(self._lan("vant-aaaa", kan=[UB], karnor=1, minne=1)["beviljat"])
        self._put("kor-aaaaa", kan=[UB], karnor=1, minne=1, lage="kor", dator=UB)
        self.assertEqual(self._lanen(), {"kor-aaaaa": UB})

    def test_nekat_jobb_behaller_platsen_till_dator3(self):
        self._lan("fyll-d3aa", karnor=6, kan=[D3])
        # Portalen hann ge lånet innan belastningen steg, och köraren nekade.
        self.assertEqual(self._lan("aldre-aaaa")["dator"], UB)
        self._put("aldre-aaaa", lage="kor", dator=UB)
        self.last = 23
        self.assertFalse(self._lan("aldre-aaaa", dator=UB)["beviljat"])
        self.assertFalse(self._lan("yngre-bbbb", kan=[D3])["beviljat"])
        self._lan("fyll-d3aa", karnor=6, kan=[D3], lage="klart", klar=True)
        yngre = self._lan("yngre-bbbb", karnor=4, kan=[D3])
        self.assertFalse(yngre["beviljat"])
        self.assertIn("aldre-aaaa står före i kön", yngre["vantar_pa"])
        self.assertEqual(self._lan("aldre-aaaa", utom=[UB])["dator"], D3)

    def test_aldre_jobb_far_ingen_plats_sparad_pa_belastad_dator(self):
        self.last = 23
        self._lan("fyll-d3aa", karnor=6, kan=[D3])
        self._lan("aldre-aaaa")
        self._lan("fyll-d3aa", karnor=6, kan=[D3], lage="klart", klar=True)
        self.assertFalse(self._lan("yngre-bbbb", karnor=4, kan=[D3])["beviljat"])

    def test_kortet_visar_samma_text(self):
        def kortet():
            svar = self.client.get("/api/datorkraft/datorer").json()
            lista = svar if isinstance(svar, list) else svar["datorer"]
            return {d["namn"]: d["lan"] for d in lista if d["lan"]}
        self.assertIsNone(kortet()[UB]["hinder"])
        self.last = 23
        self.assertEqual(kortet()[UB]["hinder"],
                         "ubuntu-ai: belastningen är 23, jobb startar inte över 10")
        self.assertIsNone(kortet()[D3]["hinder"])


# Bara hjälpmetoderna ärvs. ValTests egna prov körs i sin fil.
for _namn in [n for n in vars(test_val.ValTest) if n.startswith("test_")]:
    setattr(EgenlastTest, _namn, None)
