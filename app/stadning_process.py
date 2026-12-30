"""Läs lyssnarnas ålder, föräldrar och tillhörighet från procfs."""

import os
from datetime import timedelta
from pathlib import Path

from app.supervisor import systemd_active_cgroup, valid_systemd_unit

PROC = Path("/proc")
CGROUP = Path("/sys/fs/cgroup")


def _stat(pid: int) -> tuple[int, int]:
    falt = (PROC / str(pid) / "stat").read_text().rsplit(")", 1)[1].split()
    return int(falt[1]), int(falt[19])


def _har_foralder(pid: int, registrerad: int) -> bool:
    sedda = set()
    while pid > 1 and pid != registrerad and pid not in sedda:
        sedda.add(pid)
        pid, _ = _stat(pid)
    return pid == registrerad


def lyssnaralder(portlage: dict, uptime: float, registrerad: int | None) -> timedelta | None:
    pids = portlage.get("pids", [])
    if not pids or portlage.get("has_unidentified_listener"):
        return None
    if registrerad is not None and registrerad <= 1:
        return None
    try:
        if registrerad is not None and not all(_har_foralder(pid, registrerad) for pid in pids):
            return None
        starter = [_stat(pid)[1] for pid in pids]
    except (OSError, ValueError, IndexError):
        return None
    return timedelta(seconds=uptime - max(starter) / os.sysconf("SC_CLK_TCK"))


def _cgroup(pid: int | str) -> str:
    for rad in (PROC / str(pid) / "cgroup").read_text().splitlines():
        if rad.startswith("0::/"):
            return rad.removeprefix("0::")
    raise ValueError("Enhetlig cgroup saknas")


def _enhet(cgroup: str) -> tuple[str, str] | None:
    delar = cgroup.split("/")
    anvandare = f"user@{os.getuid()}.service"
    if anvandare not in delar:
        return None
    for index in range(len(delar) - 1, delar.index(anvandare), -1):
        if valid_systemd_unit(delar[index]):
            return delar[index], "/".join(delar[:index + 1])
    return None


def _cgroup_pid(cgroup: Path) -> set[int]:
    pids = {int(pid) for pid in (cgroup / "cgroup.procs").read_text().split()}
    for barn in cgroup.iterdir():
        if barn.is_dir():
            pids.update(_cgroup_pid(barn))
    return pids


def _forfader(pid: int, foraldrar: dict[int, int]) -> set[int]:
    kedja = set()
    while pid in foraldrar and pid not in kedja:
        kedja.add(pid)
        pid = foraldrar[pid]
    return kedja


def _socketportar(pid: int) -> set[int]:
    rot = PROC / str(pid)
    sockets = set()
    for fil in (rot / "fd").iterdir():
        lank = os.readlink(fil)
        if lank.startswith("socket:[") and lank.endswith("]"):
            sockets.add(lank[8:-1])
    portar = set()
    for protokoll in ("tcp", "tcp6", "udp", "udp6"):
        rader = (rot / "net" / protokoll).read_text().splitlines()
        for rad in rader[1:]:
            falt = rad.split()
            if falt[9] not in sockets:
                continue
            if falt[3] == "0A" or (protokoll.startswith("udp") and falt[2].endswith(":0000")):
                portar.add(int(falt[1].rsplit(":", 1)[1], 16))
    return portar


def _egen_enhet(post: dict, poster: list[dict], portar: dict, enheter: dict) -> str | None:
    lyssnare = set(portar[post["port"]]["pids"])
    enhetslage = {_enhet(_cgroup(pid)) for pid in lyssnare}
    if len(enhetslage) != 1 or None in enhetslage:
        return None
    enhet, cgroup = enhetslage.pop()
    portalens = _cgroup("self")
    if enhet == "portal.service" or portalens == cgroup or portalens.startswith(cgroup + "/"):
        return None
    if systemd_active_cgroup(enhet, utan_stoppberoenden=True) != cgroup:
        return None

    medlemmar = _cgroup_pid(CGROUP / cgroup.lstrip("/"))
    if not lyssnare <= medlemmar:
        return None
    foraldrar = {pid: _stat(pid)[0] for pid in medlemmar}
    forfader = set().union(*(_forfader(pid, foraldrar) for pid in lyssnare))
    if any(pid not in forfader and not _forfader(pid, foraldrar) & lyssnare for pid in medlemmar):
        return None

    enhetsportar = set().union(*(_socketportar(pid) for pid in medlemmar))
    if enhetsportar != {post["port"]}:
        return None
    if any(port != post["port"] and medlemmar.intersection(lage["pids"])
           for port, lage in portar.items()):
        return None
    for annan in poster:
        if annan["id"] == post["id"]:
            continue
        unit = annan["unit"]
        if (unit == enhet or enheter.get(unit, {}).get("Id") == enhet or
                annan["pid"] in medlemmar or annan["port"] in enhetsportar):
            return None
    return enhet


def _program(pid: int) -> str | None:
    try:
        with (PROC / str(pid) / "cmdline").open("rb") as fil:
            namn = os.fsdecode(fil.read(4096).split(b"\0", 1)[0].split(b" ", 1)[0])
        return Path(namn).name.encode("utf-8", errors="replace").decode() or None
    except OSError:
        return None


def stoppuppgifter(post: dict, poster: list[dict], portar: dict, enheter: dict) -> list[dict]:
    try:
        enhet = _egen_enhet(post, poster, portar, enheter)
    except (OSError, ValueError, IndexError):
        enhet = None
    if enhet:
        return [{"kommando": f"systemctl --user stop -- {enhet}"}]
    return [{"pid": pid, "program": _program(pid)} for pid in portar[post["port"]]["pids"]]
