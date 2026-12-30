"""Går igenom alla gamla adresser under /api/modelljobb, /api/ollama och
/api/fjarrjobb och återger svaren i en jämförbar form.

`tests/fixtures/gamla_adresser.json` är skriven av den här modulen mot koden
på main före Datorkraft. Kör om den bara om ett gammalt svar ska ändras:

    python -m tests.gamla_scenario > tests/fixtures/gamla_adresser.json
"""

import base64
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

from app import config, modelljobb, ollama
from app import database as db
from app.main import app

FIL = Path(__file__).parent / "fixtures" / "gamla_adresser.json"
JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64
_TID = re.compile(r"^\d{4}-\d\d-\d\dT")


def form(v):
    """Fält, texter och sanningsvärden ordagrant. Tal och tidpunkter varierar."""
    if isinstance(v, dict):
        return {k: form(x) for k, x in v.items()}
    if isinstance(v, list):
        return [form(x) for x in v]
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return "tal"
    if isinstance(v, str) and _TID.match(v):
        return "tid"
    return v


def _jobb(**over):
    return {"beskrivning": "Prov", "projekt": "p", "agare": "a1", "endpoint": "tervo2",
            "spar": [{"modell": "m", "klara": 1, "totalt": 4}], **over}


def _fjarr(dator="rasmus-dator3", lage="vantar", **over):
    return {"dator": dator, "lage": lage, "kraver_gpu": True, **over}


def _anrop():
    """(metod, adress, kropp, huvuden) i den ordning de ska köras."""
    bild = base64.b64encode(JPEG).decode()
    claim = "/api/ollama/endpoints/dator-ett/claim"
    yield "GET", "/api/ollama/active", None, None
    yield "GET", "/api/ollama/active/whisper", None, None
    yield "GET", "/api/ollama/active/x", None, None
    yield "POST", "/api/ollama/endpoints", {"name": "dator-ett", "url": "http://10.0.0.1:11434"}, None
    yield "POST", "/api/ollama/endpoints", {"name": "tal-ett", "url": "http://10.0.0.1:9010",
                                            "typ": "whisper", "vard": "dator-ett"}, None
    yield "POST", "/api/ollama/active", {"name": "dator-ett"}, None
    yield "GET", "/api/ollama/endpoints", None, None
    yield "GET", "/api/ollama/endpoints?probe=1", None, None
    yield "GET", claim, None, None
    yield "POST", claim, {"agare": "a1", "minuter": 10, "notis": "n"}, None
    yield "POST", claim, {"agare": "a2"}, None
    yield "DELETE", claim + "?agare=a2", None, None
    yield "DELETE", claim + "?agare=a1", None, None
    yield "DELETE", "/api/ollama/endpoints/dator-ett", None, None
    yield "DELETE", "/api/ollama/endpoints/tervo2", None, None
    yield "DELETE", "/api/ollama/endpoints/finns-inte", None, None
    yield "GET", "/api/fjarrjobb/brytare", None, None
    yield "PUT", "/api/fjarrjobb/brytare", {"pa": True}, None
    yield "GET", "/api/fjarrjobb/brytare", None, None
    yield "PUT", "/api/fjarrjobb/brytare", {"pa": False}, {"origin": "http://ond.example"}
    yield "GET", "/api/fjarrjobb/dator", None, None
    yield "PUT", "/api/modelljobb/jobb-0001", _jobb(), None
    yield "PUT", "/api/modelljobb/jobb-0002", _jobb(fjarr=_fjarr(logg=["rad"])), None
    yield "PUT", "/api/modelljobb/jobb-0003", _jobb(fjarr=_fjarr("ubuntu-ai", "kor")), None
    yield "PUT", "/api/modelljobb/kort", _jobb(), None
    yield "POST", "/api/modelljobb/jobb-0001/preview", {
        "spar": "m", "rubrik": "r", "indata": {"bild_base64": bild}, "svar": {"text": "s"}}, None
    yield "GET", "/api/modelljobb", None, None
    yield "GET", "/api/modelljobb/jobb-0001", None, None
    yield "GET", "/api/modelljobb/jobb-0001/preview/1/indata", None, None
    yield "POST", "/api/modelljobb/jobb-0002/avbryt", None, None
    yield "POST", "/api/modelljobb/jobb-0001/avbryt", None, None
    yield "PUT", "/api/modelljobb/jobb-0001", _jobb(klar=True), None
    yield "DELETE", "/api/modelljobb/jobb-0001", None, None
    yield "GET", "/api/modelljobb/jobb-0001", None, None


def kor() -> list:
    sonderat = {"up": True, "models": ["m"], "laddade": [], "version": "1"}
    ssh = subprocess.CompletedProcess([], 0, "100, 200, 3\nCPU=4\nMEM=1000,500\n", "")
    with tempfile.TemporaryDirectory() as tmp, \
            patch.object(db, "DB_PATH", Path(tmp) / "portal.db"), \
            patch.object(config, "MODELLJOBB_DIR", Path(tmp) / "modelljobb"), \
            patch.object(ollama, "probe", return_value=sonderat), \
            patch.object(subprocess, "run", return_value=ssh):
        db.init_db()
        ollama.ensure_seed()
        modelljobb.init_schema()
        client = TestClient(app)
        svaren = []
        for metod, adress, kropp, huvuden in _anrop():
            r = client.request(metod, adress, json=kropp, headers=huvuden)
            typ = r.headers.get("content-type", "")
            innehall = form(r.json()) if typ.startswith("application/json") else typ
            svaren.append([f"{metod} {adress}", r.status_code, innehall])
        svaren.append(["GET /api/modelljobb/klient.py",
                       client.get("/api/modelljobb/klient.py").status_code, "python"])
        client.close()
    return svaren


if __name__ == "__main__":
    json.dump(kor(), sys.stdout, ensure_ascii=False, indent=1)
