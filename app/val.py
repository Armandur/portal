"""Väljer dator för ett jobb. Rena funktioner: ingen databas, inget nät, ingen klocka.

Samma indata ger samma svar. `app/lan.py` hämtar underlaget och anropar dem
under rapportens skrivlås.

Först de hårda kraven: inkopplad, inte nyss nekad, brytaren på, datan får
finnas där, miljön finns och behovet ryms under datorns tak. Sedan reglerna:
en dator med plats nu går före kön. Har alla lediga en tidigare körtid för
samma sorts jobb vinner den kortaste, annars datorns `ordning` i registret.
"""

RESURSER = ("karnor", "minne_gb", "grafikminne_mb")
_NAMN = {"karnor": "kärnor", "minne_gb": "GB minne", "grafikminne_mb": "MB grafikminne"}


def for_stort(vill: dict, tak: dict, dator: str) -> str | None:
    for r in RESURSER:
        if vill[r] > tak[r]:
            return (f"jobbet behöver {vill[r]:g} {_NAMN[r]}, {dator} lånar ut högst "
                    f"{tak[r]:g}. Ange ett mindre behov.")
    return None


def omojligt(krav: dict, namn: str, dator: dict | None) -> str | None:
    """Skäl som inte går över av sig själva. `dator` är None när den inte är inkopplad."""
    if dator is None or not dator["tak"]:
        return f"{namn} är inte inkopplad"
    if krav["data"] and krav["data"] not in dator["data"]:
        return f"{krav['data']}-data får inte skickas till {namn}"
    if krav["miljo"] and dator["miljoer"] is not None and krav["miljo"] not in dator["miljoer"]:
        return f"miljön {krav['miljo']} finns inte på {namn}"
    if krav["behov"]["grafikminne_mb"] and not dator["tak"]["grafikminne_mb"]:
        return f"{namn} tar inga grafikjobb"
    return for_stort(krav["behov"], dator["tak"], namn)


def tillatna(krav: dict, datorer: dict) -> tuple[list[str], list[str]]:
    """(datorerna jobbet kan få, i registrets ordning, och varför de andra inte duger)."""
    ja, nej = [], []
    for namn in krav["kan"]:
        if namn in krav["utom"] or (krav["onskad"] and namn != krav["onskad"]):
            continue
        d = datorer.get(namn)
        skal = omojligt(krav, namn, d) or (None if d["brytare"] else f"{namn} är avslagen")
        if skal:
            nej.append(skal)
        else:
            ja.append(namn)
    return sorted(ja, key=lambda n: datorer[n]["ordning"]), nej


def nekad(krav: dict, datorer: dict) -> str | None:
    """Text när ingen av datorerna någonsin kan ta jobbet."""
    skal = [omojligt(krav, n, datorer.get(n)) for n in krav["kan"]
            if not krav["onskad"] or n == krav["onskad"]]
    if not skal or all(skal):
        return "; ".join(s for s in skal if s) or "jobbet anger ingen dator att köra på"
    return None


def ryms(vill: dict, ledigt: dict) -> bool:
    return all(vill[r] <= ledigt[r] for r in RESURSER if vill[r])


def dra(ledigt: dict, vill: dict) -> None:
    for r in RESURSER:
        ledigt[r] -= vill[r]


def valj(passar: list[str], datorer: dict, tider: dict) -> tuple[str, str]:
    """(dator, varför) bland dem med plats nu. `passar` får inte vara tom."""
    if len(passar) > 1 and all(n in tider for n in passar):
        namn = min(passar, key=lambda n: (tider[n], datorer[n]["ordning"]))
        return namn, f"{namn}: kortast tidigare körtid för samma sorts jobb, {tider[namn]:.0f} s"
    namn = min(passar, key=lambda n: datorer[n]["ordning"])
    if len(passar) > 1:
        return namn, f"{namn}: ledig och snabbast enligt registret"
    return namn, f"{namn}: ledig nu"


def tid_till_plats(vill: dict, ledigt: dict, lopande: list[tuple[float | None, dict]]) -> float | None:
    """Sekunder tills jobbet väntas få plats. None när det inte går att säga.

    `lopande` är (sekunder kvar, resurser) för datorns lån. Ett lån utan känd
    tid, eller som redan har dragit över den, väntar jobbet aldrig på. Därför
    kan väntan inte bli längre än vad historiken lovade.
    """
    ledigt = dict(ledigt)
    kanda = sorted((x for x in lopande if x[0] is not None and x[0] > 0), key=lambda x: x[0])
    for kvar, resurser in kanda:
        for r in RESURSER:
            ledigt[r] += resurser[r]
        if ryms(vill, ledigt):
            return kvar
    return None


def reserv(kan: list[str], vill: dict, ledigt: dict, datorer: dict) -> str:
    """Datorn där ett länge väntande jobb får sin plats sparad.

    Den som är närmast att få plats. Yngre jobb får inte låna där, så det lediga
    växer bara. Byter valet dator är den nya ännu närmare. Jobbet svälter därför
    inte, även om det kan köra på flera datorer.
    """
    def andel(n):
        return min((max(0, min(1, ledigt[n][r] / vill[r])) for r in RESURSER if vill[r]), default=1)
    return max(kan, key=lambda n: (andel(n), -datorer[n]["ordning"]))


def placera(ko: list[dict], datorer: dict, ledigt: dict, upptagna: set, forbigang: float) -> dict:
    """Ger de äldre väntande jobben sin plats och ändrar `ledigt`.

    `ko` är äldre väntande jobb i turordning: {"krav", "vantat", "namn", "tider"}.
    `upptagna` är datorer där någon annan har anspråk på grafikkortet. Svaret
    är {dator: det senaste jobb som fått plats sparad där}.
    """
    fore = {}
    for jobb in ko:
        krav = jobb["krav"]
        vill = krav["behov"]
        kan, _ = tillatna(krav, datorer)
        if vill["grafikminne_mb"]:
            # Ett jobb som väntar på någon annans anspråk ska inte stoppa kön.
            kan = [n for n in kan if n not in upptagna]
        if not kan:
            continue
        passar = [n for n in kan if ryms(vill, ledigt[n])]
        if passar:
            namn = valj(passar, datorer, jobb["tider"])[0]
        elif jobb["vantat"] >= forbigang:
            namn = reserv(kan, vill, ledigt, datorer)
        else:
            continue
        dra(ledigt[namn], vill)
        fore[namn] = jobb["namn"]
    return fore
