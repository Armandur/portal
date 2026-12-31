"""Kraven för en dator som lämnar hemmet: hemma, laddare ansluten och ledig i tio minuter.

Samma regler som fjarrjobbs krav.py. Ledig betyder att skärmen har varit låst i tio
minuter. Går något inte att avgöra är svaret nej. Klienten kontrollerar själv före
start och under jobbet. Portalen kontrollerar bara för att slippa ge lån i onödan.

Portalen frågar i bakgrunden, aldrig under skrivlåset, och bara när ett jobb kan
använda datorn eller sidan visas. Ett nej gäller i fyra minuter. Det är längre än
datorns tre minuter till viloläge på batteri, så frågorna kan inte hålla den vaken.
"""

import base64
import ipaddress
import logging
import re
import subprocess
import threading
import time

logger = logging.getLogger(__name__)

DATORER = {
    "rasmus-laptop3": {"ssh": "rasmus-laptop3", "tailnet": "100.100.2.69", "hemnat": "192.168.1.0/24"},
}

LEDIG_MIN = 10
# Sekunder ett svar gäller innan portalen frågar igen.
JA_SEKUNDER = 30
NEJ_SEKUNDER = 240
# Så länge efter det används det gamla svaret medan den nya frågan går.
SLAPP_SEKUNDER = 60

_SSH = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=6",
        "-o", "ServerAliveInterval=5", "-o", "ServerAliveCountMax=2"]
# Händelse 506 i Windows logg betyder vänteläge, 507 att datorn kom ur det. En rad per
# inloggad session: låsflaggan (0 = låst) och minuter sedan den låstes.
PS = r"""$ProgressPreference='SilentlyContinue'
'strom=' + @(Get-CimInstance -Namespace root\wmi BatteryStatus -ErrorAction Stop | Where-Object PowerOnline).Count
try { 'vila=' + (Get-WinEvent -FilterHashtable @{LogName='System';ProviderName='Microsoft-Windows-Kernel-Power';Id=506,507} -MaxEvents 1 -ErrorAction Stop).Id }
catch { if ($_.FullyQualifiedErrorId -like 'NoMatchingEventsFound*') { 'vila=507' } }
Add-Type 'using System; using System.Runtime.InteropServices; public static class W { [DllImport("wtsapi32.dll")] static extern bool WTSQuerySessionInformationW(IntPtr s, int id, int c, out IntPtr b, out int n); public static int Flaggor(int id) { IntPtr b; int n; if (!WTSQuerySessionInformationW(IntPtr.Zero, id, 25, out b, out n)) return -9; return Marshal.ReadInt32(b, 16); } }'
$ui = @(Get-Process LogonUI -ErrorAction SilentlyContinue)
foreach ($s in @(Get-Process explorer -ErrorAction SilentlyContinue).SessionId | Sort-Object -Unique) {
  $l = $ui | Where-Object SessionId -eq $s | Select-Object -First 1
  'session=' + $s + ' las=' + [W]::Flaggor($s) + ' minuter=' + $(if ($l) { [int][math]::Floor(((Get-Date) - $l.StartTime).TotalMinutes) } else { -1 })
}"""
_SESSION = re.compile(r"session=\d+ las=(-?\d+) minuter=(-?\d+)")

_svar: dict[str, tuple[float, str | None]] = {}
_pagar: set[str] = set()
_las = threading.Lock()


def _hemma(d: dict) -> str | None:
    r = subprocess.run(["tailscale", "ping", "--c", "4", "--timeout", "2s", d["tailnet"]],
                       capture_output=True, text=True, timeout=15, stdin=subprocess.DEVNULL)
    vagar = re.findall(r"^pong from .* via (\S+) in ", r.stdout, re.M)
    if not vagar:
        return "den svarar inte"
    adress = vagar[-1].rpartition(":")[0].strip("[]")
    try:
        direkt = ipaddress.ip_address(adress) in ipaddress.ip_network(d["hemnat"])
    except ValueError:
        direkt = False
    return None if direkt else "den är inte hemma"


def _tolka(ut: str) -> str | None:
    rader = [r.strip() for r in ut.splitlines() if r.strip()]
    varden = dict(r.split("=", 1) for r in rader if re.match(r"(strom|vila)=", r))
    if "strom" not in varden or varden.get("vila") not in ("506", "507"):
        return "det går inte att se hur den mår"
    if varden["strom"] == "0":
        return "laddaren är inte i"
    if varden["vila"] == "506":
        return "den är i vänteläge"
    sessioner = [_SESSION.fullmatch(r) for r in rader if r.startswith("session=")]
    if not sessioner or not all(sessioner):
        return "det går inte att se om den är ledig"
    if any(s[1] != "0" for s in sessioner):
        return "den är inte låst, så Rasmus kan använda den"
    if any(int(s[2]) < LEDIG_MIN for s in sessioner):
        return f"den har inte varit låst i {LEDIG_MIN} minuter"
    return None


def fraga(d: dict) -> str | None:
    """Frågar datorn nu. Windows frågas bara när den är hemma."""
    try:
        if skal := _hemma(d):
            return skal
        kommando = ("powershell -NoProfile -NonInteractive -EncodedCommand "
                    + base64.b64encode(PS.encode("utf-16le")).decode())
        r = subprocess.run(["ssh", "-n", *_SSH, d["ssh"], kommando], capture_output=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired) as exc:
        logger.info("Kunde inte fråga %s: %s", d["ssh"], exc)
        return "den svarar inte"
    if r.returncode == 255:
        return "den svarar inte"
    return _tolka(r.stdout.decode("utf-8", "replace"))


def _i_bakgrunden(fn, *args) -> None:
    threading.Thread(target=fn, args=args, daemon=True).start()


def _uppdatera(namn: str) -> None:
    skal = "det går inte att se hur den mår"
    try:
        skal = fraga(DATORER[namn])
    except Exception:
        logger.exception("Frågan till %s misslyckades", namn)
    finally:
        with _las:
            _svar[namn] = (time.monotonic(), skal)
            _pagar.discard(namn)


def skal(namn: str) -> str | None:
    """Varför datorn hoppas över, eller None. Startar en ny fråga när svaret är gammalt."""
    if namn not in DATORER:
        return None
    with _las:
        tid, svar = _svar.get(namn, (None, None))
        alder = None if tid is None else time.monotonic() - tid
        giltigt = NEJ_SEKUNDER if svar else JA_SEKUNDER
        ny = (alder is None or alder >= giltigt) and namn not in _pagar
        if ny:
            _pagar.add(namn)
    if ny:
        _i_bakgrunden(_uppdatera, namn)
        with _las:
            tid, svar = _svar.get(namn, (None, None))
            alder = None if tid is None else time.monotonic() - tid
            giltigt = NEJ_SEKUNDER if svar else JA_SEKUNDER
    if alder is None or alder >= giltigt + SLAPP_SEKUNDER:
        return "portalen kontrollerar den"
    return svar


def hinder(namn: str) -> str | None:
    """Samma sak med datorns namn först, för väntetexten."""
    s = skal(namn)
    return f"{namn}: {s}" if s else None


def glom() -> None:
    """För proven."""
    with _las:
        _svar.clear()
        _pagar.clear()
