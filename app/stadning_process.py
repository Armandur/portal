"""Läs lyssnarnas ålder, föräldrar och tillhörighet från procfs."""

import os
from datetime import timedelta
from pathlib import Path

from app.supervisor import valid_systemd_unit

PROC = Path("/proc")


def _stat(pid: int) -> tuple[int, int]:
    falt = (PROC / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()
    return int(falt[1]), int(falt[19])


def _har_foralder(pid: int, registrerad: int) -> bool:
    sedda = set()
    while pid > 0 and pid != registrerad and pid not in sedda:
        sedda.add(pid)
        pid, _ = _stat(pid)
    return pid == registrerad


def lyssnaralder(portlage: dict, uptime: float, registrerad: int | None) -> timedelta | None:
    pids = portlage.get("pids", [])
    if not pids or portlage.get("has_unidentified_listener"):
        return None
    try:
        if registrerad is not None and not all(_har_foralder(pid, registrerad) for pid in pids):
            return None
        starter = [_stat(pid)[1] for pid in pids]
    except (OSError, ValueError, IndexError):
        return None
    return timedelta(seconds=uptime - max(starter) / os.sysconf("SC_CLK_TCK"))


def _enhet(cgroup: str) -> str | None:
    delar = cgroup.removeprefix("0::").split("/")
    anvandare = f"user@{os.getuid()}.service"
    if not cgroup.startswith("0::") or anvandare not in delar:
        return None
    return next(
        (segment for segment in reversed(delar[delar.index(anvandare) + 1:]) if valid_systemd_unit(segment)),
        None,
    )


def stoppuppgifter(pids: list[int]) -> list[dict]:
    rader = []
    enheter = set()
    for pid in pids:
        rot = PROC / str(pid)
        try:
            enhet = next(filter(None, map(_enhet, (rot / "cgroup").read_text().splitlines())), None)
        except (OSError, UnicodeError):
            enhet = None
        if enhet:
            if enhet not in enheter:
                rader.append({"kommando": f"systemctl --user stop -- {enhet}"})
                enheter.add(enhet)
            continue
        try:
            with (rot / "cmdline").open("rb") as fil:
                program = os.fsdecode(fil.read(4096).split(b"\0", 1)[0].split(b" ", 1)[0])
            program = Path(program).name
            program = program.encode("utf-8", errors="replace").decode()
        except OSError:
            program = ""
        rader.append({"pid": pid, "program": program or None})
    return rader
