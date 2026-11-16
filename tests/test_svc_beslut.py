import argparse
import contextlib
import importlib.util
import io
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
