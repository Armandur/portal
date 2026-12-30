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
        self.namn = []
        portal = self.hamta("portal")
        assert portal and portal["port"] == urlsplit(base).port, "Provdatabasen tillhör en annan server"
        assert portal["port"] != 8890, "Prov får inte köras på driftportalen"

    def hamta(self, namn):
        with closing(sqlite3.connect(self.db + "?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            return conn.execute("SELECT * FROM services WHERE name = ?", (namn,)).fetchone()

    def skapa(self, suffix):
        namn = f"aaa-stadprov-{uuid4().hex[:8]}-{suffix}"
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
    lank = page.get_by_role("link", name="städförslag")
    expect(lank).to_be_visible()
    lank.click()
    expect(page).to_have_url(prov.base + "/stadning")
    expect(post(page, enkel)).to_be_visible()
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
    expect(gamla.first).to_contain_text("Stoppa servern")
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

    page.route("**/api/stadning", lambda route: route.fulfill(json={
        "forslag": [], "behallda": [], "fel": None,
    }))
    with page.expect_response("**/api/stadning"):
        page.goto(prov.base + "/")
    expect(page.locator("#stadning-sammanfattning")).to_be_hidden()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base", required=True)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--bilder", required=True, type=Path)
    args = parser.parse_args()
    args.bilder.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as pw, pw.chromium.launch() as browser:
        for bredd in (390, 1280):
            for tema in ("light", "dark"):
                context = browser.new_context(
                    viewport={"width": bredd, "height": 850}, color_scheme=tema,
                    has_touch=bredd == 390,
                )
                page = context.new_page()
                fel = []
                page.on("pageerror", lambda exc: fel.append(str(exc)))
                prov = Provposter(args.base.rstrip("/"), args.db.resolve(), page.request)
                try:
                    kontrollera(page, prov, args.bilder, bredd, tema)
                    assert not fel, fel
                finally:
                    prov.stada()
                    context.close()
                print(f"{bredd}px, {tema}: alla klickprov gick igenom", flush=True)


if __name__ == "__main__":
    main()
