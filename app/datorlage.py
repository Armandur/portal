"""En dators läge: processor, minne och grafikkort, läst med en ssh-fråga.

Bara datorer med `ssh_alias` i registret frågas, och frågan bara läser.
tervo2 har inget alias och får därför aldrig ett ssh-anrop.
"""

import logging
import subprocess
import threading
import time

from app import datorer

logger = logging.getLogger(__name__)

# PowerShell är skal på Windows-datorerna. Bara Get- och query-kommandon.
_FRAGA = (
    "nvidia-smi --query-gpu=memory.used,memory.free,utilization.gpu"
    " --format=csv,noheader,nounits; "
    '"CPU=" + (Get-CimInstance Win32_Processor |'
    " Measure-Object -Property LoadPercentage -Average).Average; "
    "$os = Get-CimInstance Win32_OperatingSystem; "
    '"MEM=" + $os.TotalVisibleMemorySize + "," + $os.FreePhysicalMemory'
)
_SSH = ["ssh", "-n", "-T", "-o", "BatchMode=yes", "-o", "ConnectTimeout=4",
        "-o", "ConnectionAttempts=1"]
SSH_TIMEOUT = 8
CACHE_SEKUNDER = 12

# En post per dator: låset och senaste svaret.
_lagen: dict[str, dict] = {}


def _tal(text: str) -> int | None:
    try:
        return round(float(text.strip()))
    except (ValueError, OverflowError):
        return None  # nvidia-smi svarar "[N/A]" för värden kortet inte mäter.


def _tomt(dator: str, svarar: bool | None = None) -> dict:
    return {"dator": dator, "svarar": svarar, "gpu": None, "fel": None, "kontrollerad": None,
            "processor": None, "minne": None}


def _tolka(ut: str) -> tuple[list, dict | None, dict | None]:
    """(grafikkortets tre värden, processor, minne) ur utskriften."""
    gpu, processor, minne = [], None, None
    for rad in ut.strip().splitlines():
        rad = rad.strip()
        if rad.startswith("CPU="):
            last = _tal(rad[4:].replace(",", "."))
            processor = None if last is None else {"belastning": last}
        elif rad.startswith("MEM="):
            kb = [_tal(v) for v in rad[4:].split(",")]
            if len(kb) == 2 and None not in kb:
                minne = {"totalt_mb": round(kb[0] / 1024), "ledigt_mb": round(kb[1] / 1024)}
        elif not gpu:
            gpu = [_tal(v) for v in rad.split(",")]
    return gpu, processor, minne


def _fraga(dator: str, alias: str) -> dict:
    svar = _tomt(dator, False)
    try:
        r = subprocess.run([*_SSH, alias, _FRAGA], capture_output=True, text=True,
                           errors="replace", timeout=SSH_TIMEOUT)
    except subprocess.TimeoutExpired:
        return {**svar, "fel": "Datorn svarade inte i tid."}
    except OSError as exc:
        logger.warning("Kunde inte starta ssh: %s", exc)
        return {**svar, "fel": "Portalen kunde inte starta ssh."}
    if r.returncode == 255:  # ssh:s egen kod när anslutningen inte gick.
        logger.info("ssh till %s misslyckades: %s", alias, r.stderr.strip())
        return {**svar, "fel": "Det gick inte att ansluta till datorn."}
    gpu, processor, minne = _tolka(r.stdout)
    svar.update(svarar=True, processor=processor, minne=minne)
    if r.returncode or len(gpu) != 3:
        logger.warning("Frågan till %s gav kod %s: %s", alias, r.returncode,
                       (r.stderr or r.stdout).strip()[:300])
        return {**svar, "fel": "Datorn svarar, men grafikkortet gick inte att läsa."}
    return {**svar, "gpu": dict(zip(("anvant_mb", "fritt_mb", "belastning"), gpu))}


def las(dator: str) -> dict | None:
    """Datorns läge, högst en ssh-fråga åt gången och en per CACHE_SEKUNDER.

    Pågår redan en fråga svarar den här med det senast kända läget, så flera
    öppna sidor aldrig köar bakom en avstängd dator. None när portalen inte
    har någon väg till datorn.
    """
    rad = datorer.hamta(dator)
    if rad is None or not rad["ssh_alias"]:
        return None
    post = _lagen.setdefault(dator, {"las": threading.Lock(), "svar": None})
    if not post["las"].acquire(blocking=False):
        return post["svar"] or _tomt(dator)
    try:
        if post["svar"] is None or time.time() - post["svar"]["kontrollerad"] >= CACHE_SEKUNDER:
            svar = _fraga(dator, rad["ssh_alias"])
            # Cachen räknas från svaret, inte från frågan.
            post["svar"] = {**svar, "kontrollerad": time.time()}
        return post["svar"]
    finally:
        post["las"].release()
