"""Läs driftläget och föreslå poster att städa i tjänsteregistret."""

import asyncio
import logging
import os
import sqlite3
import subprocess
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from threading import Lock

from app import database, ports
from app.ledger import write_ledger
from app.supervisor import valid_systemd_unit

logger = logging.getLogger(__name__)
GRANS = timedelta(days=7)
OTILLGANGLIGT = "Portalen kunde inte kontrollera driftläget. Försök igen om en stund."
ANDRAT = "Driftläget eller registret har ändrats. Kontrollera listan och försök igen."
_las = Lock()


def _kor(*kommando: str) -> str | None:
    try:
        svar = subprocess.run(kommando, capture_output=True, text=True, timeout=5)
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        logger.debug("Kunde inte läsa driftläget med %s.", kommando[0], exc_info=True)
        return None
    if svar.returncode != 0:
        logger.debug("%s svarade med kod %s.", kommando[0], svar.returncode)
        return None
    return svar.stdout


def _systemd(poster: list[dict]) -> dict | None:
    enheter = sorted({
        post["unit"] for post in poster
        if post["kind"] != "docker" and valid_systemd_unit(post["unit"])
    })
    if not enheter:
        return {} if _kor("systemctl", "--user", "show", "-p", "SystemState") else None
    timerlista = _kor(
        "systemctl", "--user", "list-unit-files", "--type=timer", "--no-legend", "--no-pager",
    )
    if timerlista is None:
        return None
    timers = [
        namn for namn, *_ in (rad.split() for rad in timerlista.splitlines() if rad.strip())
        if namn.endswith(".timer") and not namn.endswith("@.timer")
    ]
    svar = _kor(
        "systemctl", "--user", "show", "--all", "-p",
        "Id,Names,LoadState,ActiveState,TriggeredBy,Unit", "--", *enheter, *timers,
    )
    if not svar:
        return None
    enhetslage = {}
    timerkopplingar = {}
    for block in svar.strip().split("\n\n"):
        egenskaper = dict(rad.split("=", 1) for rad in block.splitlines() if "=" in rad)
        if not {"Id", "Names", "LoadState", "ActiveState", "TriggeredBy"} <= egenskaper.keys():
            return None
        if egenskaper["Id"].endswith(".timer") and egenskaper.get("Unit"):
            timerkopplingar.setdefault(egenskaper["Unit"], []).append(egenskaper["Id"])
        for namn in [egenskaper["Id"], *egenskaper["Names"].split()]:
            enhetslage[namn] = egenskaper
    if not set(enheter + timers) <= enhetslage.keys():
        return None
    for enhet, kopplingar in timerkopplingar.items():
        if enhet in enhetslage:
            lage = enhetslage[enhet]
            lage["TriggeredBy"] = " ".join([lage["TriggeredBy"], *kopplingar])
    return enhetslage


def _docker() -> dict | None:
    svar = _kor(
        "docker", "container", "ls", "--all", "--no-trunc",
        "--format", "{{.Names}}\t{{.ID}}\t{{.State}}",
    )
    if svar is None:
        return None
    containrar = {}
    for rad in svar.splitlines():
        delar = rad.split("\t")
        if len(delar) != 3 or not all(delar):
            return None
        namn, docker_id, tillstand = delar
        containrar[namn] = containrar[docker_id] = tillstand
    return containrar


def _tidpunkt(varde: str | None) -> datetime | None:
    try:
        when = datetime.fromisoformat(varde)
    except (TypeError, ValueError):
        return None
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def _tidstext(tid: timedelta) -> str:
    timmar = int(tid.total_seconds() // 3600)
    if timmar >= 24:
        return f"i {timmar // 24} dygn"
    if timmar >= 1:
        return "i 1 timme" if timmar == 1 else f"i {timmar} timmar"
    return "i mindre än en timme"


def _lyssnaralder(portlage: dict, uptime: float) -> timedelta | None:
    pids = portlage.get("pids", [])
    if not pids or portlage.get("has_unidentified_listener"):
        return None
    try:
        starter = [
            int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[19])
            for pid in pids
        ]
    except (OSError, ValueError, IndexError):
        return None
    return timedelta(seconds=uptime - max(starter) / os.sysconf("SC_CLK_TCK"))


def _systemdlage(post: dict, portlage: dict | None, enhet: dict) -> tuple[str, str] | None:
    if post["unit"] and enhet.get("LoadState") == "not-found" and portlage is None:
        return "saknas", "Systemd-enheten saknas."
    if (enhet.get("LoadState") in {"loaded", "masked"}
            and enhet.get("ActiveState") in {"inactive", "failed"}
            and portlage is None):
        return "nere", "Systemd-enheten är nere."
    return None


def _containerlage(namn: str, containrar: dict) -> str | None:
    if namn in containrar:
        return containrar[namn]
    # Docker tar även emot början av ett container-id.
    prefixtraffar = [
        lage for identitet, lage in containrar.items()
        if len(identitet) == 64 and identitet.startswith(namn)
    ]
    if len(prefixtraffar) > 1:
        return "okand"
    return next(iter(prefixtraffar), None)


def _lage(post: dict, portar: dict, enheter: dict, containrar: dict) -> tuple[str, str] | None:
    port = post["port"]
    portlage = portar.get(port)
    enhet = enheter.get(post["unit"], {}) if post["kind"] != "docker" else {}
    if post["name"] == "agentverkstad-synk" or any(
        namn.endswith(".timer") for namn in enhet.get("TriggeredBy", "").split()
    ):
        return None
    if post["kind"] == "systemd":
        return _systemdlage(post, portlage, enhet)
    if post["kind"] == "docker":
        if portlage is not None:
            return None
        container = _containerlage(post["unit"] or post["name"], containrar)
        if container is None and post["unit"]:
            return "saknas", "Containern saknas."
        if container in {"created", "exited", "dead"}:
            return "nere", "Containern har stannat."
        if container is not None or port is None:
            return None
    if port is None:
        return None
    if portlage is None:
        return "nere", "Ingen process lyssnar på porten."
    if post["kind"] == "ephemeral" and ports.service_status(post, portar) == "up":
        return "testserver", "Servern lyssnar på porten."
    return None


def _forslag(post: dict, now: datetime, lage: tuple | None, portlage: dict | None, uptime: float):
    if lage is None:
        return None, None
    grupp, skal = lage
    if grupp == "testserver":
        alder = _lyssnaralder(portlage, uptime)
        skapad = _tidpunkt(post["created_at"])
        if alder is None or skapad is None:
            return None, None
        tid = min(alder, now - skapad)
        if tid < GRANS:
            return None, None
        forslag = {
            "grupp": grupp, "skal": skal, "tid": _tidstext(tid),
            "stopp": "Stoppa servern i terminalen eller via enheten som startade den. "
                     "Kontrollera processens ägare före ett manuellt stopp.",
            "pids": portlage["pids"],
        }
        return None, forslag
    sedan = _tidpunkt(post["nere_sedan"]) or now
    if grupp == "nere" and now - sedan < GRANS:
        return sedan.isoformat(), None
    return sedan.isoformat(), {"grupp": "dod", "skal": skal, "tid": _tidstext(now - sedan)}


def _version(post: dict) -> tuple:
    return post["name"], post["id"], post["stadning_version"]


def _bedom(poster, portar, enheter, containrar):
    now = datetime.now(timezone.utc)
    try:
        uptime = float(Path("/proc/uptime").read_text().split()[0])
    except (OSError, ValueError, IndexError):
        uptime = 0
    return {
        post["id"]: _forslag(
            post, now, _lage(post, portar, enheter, containrar), portar.get(post["port"]), uptime,
        )
        for post in poster
    }


def granska(atgard: str | None = None, valda: tuple = ()) -> dict:
    with _las, closing(database.get_conn()) as conn, conn:
        # Lås registret inför en åtgärd så driftprovet och ändringen gäller samma poster.
        if atgard:
            conn.execute("BEGIN IMMEDIATE")
        poster = database.list_services()
        enheter = _systemd(poster)
        containrar = _docker() if enheter is not None else None
        portar = ports.scan_listening_ports() if containrar is not None else None
        if portar is None or not getattr(portar, "reliable", True):
            return {"forslag": [], "behallda": [], "fel": OTILLGANGLIGT}
        beslut = _bedom(poster, portar, enheter, containrar)
        versioner = {_version(post) for post in poster}
        if not atgard:
            conn.execute("BEGIN IMMEDIATE")
        resultat = _spara_observationer(conn, beslut, versioner)
        val = set(valda)
        giltiga = {
            version for version, post in resultat
            if (post["behall"] if atgard == "angra" else
                not post["behall"] and (atgard != "ta-bort" or post["grupp"] == "dod"))
        }
        fel = ANDRAT if val - giltiga else None
        if atgard and not fel:
            if atgard == "ta-bort":
                conn.executemany("DELETE FROM services WHERE id = ?", [(v[1],) for v in val])
            else:
                conn.executemany(
                    "UPDATE services SET stadning_behall = ? WHERE id = ?",
                    [(int(atgard == "behall"), v[1]) for v in val],
                )
                for version, post in resultat:
                    if version in val:
                        post["behall"] = atgard == "behall"
        conn.commit()
        if atgard == "ta-bort" and not fel:
            try:
                write_ledger()
            except OSError:
                logger.exception("Kunde inte uppdatera liggaren efter städning.")
                fel = "Portalen tog bort posterna men kunde inte uppdatera liggaren."
            resultat = [(version, post) for version, post in resultat if version not in val]
    return {
        "forslag": [post for _, post in resultat if not post["behall"] and "grupp" in post],
        "behallda": [post for _, post in resultat if post["behall"]],
        "fel": fel,
    }


def _spara_observationer(conn, beslut, versioner):
    resultat = []
    for rad in conn.execute("SELECT * FROM services ORDER BY name").fetchall():
        post = dict(rad)
        version = _version(post)
        if version not in versioner:
            continue
        sedan, forslag = beslut[post["id"]]
        if sedan != post["nere_sedan"]:
            conn.execute("UPDATE services SET nere_sedan = ? WHERE id = ?", (sedan, post["id"]))
        if forslag or post["stadning_behall"]:
            resultat.append((version, {
                "name": post["name"], "id": post["id"], "version": post["stadning_version"],
                "project": post["project"], "port": post["port"],
                "behall": bool(post["stadning_behall"]), **(forslag or {}),
            }))
    return resultat


async def folj_driftlaget() -> None:
    while True:
        await asyncio.sleep(60)
        try:
            await asyncio.to_thread(granska)
        except sqlite3.Error:
            logger.exception("Kunde inte spara driftläget för städförslag.")
