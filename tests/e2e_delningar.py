"""Klickprov för delningar. Kör med Playwright mot en isolerad testserver."""

import argparse
import base64
import os
import sqlite3
import subprocess
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from uuid import uuid4

from playwright.sync_api import expect, sync_playwright


class Fixtures:
    def __init__(self, base, db, request):
        self.base = base
        self.db = db.as_uri() + "?mode=ro"
        self.request = request
        self.ids = set()

    def row(self, uid):
        with closing(sqlite3.connect(self.db, uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            row = conn.execute("SELECT * FROM shares WHERE uid = ?", (uid,)).fetchone()
        return dict(row) if row else None

    def track(self, url):
        share = urlsplit(url)
        assert share.netloc == urlsplit(self.base).netloc, url
        uid = share.path.split("/")[2]
        self.ids.add(uid)
        assert self.row(uid), f"Den uppladdade delningen saknas i databaskopian: {uid}"
        return uid

    def upload(self, title, project, source_path):
        response = self.request.post(self.base + "/api/shares", data={
            "filename": "rapport.html",
            "content_b64": base64.b64encode(f"<h1>{title}</h1>".encode()).decode(),
            "description": title,
            "project": project,
            "source_path": source_path,
            "ttl_minutes": 4320,
        })
        assert response.ok, response.text()
        return self.track(response.json()["url"])

    def cleanup(self):
        if self.ids:
            response = self.request.post(self.base + "/api/shares/delete", data={"uids": list(self.ids)})
            assert response.ok, response.text()
            assert all(self.row(uid) is None for uid in self.ids)


def check_cli(fixtures, tag):
    cli = Path(__file__).resolve().parents[1] / "cli" / "svc"
    env = {**os.environ, "PORTAL_URL": fixtures.base}
    with TemporaryDirectory() as tmp:
        folder = Path(tmp) / os.fsdecode(b"m\xe5ndag")
        folder.mkdir()
        path = folder / "rapport.html"
        path.write_text("Version ett", encoding="utf-8")
        args = [str(cli), "share", str(path), "--desc", tag, "--project", tag]
        first = subprocess.run(
            [*args, "--ttl", "43200"], env=env, capture_output=True, text=True, check=True,
        )
        uid = fixtures.track(first.stdout.strip())
        expiry = fixtures.row(uid)["expires_at"]
        path.write_text("Version två", encoding="utf-8")
        second = subprocess.run(args, env=env, capture_output=True, text=True, check=True)
        assert first.stdout == second.stdout
        assert fixtures.row(uid)["expires_at"] == expiry
        offset = datetime.fromisoformat(expiry).utcoffset()
        assert offset == datetime.now().astimezone().utcoffset()
        assert f"Går ut: {expiry}" in second.stderr
        assert fixtures.request.get(second.stdout.strip()).text() == "Version två"


def check_list(page, fixtures, tag, width):
    project = f"Projekt {tag}"
    titles = [f"Dokument {index:02}" for index in range(52)]
    uids = [fixtures.upload(title, project, f"/e2e/{tag}/{index}") for index, title in enumerate(titles)]
    fixtures.upload("Annan grupp", f"Sidogrupp {tag}", f"/e2e/{tag}/annan")

    old = fixtures.row(uids[1])
    assert fixtures.upload(titles[1], project, f"/e2e/{tag}/1") == uids[1]
    assert fixtures.row(uids[1])["created_at"] == old["created_at"]
    assert fixtures.row(uids[1])["last_shared_at"] > old["last_shared_at"]

    page.goto(fixtures.base)
    home_shares = page.locator("#shares li a")
    expect(home_shares).to_have_count(5)
    expect(home_shares.first).to_have_text(titles[1])
    all_shares = page.get_by_role("link", name="Alla delningar", exact=False)
    if width == 390:
        assert all_shares.bounding_box()["height"] >= 44
    all_shares.click()
    expect(page).to_have_url(fixtures.base + "/delningar")
    group = page.get_by_role("region", name=project, exact=True)
    search = page.get_by_role("searchbox")
    visible_rows = group.locator("tbody tr:visible")
    expect(visible_rows).to_have_count(25)
    expect(visible_rows.first.locator(".share-title")).to_have_text(titles[1])
    expect(visible_rows.first.locator(".share-meta")).to_contain_text("Delad ")
    expect(visible_rows.first.locator(".share-expiry")).to_have_text("går ut om 3 dagar")

    # Titeln innehåller varken gruppnamnet eller vår unika projektkod.
    # Projektträffen ligger också utanför den första omgången.
    query = project + " " + titles[0]
    search.fill(query)
    expect(visible_rows).to_have_count(1)
    link = visible_rows.first.get_by_role("link", name=titles[0])
    expect(link).to_be_visible()
    link.click()
    expect(page.get_by_role("heading", name=titles[0])).to_be_visible()
    page.go_back()
    expect(search).to_have_value(query)
    expect(visible_rows).to_have_count(1)
    expect(visible_rows.first.get_by_role("link", name=titles[0])).to_be_visible()

    search.fill("")
    expect(visible_rows).to_have_count(25)
    more = group.get_by_role("button", name="Visa fler")
    more.click()
    expect(visible_rows).to_have_count(50)

    # Lägg en ny rad först medan filen är öppen. Det flyttar både den markerade
    # raden och den sista synliga raden en position på en färsk historikladdning.
    checked = visible_rows.nth(47).get_by_role("checkbox")
    checked.check()
    expect(page.get_by_role("button", name="Radera markerade (1)")).to_be_visible()
    last_link = visible_rows.last.get_by_role("link")
    opened_title = last_link.inner_text()
    last_link.scroll_into_view_if_needed()
    last_link.click()
    expect(page.get_by_role("heading", name=opened_title, exact=True)).to_be_visible()
    inserted = fixtures.upload("Ny delning under besöket", project, f"/e2e/{tag}/ny")
    page.go_back()
    expect(visible_rows.first).to_have_attribute("data-uid", inserted)
    expect(visible_rows).to_have_count(51)
    reopened = visible_rows.get_by_role("link", name=opened_title, exact=True)
    expect(reopened).to_be_in_viewport()
    expect(group.locator("input:checked")).to_have_count(0)
    expect(page.get_by_role("button", name="Radera markerade", exact=False)).to_be_hidden()

    # Pröva även pageshow med en bevarad DOM och ett återställt formulärfält.
    visible_rows.first.get_by_role("checkbox").check()
    page.evaluate("""() => {
        window.dispatchEvent(new PageTransitionEvent("pageshow", { persisted: true }));
        document.querySelector(".share-group:not([hidden]) input[type=checkbox]").checked = true;
    }""")
    expect(page.locator("#share-groups input:checked")).to_have_count(0)
    expect(page.get_by_role("button", name="Radera markerade", exact=False)).to_be_hidden()
    expect(visible_rows).to_have_count(51)
    expect(reopened).to_be_in_viewport()

    more.click()
    expect(visible_rows).to_have_count(53)
    expect(more).to_be_hidden()
    assert page.evaluate("document.documentElement.scrollWidth") == width
    if width == 390:
        assert visible_rows.first.locator(".share-title").bounding_box()["height"] >= 44
    else:
        action_column = group.get_by_role("columnheader", name="Åtgärder").bounding_box()
        sibling = page.get_by_role("region", name=f"Sidogrupp {tag}")
        assert sibling.get_by_role("columnheader", name="Åtgärder").bounding_box()["x"] == action_column["x"]
    checkbox = visible_rows.first.get_by_role("checkbox")
    expect(checkbox).to_have_css("border-radius", "4px")
    return group, uids, titles


def check_actions(page, fixtures, group, uids, titles, shots, width, scheme):
    dialog = page.get_by_role("dialog")
    status = page.locator("#shares-message")
    dismiss = page.get_by_role("button", name="Stäng besked")
    uid = uids[7]
    row = group.locator(f'[data-uid="{uid}"]')
    row.scroll_into_view_if_needed()
    assert page.evaluate("scrollY") > 500

    keep = row.get_by_role("button", name="Behåll")
    route = f"**/api/shares/{uid}"
    page.route(route, lambda request: request.abort())
    keep.click()
    expect(status).to_have_text("Kunde inte nå portalen. Försök igen.")
    expect(status).to_be_in_viewport()
    assert fixtures.row(uid)["expires_at"]
    dismiss.click()
    expect(status).to_be_hidden()
    page.unroute(route)

    extend = row.get_by_role("button", name="Förläng")
    for label, amount in (("1 dag", 1), ("3 dagar", 3), ("7 dagar", 7), ("30 dagar", 30), (None, 5)):
        before = datetime.fromisoformat(fixtures.row(uid)["expires_at"])
        extend.click()
        if label:
            dialog.get_by_role("button", name=label, exact=True).click()
        else:
            field = dialog.get_by_label("Antal dagar")
            field.fill(str(amount))
            field.press("Enter")
        expect(dialog).to_be_hidden()
        expect(status).to_have_text("Delningen är förlängd.")
        expect(status).to_be_in_viewport()
        assert datetime.fromisoformat(fixtures.row(uid)["expires_at"]) == before + timedelta(days=amount)
        dismiss.click()
    keep.click()
    expect(row.locator(".share-expiry")).to_have_text("utan slutdatum")
    expect(status).to_be_in_viewport()
    assert fixtures.row(uid)["expires_at"] is None
    dismiss.click()

    delete = row.get_by_role("button", name="Radera")
    delete.click()
    expect(dialog).to_be_visible()
    expect(dialog.get_by_text(titles[7], exact=True)).to_be_visible()
    expect(dialog.get_by_role("button", name="Radera")).to_have_class("share-danger")
    assert fixtures.row(uid) is not None
    dialog.get_by_role("button", name="Avbryt").click()
    assert fixtures.row(uid) is not None
    delete.click()
    dialog.press("Escape")
    assert fixtures.row(uid) is not None

    delete.click()
    before = page.evaluate("scrollY")
    dialog.get_by_role("button", name="Radera").click()
    expect(row).to_have_count(0)
    expect(status).to_have_text("Tog bort 1 delning.")
    assert fixtures.row(uid) is None
    assert abs(page.evaluate("scrollY") - before) < 200
    expect(group.locator(f'[data-uid="{uids[6]}"] .share-title')).to_be_focused()

    for item in (uids[4], uids[5]):
        checkbox = group.locator(f'[data-uid="{item}"]').get_by_role("checkbox")
        if width == 390:
            checkbox.tap()
            expect(checkbox).to_be_checked()
        else:
            checkbox.check()
    bulk = page.get_by_role("button", name="Radera markerade (2)", exact=True)
    expect(bulk).to_be_in_viewport()
    if shots:
        page.screenshot(path=shots / f"delningar-atgarder-{width}-{scheme}.png")
    bulk.click()
    expect(dialog.get_by_role("heading", name="Radera 2 delningar?")).to_be_visible()
    selected_titles = dialog.get_by_role("list", name="Delningar som tas bort")
    expect(selected_titles.get_by_role("listitem")).to_have_text([titles[4], titles[5]])
    assert all(fixtures.row(item) for item in (uids[4], uids[5]))
    if shots:
        page.screenshot(path=shots / f"delningar-dialog-{width}-{scheme}.png")
    dialog.get_by_role("button", name="Radera").click()
    expect(status).to_have_text("Tog bort 2 delningar.")
    expect(status).to_be_in_viewport()
    assert all(fixtures.row(item) is None for item in (uids[4], uids[5]))
    assert page.evaluate("document.activeElement.matches('.share-title')")

    many = uids[10:20]
    for item in many:
        group.locator(f'[data-uid="{item}"]').get_by_role("checkbox").check()
    page.get_by_role("button", name="Radera markerade (10)", exact=True).click()
    expect(selected_titles.get_by_role("listitem")).to_have_text(titles[10:20])
    assert selected_titles.evaluate("(list) => list.scrollHeight > list.clientHeight")
    dialog.get_by_role("button", name="Avbryt").click()
    assert all(fixtures.row(item) is not None for item in many)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--url", required=True, help="Adressen till din isolerade testserver")
    parser.add_argument("--database", type=Path, required=True, help="Testserverns databaskopia")
    parser.add_argument("--screenshots", type=Path)
    args = parser.parse_args()
    base = args.url.rstrip("/")
    if urlsplit(base).port in (None, 80, 443, 8890):
        parser.error("Ange en egen testport. Provet skapar och raderar provdelningar.")
    database = args.database.resolve()
    if not database.is_file():
        parser.error("Databaskopian saknas.")
    if args.screenshots:
        args.screenshots.mkdir(parents=True, exist_ok=True)

    tag = "Prov 5097 " + uuid4().hex[:8]
    with sync_playwright() as pw, pw.chromium.launch() as browser:
        request = pw.request.new_context()
        cli = Fixtures(base, database, request)
        try:
            check_cli(cli, tag)
            print("CLI: råa sökvägsbyte, länkbyte, lokal tidszon och oförkortat slutdatum.", flush=True)
        finally:
            cli.cleanup()
        for width, scheme in ((390, "light"), (390, "dark"), (1280, "light"), (1280, "dark")):
            context = browser.new_context(
                viewport={"width": width, "height": 850}, color_scheme=scheme, has_touch=width == 390,
            )
            fixtures = Fixtures(base, database, context.request)
            page = context.new_page()
            errors = []
            page.on("pageerror", lambda error: errors.append(str(error)))
            try:
                group, uids, titles = check_list(page, fixtures, f"{tag} {width} {scheme}", width)
                check_actions(page, fixtures, group, uids, titles, args.screenshots, width, scheme)
                assert not errors, errors
            finally:
                fixtures.cleanup()
                context.close()
            print(f"Playwright: {width} px, {scheme}. Lista, sökning, historik, åtgärder och databaskopia.", flush=True)


if __name__ == "__main__":
    main()
