import argparse
import base64
import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from importlib.machinery import SourceFileLoader
from pathlib import Path
from unittest.mock import patch


def _load_cli():
    path = Path(__file__).parents[1] / "cli" / "svc"
    loader = SourceFileLoader("svc_cli_beslut_test", str(path))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


svc = _load_cli()


def _lage(skickad=None, stangd=None):
    return {"skickad_at": skickad, "closed_at": stangd}


class BildTest(unittest.TestCase):
    def setUp(self):
        katalog = tempfile.TemporaryDirectory()
        self.addCleanup(katalog.cleanup)
        self.katalog = Path(katalog.name)
        self.fil = self.katalog / "vy.beslut.json"
        self.bild = b'<svg xmlns="http://www.w3.org/2000/svg"/>'
        (self.katalog / "vy.svg").write_bytes(self.bild)
        self.args = argparse.Namespace(slug="vy", file=self.fil, task=None, project=None)

    def _skriv_definition(self, bild):
        self.fil.write_text(json.dumps({"titel": "Vy", "beslut": [{
            "id": "1", "titel": "Kort", "alternativ": [
                {"id": "a", "text": "A", "bild": bild, "rekommenderat": True},
                {"id": "b", "text": "B"},
            ],
        }]}), encoding="utf-8")

    def test_create_och_update_skickar_bilden_relativt_definitionen(self):
        self._skriv_definition("vy.svg")
        svar = {"slug": "vy", "summary": {"total": 1}, "beslut": [], "url": "/beslut/vy"}
        with patch.object(svc, "_request", return_value=svar) as request, contextlib.redirect_stdout(io.StringIO()):
            svc.cmd_beslut_create(self.args)
            svc.cmd_beslut_update(self.args)
        self.assertEqual([anrop.args[:2] for anrop in request.call_args_list], [
            ("POST", "/api/beslut"), ("PATCH", "/api/beslut/vy"),
        ])
        for anrop in request.call_args_list:
            bild = anrop.args[2]["definition"]["beslut"][0]["alternativ"][0]["bild"]
            self.assertEqual(bild["format"], "svg")
            self.assertEqual(base64.b64decode(bild["data"]), self.bild)

    def test_ogiltiga_bildfiler_avbryter_fore_http(self):
        with (self.katalog / "stor.png").open("wb") as fil:
            fil.truncate(5 * 1024 * 1024 + 1)
        for fil in ("saknas.png", "vy.txt", "https://example.invalid/vy.svg", "stor.png"):
            with self.subTest(fil=fil):
                self._skriv_definition(fil)
                with patch.object(svc, "_request") as request, self.assertRaises(SystemExit) as fel:
                    svc.cmd_beslut_update(self.args)
                self.assertIn("kort 1, alternativ a", str(fel.exception))
                request.assert_not_called()

    def test_update_skickar_aterlast_bildlank_till_portalen(self):
        lank = "/api/beslut/vy/bilder/" + "0" * 64
        self._skriv_definition(lank)
        svar = {"slug": "vy", "summary": {"total": 1}, "beslut": [], "url": "/beslut/vy"}
        with patch.object(svc, "_request", return_value=svar) as request, contextlib.redirect_stdout(io.StringIO()):
            svc.cmd_beslut_update(self.args)
        metod, path, body = request.call_args.args
        self.assertEqual((metod, path), ("PATCH", "/api/beslut/vy"))
        self.assertEqual(body["definition"]["beslut"][0]["alternativ"][0]["bild"], lank)


class VantaTest(unittest.TestCase):
    """`svc beslut vanta` ska avslutas på ett nytt tryck och tåla en portal
    som startas om under tiden."""

    def _kor(self, svar, timeout=0):
        args = argparse.Namespace(slug="vy", namn="Claude", timeout=timeout, intervall=0)
        ut = io.StringIO()
        with patch.object(svc, "_lyssna", side_effect=svar) as lyssna, \
                patch.object(svc, "cmd_beslut_svar") as visa, \
                patch.object(svc.time, "sleep"), contextlib.redirect_stdout(ut):
            svc.cmd_beslut_vanta(args)
        return lyssna, visa, ut.getvalue()

    def test_nytt_tryck_avslutar_och_visar_svaren(self):
        # Ett tryck före väntan räknas inte, och en nere portal avbryter inte.
        lyssna, visa, ut = self._kor([_lage("t1"), None, _lage("t1"), _lage("t2")])
        self.assertEqual(lyssna.call_count, 4)
        visa.assert_called_once()
        self.assertIn("Rasmus tryckte", ut)

    def test_stangd_vy_avslutar_utan_svar(self):
        _, visa, ut = self._kor([_lage(), _lage(stangd="nu")])
        visa.assert_not_called()
        self.assertIn("stängd", ut)

    def test_timeout_ger_egen_kod(self):
        with patch.object(svc.time, "monotonic", side_effect=[0, 0, 120]):
            with self.assertRaises(SystemExit) as ctx:
                self._kor([_lage(), _lage()], timeout=1)
        self.assertEqual(ctx.exception.code, 3)


if __name__ == "__main__":
    unittest.main()
