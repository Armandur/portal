"""Jobblistan på /datorkraft: alla pågående och en sida av de avslutade.

Sidan hämtar listan var femte sekund. Därför väljs raderna i SQL, så att bara
de jobb som faktiskt skickas räknas fram. /api/modelljobb ger fortfarande allt.
"""

import time

from app import datorkraft, fjarrjobb, modelljobb
from app.database import get_conn

# Samma regel som `overgivet` i modelljobb.berakna, där tystnaden avrundas.
_SLUT = ("(klar = 1 OR :nu - senast >= 0.5 +"
         " CASE WHEN fjarr IS NULL THEN :modell ELSE :fjarr END)")

# Filtrets namn till villkor, samma indelning som datorkraft.slag.
_FILTER = {
    "alla": "1",
    "sprakmodell": "fjarr IS NULL",
    "grafikkort": "fjarr IS NOT NULL AND COALESCE(json_extract(fjarr, '$.kraver_gpu'), 0) = 1",
    "processor": "fjarr IS NOT NULL AND COALESCE(json_extract(fjarr, '$.kraver_gpu'), 0) = 0",
}


def lista(filtret: str, antal: int, fore: tuple[float, str] | None = None) -> dict:
    """De avslutade filtreras och delas i sidor, nyast först.

    `fore` är (senast, uuid) för det äldsta jobbet sidan redan har. Pågående
    jobb är få och skickas alltid ofiltrerade, för sammanfattningen och kön.
    """
    modelljobb.stada()
    nu = time.time()
    v = {"nu": nu, "modell": modelljobb.OVERGIVET_SEKUNDER,
         "fjarr": fjarrjobb.AVSLUTAT_TYST_SEKUNDER, "antal": antal + 1}
    urval = f"{_SLUT} AND {_FILTER[filtret]}"
    aldre = ""
    if fore:
        aldre = " AND (senast, uuid) < (:senast, :uuid)"
        v["senast"], v["uuid"] = fore
    with get_conn() as conn:
        former = lambda rader: [datorkraft.ny_form(modelljobb.berakna(r, conn, nu)) for r in rader]
        rader = conn.execute(
            f"SELECT * FROM modelljobb WHERE {urval}{aldre}"
            " ORDER BY senast DESC, uuid DESC LIMIT :antal", v).fetchall()
        totalt = conn.execute(f"SELECT COUNT(*) FROM modelljobb WHERE {urval}", v).fetchone()[0]
        pagaende = [] if fore else conn.execute(
            f"SELECT * FROM modelljobb WHERE NOT {_SLUT} ORDER BY start DESC", v).fetchall()
        return {"pagaende": former(pagaende), "avslutade": former(rader[:antal]),
                "avslutade_totalt": totalt, "fler": len(rader) > antal}
