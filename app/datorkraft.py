"""Sammanställningen för /api/datorkraft: datorer med tjänster, och jobben.

Allt bygger på samma data som de gamla adresserna. Här läggs bara det till
som sidan Datorkraft behöver.
"""

from app import datorer, fjarrjobb, lan, modelljobb
from app.database import get_conn

_GAMMAL_BILD = "/api/modelljobb/"
_NY_BILD = "/api/datorkraft/jobb/"


def _ollamaminne(tjanster: list[dict]) -> int | None:
    """MB grafikminne som Ollamas laddade modeller tar, ur dess eget API.

    None när ingen Ollama svarade. Annat på grafikkortet syns inte härifrån.
    """
    svarade = [t for t in tjanster if t.get("up")]
    if not svarade:
        return None
    return round(sum(
        m["storlek_gb"] * m["gpu_procent"] / 100 * 1e9 / 1024**2
        for t in svarade for m in t["laddade"] if m["storlek_gb"] and m["gpu_procent"] is not None
    ))


def _dator(namn: str, rad: dict | None, tjanster: list[dict]) -> dict:
    """En dator ur registret, eller en värd som bara finns i växlaren."""
    rad = rad or {}
    return {
        "namn": namn,
        "registrerad": bool(rad),
        **{falt: rad.get(falt) for falt in ("maskinvara", "karnor", "tradar", "minne_gb",
                                            "grafikkort", "grafikminne_mb")},
        "data": rad.get("data", []),
        "tar_fjarrjobb": rad.get("tar_fjarrjobb", False),
        "har_lage": bool(rad.get("ssh_alias")),
        "brytare": fjarrjobb.brytare(namn) if rad.get("tar_fjarrjobb") else None,
        "ansprak": tjanster[0]["ansprak"] if tjanster else None,
        "ollama_minne_mb": _ollamaminne(tjanster),
        "lan": _lan(rad) if rad else None,
        "tjanster": tjanster,
    }


def _lan(rad: dict) -> dict | None:
    paslagen = fjarrjobb.brytare(rad["namn"])["pa"]
    with get_conn() as conn:
        return lan.oversikt(conn, rad, fjarrjobb.AVSLUTAT_TYST_SEKUNDER, paslagen)


def datorlista(endpoints: list[dict]) -> list[dict]:
    """Registrets datorer, och sedan värdarna som saknar rad där."""
    per_vard: dict[str, list[dict]] = {}
    for e in sorted(endpoints, key=lambda e: (e["typ"], e["name"])):
        per_vard.setdefault(e["vard"], []).append(e)
    lista = [_dator(r["namn"], r, per_vard.pop(r["namn"], [])) for r in datorer.lista()]
    return lista + [_dator(vard, None, tj) for vard, tj in sorted(per_vard.items())]


def slag(jobb: dict) -> str:
    """Vilket filter jobbet hör till."""
    fjarr = jobb.get("fjarr")
    if not fjarr:
        return "sprakmodell"
    return "grafikkort" if fjarr.get("kraver_gpu") else "processor"


def ny_form(jobb: dict) -> dict:
    """Jobbet med filtrets namn och bildlänkar under de nya adresserna."""
    for p in jobb["previews"]:
        for del_ in modelljobb.DELAR:
            if p[del_]["bild"]:
                p[del_]["bild"] = p[del_]["bild"].replace(_GAMMAL_BILD, _NY_BILD, 1)
    return {**jobb, "slag": slag(jobb)}
