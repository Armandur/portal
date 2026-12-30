import json
import unittest

from tests.gamla_scenario import FIL, kor


class GamlaAdresserTest(unittest.TestCase):
    """Klienter som kör nu ska inte märka något. Facit kommer från main."""

    def test_samma_svar_som_fore_datorkraft(self):
        fore = json.loads(FIL.read_text(encoding="utf-8"))
        # Det enda avsedda undantaget: reservdatorn ubuntu-ai har ingen
        # brytare. Förr fick den dator3:s läge. Ingen klient läser värdet
        # under en reservkörning.
        styr = next(r for r in fore if r[0] == "PUT /api/modelljobb/jobb-0003")[2]["styr"]
        self.assertTrue(styr["brytare_pa"])
        styr["brytare_pa"] = False
        nu = json.loads(json.dumps(kor()))
        self.assertEqual([r[0] for r in nu], [r[0] for r in fore])
        for gammalt, nytt in zip(fore, nu):
            with self.subTest(gammalt[0]):
                self.assertEqual(nytt, gammalt)


if __name__ == "__main__":
    unittest.main()
