"""Belastning och ledigt minne på ubuntu-ai, där portalen själv kör.

Datorn nekar jobb när den har för mycket att göra. Utan den här kontrollen
ger portalen lånet till ett jobb som ändå nekas, om och om igen. Körarens
egen spärr gäller fortfarande.
"""

import logging
import os
from pathlib import Path

from app import datorer

logger = logging.getLogger(__name__)

# Samma gränser som max_last och minne_kvar_gb i fjarrjobbs datorer.toml.
MAX_LAST = 10
MINNE_KVAR_GB = 8


def las() -> tuple[float, float | None]:
    """(belastningen senaste minuten, ledigt minne i GB eller None)."""
    fritt = None
    try:
        for rad in Path("/proc/meminfo").read_text().splitlines():
            if rad.startswith("MemAvailable:"):
                fritt = int(rad.split()[1]) / 2**20
    except (OSError, ValueError) as exc:
        logger.warning("Kunde inte läsa ledigt minne: %s", exc)
    return os.getloadavg()[0], fritt


def _tal(last: float) -> str:
    """Heltal, men inte så att 10,3 skrivs som 10."""
    return f"{last:.0f}" if last >= MAX_LAST + 0.5 else f"{last:.1f}".replace(".", ",")


def hinder(namn: str, minne_gb: float = 0) -> str | None:
    """Varför datorn inte startar ett jobb med det behovet just nu."""
    if namn != datorer.RESERV:
        return None
    last, fritt = las()
    if last > MAX_LAST:
        return f"{namn}: belastningen är {_tal(last)}, jobb startar inte över {MAX_LAST}"
    if fritt is not None and fritt < minne_gb + MINNE_KVAR_GB:
        behov = f"jobbet behöver {minne_gb:g} och " if minne_gb else ""
        return f"{namn}: {fritt:.0f} GB ledigt minne, {behov}{MINNE_KVAR_GB} GB ska finnas kvar"
    return None


def begransa(namn: str, ledigt: dict) -> None:
    """Drar ner det lediga till vad datorn orkar, så att ingen får plats sparad där i onödan."""
    if namn != datorer.RESERV:
        return
    last, fritt = las()
    if last > MAX_LAST:
        ledigt.update(dict.fromkeys(ledigt, 0))
    elif fritt is not None:
        ledigt["minne_gb"] = min(ledigt["minne_gb"], max(0, fritt - MINNE_KVAR_GB))
