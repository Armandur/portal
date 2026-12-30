"""Klickprov på en isolerad portalkopia med egna döda registerposter."""

import argparse
import sqlite3
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright


class Provposter:
    def __init__(self, base: str, db: Path, request):
        self.base = base
        self.db = db.as_uri()
        self.request = request
        self.provid = uuid4().hex[:8]
        self.namn = []
        portal = self.hamta("portal")
        assert portal and portal["port"] == urlsplit(base).port, "Provdatabasen tillhör en annan server"
        assert portal["port"] != 8890, "Prov får inte köras på driftportalen"

    def hamta(self, namn):
        with closing(sqlite3.connect(self.db + "?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            return conn.execute("SELECT * FROM services WHERE name = ?", (namn,)).fetchone()

    def skapa(self, suffix):
        namn = f"aaa-stadprov-{self.provid}-{suffix}"
        svar = self.request.post(self.base + "/api/services", data={
            "name": namn, "project": "Städprov", "kind": "systemd", "unit": namn + ".service",
        })
        assert svar.status == 201, svar.text()
        assert self.hamta(namn), f"Posten {namn} saknas i provdatabasen"
        self.namn.append(namn)
        return namn

    def stada(self):
        for namn in self.namn:
            if self.hamta(namn):
                svar = self.request.delete(self.base + "/api/services/" + namn)
                assert svar.ok, svar.text()


def post(page, namn):
    return page.locator(f'li[data-post="{namn}"]')


def markering(page, namn):
    return page.get_by_role("checkbox", name=f"Markera {namn}", exact=True)


def kontrollera(page, prov, bilder: Path, bredd, tema):
    enkel, flera1, flera2 = [prov.skapa(suffix) for suffix in ("enkel", "flera1", "flera2")]
    page.goto(prov.base + "/")
    lank = page.locator("#stadning-sammanfattning").get_by_role("link", name="städförslag")
    expect(lank).to_be_visible()
    assert lank.bounding_box()["height"] >= 44
    lank.click()
    expect(page).to_have_url(prov.base + "/stadning")
    expect(post(page, enkel)).to_be_visible()
    assert page.get_by_role("link", name="Portalen", exact=True).bounding_box()["height"] >= 44
    expect(post(page, enkel)).to_contain_text("Portalen upptäckte det i dag")
    expect(page.get_by_text("Du kan ångra valet", exact=False)).to_be_visible()
    expect(page.get_by_role("heading", name="Döda poster")).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
    expect(page.locator("main")).to_have_attribute("aria-busy", "false")

    page.evaluate("scrollTo(0, 0)")
    page.screenshot(path=bilder / f"lista-{bredd}-{tema}.png", full_page=True)
    post(page, enkel).get_by_role("button", name="Behåll", exact=True).click()
    expect(page.locator("#behallda").locator(post(page, enkel))).to_be_visible()
    expect(page.get_by_role("status").filter(has_text="Portalen behöll posten.")).to_be_visible()
    assert prov.hamta(enkel)["stadning_behall"] == 1
    post(page, enkel).get_by_role("button", name="Ångra behåll").click()
    expect(page.locator("#dod").locator(post(page, enkel))).to_be_visible()
    assert prov.hamta(enkel)["stadning_behall"] == 0

    gamla = page.locator("#testserver li")
    expect(page.locator("#testserver > p")).to_contain_text("stoppa en systemd-enhet")
    expect(gamla.first.locator("code")).to_contain_text("systemctl --user stop")
    expect(gamla.first.get_by_role("button", name="Ta bort posten")).to_have_count(0)
    gammalt_namn = gamla.first.get_attribute("data-post")
    assert gammalt_namn
    gamla.first.get_by_role("button", name="Behåll", exact=True).click()
    expect(page.locator("#behallda").locator(post(page, gammalt_namn))).to_be_visible()
    post(page, gammalt_namn).get_by_role("button", name="Ångra behåll").click()
    expect(page.locator("#testserver").locator(post(page, gammalt_namn))).to_be_visible()

    dialog = page.get_by_role("dialog")
    ensamknapp = post(page, enkel).get_by_role("button", name="Ta bort posten")
    ensamknapp.click()
    expect(dialog.get_by_role("listitem")).to_have_text([enkel])
    expect(dialog.get_by_role("button", name="Avbryt")).to_be_focused()
    dialog.get_by_role("button", name="Avbryt").click()
    expect(dialog).to_be_hidden()
    expect(ensamknapp).to_be_focused()
    assert prov.hamta(enkel)
    ensamknapp.click()
    dialog.get_by_role("button", name="Ta bort", exact=True).click()
    expect(post(page, enkel)).to_have_count(0)
    expect(page.get_by_role("status").filter(has_text="Portalen tog bort posten.")).to_be_visible()
    expect(page.locator(":focus")).to_have_count(1)
    assert prov.hamta(enkel) is None

    markering(page, flera1).check()
    expect(page.get_by_role("button", name="Ta bort markerade (1)")).to_be_visible()
    page.get_by_role("link", name="Portalen", exact=True).click()
    page.go_back()
    expect(post(page, flera1)).to_be_visible()
    expect(markering(page, flera1)).not_to_be_checked()
    expect(page.get_by_role("button", name="Ta bort markerade")).to_be_hidden()
    markering(page, flera1).check()
    markering(page, flera2).check()
    page.get_by_role("button", name="Ta bort markerade (2)").click()
    expect(dialog.get_by_role("listitem")).to_have_count(2)
    expect(dialog.get_by_text(flera1, exact=True)).to_be_visible()
    expect(dialog.get_by_text(flera2, exact=True)).to_be_visible()
    assert page.evaluate("document.documentElement.scrollWidth === window.innerWidth")
    page.screenshot(path=bilder / f"bekraftelse-{bredd}-{tema}.png")
    dialog.get_by_role("button", name="Ta bort", exact=True).click()
    expect(post(page, flera1)).to_have_count(0)
    expect(post(page, flera2)).to_have_count(0)
    expect(page.get_by_role("status").filter(has_text="Portalen tog bort 2 poster.")).to_be_visible()
    assert prov.hamta(flera1) is None and prov.hamta(flera2) is None
    assert prov.hamta(gammalt_namn)["stadning_behall"] == 0

    fler_floden(page, prov, bilder, bredd, tema)


def fler_floden(page, prov, bilder, bredd, tema):
    nya = [prov.skapa(f"{index:02d}") for index in range(12)]
    page.reload()
    expect(post(page, nya[-1])).to_be_visible()
    for namn in nya:
        markering(page, namn).check()
    page.get_by_role("button", name="Ta bort markerade (12)").click()
    dialog = page.get_by_role("dialog")
    expect(dialog.get_by_role("heading")).to_contain_text("12 poster")
    expect(dialog.get_by_text("Rulla i listan")).to_be_visible()
    expect(dialog.get_by_text("Portalen lämnar processer, containrar och tjänstens filer orörda.")).to_be_visible()
    lista = dialog.get_by_role("list")
    assert lista.evaluate("nod => nod.scrollHeight > nod.clientHeight")
    sista = dialog.get_by_role("listitem").last
    sista.scroll_into_view_if_needed()
    assert lista.evaluate("nod => nod.scrollTop") > 0
    page.screenshot(path=bilder / f"lang-dialog-{bredd}-{tema}.png")
    dialog.get_by_role("button", name="Avbryt").click()

    led = page.locator("#dod li").filter(has_text=nya[-1]).get_by_role("button", name="Behåll", exact=True)
    led.scroll_into_view_if_needed()
    pos = page.evaluate("window.scrollY")
    assert pos > 200
    led.click()
    expect(page.locator("#behallda").locator(post(page, nya[-1]))).to_be_visible()
    assert abs(page.evaluate("window.scrollY") - pos) <= 5
    expect(page.locator("#dod strong:focus")).to_have_count(1)
    for namn in nya[:-1]:
        expect(markering(page, namn)).to_be_checked()
    page.get_by_role("button", name="Stäng besked").click()
    expect(page.locator("#stadning-besked")).to_be_hidden()

    # En granne i gruppen finns kvar när den första åtgärden ångras.
    post(page, nya[-2]).get_by_role("button", name="Behåll", exact=True).click()
    expect(page.locator("#behallda").locator(post(page, nya[-2]))).to_be_visible()
    angra = post(page, nya[-1]).get_by_role("button", name="Ångra behåll")
    angra.scroll_into_view_if_needed()
    angra.evaluate("""knapp => knapp.addEventListener(
        'click', () => { window.provrullning = scrollY; }, {once: true, capture: true}
    )""")
    angra.click()
    expect(page.locator("#dod").locator(post(page, nya[-1]))).to_be_visible()
    expect(post(page, nya[-2]).locator("strong")).to_be_focused()
    rullning = page.evaluate("""() => ({
        nu: scrollY, fore: window.provrullning,
        max: document.documentElement.scrollHeight - innerHeight,
    })""")
    assert abs(rullning["nu"] - min(rullning["fore"], rullning["max"])) <= 5, rullning
    for namn in nya[:-2]:
        expect(markering(page, namn)).to_be_checked()
    expect(markering(page, nya[-1])).not_to_be_checked()

    andrad = nya[-3]
    assert prov.request.patch(prov.base + f"/api/services/{andrad}", data={"description": "Ny version"}).ok
    page.get_by_role("button", name="Ta bort markerade (10)").click()
    dialog.get_by_role("button", name="Ta bort", exact=True).click()
    besked = page.locator("#stadning-besked")
    expect(besked).to_contain_text("Driftläget eller registret har ändrats")
    expect(besked).to_be_in_viewport()
    expect(markering(page, andrad)).not_to_be_checked()
    for namn in (namn for namn in nya[:-2] if namn != andrad):
        expect(markering(page, namn)).to_be_checked()
    assert all(prov.hamta(namn) for namn in nya)
    page.screenshot(path=bilder / f"konflikt-{bredd}-{tema}.png")
    markering(page, andrad).check()
    expect(besked).to_be_hidden()

    def simulera(route):
        if route.request.method == "POST":
            route.abort()
        else:
            route.continue_()

    page.route("**/api/stadning", simulera)
    knapp = post(page, andrad).get_by_role("button", name="Behåll", exact=True)
    knapp.click()
    expect(besked).to_contain_text("Portalen kunde inte slutföra åtgärden")
    expect(besked).to_be_in_viewport()
    expect(knapp).to_be_focused()
    expect(markering(page, andrad)).to_be_checked()
    page.unroute("**/api/stadning", simulera)

    def laddfel(route):
        route.fulfill(status=503, body="provfel")

    page.route("**/api/stadning", laddfel)
    page.reload()
    retry = page.get_by_role("button", name="Försök igen")
    expect(retry).to_be_visible()
    page.unroute("**/api/stadning", laddfel)
    retry.click()
    expect(post(page, andrad)).to_be_visible()
    expect(retry).to_be_hidden()

    behallna = prov.request.get(prov.base + "/api/stadning").json()["behallda"]
    assert [post["name"] for post in behallna] == [nya[-2]]

    def visa_endast_behallda(route):
        if route.request.method == "GET":
            route.fulfill(json={"forslag": [], "behallda": behallna, "fel": None})
        else:
            route.continue_()

    page.route("**/api/stadning", visa_endast_behallda)
    page.goto(prov.base + "/")
    lank = page.locator("#stadning-sammanfattning").get_by_role("link", name="Städning", exact=True)
    expect(lank).to_be_visible()
    lank.click()
    expect(page.locator("#behallda").locator(post(page, nya[-2]))).to_be_visible()
    post(page, nya[-2]).get_by_role("button", name="Ångra behåll").click()
    expect(page.locator("#dod").locator(post(page, nya[-2]))).to_be_visible()
    assert prov.hamta(nya[-2])["stadning_behall"] == 0
    page.unroute("**/api/stadning", visa_endast_behallda)

    page.route("**/api/stadning", lambda route: route.fulfill(json={
        "forslag": [], "behallda": [], "fel": None,
    }))
    with page.expect_response("**/api/stadning"):
        page.goto(prov.base + "/")
    expect(page.locator("#stadning-sammanfattning")).to_be_hidden()


def besked_vid_botten(page, prov, bilder, bredd, tema):
    namn = prov.skapa("botten")
    page.goto(prov.base + "/stadning")
    kryss = markering(page, namn)
    expect(kryss).to_be_visible()
    kryss.check()

    def neka(route):
        if route.request.method == "POST":
            route.abort()
        else:
            route.continue_()

    page.route("**/api/stadning", neka)
    startknapp = post(page, namn).get_by_role("button", name="Behåll", exact=True)
    startknapp.click()
    besked = page.locator("#stadning-besked")
    expect(besked).to_contain_text("Portalen kunde inte slutföra åtgärden")
    page.unroute("**/api/stadning", neka)
    page.evaluate("window.scrollTo({top: document.documentElement.scrollHeight, behavior: 'instant'})")
    sista = page.locator("#testserver li").last
    sista_namn = sista.get_attribute("data-post")
    sista_knapp = sista.get_by_role("button", name="Behåll", exact=True)
    assert sista_namn
    knapp = sista_knapp.bounding_box()
    lada = page.locator("#stadning-atgarder").bounding_box()
    assert knapp and lada and lada["height"] > 128, lada
    assert knapp["y"] >= 0 and knapp["y"] + knapp["height"] <= lada["y"], (knapp, lada)
    page.screenshot(path=bilder / f"botten-{bredd}-{tema}.png")
    sista_knapp.click()
    expect(page.locator("#behallda").locator(post(page, sista_namn))).to_be_visible()
    post(page, sista_namn).get_by_role("button", name="Ångra behåll").click()
    expect(page.locator("#testserver").locator(post(page, sista_namn))).to_be_visible()

    kryss.uncheck()
    page.route("**/api/stadning", neka)
    startknapp.click()
    expect(besked).to_be_in_viewport()
    stang = page.get_by_role("button", name="Stäng besked")
    stang.focus()
    page.keyboard.press("Enter")
    expect(besked).to_be_hidden()
    expect(startknapp).to_be_focused()
    page.unroute("**/api/stadning", neka)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--bilder", required=True, type=Path)
    parser.add_argument("--bredd", type=int, choices=(320, 390, 1280))
    parser.add_argument("--tema", choices=("light", "dark"))
    args = parser.parse_args()
    args.bilder.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw, pw.chromium.launch() as browser:
        for bredd in (args.bredd,) if args.bredd else (320, 390, 1280):
            for tema in (args.tema,) if args.tema else ("light", "dark"):
                context = browser.new_context(
                    viewport={"width": bredd, "height": 568 if bredd == 320 else 850}, color_scheme=tema,
                    has_touch=bredd <= 390,
                )
                page = context.new_page()
                fel = []
                page.on("pageerror", lambda exc: fel.append(str(exc)))
                prov = Provposter(args.base.rstrip("/"), args.db.resolve(), page.request)
                try:
                    if bredd >= 390:
                        kontrollera(page, prov, args.bilder, bredd, tema)
                        page.unroute_all()
                    if bredd <= 390:
                        besked_vid_botten(page, prov, args.bilder, bredd, tema)
                    assert not fel, fel
                finally:
                    prov.stada()
                    context.close()
                print(f"{bredd}px, {tema}: alla klickprov gick igenom", flush=True)


if __name__ == "__main__":
    main()
