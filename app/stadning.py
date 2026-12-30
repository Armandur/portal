"""Läs driftläget och föreslå poster att städa i tjänsteregistret."""

import asyncio
import logging
import subprocess
import time
from contextlib import closing
from datetime import datetime, timedelta, timezone
from threading import Lock

from app import database, ports, stadning_process
from app.ledger import write_ledger
from app.supervisor import valid_systemd_unit

logger = logging.getLogger(__name__)
GRANS = timedelta(days=7)
OTILLGANGLIGT = "Portalen kunde inte kontrollera driftläget. Försök igen om en stund."
ANDRAT = "Driftläget eller registret har ändrats. Kontrollera listan och försök igen."
_las = Lock()
_OBSERVATION = ("nere_sedan", "stadning_saknas_sedan", "stadning_behall")
_BEHALL = {"dod": 1, "testserver": 2}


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
        and not post["unit"].endswith("@.service")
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
    if post["kind"] == "ephemeral":
        return "testserver", "Servern lyssnar på porten."
    return None


def _forslag(post: dict, now: datetime, lage: tuple | None, portlage: dict | None, uptime: float):
    if lage is None:
        return None, None, None
    grupp, skal = lage
    if grupp == "testserver":
        alder = stadning_process.lyssnaralder(portlage, uptime, post["pid"])
        skapad = _tidpunkt(post["created_at"])
        if alder is None or skapad is None:
            return None, None, None
        tid = min(alder, now - skapad)
        if tid < GRANS:
            return None, None, None
        return None, None, {
            "grupp": grupp, "skal": skal, "tid": _tidstext(tid),
        }
    sedan = _tidpunkt(post["nere_sedan"]) or now
    if grupp == "saknas":
        saknas = _tidpunkt(post["stadning_saknas_sedan"]) or now
        dag = ("i dag" if saknas.astimezone().date() == now.astimezone().date()
               else saknas.astimezone().date().isoformat())
        return sedan.isoformat(), saknas.isoformat(), {
            "grupp": "dod", "skal": skal, "upptackt": dag,
        }
    forslag = {"grupp": "dod", "skal": skal, "tid": _tidstext(now - sedan)}
    return sedan.isoformat(), None, forslag if now - sedan >= GRANS else None


def _version(post: dict) -> tuple:
    return post["name"], post["id"], post["stadning_version"]


def _bedom(poster, portar, enheter, containrar):
    now = datetime.now(timezone.utc)
    try:
        uptime = float((stadning_process.PROC / "uptime").read_text().split()[0])
    except (OSError, ValueError, IndexError):
        uptime = 0
    beslut = {}
    for post in poster:
        sedan, saknas, forslag = _forslag(
            post, now, _lage(post, portar, enheter, containrar), portar.get(post["port"]), uptime,
        )
        behall = post["stadning_behall"]
        if (behall == _BEHALL["testserver"] and sedan is not None or
                behall == _BEHALL["dod"] and sedan is None):
            behall = 0
        beslut[_version(post)] = (sedan, saknas, behall, forslag)
    return beslut


def _observation(post):
    return tuple(post[falt] for falt in _OBSERVATION)


def _resultat(poster, beslut):
    resultat = {}
    for post in poster:
        version = _version(post)
        if version not in beslut:
            continue
        _, _, behall, forslag = beslut[version]
        if forslag or behall:
            resultat[version] = {
                "name": post["name"], "id": post["id"], "version": post["stadning_version"],
                "project": post["project"], "port": post["port"],
                "behall": bool(behall), **(forslag or {}),
            }
    return resultat


def _andra(conn, atgard, val, resultat):
    for version, grupp in val:
        post = resultat.get(version)
        if post is None or post["behall"] != (atgard == "angra"):
            return ANDRAT
        if atgard == "ta-bort" and post["grupp"] != "dod":
            return ANDRAT
        if atgard == "behall" and post["grupp"] != grupp:
            return ANDRAT
    for version, _ in val:
        if atgard == "ta-bort":
            conn.execute("DELETE FROM services WHERE id = ?", (version[1],))
            del resultat[version]
        else:
            post = resultat[version]
            behall = _BEHALL[post["grupp"]] if atgard == "behall" else 0
            conn.execute("UPDATE services SET stadning_behall = ? WHERE id = ?", (behall, version[1]))
            post["behall"] = bool(behall)
    return None


def granska(atgard: str | None = None, valda: tuple = ()) -> dict:
    with _las:
        poster = sorted(database.list_services(), key=lambda post: post["name"])
        enheter = _systemd(poster)
        containrar = _docker() if enheter is not None else None
        # Läs portarna sist så borttagningen använder ett färskt driftläge.
        portar = ports.scan_listening_ports() if containrar is not None else None
        if portar is None or not getattr(portar, "reliable", True):
            return {"forslag": [], "behallda": [], "fel": OTILLGANGLIGT}
        skannad = time.monotonic()
        beslut = _bedom(poster, portar, enheter, containrar)
        resultat = _resultat(poster, beslut)
        fel = None
        if atgard or any(beslut[_version(post)][:3] != _observation(post) for post in poster):
            with closing(database.get_conn()) as conn, conn:
                conn.execute("BEGIN IMMEDIATE")
                poster = [dict(rad) for rad in conn.execute("SELECT * FROM services ORDER BY name")]
                resultat = _resultat(poster, beslut)
                if atgard == "ta-bort" and time.monotonic() - skannad > 1:
                    # Ett upptaget register kan ha fördröjt skrivlåset.
                    fel = ANDRAT
                else:
                    for post in poster:
                        observation = beslut.get(_version(post))
                        if observation and observation[:3] != _observation(post):
                            conn.execute(
                                "UPDATE services SET nere_sedan = ?, stadning_saknas_sedan = ?, "
                                "stadning_behall = ? WHERE id = ?", (*observation[:3], post["id"]),
                            )
                    if atgard:
                        fel = _andra(conn, atgard, dict(valda).items(), resultat)
        if atgard == "ta-bort" and not fel:
            try:
                write_ledger()
            except OSError:
                logger.exception("Kunde inte uppdatera liggaren efter städning.")
                fel = "Portalen tog bort posterna men kunde inte uppdatera liggaren."
    forslag = [post for post in resultat.values() if not post["behall"] and "grupp" in post]
    original = {post["id"]: post for post in poster}
    for post in forslag:
        if post["grupp"] == "testserver":
            post["stoppuppgifter"] = stadning_process.stoppuppgifter(
                original[post["id"]], poster, portar, enheter,
            )
    return {
        "forslag": forslag,
        "behallda": [post for post in resultat.values() if post["behall"]],
        "fel": fel,
    }


async def folj_driftlaget() -> None:
    while True:
        await asyncio.sleep(60)
        try:
            await asyncio.to_thread(granska)
        except Exception:
            logger.exception("Kunde inte spara driftläget för städförslag.")
